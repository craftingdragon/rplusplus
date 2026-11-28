// SPDX-License-Identifier: GPL-3.0-or-later
//! Build-tree publication protocol. An interrupted journal authorizes both the
//! old and new digest of each path, so a subsequent export can finish safely.
use crate::{Result, sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File, Metadata, OpenOptions},
    io::{ErrorKind, Write},
    os::{fd::AsRawFd, unix::fs::MetadataExt},
    path::{Component, Path, PathBuf},
};

pub(super) const DIRECTORY: &str = ".rpp-rust-project";
const MANIFEST: &str = "rust-project.json";
const HEADER: &str = "rpp-rust-project-v1";
type Digests = BTreeMap<String, String>;

unsafe extern "C" {
    fn flock(fd: std::ffi::c_int, operation: std::ffi::c_int) -> std::ffi::c_int;
}

pub(super) struct Publication {
    build: PathBuf,
    state: PathBuf,
    _lock: File,
}

impl Publication {
    pub(super) fn lock(build: PathBuf) -> Result<Self> {
        let state = build.join(DIRECTORY);
        directory(&state, true)?;
        let path = state.join("lock");
        regular_file(&path)?;
        // Keep this inode for the lifetime of the build tree. Removing a locked
        // file would allow another process to lock a second inode.
        let lock = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(false)
            .open(path)?;
        const LOCK_EX: std::ffi::c_int = 2;
        const LOCK_NB: std::ffi::c_int = 4;
        // SAFETY: the descriptor is live and held until Publication is dropped.
        if unsafe { flock(lock.as_raw_fd(), LOCK_EX | LOCK_NB) } != 0 {
            let error = std::io::Error::last_os_error();
            if error.kind() == ErrorKind::WouldBlock {
                return Err("another Rpp configure/export is active in this build tree; retry when it finishes".into());
            }
            return Err(format!("cannot lock Rpp project publication: {error}").into());
        }
        Ok(Self {
            build,
            state,
            _lock: lock,
        })
    }

    pub(super) fn mark_configure_incomplete(&self) -> Result<()> {
        let cmake = self.build.join("CMakeFiles");
        directory(&cmake, true)?;
        let attempt = cmake.join("rpp-project-attempt");
        regular_file(&attempt)?;
        self.stage("configure", b"wrapper-incomplete\n")?
            .replace(&attempt)
    }

    pub(super) fn publish(
        &self,
        manifests: BTreeMap<String, String>,
        recheck: impl Fn() -> Result<()>,
    ) -> Result<()> {
        let state_path = self.state.join("ownership");
        let ledger = Ledger::read(&state_path)?;
        self.clean_stages()?;
        let desired: Digests = manifests
            .iter()
            .map(|(config, text)| (config.clone(), sha256::hex(text.as_bytes())))
            .collect();
        let mut observed = Digests::new();
        let all_paths: BTreeSet<_> = ledger
            .previous
            .keys()
            .chain(ledger.next.keys())
            .chain(desired.keys())
            .collect();
        for config in all_paths {
            let path = self.destination(config, false)?;
            if let Some(found) = digest(&path)? {
                if !ledger
                    .previous
                    .get(config)
                    .into_iter()
                    .chain(ledger.next.get(config))
                    .any(|hash| hash == &found)
                {
                    return Err(conflict(&path));
                }
                observed.insert(config.clone(), found);
            }
        }
        if !ledger.pending && observed == desired && ledger.next == desired {
            return recheck();
        }
        if ledger.pending {
            eprintln!("rpp: recovering an interrupted rust-project publication");
        }
        let mut stages = Vec::new();
        for (index, (config, content)) in manifests.iter().enumerate() {
            if observed.get(config) != desired.get(config) {
                let path = self.destination(config, true)?;
                if fs::metadata(path.parent().unwrap())?.dev() != fs::metadata(&self.state)?.dev() {
                    return Err(format!("cannot publish {} across filesystems; move the configuration directory into the build filesystem", path.display()).into());
                }
                stages.push((
                    config,
                    path,
                    self.stage(&format!("manifest-{index}"), content.as_bytes())?,
                ));
            }
        }
        let pending = Ledger {
            pending: true,
            previous: observed.clone(),
            next: desired.clone(),
        };
        let complete = Ledger {
            pending: false,
            previous: Digests::new(),
            next: desired,
        };
        let journal = self.stage("pending", pending.encode().as_bytes())?;
        let final_state = self.stage("complete", complete.encode().as_bytes())?;
        recheck()?;
        journal.replace(&state_path)?;

        for (config, path, stage) in stages {
            self.require_unchanged(config, &path, &observed)?;
            if observed.contains_key(config) {
                stage.replace(&path)?;
            } else {
                // An absent destination must remain absent until installation.
                fs::hard_link(&stage.0, &path).map_err(|error| {
                    if error.kind() == ErrorKind::AlreadyExists {
                        conflict(&path)
                    } else {
                        error.into()
                    }
                })?;
                sync_parent(&path)?;
            }
        }
        for config in observed
            .keys()
            .filter(|config| !complete.next.contains_key(*config))
        {
            let path = self.destination(config, false)?;
            self.require_unchanged(config, &path, &observed)?;
            fs::remove_file(&path)?;
            sync_parent(&path)?;
        }
        recheck()?;
        final_state.replace(&state_path)
    }

