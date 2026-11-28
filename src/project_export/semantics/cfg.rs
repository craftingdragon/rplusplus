// SPDX-License-Identifier: GPL-3.0-or-later
use crate::{
    Result,
    lex::{self, Edition, Kind, Literal},
};
use std::{collections::BTreeSet, fmt};

use super::super::arguments::{Flag, rustc_flags};

#[derive(Clone, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub(super) struct Atom {
    key: String,
    value: Option<String>,
}

impl fmt::Display for Atom {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.key)?;
        if let Some(value) = &self.value {
            write!(f, "=\"{value}\"")?;
        }
        Ok(())
    }
}

pub(super) type Set = BTreeSet<Atom>;

pub(super) fn parse(stdout: &str) -> Result<Set> {
    let mut result = Set::new();
    for line in stdout.lines() {
        let (key, value) = match line.split_once('=') {
            Some((key, rhs)) => {
                let value = rhs
                    .strip_prefix('"')
                    .and_then(|s| s.strip_suffix('"'))
                    .ok_or("rustc returned an invalid cfg string")?;
                if !value.chars().all(compatible) {
                    return Err(format!("cfg {key} contains a string not faithfully supported by both rust-analyzer versions").into());
                }
                (key, Some(value.to_owned()))
            }
            None => (line, None),
        };
        if !lex::scan_fragment(key, Edition::Rust2024).is_ok_and(|tokens| {
            matches!(&tokens.tokens[..], [token] if token.kind == Kind::Identifier { raw: false })
        }) {
            return Err("rustc returned an invalid cfg key".into());
        }
        result.insert(Atom {
            key: key.into(),
            value,
        });
    }
    if result.is_empty() {
        return Err("rustc returned no cfg atoms".into());
    }
    Ok(result)
}

fn compatible(c: char) -> bool {
    !matches!(c, '"' | '\\') && !c.is_control()
}

fn explicit_cfg(text: &str) -> Result<()> {
    let error = || {
        format!(
            "unsupported --cfg {text:?}; use a flag or a string value representable in both supported rust-analyzer versions"
        )
    };
    let lexed = lex::scan_fragment(text, Edition::Rust2024).map_err(|_| error())?;
    let tokens: Vec<_> = lexed
        .tokens
        .iter()
        .filter(|token| !token.kind.trivia())
        .collect();
    let [key, rest @ ..] = tokens.as_slice() else {
        return Err(error().into());
    };
    if !matches!(key.kind, Kind::Identifier { .. }) {
        return Err(error().into());
    }
    if rest.is_empty() {
        return Ok(());
    }
    let [equal, literal] = rest else {
        return Err(error().into());
    };
    if equal.kind != Kind::Punct('=') {
        return Err(error().into());
    }
    let spelling = lexed.text(literal.span);
    let valid = match literal.kind {
        Kind::Literal(Literal::String) => spelling
            .strip_prefix('"')
            .and_then(|s| s.strip_suffix('"'))
            .is_some_and(compatible_cooked_literal),
        Kind::Literal(Literal::RawString) => {
            let quote = spelling.find('"').ok_or_else(error)?;
            let suffix = &spelling[1..quote];
            spelling[quote + 1..]
                .strip_suffix(suffix)
                .and_then(|s| s.strip_suffix('"'))
                .is_some_and(|s| s.chars().all(compatible))
        }
        _ => false,
    };
    if !valid {
        return Err(error().into());
    }
    Ok(())
}

// rustc prints decoded cfg strings without escaping, so a CR/LF in an
// explicit value can masquerade as another atom. Check literal escapes
// before querying. rustc still interprets the original argument.
fn compatible_cooked_literal(value: &str) -> bool {
    let mut chars = value.chars();
    while let Some(c) = chars.next() {
        let decoded = if c == '\\' {
            match chars.next() {
                Some('\'') => Some('\''),
                Some('x') => (|| {
                    let hi = chars.next()?.to_digit(16)?;
                    let lo = chars.next()?.to_digit(16)?;
                    char::from_u32(hi * 16 + lo)
                })(),
                Some('u') if chars.next() == Some('{') => {
                    let digits: String = chars
                        .by_ref()
                        .take_while(|&ch| ch != '}')
                        .filter(|&ch| ch != '_')
                        .collect();
                    u32::from_str_radix(&digits, 16)
                        .ok()
                        .and_then(char::from_u32)
                }
                _ => None,
            }
        } else {
            Some(c)
        };
        if !decoded.is_some_and(compatible) {
            return false;
        }
    }
    true
}

