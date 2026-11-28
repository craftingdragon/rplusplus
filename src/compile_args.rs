// SPDX-License-Identifier: GPL-3.0-or-later
use crate::Result;
use std::{
    collections::BTreeMap,
    fs,
    io::Read,
    path::{Path, PathBuf},
};

pub(crate) const MAX_ENV_ENTRIES: usize = 1024;
const MAX_ENV_BYTES: usize = 1024 * 1024;

pub(crate) fn replay_kind(kind: &str, entry: &str) -> Option<&'static str> {
    match kind {
        "rlib" => None,
        "staticlib" => Some("staticlib"),
        _ if entry == "CXX" => Some("staticlib"),
        _ => Some("bin"),
    }
}

#[derive(Debug, Default, PartialEq, Eq)]
pub(crate) struct RustcEnvironment(BTreeMap<String, String>);

impl RustcEnvironment {
    pub(crate) fn parse<'a>(entries: impl IntoIterator<Item = &'a str>) -> Result<Self> {
        let mut values = BTreeMap::new();
        let mut bytes = 0;
        for entry in entries {
            if values.len() == MAX_ENV_ENTRIES || entry.len() > MAX_ENV_BYTES - bytes {
                return Err("explicit Rust compiler environment is too large".into());
            }
            bytes += entry.len();
            let (key, value) = entry
                .split_once('=')
                .ok_or("Rust compiler environment entry requires KEY=value")?;
            let mut key_bytes = key.bytes();
            if !key_bytes
                .next()
                .is_some_and(|b| b.is_ascii_alphabetic() || b == b'_')
                || !key_bytes.all(|b| b.is_ascii_alphanumeric() || b == b'_')
            {
                return Err(
                    "invalid Rust compiler environment key; use [A-Za-z_][A-Za-z0-9_]*".into(),
                );
            }
            if value.contains('\0') {
                return Err("Rust compiler environment value contains a NUL byte".into());
            }
            if values.insert(key.to_owned(), value.to_owned()).is_some() {
                return Err(format!("duplicate Rust compiler environment key: {key}").into());
            }
        }
        Ok(Self(values))
    }

    pub(crate) fn values(&self) -> &BTreeMap<String, String> {
        &self.0
    }
}

fn read_cmake_environment(path: &Path) -> Result<Vec<String>> {
    let mut text = String::new();
    let result = fs::File::open(path).and_then(|file| {
        file.take((2 * MAX_ENV_BYTES) as u64 + 1)
            .read_to_string(&mut text)
    });
    result.map_err(|error| {
        format!(
            "cannot read Rust compiler environment {}: {error}; reconfigure the build",
            path.display()
        )
    })?;
    if text.len() > 2 * MAX_ENV_BYTES {
        return Err("Rust compiler environment file is too large".into());
    }
    let list = text
        .strip_prefix("rpp-rustc-env-v1\n")
        .ok_or("invalid Rust compiler environment file; reconfigure the build")?;
    // CMake lists split only at unescaped semicolons outside square brackets.
    let mut fields = Vec::new();
    let mut field = String::new();
    let mut brackets = 0;
    let mut chars = list.chars().peekable();
    while let Some(ch) = chars.next() {
        match ch {
            '\\' if chars.peek() == Some(&';') => {
                chars.next();
                field.push(';');
            }
            ';' if brackets == 0 => {
                if !field.is_empty() {
                    fields.push(std::mem::take(&mut field));
                    if fields.len() > MAX_ENV_ENTRIES {
                        return Err("explicit Rust compiler environment is too large".into());
                    }
                }
            }
            '[' => {
                brackets += 1;
                field.push(ch);
            }
            ']' => {
                brackets -= 1;
                field.push(ch);
            }
            _ => field.push(ch),
        }
    }
    if brackets != 0 {
        return Err("unbalanced square brackets in RPP_RUSTC_ENV CMake list".into());
    }
    if !field.is_empty() {
        fields.push(field);
    }
    Ok(fields)
}

pub(crate) fn take(args: &mut Vec<String>, flag: &str) -> Result<Option<String>> {
    if let Some(i) = args.iter().position(|a| a == flag) {
        args.remove(i);
        if i == args.len() {
            return Err(format!("missing value for {flag}").into());
        }
        Ok(Some(args.remove(i)))
    } else {
        Ok(None)
    }
}

