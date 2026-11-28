# Export a rust-analyzer project

Rpp can export a static rust-analyzer model from an out-of-source CMake
build tree. The model uses the evaluated native Rust compile groups and
the configured rustc. It includes local crate dependencies, extern names,
editions, representable compiler cfg and the explicitly declared
`RPP_RUSTC_ENV` values. Rpp can export before compiling project crates.

## Mixed C++ and Rust

With the installed `rpp` on PATH, configure the repository's mixed
[examples/native](../examples/native) project with both exports enabled.

```sh
cmake -S examples/native -B build-ide -G Ninja \
  -DRPLUSPLUS_MODULE_DIR=/path/to/install/share/rplusplus/cmake \
  -DRPP_RUSTC_EXECUTABLE=/absolute/path/to/rustc \
  -DCMAKE_BUILD_TYPE=Debug -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
  -DRPP_EXPORT_RUST_PROJECT=ON
cmake --build build-ide --target rpp-rust-project
```

Point clangd at `build-ide/compile_commands.json` and rust-analyzer at
`build-ide/rust-project.json`. A consumer can also use
`find_package(Rplusplus CONFIG REQUIRED)` before
`project(MyApp LANGUAGES CXX Rpp)` so the installed package supplies the
Rpp language modules.

`RPP_EXPORT_RUST_PROJECT` is OFF by default. Set it in the CMake cache,
in a configure preset, or as a top-level variable. Like other CMake
options, a top-level normal variable can shadow a cache value. The toggle
applies to the complete build tree, including subdirectories, nested
projects and locally available FetchContent dependencies. A project that
enables Rpp but declares zero Rust targets exports an empty graph.
Projects that never enable Rpp and `try_compile` subprojects do not
register export infrastructure. The name `rpp-rust-project` is reserved
when export is enabled.

## Command-line workflows

```sh
rpp rust-project --build-dir build-ide
rpp rust-project --build-dir build-ide --configure -- \
  cmake -S examples/native -G Ninja \
  -DRPLUSPLUS_MODULE_DIR=/path/to/install/share/rplusplus/cmake \
  -DRPP_RUSTC_EXECUTABLE=/absolute/path/to/rustc \
  -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
```

The standalone command and the utility target export the latest valid
completed generation. The target stays outside the default build and
compiles no project sources. The wrapper prepares a client-specific
File API query, runs the supplied CMake executable and its configure
arguments directly, and exports only after CMake succeeds. Relative
paths are relative to the caller's working directory. Use `--help` to
see the command syntax. Success returns 0, validation or publication
errors return 1, and the wrapper propagates CMake's nonzero exit status
(or returns 1 if CMake terminates by signal).

The wrapper supplies CMake's `-B` and
`-DRPP_EXPORT_RUST_PROJECT:BOOL=ON`. Omit these options from the arguments
after `--`. With `--preset`, the wrapper's build directory and export
setting take precedence over preset defaults. A project must still enable
Rpp and allow the opt-in. Configure presets can otherwise select the
source tree, generator, compiler and other settings as usual.

