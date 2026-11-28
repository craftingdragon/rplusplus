// SPDX-License-Identifier: GPL-3.0-or-later
mod cfg;
mod toolchain;

pub(crate) use toolchain::Compiler;

use super::{NormalizedUnit, Project, codemodel::Reply, publication::DIRECTORY};
use crate::{Result, compile_args::replay_kind, json::write_string};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::{Component, Path, PathBuf},
};

pub(crate) struct SemanticRun {
    pub compiler: Option<Compiler>,
    pub warnings: Vec<String>,
    pub processes: usize,
    pub cfg_queries: usize,
    pub cache_hits: usize,
    sysroot_src: Option<PathBuf>,
    cfgs: Vec<CrateSettings>,
}

struct CrateSettings {
    cfg: cfg::Set,
    include_dirs: Option<BTreeSet<PathBuf>>,
    exclude_dirs: BTreeSet<PathBuf>,
}

#[derive(Eq, Ord, PartialEq, PartialOrd)]
struct Query<'a> {
    cwd: &'a Path,
    environment: &'a toolchain::Env,
    edition: &'a str,
    kind: &'static str,
    flags: &'a [String],
}

// The validated executable and native host triple are fixed for an export.
// Include working directory and overlay because a configured compiler may be
// an environment-sensitive vendor launcher.
struct Queries<'a> {
    compiler: &'a Compiler,
    identities: BTreeSet<(&'a Path, &'a toolchain::Env)>,
    cfgs: BTreeMap<Query<'a>, cfg::Set>,
    processes: usize,
    cfg_queries: usize,
    hits: usize,
}

impl<'a> Queries<'a> {
    fn cfg(&mut self, key: Query<'a>) -> Result<&cfg::Set> {
        use std::collections::btree_map::Entry;
        match self.cfgs.entry(key) {
            Entry::Occupied(cached) => {
                self.hits += 1;
                Ok(cached.into_mut())
            }
            Entry::Vacant(slot) => {
                let key = slot.key();
                if self.identities.insert((key.cwd, key.environment)) {
                    Compiler::inspect(
                        self.compiler.path.clone(),
                        key.cwd,
                        key.environment,
                        &mut self.processes,
                    )?
                    .require_fingerprint(&self.compiler.fingerprint)?;
                }
                // No input path, output option, target override, dependency
                // or Rust source is involved. rustc only prints its session cfg.
                let edition = format!("--edition={}", key.edition);
                let kind = format!("--crate-type={}", key.kind);
                let mut args = vec!["--print", "cfg", edition.as_str(), kind.as_str()];
                args.extend(key.flags.iter().map(String::as_str));
                self.cfg_queries += 1;
                let stdout = toolchain::query(
                    &self.compiler.path,
                    key.cwd,
                    key.environment,
                    &args,
                    &format!("rustc cfg query ({})", key.kind),
                    &mut self.processes,
                )?;
                Ok(slot.insert(cfg::parse(&stdout)?))
            }
        }
    }
}

fn check_cfg(initial: &cfg::Set, replay: Option<&cfg::Set>, baseline: &cfg::Set) -> Result<()> {
    if let Some(replay) = replay.filter(|replay| *replay != initial) {
        let difference = initial.symmetric_difference(replay).next().unwrap();
        return Err(format!(
            "initial rlib and final rustc replay report different cfg sets (including {difference}); one rust-analyzer crate cannot represent both stages"
        ).into());
    }
    if let Some(missing) = baseline.difference(initial).next() {
        return Err(format!(
            "effective compiler cfg removes {missing}, but the supported rust-analyzer versions introduce that baseline atom; per-crate subtraction is unsupported"
        ).into());
    }
    Ok(())
}

