// SPDX-License-Identifier: GPL-3.0-or-later
//! Builds an analysis graph from the native Rpp compilation units.
mod arguments;
mod codemodel;
pub(crate) mod command;
mod publication;
mod semantics;
#[cfg(test)]
mod tests;

use crate::{Result, compile_args::CompileArgs, json::write_string};
use arguments::Extern;
use codemodel::Unit;
pub(crate) use semantics::SemanticRun;
use std::{
    collections::{BTreeMap, VecDeque},
    fmt::Write as _,
    io::ErrorKind,
    path::{Component, Path, PathBuf},
};

pub(crate) struct NormalizedUnit {
    pub input: Unit,
    pub compile: CompileArgs,
    #[cfg_attr(not(test), allow(dead_code))] // Private probe instrumentation.
    pub rlib: Option<PathBuf>,
}

pub(crate) struct Exclusion {
    pub target: String,
    pub reason: String,
}

struct Crate {
    unit: usize,
    deps: Vec<(String, usize)>,
}

pub(crate) struct Project {
    #[cfg_attr(not(test), allow(dead_code))] // Also inspected by the private probe.
    pub units: Vec<NormalizedUnit>,
    pub exclusions: Vec<Exclusion>,
    crates: Vec<Crate>,
}

impl Project {
    #[allow(dead_code)] // Structural-only entry point for the private probe.
    pub(crate) fn read(build: &Path, configuration: &str) -> Result<Self> {
        Self::from_units(codemodel::Reply::open(build)?.units(configuration)?)
            .map_err(|error| format!("CMake configuration {configuration}: {error}").into())
    }

    fn from_units(mut inputs: Vec<Unit>) -> Result<Self> {
        inputs.sort_by(|a, b| {
            (&a.source_dir, &a.target, &a.id).cmp(&(&b.source_dir, &b.target, &b.id))
        });
        let mut units = Vec::with_capacity(inputs.len());
        let mut externs = Vec::with_capacity(inputs.len());
        let mut owners = BTreeMap::new();
        for input in inputs {
            let (compile, deps) = arguments::parse(&input.flags, &input.cwd, &input.root)
                .map_err(|error| format!("CMake target {}: {error}", input.target))?;
            if compile.snapshot_dir.is_none() && !input.root.is_file() {
                return Err(format!(
                    "CMake target {}: missing Rust root {}",
                    input.target,
                    input.root.display()
                )
                .into());
            }
            let rlib = if compile.kind == "rlib" {
                let mut rlibs = input
                    .artifacts
                    .iter()
                    .filter(|path| path.extension().is_some_and(|ext| ext == "rlib"));
                let artifact =
                    rlibs
                        .next()
                        .filter(|_| rlibs.next().is_none())
                        .ok_or_else(|| {
                            format!(
                                "CMake target {} must own exactly one rlib artifact",
                                input.target
                            )
                        })?;
                let key = artifact_identity(artifact)
                    .map_err(|e| format!("CMake target {}: {e}", input.target))?;
                if let Some(&previous) = owners.get(&key) {
                    let previous: &NormalizedUnit = &units[previous];
                    return Err(format!(
                        "rlib {} is owned by both {} and {}",
                        key.display(),
                        previous.input.target,
                        input.target
                    )
                    .into());
                }
                owners.insert(key.clone(), units.len());
                Some(key)
            } else {
                None
            };
            units.push(NormalizedUnit {
                input,
                compile,
                rlib,
            });
            externs.push(deps);
        }
        let (edges, mut excluded) = resolve_externs(&units, externs, &owners)?;
        propagate_exclusions(&units, &edges, &mut excluded)?;
        let exclusions: Vec<_> = units
            .iter()
            .zip(&excluded)
            .filter_map(|(unit, reason)| {
                Some(Exclusion {
                    target: unit.input.target.clone(),
                    reason: reason.clone()?,
                })
            })
            .collect();
        if !units.is_empty() && exclusions.len() == units.len() {
            let mut error = "no Rpp crates can be represented".to_owned();
            for exclusion in &exclusions {
                write!(error, "\n{}: {}", exclusion.target, exclusion.reason).unwrap();
            }
            return Err(error.into());
        }
        let mut indices = vec![None; units.len()];
        let mut crates = Vec::with_capacity(units.len() - exclusions.len());
        for (unit, reason) in excluded.iter().enumerate() {
            if reason.is_none() {
                indices[unit] = Some(crates.len());
                crates.push(Crate {
                    unit,
                    deps: Vec::new(),
                });
            }
        }
        for krate in &mut crates {
            for (name, target) in &edges[krate.unit] {
                let index =
                    indices[*target].ok_or("Rust project dependency closure is incomplete")?;
                krate.deps.push((name.clone(), index));
            }
        }
        Ok(Self {
            units,
            exclusions,
            crates,
        })
    }

    // M1 emits the structural schema only. Compiler cfg, environment and
    // sysroot information need their own fidelity gate before publication.
    #[allow(dead_code)] // Structural graph tests.
    pub(crate) fn json(&self) -> Result<String> {
        self.json_with(None)
    }

