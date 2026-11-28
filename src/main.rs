// SPDX-License-Identifier: GPL-3.0-or-later
mod compile_args;
mod compile_record;
mod json;
#[allow(dead_code)]
mod lex;
mod preprocess;
mod preprocess_cli;
mod project_export;
#[path = "preprocess_cli/sha256.rs"]
mod sha256;
mod snapshot_compile;
use compile_args::{CompileArgs, expand_response_files, read_args, take};
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::{Command, Stdio},
};
#[derive(Debug)]
struct ToolFailure(i32, bool);
impl std::fmt::Display for ToolFailure {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "compiler or linker exited with status {}", self.0)
    }
}
impl std::error::Error for ToolFailure {}
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
fn run(tool: &str, args: &[String]) -> Result<()> {
    run_command(Command::new(tool).args(args))
}
fn run_command(command: &mut Command) -> Result<()> {
    let status = command.status()?;
    if !status.success() {
        return Err(Box::new(ToolFailure(status.code().unwrap_or(1), false)));
    }
    Ok(())
}
#[cfg(test)]
fn write_args(path: &Path, args: &[String]) -> Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let mut bytes = Vec::new();
    for arg in args {
        bytes.extend_from_slice(arg.as_bytes());
        bytes.push(0);
    }
    fs::write(path, bytes)?;
    Ok(())
}
// Store the private compile record as a non-object ar member, so metadata and
// compiler output have one build-system owner and cannot become separated.
fn embed_named(path: &Path, name: &str, args: &[String]) -> Result<()> {
    use std::io::Write;
    let bytes = args.join("\0").into_bytes();
    let mut file = fs::OpenOptions::new().append(true).open(path)?;
    write!(
        file,
        "{:<16}{:<12}{:<6}{:<6}{:<8}{:<10}`\n",
        name,
        0,
        0,
        0,
        "644",
        bytes.len()
    )?;
    file.write_all(&bytes)?;
    if bytes.len() % 2 != 0 {
        file.write_all(b"\n")?;
    }
    Ok(())
}
fn embed(path: &Path, args: &[String]) -> Result<()> {
    embed_named(path, "rpp-args/", args)
}
fn embedded_named(path: &Path, name: &[u8]) -> Result<Option<Vec<String>>> {
    let bytes = fs::read(path)?;
    if !bytes.starts_with(b"!<arch>\n") {
        return Err("invalid rlib archive".into());
    }
    let mut offset = 8;
    while offset + 60 <= bytes.len() {
        let header = &bytes[offset..offset + 60];
        let size = std::str::from_utf8(&header[48..58])?
            .trim()
            .parse::<usize>()?;
        offset += 60;
        let end = offset
            .checked_add(size)
            .ok_or("invalid archive member size")?;
        if &header[58..60] != b"`\n" {
            return Err("invalid archive member header".into());
        }
        let member = bytes.get(offset..end).ok_or("truncated rlib")?;
        if header.starts_with(name) {
            if name == b"rpp-args/"
                && member.split(|b| *b == 0).next() == Some(compile_record::ENV_RECORD.as_bytes())
            {
                if member.len() > compile_record::MAX_RECORD_BYTES {
                    return Err("rpp-record-v3 exceeds the maximum record size".into());
                }
                if size % 2 != 0 && bytes.get(end) != Some(&b'\n') {
                    return Err("missing rpp-record-v3 archive padding".into());
                }
            }
            return Ok(Some(
                member
                    .split(|b| *b == 0)
                    .map(|s| String::from_utf8(s.to_vec()))
                    .collect::<std::result::Result<_, _>>()?,
            ));
        }
        offset = end.checked_add(size % 2).ok_or("invalid archive padding")?;
    }
    if offset != bytes.len() {
        return Err("truncated archive header".into());
    }
    Ok(None)
}
fn embedded(path: &Path) -> Result<Vec<String>> {
    embedded_named(path, b"rpp-args/")?.ok_or_else(|| "missing rpp compile record".into())
}
fn main() {
    if let Err(e) = execute() {
        let failure = e.downcast_ref::<ToolFailure>();
        if !failure.is_some_and(|e| e.1) {
            eprintln!("rpp: {e}");
        }
        std::process::exit(failure.map_or(1, |e| e.0));
    }
}
fn execute() -> Result<()> {
    let mut raw = env::args().skip(1).peekable();
    // The wrapper passes CMake argv literally, including arguments starting with @.
    if raw.peek().is_some_and(|op| op == "rust-project") {
        let status = project_export::command::run(&raw.skip(1).collect::<Vec<_>>())?;
        return if status == 0 {
            Ok(())
        } else {
            Err(Box::new(ToolFailure(status, true)))
        };
    }
    let mut args = expand_response_files(raw, Path::new(""))?;
    if args.first().is_some_and(|op| op == "preprocess") {
        let status = preprocess_cli::run(&args[1..]);
        if status != 0 {
            std::process::exit(status);
        }
        return Ok(());
    }
    let Some(index) = args.iter().position(|s| s == "-o") else {
        return execute_inner(args, None);
    };
    let Some(output) = args.get(index + 1).cloned() else {
        return execute_inner(args, None);
    };
    let staged = format!("{output}.rpp-stage.rlib");
    args[index + 1] = staged.clone();
    let dep = args
        .iter()
        .position(|s| s == "--depfile")
        .and_then(|i| args.get(i + 1))
        .cloned();
    if let Some(dep) = &dep {
        let i = args.iter().position(|s| s == "--depfile").unwrap();
        args[i + 1] = format!("{dep}.rpp-stage");
    }
    let snapshot_compile = args.first().is_some_and(|op| op == "compile")
        && args.iter().any(|arg| arg == "--rpp-snapshot");
    if snapshot_compile {
        if let Some(dep) = &dep {
            let cwd = env::current_dir()?;
            let output_path = preprocess_cli::absolute(&cwd, Path::new(&output));
            let dep_path = preprocess_cli::absolute(&cwd, Path::new(dep));
            if preprocess_cli::artifacts::aliases(&output_path, &dep_path) {
                return Err("compiler output and depfile must be distinct".into());
            }
        }
    }
    let mut cleanup = vec![staged.clone(), format!("{staged}.rust.a")];
    if let Some(dep) = &dep {
        cleanup.push(format!("{dep}.rpp-stage"));
    }
    // An invalid output destination can name an existing verified payload
    // through the staging spelling. On failure retain paths we did not own.
    let preexisting: Vec<_> = cleanup
        .iter()
        .map(|p| fs::symlink_metadata(p).is_ok())
        .collect();
    let result = (|| {
        execute_inner(args, Some(&output))?;
        if let Some(dep) = &dep {
            let temp = format!("{dep}.rpp-stage");
            if !snapshot_compile {
                let escape = |s: &str| {
                    s.replace('\\', "\\\\")
                        .replace(' ', "\\ ")
                        .replace('#', "\\#")
                        .replace('$', "$$")
                };
                let text = fs::read_to_string(&temp)?.replace(&escape(&staged), &escape(&output));
                fs::write(&temp, text)?;
            }
            fs::rename(temp, dep)?;
        }
        fs::rename(&staged, &output)?;
        Ok(())
    })();
    for (path, existed) in cleanup.into_iter().zip(preexisting) {
        if !existed || result.is_ok() {
            let _ = fs::remove_file(path);
        }
    }
    result
}
fn execute_inner(args: Vec<String>, final_output: Option<&str>) -> Result<()> {
    if args.first().map(String::as_str) == Some("--version") {
        println!("rpp 0.2.0");
        return Ok(());
    }
    if args.is_empty() || args[0] == "--help" {
        println!(
            "rpp compile|link --rustc PATH [options]\nrpp preprocess INPUT -o OUTPUT [options]\nCargo-free Rust compiler driver"
        );
        return Ok(());
    }
    let mut args = args;
    let op = args.remove(0);
    let rustc = take(&mut args, "--rustc")?.unwrap_or_else(|| "rustc".into());
    let cxx = take(&mut args, "--cxx")?
        .filter(|a| !a.is_empty())
        .unwrap_or_else(|| "c++".into());
    if op == "rustc-version" {
        return run(&rustc, &["--version".into()]);
    }
    let output = take(&mut args, "-o")?.ok_or("missing -o")?;
    if op == "compile" {
        let CompileArgs {
            kind,
            entry,
            depfile: dep,
            edition,
            snapshot_dir,
            original_entry,
            name,
            environment,
            environment_files,
            passthrough: mut args,
        } = CompileArgs::parse(args)?;
        let snapshot = snapshot_dir
            .as_deref()
            .map(|dir| {
                snapshot_compile::Snapshot::compile(
                    dir,
                    &edition,
                    original_entry.as_deref(),
                    &mut args,
                )
            })
            .transpose()?;
        use std::hash::{Hash, Hasher};
        let mut identity = std::collections::hash_map::DefaultHasher::new();
        output.hash(&mut identity);
        let mut saved = vec![
            format!("--edition={edition}"),
            format!("--crate-name={name}"),
        ];
        saved.push(format!("-Cmetadata={:x}", identity.finish()));
        saved.extend(args);
        let mut compile = saved.clone();
        if kind == "bin" && entry == "Rpp" {
            compile.push("--cap-lints=allow".into());
        }
        compile.push("--crate-type=rlib".into());
        if snapshot.is_none() {
            compile.push(format!("--emit=link,dep-info={dep}"));
        }
        compile.extend(["-o".into(), output.clone()]);
        let mut compiler = Command::new(&rustc);
        compiler.envs(environment.values());
        if let Some(snapshot) = &snapshot {
            let final_output = final_output.ok_or("missing final compile output")?;
            snapshot.outside(final_output)?;
            snapshot.outside(
                dep.strip_suffix(".rpp-stage")
                    .ok_or("missing staged depfile")?,
            )?;
            let mut report =
                snapshot.run(&mut compiler, compile, &output, Path::new(&dep), false)?;
            report.files.extend(environment_files);
            report.publish_rule(Path::new(&dep), final_output, &env::current_dir()?)?;
            let record = compile_record::write(kind, entry, Some(snapshot), saved, &environment)?;
            return embed(Path::new(&output), &record);
        }
        run_command(compiler.args(&compile))?;
        // rustc escapes spaces but leaves literal # and $ in file names.
        // Escape those for the generator's Make-style depfile parser.
        let raw = fs::read_to_string(&dep)?;
        let mut deptext = String::with_capacity(raw.len());
        for line in raw.split_inclusive('\n') {
            // Make's CMake depfile reader rejects rustc's environment records.
            // Declared environment inputs are tracked as file prerequisites.
            if !line.starts_with("# env-dep:") {
                deptext.push_str(&line.replace('#', "\\#").replace('$', "$$"));
            }
        }
        let escape = |s: &str| {
            s.replace('\\', "\\\\")
                .replace(' ', "\\ ")
                .replace('#', "\\#")
                .replace('$', "$$")
        };
        let cwd = env::current_dir()?;
        let mut dependencies: Vec<_> = environment_files
            .iter()
            .map(|path| escape(&path.strip_prefix(&cwd).unwrap_or(path).to_string_lossy()))
            .collect();
        let mut externs: Vec<String> = saved
            .iter()
            .filter_map(|a| a.strip_prefix("--extern=").map(String::from))
            .collect();
        for pair in saved.windows(2) {
            if pair[0] == "--extern" {
                externs.push(pair[1].clone());
            }
        }
        for item in externs {
            {
                if let Some((_, path)) = item.split_once('=') {
                    dependencies.push(escape(
                        &Path::new(path)
                            .strip_prefix(&cwd)
                            .unwrap_or(Path::new(path))
                            .to_string_lossy(),
                    ));
                }
            }
        }
        deptext = deptext.replacen('\n', &format!(" {}\n", dependencies.join(" ")), 1);
        fs::write(&dep, deptext)?;
        let record = compile_record::write(kind, entry, None, saved, &environment)?;
        embed(Path::new(&output), &record)?;
    } else if op == "link" {
        let archive = if let Some(i) = args.iter().position(|a| a == "--rpp-archive") {
            args.remove(i);
            true
        } else {
            false
        };
        let ar = take(&mut args, "--ar")?.unwrap_or_else(|| "ar".into());
        let split = args
            .iter()
            .position(|a| a == "--libraries")
            .unwrap_or(args.len());
        let mut native = if split < args.len() {
            args.split_off(split + 1)
        } else {
            vec![]
        };
        if args.last().map(String::as_str) == Some("--libraries") {
            args.pop();
        }
        let records: Vec<_> = args
            .iter()
            .filter(|a| a.ends_with(".rlib"))
            .cloned()
            .collect();
        let objects: Vec<_> = args.into_iter().filter(|a| !a.ends_with(".rlib")).collect();
        let mut runtime = Vec::new();
        let mut boundaries = 0;
        for lib in &native {
            let sidecar = PathBuf::from(format!("{lib}.runtime"));
            let record = if lib.ends_with(".a") && Path::new(lib).is_file() {
                embedded_named(Path::new(lib), b"rpp-runtime/")?
            } else {
                None
            };
            if let Some(record) = record {
                if record.first().map(String::as_str) != Some("rpp-runtime-v1") {
                    return Err(format!(
                        "invalid Rpp runtime metadata in {lib}; rebuild the library"
                    )
                    .into());
                }
                boundaries += 1;
                runtime.extend(record.into_iter().skip(1));
            } else if sidecar.exists() {
                boundaries += 1;
                runtime.extend(read_args(&sidecar)?);
            }
        }
        native.retain(|a| !a.ends_with(".rlib"));
        if records.len() > 1 {
            return Err("each target must have one Rust crate root".into());
        }
        if let Some(object) = records.first() {
            let data = embedded(Path::new(object))?;
            let compile_record::CompileRecord {
                kind,
                entry,
                snapshot,
                environment,
                args,
            } = compile_record::CompileRecord::read(&data)?;
            if let Some(snapshot) = &snapshot {
                snapshot.outside(&output)?;
                if let Some(path) = final_output {
                    snapshot.outside(path)?;
                }
                snapshot_compile::remove_if_present(Path::new(&output))?;
            }
            let Some(replay_kind) = compile_args::replay_kind(kind, entry) else {
                if !objects.is_empty() {
                    return Err("rlib cannot contain C++ sources".into());
                }
                fs::copy(object, &output)?;
                return Ok(());
            };
            let static_boundary = replay_kind == "staticlib";
            let destination = if kind == "bin" && static_boundary {
                format!("{output}.rust.a")
            } else {
                output.clone()
            };
            let mut compiler = Command::new(&rustc);
            compiler.envs(environment.values());
            let mut compile = args.to_vec();
            compile.extend([
                format!("--crate-type={replay_kind}"),
                "-o".into(),
                destination.clone(),
            ]);
            if static_boundary {
                if boundaries > 0 {
                    return Err("multiple Rust static runtime boundaries".into());
                }
                compile.push("--print=native-static-libs".into());
                if let Some(snapshot) = &snapshot {
                    runtime.extend(snapshot_final(
                        snapshot,
                        &mut compiler,
                        compile,
                        &destination,
                        true,
                    )?);
                } else {
                    let result = compiler.args(&compile).stdout(Stdio::inherit()).output()?;
                    let stderr = String::from_utf8_lossy(&result.stderr);
                    for line in stderr.lines() {
                        if let Some((_, libs)) = line.split_once("native-static-libs:") {
                            runtime.extend(
                                libs.split('"')
                                    .next()
                                    .unwrap_or(libs)
                                    .split_whitespace()
                                    .map(String::from),
                            );
                        } else {
                            eprintln!("{line}");
                        }
                    }
                    if !result.status.success() {
                        return Err(Box::new(ToolFailure(
                            result.status.code().unwrap_or(1),
                            false,
                        )));
                    }
                }
                let mut record = vec!["rpp-runtime-v1".into()];
                record.extend(runtime.clone());
                embed_named(Path::new(&destination), "rpp-runtime/", &record)?;
                if kind == "staticlib" {
                    if !objects.is_empty() {
                        let mut a = vec!["q".into(), destination];
                        a.extend(objects);
                        run(&ar, &a)?;
                    }
                    return Ok(());
                }
                native.insert(0, destination);
            } else {
                compile.push(format!("-Clinker={cxx}"));
                for arg in objects.iter().chain(native.iter()) {
                    compile.push(format!("-Clink-arg={arg}"));
                }
                if let Some(snapshot) = &snapshot {
                    snapshot_final(snapshot, &mut compiler, compile, &destination, false)?;
                    return Ok(());
                }
                return run_command(compiler.args(&compile));
            }
        }
        if archive && records.is_empty() {
            if Path::new(&output).exists() {
                fs::remove_file(&output)?;
            }
            let mut archive_args = vec!["qc".into(), output];
            archive_args.extend(objects);
            return run(&ar, &archive_args);
        }
        if boundaries > 1 {
            return Err("multiple Rust static runtime boundaries".into());
        }
        let mut link = objects;
        link.extend(native);
        link.extend(runtime);
        link.extend(["-o".into(), output]);
        run(&cxx, &link)?;
    } else {
        return Err(format!("unknown operation: {op}").into());
    }
    Ok(())
}