fn source_coverage(unit: &NormalizedUnit) -> Result<BTreeSet<PathBuf>> {
    let parent = unit
        .input
        .root
        .parent()
        .ok_or("Rust crate root has no directory")?;
    let mut dirs = BTreeSet::from([parent.to_path_buf()]);
    for source in &unit.input.declared_rust_sources {
        if let Some(dir) = source.parent() {
            dirs.insert(dir.to_path_buf());
        }
    }
    if let Some(path) = unit
        .compile
        .environment
        .values()
        .get("OUT_DIR")
        .filter(|s| !s.is_empty())
    {
        let path = Path::new(path);
        if !path.is_absolute() {
            return Err(
                "use an absolute declared OUT_DIR for rust-analyzer source coverage".into(),
            );
        }
        if path.exists() && !path.is_dir() {
            return Err("declared OUT_DIR exists but is not a directory".into());
        }
        dirs.insert(path.to_path_buf());
    }
    Ok(dirs)
}

fn covered_by(path: &Path, parent: &Path) -> bool {
    let Ok(relative) = path.strip_prefix(parent) else {
        return false;
    };
    if relative
        .components()
        .any(|component| component == Component::ParentDir)
    {
        return false;
    }
    // An alias under the root can lead to a directory the VFS does not scan
    // under that root. Keep its declared spelling if explicit coverage is needed.
    match (path.canonicalize(), parent.canonicalize()) {
        (Ok(path), Ok(parent)) => path.starts_with(parent),
        _ => true, // A declared output directory may not exist before the build.
    }
}

impl SemanticRun {
    #[allow(dead_code)] // Private differential test entry point.
    pub(crate) fn read(
        build: &Path,
        config: &str,
        override_sources: Option<&Path>,
    ) -> Result<(Project, Self)> {
        let reply = Reply::open(build)?;
        Self::from_reply(&reply, build, config, override_sources)
    }

    pub(super) fn from_reply(
        reply: &Reply,
        build: &Path,
        config: &str,
        override_sources: Option<&Path>,
    ) -> Result<(Project, Self)> {
        let project = Project::from_units(reply.units(config)?)
            .map_err(|error| format!("CMake configuration {config}: {error}"))?;
        let semantic = Self::inspect(&project, reply, build, config, override_sources)?;
        Ok((project, semantic))
    }

