# M2 validation and review

The [M2 implementation notes](rust-project-m2.md) describe the compiler queries,
flag classification, cfg compatibility rules, source mapping and JSON output.
The E1 compiler feature has its own [closure report](rustc-environment-e1.md).
The original strict-isolation observations remain part of its evidence.

## Changed components

| Files | Responsibility |
|---|---|
| `cmake/CMakeRppInformation.cmake`, `src/project_export/codemodel.rs` | Capture the exact rustc bound to native rules and read it with the existing toolchain hash from the same File API reply. Preserve configured source declarations. |
| `src/compile_args.rs`, `src/main.rs` | Share the final crate-kind choice with the compiler. The E1 overlay and replay archive remain the sources of actual compiler inputs. |
| `src/project_export/arguments.rs`, `src/project_export/semantics/cfg.rs` | Use one rustc operand reader for dependency extraction and semantic classification. Query and compare structured cfg atoms. |
| `src/project_export/semantics/{mod,toolchain}.rs` | Validate compiler identity, compare stage and rust-analyzer baseline cfg, cache equivalent queries, discover standard library sources, and enrich the existing crate graph. |
| `src/project_export/mod.rs`, `tests/project_export_probe.rs` | Keep structural output and extend the private interface with semantic JSON and query diagnostics. |
| `src/preprocess_cli/mod.rs`, `CMakeLists.txt` | Share the existing SHA-256 implementation and track M2 test source dependencies. |
| `tests/project_semantics.py`, `tests/project_lsp.py` | Compare private output to recorded compile invocations and run representative offline LSP sessions on the pinned binaries. |

## Reproduction commands

The host used Ninja 1.13.2, GNU Make 4.4.1, GCC/G++ 16.2.1 and Python 3.14.10.
The commands use actual installed Rust binaries, with no rustup or Cargo
invocation during bootstrap or export.

```bash
cm_min="$HOME/Downloads/cmake-3.25.0-linux-x86_64/bin/cmake"
cm_current=/usr/bin/cmake
rust_min="$HOME/.rustup/toolchains/1.85.0-x86_64-unknown-linux-gnu/bin/rustc"
rust_previous="$HOME/.rustup/toolchains/1.99.1-x86_64-unknown-linux-gnu/bin/rustc"
rust_current="$HOME/.rustup/toolchains/1.100.0-x86_64-unknown-linux-gnu/bin/rustc"
matrix=(--cmake "$cm_min" --cmake "$cm_current" --rustc "$rust_min" --rustc "$rust_current")
export PYTHONDONTWRITEBYTECODE=1

for compiler in "$rust_min" "$rust_current"; do
  "$compiler" --edition=2024 -Dwarnings --test src/main.rs -o /tmp/rpp-m2-unit
  /tmp/rpp-m2-unit
done

python3 tests/project_semantics.py "${matrix[@]}" --jobs 4 --output /tmp/rpp-m2-semantic.json
python3 tests/project_export.py "${matrix[@]}" --jobs 4 --output /tmp/rpp-m2-m1.json
python3 tests/rustc_environment.py "${matrix[@]}" --rustc "$rust_previous" --jobs 6 \
    --output /tmp/rpp-m2-e1.json
CTEST_PARALLEL_LEVEL=2 python3 tests/compatibility_matrix.py "${matrix[@]}" \
    --rustc "$rust_previous" --require-qt --exact-release-tests --jobs 6 \
    --output /tmp/rpp-m2-compatibility.json

python3 tests/project_lsp.py --cmake "$cm_current" \
    --offline-tools /tmp/rpp-v03-m0.TL1WVB/offline-final \
    --output-directory /tmp/rpp-m2-lsp --trace
```

The LSP fixture requires the pre-provided offline tools layout. It uses actual
standalone rust-analyzer executables in `ra/2025-06-23` and `ra/2026-11-23`,
matching minimal Rust sysroots and library sources in `tools/1.85.0` and
`tools/1.100.0`, and the runtime libraries in `usr/lib` and `usr/lib64`. The
script constructs a fresh chroot, bind-mounts the test directories at their
original absolute paths so the exported JSON can be used without rewriting
paths, and starts the server inside a new network namespace. It checks that
the chroot contents and mounted inputs have no Cargo or rustup executable.
`--trace` additionally records process and network syscalls. The script
reports missing assets as BLOCKED. It does not fetch tools.

To inspect an individual completed File API generation, request both
`codemodel-v2` and `cache-v2` before configuring, then use the private probe.

```bash
"$rust_min" --edition=2024 tests/project_export_probe.rs -o /tmp/rpp-model-probe
/tmp/rpp-model-probe /path/to/build Debug --semantic
/tmp/rpp-model-probe /path/to/build Release --semantic --sysroot-src /path/to/rust/library
```

## Observations and remaining limits

- CMake 3.25.0 and 4.5.1, both Rust endpoints, all three generators, and
  Debug/Release yielded 24 semantic cases with 192 comparisons against an
  independent rustc invocation using the recorded native compiler arguments.
  The report also checks prebuild output, repeat byte equality, generated
  inputs, the decoy executable, separate crate environments and no queries
  during the ordinary build.
