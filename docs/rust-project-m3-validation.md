# M3 production export validation

See the [user workflow](rust-project.md) for the public CMake and CLI
contracts. M3 adds an explicit post-generation exporter to the installed
toolchain. The wrapper and utility target use the same CMake File API
graph, effective compiler arguments, environment validation and compiler
queries tested in M1, E1 and M2.

## E1 and M2 entry gate

The entry tree was signed M2 commit `cb39749` with no tracked changes.
All 14 saved M2 source digests matched that tree, and the saved evidence
bundle's digests verified. The prior history rewrite removed the local
plan and preserved the implementation bytes. Current signed review
boundaries are M1 `d018923`, E1 `2d584c9` and M2 `cb39749`.

**E1 PASS.** The maintainer approved the compiler process-boundary
contract. In all 36 cases, direct native tools observed their ambient
environment, rustc descendants inherited the crate overlay normally,
and unrelated crate invocations remained isolated. The same-process
control verified that Rpp retained its ambient environment before invoking
a direct native linker. The original 36 strict-isolation failures remain
historical evidence in the [E1 report](rustc-environment-e1.md).
The installed regression also covers v1/v2/v3 records, preprocessing,
environment invalidation, Make depfiles, and zero-command no-op builds.

| M2 acceptance criterion | Entry result and observed evidence |
|---|---|
| 1. Exact compiler identity | **PASS**. The configured compiler and fingerprint were checked, a PATH decoy went unused, changed identities were rejected. |
| 2. Effective cfg | **PASS**. 192 independent cfg comparisons used the actual recorded initial and final rustc arguments, including explicit assertions and optimization overrides. Initial/final divergence also has a focused negative test. |
| 3. Baseline subtraction | **PASS**. Panic and target-feature removal rejected with the missing atom and target/config context. |
| 4. Cfg encoding | **PASS**. Both pinned servers accept the common subset. Quotes, backslashes and control encodings rejected, including the older pin's tab failure. |
| 5. Explicit environment | **PASS**. The E1 map matched the graph and actual per-crate macro expansions. |
| 6. Ambient disclosure | **PASS**. An ambient canary stayed out of JSON and out of diagnostics from a forced failing compiler query. |
| 7. Sysroot and source coverage | **PASS**. Compiler sysroot, conventional sources, explicit override, missing-source warning, declared external and generated modules, and std/no-std navigation passed. |
| 8. Distinct semantic inputs | **PASS**. Separate identities sharing names or roots and separate configurations retained their own cfg and environment. |
| 9. Stable, deterministic, read-only queries | **PASS**. Repeated output was byte-identical and prebuild export produced no project artifacts. |
| 10. Query caching | **PASS**. The 128-crate case had 127 reuse hits. Independent overlays separated cache entries and compiler identity checks. |
| 11. Real semantic sessions | **PASS**. The actual M2 export loaded in eight sessions on the two pinned servers. |
| 12. Offline validation | **PASS**. Cargo and rustup were absent. Syscall logs recorded no successful invocation or network connection. |
| 13. Existing regressions | **PASS**. 66 v0.2 CTest results, 24 M1 structural cases and 36 revised E1 cases passed. |
| 14. Private M2 scope | **PASS**. Only the private probe exposed graph export in the signed M2 revision. |

The original complete result inventory and run instructions are in the
[M2 validation report](rust-project-m2-validation.md). M3 was implemented
after verifying that evidence against the entry tree.

## Implementation boundaries

| Files | Responsibility |
|---|---|
| `cmake/RppRustProject.cmake`, `cmake/RppTargets.cmake` | Opt-in, CMake 3.25/3.26 query preparation, in-project query on newer CMake, generation markers, and the utility target outside ALL. |
| `src/main.rs`, `src/project_export/command.rs` | Installed subcommand and configure wrapper. Wrapper CMake argv is passed directly and is outside the compiler's response-file expansion. |
| `src/project_export/codemodel.rs` | Read one File API snapshot, validate its configuration list, roots, generator and matching cache/codemodel generation identity, and check whether CMake superseded the snapshot. |
| `src/project_export/semantics/mod.rs` | Keep the M2 graph and compiler engine. Preserve explicit directories when a more deeply nested crate root would otherwise take ownership of declared Rust files. Exclude current build infrastructure where declared sources permit it. |
| `src/project_export/publication.rs` | Check manifest ownership, serialize concurrent exporters, stage complete files, publish individuals atomically and recover interrupted sets. |
| `CMakeLists.txt`, `tests/project_export.py`, `tests/project_lifecycle*.py` | Include production units in Cargo-free bootstrap and exercise relocated installed consumers, runtime isolation, failure transitions and real offline LSP. |