    fn inspect(
        project: &Project,
        reply: &Reply,
        build: &Path,
        config: &str,
        override_sources: Option<&Path>,
    ) -> Result<Self> {
        let mut run = Self {
            compiler: None,
            warnings: Vec::new(),
            processes: 0,
            cfg_queries: 0,
            cache_hits: 0,
            sysroot_src: None,
            cfgs: Vec::new(),
        };
        if project.crates.is_empty() {
            return Ok(run);
        }
        let cwd = build.canonicalize()?;
        let (path, fingerprint) = reply.compiler()?;
        let empty = toolchain::Env::new();
        let compiler = Compiler::inspect(path, &cwd, &empty, &mut run.processes)?;
        compiler.require_fingerprint(&fingerprint)?;
        run.sysroot_src = compiler.sources(override_sources, &mut run.warnings)?;
        let baseline_args = ["--print", "cfg", "-O", "--target", &compiler.host];
        let baseline = cfg::parse(&toolchain::query(
            &compiler.path,
            &cwd,
            &empty,
            &baseline_args,
            "rust-analyzer baseline query",
            &mut run.processes,
        )?)?;
        run.cfg_queries += 1;
        let default_rustc = compiler.sysroot.join("bin/rustc");
        if default_rustc.is_file() {
            if default_rustc.canonicalize()? != compiler.path.canonicalize()? {
                let analyzer = Compiler::inspect(default_rustc, &cwd, &empty, &mut run.processes)?;
                analyzer.require_fingerprint(&fingerprint).map_err(|_| {
                    "rust-analyzer prefers sysroot/bin/rustc, which does not match the configured compiler; use a matching toolchain"
                })?;
                let default_baseline = cfg::parse(&toolchain::query(
                    &analyzer.path,
                    &cwd,
                    &empty,
                    &baseline_args,
                    "rust-analyzer sysroot compiler baseline query",
                    &mut run.processes,
                )?)?;
                run.cfg_queries += 1;
                if default_baseline != baseline {
                    return Err("rust-analyzer's sysroot compiler cfg baseline differs from the configured compiler; use a matching toolchain".into());
                }
            }
        } else {
            run.warnings.push(format!(
                "sysroot/bin/rustc is missing; set RUSTC={} when starting rust-analyzer and use a Cargo home without an alternative rustc proxy",
                compiler.path.display()
            ));
        }
        // Store normalized sequences for the duration of the cache. A query
        // key can borrow these and the existing crate models.
        let inputs = project
            .crates
            .iter()
            .map(|krate| {
                let unit = &project.units[krate.unit];
                let (last, flags) = unit
                    .compile
                    .passthrough
                    .split_last()
                    .ok_or("missing crate root")?;
                debug_assert_eq!(Path::new(last), unit.input.root);
                cfg::query_flags(flags).map_err(|error| crate_error(unit, config, error))
            })
            .collect::<Result<Vec<_>>>()?;
        let mut queries = Queries {
            compiler: &compiler,
            identities: BTreeSet::from([(cwd.as_path(), &empty)]),
            cfgs: BTreeMap::new(),
            processes: run.processes,
            cfg_queries: run.cfg_queries,
            hits: 0,
        };
        let coverage = project
            .crates
            .iter()
            .map(|krate| {
                let unit = &project.units[krate.unit];
                source_coverage(unit).map_err(|error| crate_error(unit, config, error))
            })
            .collect::<Result<Vec<_>>>()?;
        let crate_roots: BTreeSet<_> = project
            .crates
            .iter()
            .filter_map(|krate| project.units[krate.unit].input.root.parent())
            .collect();
        let exclusions = build_exclusions(&cwd, &coverage);
        for ((krate, flags), mut dirs) in project.crates.iter().zip(&inputs).zip(coverage) {
            let unit = &project.units[krate.unit];
            let key = |kind| Query {
                cwd: &unit.input.cwd,
                environment: unit.compile.environment.values(),
                edition: &unit.compile.edition,
                kind,
                flags,
            };
            let result = (|| {
                let actual = queries.cfg(key("rlib"))?.clone();
                let replay = replay_kind(&unit.compile.kind, &unit.compile.entry)
                    .map(|kind| queries.cfg(key(kind)))
                    .transpose()?;
                check_cfg(&actual, replay, &baseline)?;
                let parent = unit.input.root.parent().expect("checked crate root parent");
                let exclude_dirs: BTreeSet<_> = exclusions
                    .iter()
                    .filter(|path| dirs.iter().any(|dir| covered_by(path, dir)))
                    .cloned()
                    .collect();
                dirs.retain(|dir| {
                    dir == parent || !covered_by(dir, parent)
                        // rust-analyzer partitions files by the closest source
                        // root. A nested configured crate could otherwise take
                        // a declared OUT_DIR or module away from its owner.
                        || dir.ancestors().take_while(|dir| *dir != parent)
                            .any(|dir| crate_roots.contains(dir))
                });
                Ok(CrateSettings {
                    cfg: actual,
                    include_dirs: (dirs.len() > 1 || !exclude_dirs.is_empty()).then_some(dirs),
                    exclude_dirs,
                })
            })();
            run.cfgs
                .push(result.map_err(|error| crate_error(unit, config, error))?);
        }
        run.processes = queries.processes;
        run.cfg_queries = queries.cfg_queries;
        run.cache_hits = queries.hits;
        run.compiler = Some(compiler);
        Ok(run)
    }

    pub(super) fn write_header(&self, out: &mut String) -> Result<()> {
        if let Some(compiler) = &self.compiler {
            out.push_str("\"sysroot\":");
            write_path(out, &compiler.sysroot)?;
            out.push(',');
        }
        if let Some(sources) = &self.sysroot_src {
            out.push_str("\"sysroot_src\":");
            write_path(out, sources)?;
            out.push(',');
        }
        Ok(())
    }

