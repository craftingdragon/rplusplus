// SPDX-License-Identifier: GPL-3.0-or-later
use crate::Result;
use std::{fs, path::Path};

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
    pub passthrough: Vec<String>,
}

impl CompileArgs {
    // The caller has already consumed the command and the common tool/output options.
    pub(crate) fn parse(mut args: Vec<String>) -> Result<Self> {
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
        Ok(Self {
            kind,
            entry,
            depfile,
            edition,
            snapshot_dir,
            original_entry,
            name,
            passthrough: args,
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
}
