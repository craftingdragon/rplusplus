// SPDX-License-Identifier: GPL-3.0-or-later
use super::*;
use std::fs;
use std::sync::atomic::{AtomicUsize, Ordering};

static COUNT: AtomicUsize = AtomicUsize::new(0);

struct Work(PathBuf);

impl Work {
    fn new() -> Self {
        let dir = std::env::temp_dir().join(format!(
            "rpp-graph-test-{}-{}",
            std::process::id(),
            COUNT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&dir).unwrap();
        fs::write(dir.join("root Ω.rs"), "").unwrap();
        Self(dir)
    }

    fn unit(&self, target: &str, artifact: Option<&str>, opts: &[&str]) -> Unit {
        let mut flags = vec!["--name".into(), "same_name".into(), "--kind".into()];
        flags.push(if artifact.is_some() { "rlib" } else { "bin" }.into());
        flags.extend(opts.iter().map(|s| s.to_string()));
        Unit {
            id: format!("{target}::@stable"),
            target: target.into(),
            source_dir: self.0.clone(),
            cwd: self.0.clone(),
            root: self.0.join("root Ω.rs"),
            flags,
            declared_rust_sources: Vec::new(),
            artifacts: artifact.into_iter().map(|path| self.0.join(path)).collect(),
        }
    }
}

impl Drop for Work {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

#[test]
fn decodes_cmake_literals_and_preserves_empty_arguments() {
    let mut flags = Vec::new();
    arguments::decode_fragment(
        r#"--cfg "feature=\"cash\$$flow # quote\\\" slash\\\\ end\"" "x\$$\$$y" 'Ω space' "" abc\ def"#,
        &mut flags,
    ).unwrap();
    assert_eq!(
        flags,
        [
            "--cfg",
            r#"feature="cash$flow # quote\" slash\\ end""#,
            "x$$y",
            "Ω space",
            "",
            "abc def",
        ]
    );
}

#[test]
fn rejects_shell_evaluation_and_incomplete_fragments() {
    for text in [
        "$(CMAKE_CURRENT_SOURCE_DIR)",
        "\"$HOME\"",
        "'a$$b'",
        "x;run",
        "a|b",
        "x *",
        "x \x60true\x60",
        "foo\\",
        "\"foo",
        "x\ny",
    ] {
        assert!(
            arguments::decode_fragment(text, &mut Vec::new()).is_err(),
            "{text:?}"
        );
    }
}

#[test]
fn extracts_only_actual_extern_options() {
    let work = Work::new();
    fs::write(
        work.0.join("relative rsp"),
        b"--extern\0other=libtwo.rlib\0--cfg=inside\0",
    )
    .unwrap();
    let flags = [
        "--remap-path-prefix",
        "--extern=not_a_dependency=unused",
        "--extern=alias=libone.rlib",
        "@relative rsp",
        "-Og",
        "-C",
        "debuginfo=2",
        "-L",
        "native=.",
        "--name",
        "demo",
        "--edition",
        "2021",
    ]
    .map(String::from);
    let (parsed, deps) = arguments::parse(&flags, &work.0, &work.0.join("root Ω.rs")).unwrap();
    assert_eq!(parsed.edition, "2021");
    assert_eq!(parsed.name, "demo");
    assert_eq!(
        deps,
        [
            Extern {
                name: "alias".into(),
                path: Some("libone.rlib".into())
            },
            Extern {
                name: "other".into(),
                path: Some("libtwo.rlib".into())
            },
        ]
    );
    assert!(parsed.passthrough.iter().any(|arg| arg == "--cfg=inside"));
}

#[test]
fn rejects_ambiguous_rustc_invocations() {
    let work = Work::new();
    fs::write(work.0.join("nested"), b"--cfg\0@other\0").unwrap();
    for args in [
        &["--edition=2018"][..],
        &["--edition", "2027"],
        &["--test"],
        &["--extern"],
        &["--extern=one="],
        &["one.rs"],
        &["--cfg"],
        &["@nested"],
        &["--unknown=unsafe"],
        &["-L", "."],
        &["-Lcrate=libs"],
        &["-Lall=libs"],
    ] {
        let flags: Vec<_> = args.iter().map(|s| s.to_string()).collect();
        assert!(
            arguments::parse(&flags, &work.0, &work.0.join("root Ω.rs")).is_err(),
            "{args:?}"
        );
    }
}

#[test]
fn diamond_does_not_promote_transitive_externs_to_direct_dependencies() {
    let work = Work::new();
    let project = Project::from_units(vec![
        work.unit("leaf", Some("libleaf.rlib"), &[]),
        work.unit(
            "right",
            Some("libright.rlib"),
            &["--extern=leaf=libleaf.rlib"],
        ),
        work.unit(
            "left",
            Some("libleft.rlib"),
            &["--extern=leaf=libleaf.rlib"],
        ),
        work.unit(
            "app",
            None,
            &[
                "--extern=left=libleft.rlib",
                "-Ldependency=.",
                "--extern=right=libright.rlib",
            ],
        ),
    ])
    .unwrap();
    assert_eq!(
        project.crates[0].deps,
        [("left".into(), 2), ("right".into(), 3)]
    );
    assert_eq!(project.crates[2].deps, [("leaf".into(), 1)]);
    assert_eq!(project.crates[3].deps, [("leaf".into(), 1)]);
}

#[test]
fn artifact_spelling_must_name_a_file_slot() {
    let work = Work::new();
    let artifact = work.0.join("lib.rlib");
    assert!(artifact_identity(&artifact).is_ok());
    assert!(artifact_identity(&artifact.join(".")).is_err());
    assert!(artifact_identity(&work.0.join("root Ω.rs/lib.rlib")).is_err());
}

#[test]
fn project_json_round_trips_source_spelling() {
    let work = Work::new();
    let mut unit = work.unit("app", None, &[]);
    unit.root = work.0.join("quote\"-slash\\-Ω.rs");
    fs::write(&unit.root, "").unwrap();
    let expected = unit.root.clone();
    let project = Project::from_units(vec![unit]).unwrap();
    let parsed = crate::json::parse(&project.json().unwrap()).unwrap();
    assert_eq!(
        parsed.array("crates").unwrap()[0].text("root_module"),
        expected.to_str()
    );
}

#[test]
fn separates_same_name_and_root_and_indexes_relative_artifacts_without_building() {
    let work = Work::new();
    let units = || {
        vec![
            work.unit(
                "branch_two",
                Some("future output/libtwo.rlib"),
                &["--edition", "2021"],
            ),
            work.unit(
                "app",
                None,
                &[
                    "--extern",
                    "first=libone.rlib",
                    "--extern=second=future output/libtwo.rlib",
                    "--extern=other_name=libone.rlib",
                ],
            ),
            work.unit("branch_one", Some("libone.rlib"), &[]),
        ]
    };
    let project = Project::from_units(units()).unwrap();
    let source = project.units[0].input.root.clone();
    assert!(project.units.iter().all(|unit| unit.input.root == source));
    assert!(
        project
            .units
            .iter()
            .all(|unit| unit.compile.name == "same_name")
    );
    assert!(
        project
            .units
            .iter()
            .filter_map(|unit| unit.rlib.as_ref())
            .all(|artifact| !artifact.exists())
    );
    assert_eq!(
        project.crates[0].deps,
        [
            ("first".into(), 1),
            ("other_name".into(), 1),
            ("second".into(), 2)
        ]
    );
    let json = project.json().unwrap();
    let parsed = crate::json::parse(&json).unwrap();
    let crates = parsed.array("crates").unwrap();
    assert_eq!(crates[2].text("edition"), Some("2021"));
    assert_eq!(crates[1].text("root_module"), source.to_str());
    assert_eq!(
        json,
        Project::from_units(units().into_iter().rev().collect())
            .unwrap()
            .json()
            .unwrap()
    );
}

#[test]
fn propagates_exclusions_and_keeps_independent_crates() {
    let work = Work::new();
    let result = Project::from_units(vec![
        work.unit("snapshot", Some("libpp.rlib"), &["--rpp-snapshot", "tree"]),
        work.unit(
            "opaque",
            Some("libopaque.rlib"),
            &["--extern=third_party=external.rlib"],
        ),
        work.unit("independent", None, &[]),
        work.unit("one", Some("libone.rlib"), &["--extern=first=libpp.rlib"]),
        work.unit(
            "two",
            None,
            &[
                "--extern=first=libone.rlib",
                "--extern=second=libopaque.rlib",
            ],
        ),
    ])
    .unwrap();
    assert_eq!(result.crates.len(), 1);
    assert_eq!(
        result.units[result.crates[0].unit].input.target,
        "independent"
    );
    assert!(
        result
            .exclusions
            .iter()
            .any(|e| e.target == "snapshot" && e.reason.contains("preprocessing"))
    );
    assert!(
        result
            .exclusions
            .iter()
            .any(|e| e.target == "opaque" && e.reason.contains("no local Rpp source owner"))
    );
    assert!(
        result
            .exclusions
            .iter()
            .any(|e| e.target == "one" && e.reason.contains("snapshot"))
    );
    assert!(
        result
            .exclusions
            .iter()
            .any(|e| e.target == "two" && e.reason.contains("depends on"))
    );
}

#[test]
fn distinguishes_empty_projects_from_all_excluded() {
    let work = Work::new();
    assert_eq!(
        Project::from_units(Vec::new()).unwrap().json().unwrap(),
        "{\"crates\":[]}\n"
    );
    let result = Project::from_units(vec![work.unit("app", None, &["--extern=pathless"])]);
    assert!(
        result
            .err()
            .unwrap()
            .to_string()
            .contains("does not declare a local rlib path")
    );
}

#[test]
fn rejects_conflicting_artifact_owners_and_extern_bindings() {
    let work = Work::new();
    let result = Project::from_units(vec![
        work.unit("a", Some("libsame.rlib"), &[]),
        work.unit("b", Some("./libsame.rlib"), &[]),
    ]);
    assert!(result.err().unwrap().to_string().contains("owned by both"));
    let result = Project::from_units(vec![work.unit(
        "a",
        None,
        &["--extern=a=one.rlib", "--extern=a=two.rlib"],
    )]);
    assert!(
        result
            .err()
            .unwrap()
            .to_string()
            .contains("conflicting --extern bindings")
    );
}

#[test]
fn rejects_cycles_from_actual_extern_edges() {
    let work = Work::new();
    let result = Project::from_units(vec![
        work.unit("a", Some("liba.rlib"), &["--extern=b=libb.rlib"]),
        work.unit("b", Some("libb.rlib"), &["--extern=a=liba.rlib"]),
    ]);
    assert!(
        result
            .err()
            .unwrap()
            .to_string()
            .contains("Rust --extern dependency cycle")
    );
}

#[test]
fn file_api_rejects_paths_that_are_not_refs_to_a_reply_file() {
    let work = Work::new();
    let reply_dir = work.0.join(".cmake/api/v1/reply");
    fs::create_dir_all(&reply_dir).unwrap();
    fs::write(
        reply_dir.join("index-2026-01-01.json"),
        r#"{
        "cmake":{"generator":{"name":"Ninja"}},
        "objects":[{"kind":"codemodel","version":{"major":2},"jsonFile":"../codemodel.json"}]
    }"#,
    )
    .unwrap();
    let error = Project::read(&work.0, "Debug").err().unwrap();
    assert!(
        error
            .to_string()
            .contains("invalid File API reply filename")
    );
}

#[test]
fn file_api_reports_a_missing_or_malformed_index() {
    let work = Work::new();
    let reply_dir = work.0.join(".cmake/api/v1/reply");
    fs::create_dir_all(&reply_dir).unwrap();
    let error = Project::read(&work.0, "Debug").err().unwrap();
    assert!(error.to_string().contains("no File API reply index"));
    fs::write(reply_dir.join("index-2026-01-01.json"), "{").unwrap();
    let error = Project::read(&work.0, "Debug").err().unwrap();
    assert!(error.to_string().contains("invalid File API JSON"));
}
