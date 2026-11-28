// SPDX-License-Identifier: GPL-3.0-or-later
use crate::{Result, sha256};
use std::{
    collections::BTreeMap,
    path::{Path, PathBuf},
    process::{Command, Stdio},
};

pub(super) type Env = BTreeMap<String, String>;

pub(crate) struct Compiler {
    pub path: PathBuf,
    #[allow(dead_code)] // Private probe instrumentation.
    pub version: String,
    #[allow(dead_code)] // Private probe instrumentation.
    pub commit: String,
    pub host: String,
    pub sysroot: PathBuf,
    pub fingerprint: String,
}

pub(super) fn query(
    program: &Path,
    cwd: &Path,
    env: &Env,
    args: &[&str],
    purpose: &str,
    processes: &mut usize,
) -> Result<String> {
    *processes += 1;
    let result = Command::new(program)
        .args(args)
        .current_dir(cwd)
        .envs(env)
        .stdin(Stdio::null())
        .output()
        .map_err(|error| format!("cannot run {purpose} using {}: {error}", program.display()))?;
    if !result.status.success() {
        // Wrappers can print ambient values on failure. Avoid copying
        // arbitrary compiler stderr into the exporter diagnostics.
        return Err(format!(
            "{purpose} failed with {}; check the selected compiler and its evaluated options",
            result.status
        )
        .into());
    }
    Ok(String::from_utf8(result.stdout)
        .map_err(|_| format!("invalid UTF-8 returned by {purpose}"))?)
}

impl Compiler {
    pub(super) fn inspect(
        path: PathBuf,
        cwd: &Path,
        env: &Env,
        processes: &mut usize,
    ) -> Result<Self> {
        if !path.is_absolute() || !path.is_file() {
            return Err(format!(
                "native Rpp rule has no usable absolute rustc path ({:?}); configure again with -DRPP_RUSTC_EXECUTABLE=/absolute/path/to/rustc",
                path
            ).into());
        }
        let identity = query(&path, cwd, env, &["-vV"], "rustc identity query", processes)?;
        let field = |prefix: &str| {
            identity
                .lines()
                .find_map(|line| line.strip_prefix(prefix))
                .filter(|s| !s.is_empty())
                .ok_or("rustc -vV did not report complete toolchain identity")
        };
        let release = field("release: ")?;
        let version: Vec<_> = release
            .split('.')
            .map(|piece| piece.parse::<u32>())
            .collect();
        if !matches!(version.as_slice(), [Ok(major), Ok(minor), Ok(_)] if (*major, *minor) >= (1, 85))
        {
            return Err(format!(
                "semantic export requires stable rustc 1.85 or newer, found {release:?}"
            )
            .into());
        }
        let commit = field("commit-hash: ")?;
        let host = field("host: ")?;
        if !host
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
            || !host.contains('-')
        {
            return Err("rustc did not report a supported native host triple".into());
        }
        let sysroot = query(
            &path,
            cwd,
            env,
            &["--print", "sysroot"],
            "rustc sysroot query",
            processes,
        )?;
        let sysroot = sysroot.trim_end();
        let fingerprint = sha256::hex(format!("{identity}\nsysroot: {sysroot}").as_bytes());
        let sysroot = PathBuf::from(sysroot);
        if !sysroot.is_absolute() || !sysroot.join("lib/rustlib").is_dir() {
            return Err("rustc has no usable absolute sysroot with lib/rustlib".into());
        }
        Ok(Self {
            path,
            version: release.into(),
            commit: commit.into(),
            host: host.into(),
            sysroot,
            fingerprint,
        })
    }

    pub(super) fn require_fingerprint(&self, expected: &str) -> Result<()> {
        if self.fingerprint != expected {
            return Err(format!(
                "selected compiler {} no longer matches the Rpp toolchain fingerprint; configure a fresh build directory with the intended compiler",
                self.path.display()
            ).into());
        }
        Ok(())
    }

    pub(super) fn sources(
        &self,
        override_path: Option<&Path>,
        warnings: &mut Vec<String>,
    ) -> Result<Option<PathBuf>> {
        fn valid(path: &Path) -> bool {
            path.is_absolute()
                && ["core", "alloc", "std"]
                    .iter()
                    .all(|name| path.join(name).join("src/lib.rs").is_file())
        }
        if let Some(path) = override_path {
            if !valid(path) {
                return Err("RPP_RUST_ANALYZER_SYSROOT_SRC must be an absolute library directory containing core, alloc and std sources".into());
            }
            return Ok(Some(path.to_path_buf()));
        }
        let path = self.sysroot.join("lib/rustlib/src/rust/library");
        if valid(&path) {
            return Ok(Some(path));
        }
        warnings.push(format!(
            "Rust library sources are missing at {}; install matching system sources or supply RPP_RUST_ANALYZER_SYSROOT_SRC to enable standard-library navigation",
            path.display(),
        ));
        Ok(None)
    }
}
