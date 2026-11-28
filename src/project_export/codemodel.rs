// SPDX-License-Identifier: GPL-3.0-or-later
//! Typed subset of CMake File API v1 / codemodel v2.
use crate::{
    Result,
    json::{self, Value},
};
use std::{
    collections::BTreeSet,
    fs,
    path::{Component, Path, PathBuf},
};

use super::arguments::decode_fragment;

enum Generator {
    Ninja,
    Make,
}

impl Generator {
    fn parse(name: &str) -> Result<Self> {
        match name {
            "Ninja" | "Ninja Multi-Config" => Ok(Self::Ninja),
            "Unix Makefiles" => Ok(Self::Make),
            _ => Err(format!("unsupported generator for Rpp project metadata: {name}").into()),
        }
    }

    fn compile_directory(&self, build: &Path, target_paths: &Value) -> Result<PathBuf> {
        // Ninja runs the native compile rule at the top of the build tree.
        // Makefiles explicitly cd to the target's binary directory.
        match self {
            Self::Ninja => Ok(build.to_path_buf()),
            Self::Make => Ok(build.join(text(target_paths, "build")?)),
        }
    }
}

pub(crate) struct Unit {
    pub id: String,
    pub target: String,
    pub source_dir: PathBuf,
    pub cwd: PathBuf,
    pub root: PathBuf,
    pub declared_rust_sources: Vec<PathBuf>,
    pub flags: Vec<String>,
    pub artifacts: Vec<PathBuf>,
}

pub(super) struct Reply {
    build: PathBuf,
    directory: PathBuf,
    index: Value,
}

impl Reply {
    pub(super) fn open(build: &Path) -> Result<Self> {
        let build = build.canonicalize()?;
        let directory = build.join(".cmake/api/v1/reply");
        let index = read_json(&latest_index(&directory)?)?;
        Ok(Self {
            build,
            directory,
            index,
        })
    }

    fn object(&self, kind: &str, major: usize) -> Result<Value> {
        let mut objects = array(&self.index, "objects")?.iter().filter(|object| {
            object.text("kind") == Some(kind)
                && object.get("version").and_then(|v| v.number("major")) == Some(major)
        });
        let reference = objects.next().ok_or_else(|| format!(
            "File API index has no {kind} v{major} reply; request {kind}-v{major} and configure again"
        ))?;
        if objects.next().is_some() {
            return Err(format!("File API index has more than one {kind} v{major} reply").into());
        }
        let object = read_reply(&self.directory, reference)?;
        if text(&object, "kind")? != kind
            || field(&object, "version")?.number("major") != Some(major)
        {
            return Err(format!("File API response is not a {kind} v{major} object").into());
        }
        Ok(object)
    }

    pub(super) fn compiler(&self) -> Result<(PathBuf, String)> {
        let cache = self.object("cache", 2)?;
        let entries = array(&cache, "entries")?;
        let get = |name: &str| {
            let mut found = entries
                .iter()
                .filter(|entry| entry.text("name") == Some(name));
            let entry = found.next().ok_or_else(|| format!(
                "missing {name} in File API cache; configure again with the matching installed Rpp modules"
            ))?;
            if found.next().is_some() || entry.text("type") != Some("INTERNAL") {
                return Err(format!("invalid File API cache entry for {name}").into());
            }
            text(entry, "value")
        };
        Ok((
            PathBuf::from(get("RPP_RULE_RUSTC")?),
            get("RPP_TOOLCHAIN_HASH")?.into(),
        ))
    }

    pub(super) fn units(&self, config: &str) -> Result<Vec<Unit>> {
        let build = &self.build;
        let generator = Generator::parse(text(
            field(field(&self.index, "cmake")?, "generator")?,
            "name",
        )?)?;
        let codemodel = self.object("codemodel", 2)?;
        let paths = field(&codemodel, "paths")?;
        let source = Path::new(text(paths, "source")?);
        let recorded_build = Path::new(text(paths, "build")?);
        if !source.is_absolute()
            || !recorded_build.is_absolute()
            || recorded_build.canonicalize()? != *build
        {
            return Err("File API codemodel does not describe this build directory".into());
        }

        let mut matching = Vec::new();
        for candidate in array(&codemodel, "configurations")? {
            if text(candidate, "name")? == config {
                matching.push(candidate);
            }
        }
        let [configuration] = matching.as_slice() else {
            return Err(format!("expected one File API configuration named {config:?}").into());
        };
        let mut ids = BTreeSet::new();
        let mut units = Vec::new();
        for target_ref in array(configuration, "targets")? {
            let id = text(target_ref, "id")?;
            let name = text(target_ref, "name")?;
            if !ids.insert(id) {
                return Err(format!("duplicate CMake target identity {id}").into());
            }
            let result = (|| {
                let target = read_reply(&self.directory, target_ref)?;
                if text(&target, "id")? != id || text(&target, "name")? != name {
                    return Err("File API target does not match its reference".into());
                }
                read_target(&target, &generator, source, build, id, name)
            })();
            if let Some(unit) = result.map_err(|e| format!("CMake target {name} ({id}): {e}"))? {
                units.push(unit);
            }
        }
        Ok(units)
    }
}

