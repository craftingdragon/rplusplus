// SPDX-License-Identifier: GPL-3.0-or-later
use super::{
    SemanticRun,
    codemodel::Reply,
    publication::{self, Publication},
};
use crate::Result;
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    path::Path,
    process::Command,
};

const HELP: &str = "Usage:
  rpp rust-project --build-dir <directory>
  rpp rust-project --build-dir <directory> --configure -- <cmake> <arguments...>

Export rust-project.json from a completed CMake generation with
RPP_EXPORT_RUST_PROJECT enabled. Multi-config builds export all configurations.
The configure form prepares the File API query and owns CMake's -B and
RPP_EXPORT_RUST_PROJECT arguments. Relative paths use the caller's directory.";

pub(crate) fn run(args: &[String]) -> Result<i32> {
    let (build, configure) = match args {
        [flag] if matches!(flag.as_str(), "-h" | "--help") => {
            println!("{HELP}");
            return Ok(0);
        }
        [flag, build] if flag == "--build-dir" && !build.is_empty() => (build, None),
        [flag, build, configure, delimiter, cmake, tail @ ..]
            if flag == "--build-dir"
                && !build.is_empty()
                && configure == "--configure"
                && delimiter == "--"
                && !cmake.is_empty() =>
        {
            validate_cmake_arguments(tail)?;
            (build, Some((cmake, tail)))
        }
        _ => return Err(format!("invalid rust-project arguments\n{HELP}").into()),
    };

    let build = env::current_dir()?.join(build);
    if configure.is_some() {
        fs::create_dir_all(&build)?;
    }
    let build = build.canonicalize().map_err(|error| {
        format!(
            "cannot open CMake build directory {}: {error}",
            build.display()
        )
    })?;
    if !build.is_dir() {
        return Err(format!("CMake build path is not a directory: {}", build.display()).into());
    }
    if configure.is_none() {
        publication::directory(&build.join("CMakeFiles"), false)?;
        let attempt = build.join("CMakeFiles/rpp-project-attempt");
        if publication::regular_file(&attempt)?.is_none() {
            return Err("no Rpp export generation in this build directory; configure with -DRPP_EXPORT_RUST_PROJECT=ON and enable the Rpp language".into());
        }
        if fs::read_to_string(attempt)? == "disabled\n" {
            return Err(
                "Rpp project export is disabled; configure with -DRPP_EXPORT_RUST_PROJECT=ON"
                    .into(),
            );
        }
    }
    let publication = Publication::lock(build.clone())?;
    if let Some((cmake, args)) = configure {
        prepare_query(&build)?;
        publication.mark_configure_incomplete()?;
        let status = Command::new(cmake)
            .args(args)
            .arg("-B")
            .arg(&build)
            .arg("-DRPP_EXPORT_RUST_PROJECT:BOOL=ON")
            .status()
            .map_err(|error| format!("cannot run CMake {cmake:?}: {error}"))?;
        if !status.success() {
            publication.mark_configure_incomplete()?;
            eprintln!(
                "rpp: CMake configuration failed ({status}); kept previous rust-project manifests"
            );
            return Ok(status.code().unwrap_or(1));
        }
    }

    let reply = Reply::open(&build).map_err(|error| format!(
        "{error}; enable RPP_EXPORT_RUST_PROJECT and rerun CMake to produce File API replies (CMake 3.25/3.26 need the query before the first configure, or use the configure wrapper)"
    ))?;
    let generation = reply.generation()?;
    let mut destinations = BTreeSet::new();
    for config in &generation.configurations {
        if generation.multi {
            publication::validate_config(config)?;
            if !destinations.insert(config.to_lowercase()) {
                return Err(
                    format!("colliding CMake configuration output directory: {config:?}").into(),
                );
            }
        }
    }
    let mut manifests = BTreeMap::new();
    let mut warnings = BTreeSet::new();
    for config in &generation.configurations {
        let result =
            SemanticRun::from_reply(&reply, &build, config, generation.sysroot_src.as_deref());
        let (project, semantic) = match result {
            Ok(model) => model,
            Err(error) => {
                // CMake can retire files belonging to the index as a new
                // generation becomes current. Report that before the I/O error.
                reply.recheck(&generation)?;
                return Err(error);
            }
        };
        warnings.extend(semantic.warnings.iter().cloned());
        for exclusion in &project.exclusions {
            warnings.insert(format!(
                "excluding target {} ({config}): {}",
                exclusion.target, exclusion.reason
            ));
        }
        let key = if generation.multi {
            config.clone()
        } else {
            String::new()
        };
        manifests.insert(key, project.json_with(Some(&semantic))?);
    }

    publication.publish(manifests, || reply.recheck(&generation))?;
    for warning in warnings {
        eprintln!("rpp: warning: {warning}");
    }
    Ok(0)
}

fn prepare_query(build: &Path) -> Result<()> {
    let mut query = build.to_path_buf();
    for component in [".cmake", "api", "v1", "query", "client-rpp"] {
        query.push(component);
        publication::directory(&query, true)?;
    }
    for name in ["codemodel-v2", "cache-v2"] {
        let file = query.join(name);
        if publication::regular_file(&file)?.is_none() {
            fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(file)?;
        }
    }
    Ok(())
}

fn validate_cmake_arguments(args: &[String]) -> Result<()> {
    let mut definition = false;
    for arg in args {
        if arg.starts_with("-B") || arg == "--build" || arg.starts_with("--build=") {
            return Err(
                "the rust-project wrapper owns CMake's -B argument; use --build-dir".into(),
            );
        }
        if [
            "--",
            "-E",
            "--install",
            "--open",
            "--workflow",
            "--find-package",
            "--help",
            "--version",
            "--system-information",
        ]
        .contains(&arg.as_str())
            || arg.starts_with("-P")
            || arg.starts_with("--list-presets")
            || arg.starts_with("--help-")
        {
            return Err(format!("expected CMake configure arguments, got {arg:?}").into());
        }
        let assignment = if definition {
            Some(arg.as_str())
        } else {
            arg.strip_prefix("-D")
        };
        if assignment
            .is_some_and(|arg| arg.split([':', '=']).next() == Some("RPP_EXPORT_RUST_PROJECT"))
        {
            return Err(
                "the rust-project wrapper owns RPP_EXPORT_RUST_PROJECT; omit its -D definition"
                    .into(),
            );
        }
        definition = arg == "-D";
    }
    Ok(())
}