pub(super) fn query_flags(flags: &[String]) -> Result<Vec<String>> {
    let mut arguments = Vec::new();
    for flag in rustc_flags(flags)? {
        match flag {
            Flag::Long("cfg", Some(value)) => {
                explicit_cfg(value)?;
                arguments.push(format!("--cfg={value}"));
            }
            Flag::Short('C', Some(value)) | Flag::Long("codegen", Some(value)) => {
                let name = value.split_once('=').map_or(value, |(name, _)| name);
                match name {
                    "opt-level" | "debug-assertions" | "panic" | "target-cpu"
                    | "target-feature" | "overflow-checks" | "relocation-model" | "code-model"
                    | "debuginfo" => arguments.push(format!("-C{value}")),
                    "metadata"
                    | "extra-filename"
                    | "linker"
                    | "linker-flavor"
                    | "link-arg"
                    | "link-args"
                    | "link-self-contained"
                    | "link-dead-code"
                    | "prefer-dynamic"
                    | "codegen-units"
                    | "lto"
                    | "embed-bitcode"
                    | "incremental"
                    | "strip"
                    | "split-debuginfo"
                    | "rpath"
                    | "no-redzone"
                    | "force-frame-pointers"
                    | "force-unwind-tables"
                    | "symbol-mangling-version" => (),
                    _ => {
                        return Err(format!(
                            "unsupported rustc codegen option -C {name} for cfg queries"
                        )
                        .into());
                    }
                }
            }
            Flag::Short(flag @ ('g' | 'O'), None) => arguments.push(format!("-{flag}")),
            Flag::Short(flag @ ('A' | 'W' | 'D' | 'F'), Some(value)) => {
                arguments.push(format!("-{flag}{value}"))
            }
            Flag::Long(
                flag @ ("allow" | "warn" | "deny" | "forbid" | "force-warn" | "cap-lints"),
                Some(value),
            ) => arguments.push(format!("--{flag}={value}")),
            Flag::Long(
                "extern" | "check-cfg" | "error-format" | "json" | "color" | "diagnostic-width"
                | "remap-path-prefix" | "out-dir" | "verbose",
                _,
            )
            | Flag::Short('v' | 'L' | 'l', _) => (),
            _ => return Err("unclassified rustc flag for cfg queries".into()),
        }
    }
    Ok(arguments)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recognized_cfg_atoms_keep_boolean_and_multiple_values() {
        let atoms =
            parse("unix\nfeature=\"01\"\nfeature=\"\"\nfeature=\"  東京=Ω  \"\nunix\n").unwrap();
        assert_eq!(
            atoms.iter().map(ToString::to_string).collect::<Vec<_>>(),
            [
                "feature=\"\"",
                "feature=\"  東京=Ω  \"",
                "feature=\"01\"",
                "unix"
            ]
        );
        assert!(parse(r#"feature="c:\""#).is_err());
        assert!(parse(r#"feature="say "Hello""#).is_err());
    }

    #[test]
    fn preflights_explicit_literals_before_split_lines() {
        for text in [
            r#"feature="caf\u{e9}""#,
            r##"feature=r#"  Ω  "#"##,
            r#"r#type="\x41""#,
            "plain",
        ] {
            assert!(explicit_cfg(text).is_ok(), "{text}");
        }
        for text in [
            r#"feature="x\\""#,
            r#"feature="escaped\"quote""#,
            r#"feature="\x0a""#,
            r#"feature="\u{000a}""#,
            r#"feature="\t""#,
            r#"feature="literal\nline""#,
            r##"feature=r#"with \ slash"#"##,
            "feature=\"a\nsecond\"",
        ] {
            assert!(explicit_cfg(text).is_err(), "{text}");
        }
    }

    #[test]
    fn parses_ordered_split_combined_and_compound_flags_once() {
        let flags = [
            "-Og",
            "-C",
            "opt-level=1",
            "--codegen=panic=unwind",
            "--cfg",
            "feature=\"value\"",
            "--cfg=debug",
            "--extern=alias=lib.rlib",
            "-Ldependency=lib",
            "-Cincremental=build",
            "--out-dir",
            "out",
            "-Ctarget-feature=+sse3",
        ]
        .map(String::from);
        assert_eq!(
            query_flags(&flags).unwrap(),
            [
                "-O",
                "-g",
                "-Copt-level=1",
                "-Cpanic=unwind",
                "--cfg=feature=\"value\"",
                "--cfg=debug",
                "-Ctarget-feature=+sse3"
            ]
        );
        assert!(query_flags(&["-Cllvm-args=anything".into()]).is_err());
    }
}
