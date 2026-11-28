// SPDX-License-Identifier: GPL-3.0-or-later
use crate::{
    Result,
    compile_args::{CompileArgs, expand_response_files, take},
    lex::{self, Edition, Kind},
};
use std::path::{Path, PathBuf};

// Stock Ninja and Unix Makefiles apply a build-tool escaping layer before
// the shell sees the command. CMake spells a literal dollar as \$$ in these
// File API fragments. Accept literal words only and never evaluate expansions.
pub(super) fn decode_fragment(fragment: &str, output: &mut Vec<String>) -> Result<()> {
    let mut chars = fragment.chars();
    let mut quote = None;
    let mut word = None::<String>;
    while let Some(c) = chars.next() {
        if c.is_control() && c != '\t' {
            return Err("control character in CMake compile fragment".into());
        }
        if quote == Some('\'') {
            if c == '\'' {
                quote = None;
            } else if c == '$' {
                return Err("unresolved dollar in CMake compile fragment".into());
            } else {
                word.get_or_insert_with(String::new).push(c);
            }
            continue;
        }
        if quote.is_none() && matches!(c, ' ' | '\t') {
            output.extend(word.take());
            continue;
        }
        let word = word.get_or_insert_with(String::new);
        match c {
            '\'' if quote.is_none() => quote = Some('\''),
            '"' => quote = if quote.is_none() { Some('"') } else { None },
            '\\' => {
                let escaped = chars
                    .next()
                    .ok_or("trailing escape in CMake compile fragment")?;
                if escaped == '$' {
                    if chars.next() != Some('$') {
                        return Err("unresolved dollar escape in CMake compile fragment".into());
                    }
                } else if escaped.is_control() && escaped != '\t' {
                    return Err("control character in CMake compile fragment".into());
                } else if quote.is_some() && !matches!(escaped, '"' | '\\' | '\x60') {
                    word.push('\\');
                }
                word.push(escaped);
            }
            '$' | '\x60' => return Err("unevaluated expansion in CMake compile fragment".into()),
            '#' | ';' | '&' | '|' | '(' | ')' | '<' | '>' | '*' | '?' | '[' | '~'
                if quote.is_none() =>
            {
                return Err(
                    format!("unquoted shell character {c:?} in CMake compile fragment").into(),
                );
            }
            c => word.push(c),
        }
    }
    if quote.is_some() {
        return Err("unterminated quote in CMake compile fragment".into());
    }
    output.extend(word);
    Ok(())
}

#[derive(Debug, PartialEq, Eq)]
pub(super) struct Extern {
    pub name: String,
    pub path: Option<PathBuf>,
}

pub(super) fn parse(
    flags: &[String],
    cwd: &Path,
    root: &Path,
) -> Result<(CompileArgs, Vec<Extern>)> {
    let source = root.to_str().ok_or("Rust source path is not UTF-8")?;
    // Supply the fixed native rule positions before sharing the driver's
    // option extraction. Depfile/output values are irrelevant to the graph.
    let mut args = ["--rustc", "rustc", "--depfile", "depfile"]
        .map(String::from)
        .to_vec();
    args.extend(expand_response_files(flags.iter().cloned(), cwd)?);
    args.extend(["-o", "object", source].map(String::from));
    take(&mut args, "--rustc")?;
    take(&mut args, "--cxx")?;
    take(&mut args, "-o")?;
    let compile = CompileArgs::parse_at(args, cwd)?;
    let (input, flags) = compile
        .passthrough
        .split_last()
        .ok_or("missing Rust input")?;
    if input != source {
        return Err("Rpp compile options do not leave the codemodel's Rust input in place".into());
    }
    if !matches!(compile.edition.as_str(), "2015" | "2018" | "2021" | "2024") {
        return Err(format!("unsupported Rust edition {:?}", compile.edition).into());
    }
    let externs = rustc_externs(flags)?;
    Ok((compile, externs))
}

fn rustc_externs(flags: &[String]) -> Result<Vec<Extern>> {
    let mut externs = Vec::new();
    for flag in rustc_flags(flags)? {
        if let Flag::Long("extern", Some(value)) = flag {
            let (name, path) = value
                .split_once('=')
                .map_or((value, None), |(name, path)| (name, Some(path)));
            if !lex::scan_fragment(name, Edition::Rust2024).is_ok_and(|lexed| {
                matches!(&lexed.tokens[..], [token] if token.kind == (Kind::Identifier { raw: false }))
            }) || path == Some("") {
                return Err(format!("unsupported --extern argument {value:?}").into());
            }
            externs.push(Extern {
                name: name.into(),
                path: path.map(PathBuf::from),
            });
        }
    }
    Ok(externs)
}

pub(super) enum Flag<'a> {
    Long(&'a str, Option<&'a str>),
    Short(char, Option<&'a str>),
}

// One syntax reader for graph edges and the semantic query allowlist. In
// particular, neither consumer can mistake an operand for a separate flag.
pub(super) fn rustc_flags(flags: &[String]) -> Result<Vec<Flag<'_>>> {
    if flags.iter().any(|arg| arg.starts_with('@')) {
        return Err("nested rustc response files are unsupported in project export".into());
    }
    let mut normalized = Vec::new();
    let mut args = flags.iter().map(String::as_str);
    while let Some(arg) = args.next() {
        if let Some(long) = arg.strip_prefix("--") {
            let (option, value) = long
                .split_once('=')
                .map_or((long, None), |(k, v)| (k, Some(v)));
            let operand = match option {
                "extern" | "cfg" | "check-cfg" | "codegen" | "allow" | "warn" | "deny"
                | "forbid" | "force-warn" | "cap-lints" | "error-format" | "json" | "color"
                | "diagnostic-width" | "remap-path-prefix" | "out-dir" => Some(
                    value
                        .or_else(|| args.next())
                        .ok_or_else(|| format!("missing value for --{option}"))?,
                ),
                "verbose" if value.is_none() => None,
                "edition" => {
                    return Err("multiple Rust editions in the effective compiler arguments".into());
                }
                _ => {
                    return Err(
                        format!("unsupported rustc argument {arg:?} for project export").into(),
                    );
                }
            };
            normalized.push(Flag::Long(option, operand));
        } else if let Some(short) = arg.strip_prefix('-').filter(|short| !short.is_empty()) {
            for (index, c) in short.char_indices() {
                match c {
                    'g' | 'O' | 'v' => normalized.push(Flag::Short(c, None)),
                    'C' | 'L' | 'l' | 'A' | 'W' | 'D' | 'F' => {
                        let value = if index + 1 == short.len() {
                            args.next()
                                .ok_or_else(|| format!("missing value for -{c}"))?
                        } else {
                            &short[index + 1..]
                        };
                        if c == 'L'
                            && !value.split_once('=').is_some_and(|(kind, path)| {
                                matches!(kind, "dependency" | "native" | "framework")
                                    && !path.is_empty()
                            })
                        {
                            return Err(format!(
                                "-L {value:?} may discover direct crates without --extern; use explicit --extern bindings and typed -L paths"
                            ).into());
                        }
                        normalized.push(Flag::Short(c, Some(value)));
                        break;
                    }
                    _ => {
                        return Err(format!(
                            "unsupported rustc argument {arg:?} for project export"
                        )
                        .into());
                    }
                }
            }
        } else {
            return Err(format!("unexpected rustc argument {arg:?} before the crate root").into());
        }
    }
    Ok(normalized)
}