pub(crate) fn read_args(path: &Path) -> Result<Vec<String>> {
    Ok(fs::read(path)?
        .split(|b| *b == 0)
        .filter(|a| !a.is_empty())
        .map(|a| String::from_utf8(a.to_vec()))
        .collect::<std::result::Result<_, _>>()?)
}

pub(crate) fn expand_response_files(
    args: impl IntoIterator<Item = String>,
    cwd: &Path,
) -> Result<Vec<String>> {
    let mut expanded = Vec::new();
    for arg in args {
        if let Some(path) = arg.strip_prefix('@') {
            expanded.extend(read_args(&cwd.join(path))?);
        } else {
            expanded.push(arg);
        }
    }
    Ok(expanded)
}

pub(crate) struct CompileArgs {
    pub kind: String,
    pub entry: String,
    pub depfile: String,
    pub edition: String,
    pub snapshot_dir: Option<String>,
    pub original_entry: Option<String>,
    pub name: String,
    pub environment: RustcEnvironment,
    pub environment_files: Vec<PathBuf>,
    pub passthrough: Vec<String>,
}

impl CompileArgs {
    // The caller has already consumed the command and the common tool/output options.
    pub(crate) fn parse(args: Vec<String>) -> Result<Self> {
        Self::parse_at(args, Path::new(""))
    }