    fn require_unchanged(&self, config: &str, path: &Path, observed: &Digests) -> Result<()> {
        self.destination(config, false)?;
        if digest(path)?.as_ref() != observed.get(config) {
            return Err(conflict(path));
        }
        Ok(())
    }

    fn destination(&self, config: &str, create: bool) -> Result<PathBuf> {
        let parent = if config.is_empty() {
            self.build.clone()
        } else {
            validate_config(config)?;
            let parent = self.build.join(config);
            directory(&parent, create)?;
            parent
        };
        Ok(parent.join(MANIFEST))
    }

    fn stage(&self, name: &str, content: &[u8]) -> Result<Stage> {
        let path = self.state.join(format!("stage-{name}"));
        if regular_file(&path)?.is_some() {
            fs::remove_file(&path)?;
        }
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)?;
        let stage = Stage(path);
        file.write_all(content)?;
        file.sync_all()?;
        Ok(stage)
    }

    fn clean_stages(&self) -> Result<()> {
        for entry in fs::read_dir(&self.state)? {
            let entry = entry?;
            let name = entry.file_name();
            let Some(name) = name.to_str() else { continue };
            if matches!(name, "stage-configure" | "stage-pending" | "stage-complete")
                || name
                    .strip_prefix("stage-manifest-")
                    .is_some_and(|n| n.parse::<usize>().is_ok())
            {
                regular_file(&entry.path())?;
                fs::remove_file(entry.path())?;
            }
        }
        Ok(())
    }
}

pub(super) fn validate_config(name: &str) -> Result<()> {
    let mut parts = Path::new(name).components();
    if !matches!(parts.next(), Some(Component::Normal(value)) if value == name)
        || parts.next().is_some()
        || name.contains(['\\', ':'])
        || name.chars().any(char::is_control)
        || ["CMakeFiles", ".cmake", DIRECTORY, MANIFEST]
            .iter()
            .any(|reserved| name.eq_ignore_ascii_case(reserved))
    {
        return Err(
            format!("unsafe CMake configuration name {name:?} for rust-project output").into(),
        );
    }
    Ok(())
}

pub(super) fn directory(path: &Path, create: bool) -> Result<()> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_dir() => Ok(()),
        Ok(_) => Err(format!("expected a real directory (no symlink): {}", path.display()).into()),
        Err(error) if error.kind() == ErrorKind::NotFound => {
            if create {
                match fs::create_dir(path) {
                    Err(error) if error.kind() == ErrorKind::AlreadyExists => {
                        return directory(path, false);
                    }
                    result => result?,
                }
                sync_parent(path)?;
            }
            Ok(())
        }
        Err(error) => Err(error.into()),
    }
}

pub(super) fn regular_file(path: &Path) -> Result<Option<Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() => Ok(Some(meta)),
        Ok(_) => Err(format!("expected a regular file (no symlink): {}", path.display()).into()),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

fn digest(path: &Path) -> Result<Option<String>> {
    if regular_file(path)?.is_none() {
        return Ok(None);
    }
    Ok(Some(sha256::hex(&fs::read(path)?)))
}