    pub(crate) fn json_with(&self, semantics: Option<&SemanticRun>) -> Result<String> {
        let mut out = String::from("{");
        if let Some(semantics) = semantics {
            semantics.write_header(&mut out)?;
        }
        out.push_str("\"crates\":[");
        for (index, krate) in self.crates.iter().enumerate() {
            if index != 0 {
                out.push(',');
            }
            let unit = &self.units[krate.unit];
            out.push_str("{\"display_name\":");
            write_string(&mut out, &unit.compile.name);
            out.push_str(",\"root_module\":");
            write_string(
                &mut out,
                unit.input
                    .root
                    .to_str()
                    .ok_or("Rust root path is not UTF-8")?,
            );
            out.push_str(",\"edition\":");
            write_string(&mut out, &unit.compile.edition);
            out.push_str(",\"is_workspace_member\":true,\"deps\":[");
            for (index, (name, target)) in krate.deps.iter().enumerate() {
                if index != 0 {
                    out.push(',');
                }
                write!(out, "{{\"crate\":{target},\"name\":").unwrap();
                write_string(&mut out, name);
                out.push('}');
            }
            out.push(']');
            if let Some(semantics) = semantics {
                semantics.write_crate(&mut out, index, unit)?;
            }
            out.push('}');
        }
        out.push_str("]}\n");
        Ok(out)
    }
}

// Identify the named artifact slot rather than reading the archive. Resolve
// directory symlinks and real parent traversals, and allow output directories
// which the generator will create at build time. Never follow the final file.
fn artifact_identity(path: &Path) -> Result<PathBuf> {
    let file = path
        .file_name()
        .ok_or_else(|| format!("invalid rlib path {}", path.display()))?;
    if !path
        .as_os_str()
        .as_encoded_bytes()
        .ends_with(file.as_encoded_bytes())
    {
        return Err(format!(
            "rlib path ends in a directory component: {}",
            path.display()
        )
        .into());
    }
    let mut directory = path.parent().ok_or("rlib path has no parent directory")?;
    let mut missing = Vec::new();
    let mut present = loop {
        match directory.canonicalize() {
            Ok(directory) if directory.is_dir() => break directory,
            Ok(directory) => {
                return Err(
                    format!("rlib parent is not a directory: {}", directory.display()).into(),
                );
            }
            Err(error) if error.kind() == ErrorKind::NotFound => {
                let Some(Component::Normal(component)) = directory.components().next_back() else {
                    return Err(
                        format!("cannot resolve rlib parent {}", directory.display()).into(),
                    );
                };
                missing.push(component);
                directory = directory.parent().ok_or("rlib path is not absolute")?;
            }
            Err(error) => return Err(format!("{}: {error}", directory.display()).into()),
        }
    };
    present.extend(missing.into_iter().rev());
    present.push(file);
    Ok(present)
}

type Edges = Vec<Vec<(String, usize)>>;

fn resolve_externs(
    units: &[NormalizedUnit],
    externs: Vec<Vec<Extern>>,
    owners: &BTreeMap<PathBuf, usize>,
) -> Result<(Edges, Vec<Option<String>>)> {
    let mut edges = Vec::with_capacity(units.len());
    let mut excluded = Vec::with_capacity(units.len());
    for (unit, externs) in units.iter().zip(externs) {
        let mut reason = unit
            .compile
            .snapshot_dir
            .as_ref()
            .map(|_| "Rpp preprocessing snapshot".to_owned());
        let mut imports = BTreeMap::new();
        for dep in externs {
            let path = dep
                .path
                .map(|path| artifact_identity(&unit.input.cwd.join(path)))
                .transpose()
                .map_err(|e| {
                    format!(
                        "CMake target {}, --extern {}: {e}",
                        unit.input.target, dep.name
                    )
                })?;
            if let Some(previous) = imports.insert(dep.name.clone(), path.clone()) {
                if previous != path {
                    return Err(format!(
                        "CMake target {}: conflicting --extern bindings for {}",
                        unit.input.target, dep.name
                    )
                    .into());
                }
            }
        }
        let mut deps = Vec::new();
        for (name, path) in imports {
            if let Some(index) = path.as_ref().and_then(|path| owners.get(path)) {
                deps.push((name, *index));
            } else {
                reason.get_or_insert_with(|| match path {
                    Some(path) => format!("--extern {name} references an artifact with no local Rpp source owner ({})", path.display()),
                    None => format!("--extern {name} does not declare a local rlib path"),
                });
            }
        }
        edges.push(deps);
        excluded.push(reason);
    }
    Ok((edges, excluded))
}

fn propagate_exclusions(
    units: &[NormalizedUnit],
    edges: &Edges,
    excluded: &mut [Option<String>],
) -> Result<()> {
    let mut users = vec![Vec::new(); units.len()];
    let mut remaining: Vec<_> = edges.iter().map(Vec::len).collect();
    for (user, deps) in edges.iter().enumerate() {
        for (_, dependency) in deps {
            users[*dependency].push(user);
        }
    }
    let mut ready: VecDeque<_> = (0..units.len()).filter(|&i| remaining[i] == 0).collect();
    while let Some(dependency) = ready.pop_front() {
        for &user in &users[dependency] {
            if excluded[dependency].is_some() && excluded[user].is_none() {
                excluded[user] = Some(format!(
                    "depends on excluded Rust target {}",
                    units[dependency].input.target
                ));
            }
            remaining[user] -= 1;
            if remaining[user] == 0 {
                ready.push_back(user);
            }
        }
    }
    if let Some(index) = remaining.iter().position(|&count| count != 0) {
        return Err(format!(
            "Rust --extern dependency cycle affects {}",
            units[index].input.target
        )
        .into());
    }
    Ok(())
}