## Generation and publication

CMake writes a fresh attempt identity in the binary tree. It records
that identity in an internal cache value and in a generated source
reference on the export utility target. The reference contributes to
the File API codemodel without becoming a build input. The authoritative
codemodel-v2 and cache-v2 are selected from one index. CMake 4.1 and later
can publish an error index, which the exporter orders against success
indices by the documented suffix. The wrapper also marks incomplete
attempts before launching CMake and after explicit CMake failure.
[File API error index](https://cmake.org/cmake/help/latest/manual/cmake-file-api.7.html#v1-reply-error-index).

Before publication, the exporter checks that the attempt marker and
File API index are still current. A concurrent CMake generation can
retire older reply objects during a query. Rpp reports a retryable
generation error in that case. A raw CMake failure on an older release
can leave only the last successful generation if it never reaches
Rpp's hook. Rpp cannot infer that failed invocation from the remaining
files.

The publisher uses a Linux advisory file lock. All configurations are
validated and complete files are staged before any manifest changes.
The digest ledger records the old and new allowed contents of every
affected path before publication, so an interruption preserves a
detectable pending state. Existing manifests are replaced by rename.
New manifests are installed by an atomic hard link that fails if a
destination appeared after preflight. Obsolete manifests are removed
only when they match recorded ownership. Each destination is an
individual filesystem operation. A process interruption can leave a
mixture of complete generations, and a later export resumes using the
latest valid CMake snapshot. Equal bytes retain the original manifest
and mtime.

## Reproduce

The validation host uses Linux x86-64, Ninja 1.13.2, GNU Make 4.4.1,
GCC/G++ 16.2.1 and Python 3.14.10. CMake versions are 3.25.0 and 4.5.1.
The compiler matrix uses Rust 1.85.0, 1.99.1 and 1.100.0. The native LSP
runs use actual standalone rust-analyzer releases 2025-06-23
(`0.3.2509-standalone`) and 2026-11-23 (`0.3.3130-standalone`) with
matching 1.85.0 and 1.100.0 standard-library sources.

```bash
cm_min="$HOME/Downloads/cmake-3.25.0-linux-x86_64/bin/cmake"
cm_current=/usr/bin/cmake
rust_min="$HOME/.rustup/toolchains/1.85.0-x86_64-unknown-linux-gnu/bin/rustc"
rust_previous="$HOME/.rustup/toolchains/1.99.1-x86_64-unknown-linux-gnu/bin/rustc"
rust_current="$HOME/.rustup/toolchains/1.100.0-x86_64-unknown-linux-gnu/bin/rustc"
matrix=(--cmake "$cm_min" --cmake "$cm_current" --rustc "$rust_min" --rustc "$rust_current")
out=$(mktemp -d)
export PYTHONDONTWRITEBYTECODE=1

for compiler in "$rust_min" "$rust_current"; do
  "$compiler" --edition=2024 -Dwarnings src/main.rs -o "$out/rpp"
  "$compiler" --edition=2024 -Dwarnings --test src/main.rs -o "$out/unit"
  "$out/unit"
done

python3 tests/project_lifecycle.py "${matrix[@]}" --rustc "$rust_previous" --jobs 3 \
    --output "$out/m3.json"
python3 tests/project_export.py "${matrix[@]}" --jobs 2 --output "$out/m1.json"
python3 tests/rustc_environment.py "${matrix[@]}" --rustc "$rust_previous" --jobs 3 \
    --output "$out/e1.json"
python3 tests/project_semantics.py "${matrix[@]}" --jobs 3 --output "$out/m2.json"
CTEST_PARALLEL_LEVEL=2 python3 tests/compatibility_matrix.py "${matrix[@]}" \
    --rustc "$rust_previous" --require-qt --exact-release-tests --jobs 3 \
    --output "$out/compatibility.json"

python3 tests/project_lifecycle_lsp.py --cmake "$cm_current" \
    --offline-tools /tmp/rpp-v03-m0.TL1WVB/offline-final \
    --output-directory "$out/lsp"
```

Use a host that permits syscall tracing, unprivileged namespaces,
bind mounts inside the namespace, and chroot for the LSP test. The
tools directory must follow the layout in the M2 report. The filesystem
inside the LSP process contains no Cargo or rustup executable and the
test runs in a separate network namespace. Both `strace` and Python
are validation tools. The exporter requires neither.

## Results

- The production matrix passed **42/42 configuration cases** across 30
  build trees. Each of the six CMake/Rust pairs covered Ninja and Unix
  Makefiles in Debug and Release, plus Ninja Multi-Config with Debug,
  Release and the custom Research configuration. Each pair also ran
  preset, empty build type, no-crate, C++-only, try-compile, local
  FetchContent, toolchain and target-collision controls. The consumer
  used a relocated package after deleting the producer source copy and
  producer build directory.
- A prebuild utility invocation ran eight rustc metadata processes
  for Ninja, ten for Unix Makefiles and 24 for Ninja Multi-Config's
  three configurations in the two-crate fixture. No prebuild export
  compiled project sources or called the C++ tools or archiver. All
  ordinary build no-ops recorded zero Rpp, rustc, C++ and archiver calls.
  The documented mixed C++/Rust example emitted both project files and
  its native CTest passed using an installed Rpp and Rust 1.85.0.
- An interrupted multi-config publisher was stopped after one rename
  and killed with SIGKILL. Previously published files and the replaced
  file all parsed as complete JSON. A concurrent exporter got the lock
  error. A subsequent export detected the pending ledger and recovered
  all configurations. Independent CMake regeneration during an active
  compiler query produced an explicit stale-generation error and kept
  the previous manifests.
- The complete M2 semantic differential passed **24/24 cases** with
  **192 independent rustc comparisons** and **52 negative controls**.
  M1 passed **24/24 cases** with 96 argv comparisons. E1 passed **36/36**
  revised-contract cases. The v0.2 gate passed **66/66 CTest results**
  including Qt/SQLite. The Rust endpoint unit suites passed **75/75
  each**, with the production binary and tests built under `-Dwarnings`.
- The installed exporter generated the manifests for **12/12 offline
  LSP sessions** on both pinned servers. The sessions verified std and
  no-std resolution, completion, navigation, hover, references, generated
  and external module resolution, cfg branches, `env!` and
  `option_env!`, macro expansion and semantic diagnostics. Each
  session then reloaded a manifest with a changed environment and
  observed the new value in the existing editor buffer. The traces
  show zero successful Cargo/rustup invocations and zero network
  connect calls. The optional Cargo lookup returned ENOENT in all 12.

The first LSP trial with a build tree nested under the app crate masked
the generated module on both pinned servers. A configure-generated
crate had a more specific source root that encompassed the generated
module. Keeping the declared `OUT_DIR` explicit in the app's source set
restored successful navigation. Current-build infrastructure can still
be excluded when it contains no declared sources. Other independent
build trees and undeclared generated paths remain outside the
exporter's coverage guarantees.

| # | M3 acceptance criterion | Result |
|---|---|---|
| 1 | Installed command | **PASS**. Relocated executable used by the standalone command and utility target. |
| 2 | CMake default and opt-in | **PASS**. Default creates no export target or query. Enabled normal/cache/preset settings tested. |
| 3 | Standalone and wrapper | **PASS**. Both workflows succeeded. A preset's binaryDir and export defaults yielded to wrapper-owned settings. |
| 4 | No project compilation required | **PASS**. Prebuild exports ran only rustc metadata queries and produced no Rust or C++ compile outputs. |
| 5 | Generators and configurations | **PASS**. 42/42 cases over all three generators, including empty build type and a custom multi-config name. |
| 6 | Compiler and generation identity | **PASS**. Changed compiler, missing index, mismatched markers and concurrent regeneration rejected. |
| 7 | Failed exports preserve valid files | **PASS**. Failed configure, unsupported compiler cfg, invalid Rust source override and ownership failures preserved prior bytes and mtimes. |
| 8 | Individual atomic publication | **PASS**. SIGKILL after the first rename left only complete manifests and recoverable pending state. |
| 9 | Ownership and cleanup | **PASS**. Unowned, edited and symlink destinations refused. Removed configuration cleaned only after its contents matched ownership. |
| 10 | Repeat export mtime | **PASS**. Identical standalone and wrapper exports preserved existing manifests and modification times. |
| 11 | Ordinary no-op | **PASS**. Traces recorded zero Rpp, rustc, C++ and archiver calls after native builds with the option enabled. |
| 12 | Installed relocation | **PASS**. Both minimum and current toolchains exercised the relocated package independently of its producer. |
| 13 | Standalone rust-analyzer | **PASS**. 12/12 traced offline sessions, including explicit reload. |
| 14 | Prior regression gates | **PASS**. Full v0.2 CTest inventory and all M1, E1 and M2 matrix checks. |
| 15 | Production dependencies | **PASS**. Standard-library Rust plus the existing Linux system interfaces and CMake; Cargo, rustup, Python and rust-analyzer are unnecessary for export. |

M4 remains a separate review gate. It should add the release-level LSP
matrix, editor setup coverage and the extracted-candidate packaging
checks. This milestone does not authorize a tag or release.