fn snapshot_final(
    snapshot: &snapshot_compile::Snapshot,
    compiler: &mut Command,
    args: Vec<String>,
    destination: &str,
    native: bool,
) -> Result<Vec<String>> {
    let dep = PathBuf::from(format!("{destination}.rpp-link.d"));
    // Validate destinations before cleanup so no path inside a snapshot is
    // touched when a caller supplies an invalid output location.
    snapshot.outside(snapshot_compile::utf8(&dep)?)?;
    let result = snapshot.run(compiler, args, destination, &dep, native);
    let _ = fs::remove_file(dep);
    Ok(result?.runtime)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn records_preserve_spaces_and_unicode() {
        let path = env::temp_dir().join(format!("rpp-record-test-{}", std::process::id()));
        let values = vec!["path with spaces/🦀".into(), "--cfg=feature=\"x\"".into()];
        write_args(&path, &values).unwrap();
        assert_eq!(read_args(&path).unwrap(), values);
        fs::remove_file(path).unwrap();
    }
    #[test]
    fn runtime_archive_record_is_self_contained() {
        let path = env::temp_dir().join(format!("rpp-runtime-test-{}", std::process::id()));
        fs::write(&path, b"!<arch>\n").unwrap();
        let record = vec!["rpp-runtime-v1".into(), "-lm".into(), "-lm".into()];
        embed_named(&path, "rpp-runtime/", &record).unwrap();
        assert_eq!(
            embedded_named(&path, b"rpp-runtime/").unwrap(),
            Some(record)
        );
        let mut bytes = fs::read(&path).unwrap();
        bytes.truncate(bytes.len() - 3);
        fs::write(&path, bytes).unwrap();
        assert!(embedded_named(&path, b"rpp-runtime/").is_err());
        fs::remove_file(path).unwrap();
    }
    #[test]
    fn missing_option_value_is_an_error() {
        assert!(take(&mut vec!["-o".into()], "-o").is_err());
    }
}