- The six-crate fixture with a configured compiler launcher made 9 cfg
  queries and 21 compiler processes, including identity and baseline
  checks. One stage result was reused. The 128-crate fixture made 3 cfg
  queries and 7 processes with 127 cache hits. Giving two otherwise
  equivalent crates distinct declared overlays increased this to 5 cfg
  queries and 13 processes with 125 hits. The difference covers two
  overlay-specific identity checks and two separate cfg queries.
- The fixture's `-Ctarget-cpu=generic` trial removed `target_feature="fxsr"`
  on both endpoints. The valid fixture uses `x86-64` and adds SSE3. The
  subtraction guard also rejected panic abort and explicit removal of SSE2.
- The tab-valued cfg trial matched rustc's output but failed source navigation
  through that cfg on the 2025 rust-analyzer pin. The 2026 pin resolved it.
  The common subset now rejects that cfg alongside embedded quote, backslash
  and other control cases. Plain spaces, Unicode, numeric-looking strings and
  empty strings retain their meanings.
- The standalone LSP validation uses both pinned releases and matching
  stdlib sources. It uses the conventional source location for Debug and
  a separate source root override for Release. Build-generated Rust is
  published by an explicit fixture build after export. No export step
  builds it.
- The private probe works with a completed generation. Generation freshness,
  user-facing commands and publication remain M3 work. The compiler and
  analysis profiles assume the documented native stable contract, including
  a representable cfg set and explicitly declared source coverage.

## Results and exit criteria

The final focused unit suite passed 73/73 on each Rust endpoint. The v0.2
inventory passed 66/66 CTest results across CMake 3.25.0 and 4.5.1, stable
Rust 1.85.0, 1.99.1 and 1.100.0, and the required Qt/SQLite gate. The final
focused run also covers the private cfg string and source path refinements.
The independent legacy differential check matched compiler argv, archive
records, depfiles and seven error cases per endpoint. M1 passed 24/24
cases with 96 compile-group comparisons. The approved E1 matrix passed
36/36 before M2 and the complete rerun on the M2 implementation passed
36/36 again.

The actual M2 graph loaded in all eight LSP sessions across the two
standalone pins, the two Rust endpoints and both configurations. Completion,
cross-crate definition, hover and references resolved the Rust dependency.
Standard-library and no-std definitions resolved under the selected library
source root. The declared external module and the generated `OUT_DIR` module
resolved to their own files. Debug and Release selected different feature
and assertion branches, and built-in macro expansions observed the exact
per-crate maps and the explicit empty string. The declarative macro expanded
and an unsaved missing module produced a native rust-analyzer diagnostic.

The syscall traces recorded an optional Cargo metadata lookup that failed
with ENOENT. The servers loaded standard-library sources through their own
fallback. Across all sessions there were zero successful Cargo or rustup
executions and zero connect syscalls in the network namespaces.

| # | Exit criterion | Status and evidence |
|---|---|---|
| 1 | Exact validated compiler | **PASS**. The native rule capture matched recorded compiler calls. A PATH decoy was unused. Version and overlay toolchain changes were rejected. |
| 2 | Effective cfg in the approved subset | **PASS**. 192 comparisons matched the cfg queried from actual initial and final compiler arguments. Explicit Debug and Release overrides were verified. |
| 3 | Diagnose baseline subtraction | **PASS**. Panic strategy and target-feature removals rejected with target, config and the missing atom. |
| 4 | Diagnose incompatible cfg encodings | **PASS**. Quote, backslash, newline and tab cases rejected before JSON output. Supported string values were preserved. |
| 5 | Exact explicit env export | **PASS**. The E1 map survived into JSON and both servers expanded `env!` and `option_env!` from it. |
| 6 | Ambient disclosure boundary | **PASS**. The undeclared canary was absent from the graph and from a forced compiler-query failure whose stderr contained it. |
| 7 | Sysroot and source coverage | **PASS**. Actual sysroot, missing-source warning, validated override, normal Rust and no-std source navigation, configure-generated roots and declared generated/cross-directory modules. |
| 8 | Distinct crate inputs | **PASS**. Shared-root and duplicate-name targets retained distinct identities, flags and environments. The configuration-specific branches matched actual compiler flags. |
| 9 | Stable and deterministic queries | **PASS**. Prebuild export produced no project artifacts. Repeated semantic output was byte-identical and ordinary fixture builds recorded zero export queries. |
| 10 | Cache reuse and separation | **PASS**. 127 hits for 128 equivalent crates. Two explicit overlay differences caused two further cfg queries and distinct identity checks. |
| 11 | Real pinned LSP sessions | **PASS**. Eight sessions using the actual graph and the documented client profile on both pinned standalone releases. |
| 12 | Offline Cargo-free validation | **PASS**. No Cargo/rustup executable in the chroots, zero successful invocations and zero network connect calls. |
| 13 | Mandatory v0.2, M1 and E1 regressions | **PASS**. 66 CTest results, 24 M1 cases and all 36 revised E1 cases passed. |
| 14 | Private semantic scope | **PASS**. The probe consumes completed File API replies. M3 owns lifecycle and publication. |

M2 is ready for maintainer review as a working-tree change. E1 is recorded
separately in signed commit `1a0fd9b`.