fn read_target(
    target: &Value,
    generator: &Generator,
    source: &Path,
    build: &Path,
    id: &str,
    name: &str,
) -> Result<Option<Unit>> {
    let mut rpp = None;
    for (index, group) in optional_array(target, "compileGroups")?.iter().enumerate() {
        if text(group, "language")? == "Rpp" && rpp.replace((index, group)).is_some() {
            return Err("more than one Rpp compile group".into());
        }
    }
    let Some((group_index, group)) = rpp else {
        return Ok(None);
    };
    let sources = array(target, "sources")?;
    let [Value::Number(Some(index))] = array(group, "sourceIndexes")? else {
        return Err("expected one Rust source index for the Rpp compile group".into());
    };
    let root = sources
        .get(*index)
        .ok_or("Rust source index is out of range")?;
    if root.number("compileGroupIndex") != Some(group_index) {
        return Err("Rust source refers to a different compile group".into());
    }
    let root = source.join(text(root, "path")?);
    if root.extension().and_then(|ext| ext.to_str()) != Some("rs") {
        return Err("Rpp compile group does not name a Rust source file".into());
    }
    let paths = field(target, "paths")?;
    let cwd = generator.compile_directory(build, paths)?;
    let mut flags = Vec::new();
    for fragment in optional_array(group, "compileCommandFragments")? {
        decode_fragment(text(fragment, "fragment")?, &mut flags)?;
    }
    let mut artifacts = Vec::new();
    for artifact in optional_array(target, "artifacts")? {
        artifacts.push(build.join(text(artifact, "path")?));
    }
    let mut declared_rust_sources = Vec::new();
    for declared in sources {
        let path = source.join(text(declared, "path")?);
        if path.extension().is_some_and(|ext| ext == "rs") {
            declared_rust_sources.push(path);
        }
    }
    Ok(Some(Unit {
        id: id.into(),
        target: name.into(),
        source_dir: source.join(text(paths, "source")?),
        cwd,
        root,
        declared_rust_sources,
        flags,
        artifacts,
    }))
}

fn read_reply(directory: &Path, reference: &Value) -> Result<Value> {
    let file = text(reference, "jsonFile")?;
    let path = Path::new(file);
    let mut components = path.components();
    if !matches!(components.next(), Some(Component::Normal(name)) if name == file)
        || components.next().is_some()
        || path.extension().and_then(|ext| ext.to_str()) != Some("json")
    {
        return Err(format!("invalid File API reply filename {file:?}").into());
    }
    read_json(&directory.join(path))
}

fn latest_index(directory: &Path) -> Result<PathBuf> {
    let mut latest = None::<PathBuf>;
    for entry in fs::read_dir(directory).map_err(|e| format!("{}: {e}", directory.display()))? {
        let entry = entry?;
        let name = entry.file_name();
        if name
            .to_str()
            .is_some_and(|n| n.starts_with("index-") && n.ends_with(".json"))
            && entry.file_type()?.is_file()
        {
            let path = entry.path();
            if latest.as_ref().is_none_or(|previous| path > *previous) {
                latest = Some(path);
            }
        }
    }
    latest.ok_or_else(|| format!("no File API reply index in {}", directory.display()).into())
}

fn read_json(path: &Path) -> Result<Value> {
    let data = fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    json::parse(&data).ok_or_else(|| format!("invalid File API JSON in {}", path.display()).into())
}

fn field<'a>(object: &'a Value, name: &str) -> Result<&'a Value> {
    object
        .get(name)
        .ok_or_else(|| format!("missing File API field {name:?}").into())
}

fn text<'a>(object: &'a Value, name: &str) -> Result<&'a str> {
    object
        .text(name)
        .ok_or_else(|| format!("expected File API string field {name:?}").into())
}

fn array<'a>(object: &'a Value, name: &str) -> Result<&'a [Value]> {
    object
        .array(name)
        .ok_or_else(|| format!("expected File API array field {name:?}").into())
}

fn optional_array<'a>(object: &'a Value, name: &str) -> Result<&'a [Value]> {
    if object.get(name).is_none() {
        return Ok(&[]);
    }
    array(object, name)
}