    pub(super) fn write_crate(
        &self,
        out: &mut String,
        index: usize,
        unit: &NormalizedUnit,
    ) -> Result<()> {
        let compiler = self.compiler.as_ref().ok_or("missing semantic compiler")?;
        let settings = self
            .cfgs
            .get(index)
            .ok_or("missing crate settings for semantic export")?;
        out.push_str(",\"target\":");
        write_string(out, &compiler.host);
        out.push_str(",\"cfg\":[");
        for (i, atom) in settings.cfg.iter().enumerate() {
            if i != 0 {
                out.push(',');
            }
            write_string(out, &atom.to_string());
        }
        out.push(']');
        let values = unit.compile.environment.values();
        if !values.is_empty() {
            out.push_str(",\"env\":{");
            for (i, (key, value)) in values.iter().enumerate() {
                if i != 0 {
                    out.push(',');
                }
                write_string(out, key);
                out.push(':');
                write_string(out, value);
            }
            out.push('}');
        }
        if let Some(dirs) = &settings.include_dirs {
            out.push_str(",\"source\":{\"include_dirs\":[");
            for (i, dir) in dirs.iter().enumerate() {
                if i != 0 {
                    out.push(',');
                }
                write_path(out, dir)?;
            }
            out.push_str("],\"exclude_dirs\":[");
            for (i, dir) in settings.exclude_dirs.iter().enumerate() {
                if i != 0 {
                    out.push(',');
                }
                write_path(out, dir)?;
            }
            out.push_str("]}");
        }
        Ok(())
    }
}

fn build_exclusions(build: &Path, coverage: &[BTreeSet<PathBuf>]) -> Vec<PathBuf> {
    // An overlapping root in another crate can also require generated sources.
    let contains_sources = |path: &Path| {
        coverage.iter().flatten().any(|dir| {
            covered_by(dir, path) || dir.canonicalize().is_ok_and(|dir| covered_by(&dir, path))
        })
    };
    if !contains_sources(build) {
        return vec![build.to_path_buf()];
    }
    ["CMakeFiles", ".cmake", DIRECTORY]
        .iter()
        .map(|dir| build.join(dir))
        .filter(|path| !contains_sources(path))
        .collect()
}

fn write_path(out: &mut String, path: &Path) -> Result<()> {
    write_string(out, path.to_str().ok_or("rust-analyzer path is not UTF-8")?);
    Ok(())
}

fn crate_error(
    unit: &NormalizedUnit,
    config: &str,
    error: Box<dyn std::error::Error>,
) -> Box<dyn std::error::Error> {
    format!(
        "Cannot faithfully export target {} ({config}): {error}",
        unit.input.target
    )
    .into()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_missing_baseline_and_stage_divergence_separately() {
        let baseline = cfg::parse("unix\npanic=\"unwind\"\ntarget_feature=\"sse2\"\n").unwrap();
        let extra = cfg::parse(
            "unix\npanic=\"unwind\"\ntarget_feature=\"sse2\"\ntarget_feature=\"sse3\"\n",
        )
        .unwrap();
        let minus = cfg::parse("unix\npanic=\"unwind\"\n").unwrap();
        assert!(check_cfg(&extra, Some(&extra), &baseline).is_ok());
        assert!(
            check_cfg(&minus, None, &baseline)
                .unwrap_err()
                .to_string()
                .contains("removes target_feature")
        );
        assert!(
            check_cfg(&baseline, Some(&extra), &baseline)
                .unwrap_err()
                .to_string()
                .contains("different cfg sets")
        );
    }

    #[test]
    fn declared_future_sources_do_not_assume_parent_traversals_are_covered() {
        let parent = Path::new("/rpp-coverage-test/source");
        assert!(covered_by(&parent.join("future"), parent));
        assert!(!covered_by(&parent.join("../generated"), parent));
    }
}
