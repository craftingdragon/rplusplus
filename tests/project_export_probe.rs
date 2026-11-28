// SPDX-License-Identifier: GPL-3.0-or-later
//! Private verifier for M1. Built directly with rustc and never installed.
#![allow(dead_code)]
#[path = "../src/compile_args.rs"]
mod compile_args;
#[path = "../src/json.rs"]
mod json;
#[path = "../src/lex/mod.rs"]
mod lex;
#[path = "../src/project_export/mod.rs"]
mod project_export;

use json::write_string;
use project_export::Project;
use std::{env, path::Path};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn main() {
    if let Err(error) = run() {
        eprintln!("{error}");
        std::process::exit(1);
    }
}

fn run() -> Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    let [build, config] = args.as_slice() else {
        return Err("probe expects a build directory and exact CMake configuration".into());
    };
    let project = Project::read(Path::new(build), config)?;
    let mut out = format!("{{\"graph\":{},\"units\":[", project.json()?.trim_end());
    for (index, unit) in project.units.iter().enumerate() {
        if index != 0 {
            out.push(',');
        }
        out.push('{');
        for (key, value) in [
            ("id", unit.input.id.as_str()),
            ("target", &unit.input.target),
            ("root", unit.input.root.to_str().ok_or("non-UTF-8 root")?),
            (
                "cwd",
                unit.input
                    .cwd
                    .to_str()
                    .ok_or("non-UTF-8 working directory")?,
            ),
            ("name", &unit.compile.name),
            ("edition", &unit.compile.edition),
            ("kind", &unit.compile.kind),
        ] {
            write_string(&mut out, key);
            out.push(':');
            write_string(&mut out, value);
            out.push(',');
        }
        out.push_str("\"rlib\":");
        if let Some(rlib) = &unit.rlib {
            write_string(&mut out, rlib.to_str().ok_or("non-UTF-8 rlib")?);
        } else {
            out.push_str("null");
        }
        out.push_str(",\"flags\":");
        write_args(&mut out, &unit.input.flags);
        out.push_str(",\"passthrough\":");
        write_args(&mut out, &unit.compile.passthrough);
        out.push_str(",\"declared_env\":{");
        for (index, (key, value)) in unit.compile.environment.values().iter().enumerate() {
            if index != 0 {
                out.push(',');
            }
            write_string(&mut out, key);
            out.push(':');
            write_string(&mut out, value);
        }
        out.push_str("}}");
    }
    out.push_str("],\"excluded\":{");
    for (index, exclusion) in project.exclusions.iter().enumerate() {
        if index != 0 {
            out.push(',');
        }
        write_string(&mut out, &exclusion.target);
        out.push(':');
        write_string(&mut out, &exclusion.reason);
    }
    println!("{out}}}}}");
    Ok(())
}

fn write_args(out: &mut String, args: &[String]) {
    out.push('[');
    for (index, arg) in args.iter().enumerate() {
        if index != 0 {
            out.push(',');
        }
        write_string(out, arg);
    }
    out.push(']');
}