    pub(crate) fn parse_at(mut args: Vec<String>, cwd: &Path) -> Result<Self> {
        let kind = take(&mut args, "--kind")?.unwrap_or_else(|| "staticlib".into());
        let entry = take(&mut args, "--entry")?.unwrap_or_else(|| "Rpp".into());
        let depfile = take(&mut args, "--depfile")?.ok_or("missing depfile")?;
        let edition = take(&mut args, "--edition")?.unwrap_or_else(|| "2024".into());
        let snapshot_dir = take(&mut args, "--rpp-snapshot")?;
        let original_entry = take(&mut args, "--rpp-original-entry")?;
        if original_entry.is_some() && snapshot_dir.is_none() {
            return Err("--rpp-original-entry requires --rpp-snapshot".into());
        }
        let name = take(&mut args, "--name")?.unwrap_or_else(|| "rpp_probe".into());
        if !["bin", "rlib", "staticlib"].contains(&kind.as_str()) {
            return Err("unsupported crate type".into());
        }
        if args.iter().any(|a| {
            a.starts_with("--crate-type")
                || a.starts_with("--emit")
                || a.starts_with("--crate-name")
        }) {
            return Err("driver manages crate type, name and emitted outputs".into());
        }
        if args
            .iter()
            .any(|a| a.starts_with("--target") || a.starts_with("--sysroot"))
        {
            return Err("Rpp supports native builds only; remove --target/--sysroot and select a matching installed rustc".into());
        }
        let mut entries = Vec::new();
        let mut environment_files = Vec::new();
        let mut passthrough = Vec::with_capacity(args.len());
        for arg in args {
            if let Some(entry) = arg.strip_prefix("--rpp-env=") {
                entries.push(entry.to_owned());
            } else if let Some(path) = arg.strip_prefix("--rpp-env-file=") {
                let path = cwd.join(path);
                entries.extend(read_cmake_environment(&path)?);
                environment_files.push(path);
            } else if matches!(arg.as_str(), "--rpp-env" | "--rpp-env-file") {
                return Err("use --rpp-env=KEY=value or --rpp-env-file=PATH".into());
            } else {
                passthrough.push(arg);
            }
        }
        let environment = RustcEnvironment::parse(entries.iter().map(String::as_str))?;
        Ok(Self {
            kind,
            entry,
            depfile,
            edition,
            snapshot_dir,
            original_entry,
            name,
            environment,
            environment_files,
            passthrough,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn driver_options_leave_passthrough_in_order() {
        let args = [
            "--cfg=first",
            "--kind",
            "bin",
            "--edition=2018",
            "--edition",
            "2021",
            "--depfile",
            "crate.d",
            "--cfg",
            "second",
            "--name",
            "demo",
            "main.rs",
        ];
        let parsed = CompileArgs::parse(args.map(String::from).into()).unwrap();
        assert_eq!(parsed.kind, "bin");
        assert_eq!(parsed.edition, "2021");
        assert_eq!(parsed.entry, "Rpp");
        assert_eq!(parsed.name, "demo");
        assert_eq!(parsed.depfile, "crate.d");
        assert_eq!(
            parsed.passthrough,
            [
                "--cfg=first",
                "--edition=2018",
                "--cfg",
                "second",
                "main.rs"
            ]
        );
    }

    #[test]
    fn response_expansion_preserves_order_and_is_not_recursive() {
        let dir = std::env::temp_dir().join(format!("rpp-compile-args-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("relative args"), b"--cfg\0\0wide\0@not-expanded\0").unwrap();
        let args = ["compile", "@relative args", "--cfg=last"];
        assert_eq!(
            expand_response_files(args.map(String::from), &dir).unwrap(),
            ["compile", "--cfg", "wide", "@not-expanded", "--cfg=last"]
        );
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn compile_validation_keeps_error_precedence() {
        let args = [
            "--kind",
            "invalid",
            "--target=elsewhere",
            "--rpp-original-entry",
            "a.rs",
        ];
        let error = |args: &[&str]| {
            CompileArgs::parse(args.iter().map(|&a| a.into()).collect())
                .err()
                .unwrap()
                .to_string()
        };
        assert_eq!(error(&args), "missing depfile");
        let mut args = args.to_vec();
        args.extend(["--depfile", "a.d"]);
        assert_eq!(error(&args), "--rpp-original-entry requires --rpp-snapshot");
        args.truncate(3);
        args.extend(["--depfile", "a.d"]);
        assert_eq!(error(&args), "unsupported crate type");
    }

    #[test]
    fn compiler_environment_is_private_and_keeps_passthrough_order() {
        let args = [
            "--depfile",
            "crate.d",
            "--cfg",
            "first",
            "--rpp-env=NAME=café = 🦀",
            "--rpp-env=EMPTY=",
            "--cfg=last",
            "main.rs",
        ];
        let parsed = CompileArgs::parse(args.map(String::from).into()).unwrap();
        assert_eq!(
            parsed.passthrough,
            ["--cfg", "first", "--cfg=last", "main.rs"]
        );
        assert_eq!(parsed.environment.values()["NAME"], "café = 🦀");
        assert_eq!(parsed.environment.values()["EMPTY"], "");
        assert_eq!(
            parsed
                .environment
                .values()
                .keys()
                .map(String::as_str)
                .collect::<Vec<_>>(),
            ["EMPTY", "NAME"]
        );
    }

    #[test]
    fn invalid_and_duplicate_compiler_environment_entries_are_rejected() {
        for entries in [
            vec!["NO_EQUALS"],
            vec!["=no"],
            vec!["2NAME=no"],
            vec!["BAD+KEY=x"],
            vec!["é=x"],
            vec!["A=\0"],
            vec!["A=one", "A=two"],
            vec!["A=one", "A=one"],
        ] {
            assert!(
                RustcEnvironment::parse(entries.iter().copied()).is_err(),
                "{entries:?}"
            );
        }
        let long = "A=".to_owned() + &"x".repeat(MAX_ENV_BYTES);
        assert!(RustcEnvironment::parse([long.as_str()]).is_err());
        assert!(
            RustcEnvironment::parse(
                (0..=MAX_ENV_ENTRIES)
                    .map(|i| format!("KEY_{i}=value"))
                    .collect::<Vec<_>>()
                    .iter()
                    .map(String::as_str)
            )
            .is_err()
        );
    }

    #[test]
    fn cmake_environment_is_resolved_from_the_compiler_directory() {
        let dir = std::env::temp_dir().join(format!("rpp-env-args-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        fs::write(
            dir.join("env list"),
            "rpp-rustc-env-v1\nB=left\\;right = [1;2];;A=;C=  🦀  ",
        )
        .unwrap();
        let args = ["--depfile", "crate.d", "--rpp-env-file=env list", "main.rs"];
        let parsed = CompileArgs::parse_at(args.map(String::from).into(), &dir).unwrap();
        assert_eq!(parsed.environment_files, [dir.join("env list")]);
        assert_eq!(parsed.environment.values()["A"], "");
        assert_eq!(parsed.environment.values()["B"], "left;right = [1;2]");
        assert_eq!(parsed.environment.values()["C"], "  🦀  ");
        assert_eq!(parsed.passthrough, ["main.rs"]);
        fs::remove_dir_all(dir).unwrap();
    }
}