fn conflict(path: &Path) -> Box<dyn std::error::Error> {
    format!(
        "Rpp cannot replace or remove an unowned or modified manifest: {}; move it aside and retry",
        path.display()
    )
    .into()
}

fn sync_parent(path: &Path) -> Result<()> {
    File::open(path.parent().expect("publication paths have a parent"))?.sync_all()?;
    Ok(())
}

struct Stage(PathBuf);

impl Stage {
    fn replace(self, destination: &Path) -> Result<()> {
        fs::rename(&self.0, destination)?;
        sync_parent(destination)
    }
}

impl Drop for Stage {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

#[derive(Default)]
struct Ledger {
    pending: bool,
    previous: Digests,
    next: Digests,
}

impl Ledger {
    fn read(path: &Path) -> Result<Self> {
        if regular_file(path)?.is_none() {
            return Ok(Self::default());
        }
        let content = fs::read_to_string(path)?;
        Self::decode(&content).map_err(|error| {
            format!("invalid Rpp publication state at {}: {error}; inspect the build tree before retrying", path.display()).into()
        })
    }

    fn decode(content: &str) -> Result<Self> {
        let mut lines = content.lines();
        if lines.next() != Some(HEADER) {
            return Err("unknown ownership format".into());
        }
        let pending = match lines.next() {
            Some("pending") => true,
            Some("complete") => false,
            _ => return Err("unknown publication state".into()),
        };
        let mut ledger = Self {
            pending,
            ..Self::default()
        };
        for line in lines {
            let mut fields = line.split('\t');
            let (Some(which), Some(config), Some(hash), None) =
                (fields.next(), fields.next(), fields.next(), fields.next())
            else {
                return Err("invalid ownership entry".into());
            };
            if !config.is_empty() {
                validate_config(config)?;
            }
            if hash.len() != 64
                || !hash
                    .bytes()
                    .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            {
                return Err("invalid manifest digest".into());
            }
            let map = match which {
                "before" if pending => &mut ledger.previous,
                "after" => &mut ledger.next,
                _ => return Err("invalid ownership entry state".into()),
            };
            if map.insert(config.into(), hash.into()).is_some() {
                return Err("duplicate owned path".into());
            }
        }
        Ok(ledger)
    }

    fn encode(&self) -> String {
        use std::fmt::Write as _;
        let status = if self.pending { "pending" } else { "complete" };
        let mut out = format!("{HEADER}\n{status}\n");
        for (which, map) in [("before", &self.previous), ("after", &self.next)] {
            for (config, hash) in map {
                writeln!(out, "{which}\t{config}\t{hash}").unwrap();
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn configuration_names_are_single_safe_components() {
        for name in ["Debug", "Research Ω", "Profile-with-spaces here"] {
            assert!(validate_config(name).is_ok(), "{name:?}");
        }
        for name in [
            "",
            ".",
            "..",
            "../../elsewhere",
            "/tmp",
            "Debug/",
            "Debug\\Release",
            "C:build",
            "Line\nBreak",
            "Extra\tField",
            "CMakeFiles",
            ".cmake",
            DIRECTORY,
            MANIFEST,
        ] {
            assert!(validate_config(name).is_err(), "{name:?}");
        }
    }

    #[test]
    fn pending_ledger_distinguishes_old_and_new_digests() {
        let old = sha256::hex(b"old");
        let new = sha256::hex(b"new");
        let pending = Ledger {
            pending: true,
            previous: BTreeMap::from([(String::new(), old.clone())]),
            next: BTreeMap::from([("Debug".into(), new.clone())]),
        };
        let decoded = Ledger::decode(&pending.encode()).unwrap();
        assert!(decoded.pending);
        assert_eq!(decoded.previous[""], old);
        assert_eq!(decoded.next["Debug"], new);
        for malformed in [
            format!("{HEADER}\ncomplete\nbefore\tDebug\t{old}\n"),
            format!("{HEADER}\npending\nafter\t../Release\t{new}\n"),
            format!("{HEADER}\npending\nafter\tDebug\ttoo-short\n"),
            format!("{HEADER}\npending\nafter\tDebug\t{old}\nafter\tDebug\t{new}\n"),
            format!("{HEADER}\ninvalid\n"),
        ] {
            assert!(Ledger::decode(&malformed).is_err());
        }
    }
}