CMake 3.27 and later register the query while configuring. On 3.25 and
3.26, the first unprepared opt-in configure leaves queries for the next
configure. Run the same configure command again before exporting, or use
the configure wrapper for first-run preparation. Rpp does not invoke a
second configure on its own. Other File API clients can keep their own
queries. [CMake File API 3.25](https://cmake.org/cmake/help/v3.25/manual/cmake-file-api.7.html)
and [in-project query command](https://cmake.org/cmake/help/latest/command/cmake_file_api.html).

Ninja and Unix Makefiles export `<build>/rust-project.json`, including
when the build type is empty. Ninja Multi-Config exports
`<build>/<configuration>/rust-project.json` for each configured
configuration. Choose a single manifest in the editor and reload when
switching configurations. Rpp does not combine the config graphs.

## Editor and toolchain settings

Use this rust-analyzer profile to keep workspace defaults from adding
cfg values the actual compiler may omit. The keys below are the nested
LSP configuration. Clients using flattened keys can prefix each one
with `rust-analyzer.`.

```json
{
  "linkedProjects": ["build-ide/rust-project.json"],
  "cargo": { "cfgs": [] },
  "cfg": { "setTest": false },
  "checkOnSave": false,
  "procMacro": { "enable": false }
}
```

After a CMake configure or a change to an editable response file, rerun the
utility target or command. Use rust-analyzer's **Reload Workspace** action
if the editor has not refreshed the project. Rpp leaves byte-identical
manifests in place so repeated exports do not produce file change events.

rust-analyzer and Rust library sources are optional installations. Rpp
uses the configured compiler's actual sysroot. It looks for matching
sources under `lib/rustlib/src/rust/library` in that sysroot. For sources
installed elsewhere, set
`-DRPP_RUST_ANALYZER_SYSROOT_SRC=/absolute/path/to/library` when
configuring. The directory must contain the `core`, `alloc` and `std`
sources and should match the selected compiler version. Missing optional
sources reduce standard-library navigation. Rpp does not download them.
See [toolchain and cfg compatibility](rust-project-m2.md).

## Freshness and ownership

Generation identity ties the utility target's File API codemodel entry
to the cache and an attempt marker in the binary tree. When CMake
publishes an error index or Rpp sees a mismatched attempt, run CMake
successfully before refreshing the manifest. A raw configure that fails
before writing either marker can leave only the observable last
successful generation. The wrapper records its own failed attempts and
never exports after a failed configure. A raw CMake configure does not
take the Rpp publication lock. Prefer sequencing raw configures and
exports, or use the wrapper to serialize both operations with other
Rpp exports.

Manifests and the private `.rpp-rust-project/` directory are build
artifacts. The directory holds a lock and a digest ledger. Concurrent
wrappers or exporters targeting the same build tree get an explicit
retry error. Keep the ledger if you keep the generated manifests. If a
destination already holds a user file or a modified manifest, move it
aside and retry. Rpp only cleans obsolete configuration manifests with
matching ownership and content. Disabling the option removes the export
target and retains the last manifests. Re-enabling and exporting
reconciles them with the current configurations.

Rpp validates all configurations and stages complete files before
publication. Each manifest is published atomically on the build
filesystem. A process interruption can leave complete files from
different generations. Rpp records the pending publication, reports
recovery on the next successful export, and finishes safely from the
latest valid CMake generation. Keep configuration directories on the
build filesystem and avoid relocating an active build tree. Relocating an
installed Rpp package before configuring a consumer is supported.

## Limits and disclosure

The exporter rejects compiler cfg that would require removing a
rust-analyzer baseline atom or that cannot be encoded faithfully for
both supported servers. These settings can still be used in native
builds. Rpp reports preprocessing snapshots, binary-only Rust
dependencies and their dependent crates as exclusions. Export fails
if all Rust crates are excluded. Procedural macros, original-source
IDE support for Rpp preprocessing, cross-compilation beyond Rpp's
native contract, compiler diagnostics on save and run/debug commands
are outside this interface.

Declare cross-directory Rust sources and use an absolute declared
`OUT_DIR` for build-generated includes. Export does not generate those
files. A build directory inside a crate's source scope is excluded where
safe. When configured or generated Rust needs that tree, Rpp can only
exclude known infrastructure subdirectories that contain no declared
Rust source locations. Keep independent CMake build trees outside broad
Rust roots or exclude them in the editor. Rpp does not guess ownership of
other build trees or undeclared include paths.

Generated manifests can contain absolute paths and explicit compiler
environment values. Use trusted public values and keep the manifests out
of version control. Export does not collect the ambient environment or
read compiler stderr into its query diagnostics. The wrapper forwards
ordinary CMake diagnostics. CMake and the configured compiler execute
as trusted build inputs.
