# E1 validation report

**E1 gate: PASS under the approved process-boundary contract.** Signed
commit `d2f6027` closes M1. E1 has a separate review boundary.

## Implementation boundaries

| Files | Responsibility |
|---|---|
| `cmake/RppTargets.cmake` | Evaluate `RPP_RUSTC_ENV` once for each target and configuration and provide the resulting input to the native Rust object rule. |
| `src/compile_args.rs`, `src/project_export/arguments.rs` | Parse and validate private environment options and files in the shared compile model. The private M1 reader uses the same working-directory rules. |
| `src/compile_record.rs`, `src/main.rs` | Serialize and read archive v3, preserve v1/v2, and apply the explicit map to the initial and replay rustc processes. |
| `src/snapshot_compile/{mod,depfile}.rs` | Preserve snapshot verification and diagnostics while using the configured rustc command and publishing GCC-format file dependencies. |
| `CMakeLists.txt`, `tests/rustc_environment.py` | Keep Cargo-free bootstrap dependencies current and exercise E1 independently on relocated installations. |
| [Property and record specification](rustc-environment.md) | Document property scope, list encoding, private arguments, disclosure and downgrade compatibility. |

## Observations

CMake 3.25.0 passes an `OBJECT_DEPENDS` path containing `$<CONFIG>` to Ninja
literally. Single-configuration builds therefore have a concrete
`OBJECT_DEPENDS` for the generated environment file. The driver records the
actual input in GCC-format dep-info for all generators. Ninja Multi-Config
tracks the right input for each Rust object's dependency log. An environment
edit in Debug left a previously built Release unchanged.

During Make validation, the tool regenerated its consolidated dependencies
after a reconfiguration and discarded rules that still contained rustc's
`# env-dep:` records. CMake's `-E cmake_transform_depfile` on 3.25.0 and
4.5.1 also failed to produce a transformed file for the original depfile.
Removing just those records let the same depfile populate
`compiler_depend.make`. Rustc's environment records are compiler metadata.
Rpp's declared environment dependency is the generated input file. The
ordinary and snapshot GCC-format publications carry file rules and omit
those records. The paired output fix for deleted Unix Makefiles compiler
depfiles remains in place.

### Process-boundary validation and historical isolation result

A Rust entry-point executable asks rustc to drive the C++ linker.
The C++ compiler and archiver invocations issued directly by CMake or Rpp
observed their original ambient values. The C++ linker process started by
rustc inherited the explicit Rust values. This also happens outside Rpp.
The following fixture only needs a real stable rustc and a native C++ driver.

```sh
scratch=$(mktemp -d)
cat > "$scratch/main.rs" <<'RS'
fn main() { println!("{}", env!("E1_PROBE")); }
RS
cat > "$scratch/c++" <<'SH'
#!/bin/sh
printf '%s\n' "${E1_PROBE-unset}" > "$E1_LINK_LOG"
exec /usr/bin/c++ "$@"
SH
chmod +x "$scratch/c++"
E1_PROBE=declared E1_LINK_LOG="$scratch/link.log" \
    "$rustc" --edition=2024 "$scratch/main.rs" "-Clinker=$scratch/c++" -o "$scratch/app"
cat "$scratch/link.log"
"$scratch/app"
```

On both Rust 1.85.0 and 1.100.0, the linker log and executable printed
`declared`. The stable `-Clinker` flag selects a program. No documented
stable flag independently sets that program's environment, and
`--print=link-args` executes the link with an unstable debug output format.
See the [rustc linker option](https://doc.rust-lang.org/rustc/codegen-options/#linker)
and [link arguments print option](https://doc.rust-lang.org/rustc/command-line-arguments/print-options.html#link-args).

The original strict isolation gate failed in 36/36 build cases. The maintainer
explicitly approved normal descendant-process inheritance. The revised test
checks the full captured environment for each compiler, direct native tool,
and rustc-launched linker. The same-invocation control compiles a Rust
static library with an overlay and then invokes the C++ linker using the
ambient value from the same Rpp process. Together with the use of
`Command::envs`, this checks the process boundary without mutating Rpp's
environment. The two targets with a shared root and the local dependency
also verify isolation between crates.

## Commands

The host was Linux x86-64 with Ninja 1.13.2, GNU Make 4.4.1,
GCC/G++ 16.2.1 and Python 3.14.10 for tests. The toolpaths below refer to
installed executables. No build or test requires Cargo or rustup invocations.

```bash
cmake_min="$HOME/Downloads/cmake-3.25.0-linux-x86_64/bin/cmake"
cmake_current=/usr/bin/cmake
rust_min="$HOME/.rustup/toolchains/1.85.0-x86_64-unknown-linux-gnu/bin/rustc"
rust_previous="$HOME/.rustup/toolchains/1.99.1-x86_64-unknown-linux-gnu/bin/rustc"
rust_current="$HOME/.rustup/toolchains/1.100.0-x86_64-unknown-linux-gnu/bin/rustc"
matrix=(--cmake "$cmake_min" --cmake "$cmake_current" --rustc "$rust_min" --rustc "$rust_current")
export PYTHONDONTWRITEBYTECODE=1

for compiler in "$rust_min" "$rust_current"; do
    "$compiler" --edition=2024 --test -Dwarnings src/main.rs -o /tmp/rpp-e1-unit
    /tmp/rpp-e1-unit
done
python3 tests/rustc_environment.py "${matrix[@]}" --rustc "$rust_previous" --jobs 6 \
    --output /tmp/rpp-e1-matrix.json
python3 tests/project_export.py "${matrix[@]}" --jobs 4 --output /tmp/rpp-e1-m1.json
CTEST_PARALLEL_LEVEL=2 python3 tests/compatibility_matrix.py "${matrix[@]}" \
    --rustc "$rust_previous" --require-qt --exact-release-tests --jobs 6 \
    --output /tmp/rpp-e1-regressions.json
```

The revised E1 matrix passed 36/36 cases with the positive process-boundary
assertions enabled. It additionally checks both kinds of published depfiles
through their Make files or Ninja dependency log. The previous 66/66 v0.2
CTest results are reused because the E1 production files are byte-identical.

## Exit criteria

| # | Criterion | Status and observed evidence |
|---|---|---|
| 1 | Reach the Rust compilation stages | PASS. The tracer saw the expected values in the initial rlib, final binary and final static library rustc processes. Programs read those values through `env!` and `option_env!`. |
| 2 | Replay with changed ambient values | PASS. The fixture used distinct ambient overrides for the compile and link processes. Explicit values, including empty strings, stayed identical across phases. |
| 3 | Ordinary and preprocessed compilation | PASS. Both compiled and replayed with the declared map. Ordinary and snapshot static libraries were consumed by C++. |
| 4 | Invalidate correct outputs | PASS. A changed value and entry addition/removal recompiled the intended Rust target and linked it again. A Debug-only change induced zero Release tool calls in Ninja Multi-Config. Make recovered after deletion of a compiler depfile and picked up the subsequent asset edit. Snapshot environment edits rebuilt only the Rust object and link. Deleting the snapshot source map recovered preprocessing and replay in all 18 Debug cases. |
| 5 | No-op and equivalent reconfigure | PASS. All 36 build cases recorded zero Rpp, rustc, C++ and archiver invocations on ordinary no-ops, including after equivalent configuration and clean recovery. |
| 6 | Read and write v1 and v2 | PASS. Both legacy formats replayed using the receiving process environment. Direct comparisons to the v0.2.0 driver matched ordinary/snapshot compiler commands, archive payloads, depfiles and the status and diagnostics of seven invalid invocations per Rust endpoint. |
| 7 | Deterministic v3 | PASS. Reordering repeated arguments produced identical archive record bytes. Invalid UTF-8, count mismatches, duplicate keys, invalid names, truncation and unknown versions were rejected. The released driver rejected a valid v3 record when asked to replay it. |
| 8 | Separate crates and configurations | PASS. Two targets sharing the same root observed separate values, a local rlib kept its own values, and distinct Debug/Release programs observed their own configurations. |
| 9 | Serialize only declared keys | PASS. The undeclared ambient canary was absent from replay payloads and private File API probe output. |
| 10 | Existing regression and M1 suites | PASS. The complete v0.2 inventory passed 66/66 CTest results on the E1 implementation, including Qt/SQLite. The M1 suite passed 24/24 cases with 96 actual compile-group comparisons. |
| 11 | Keep production dependencies unchanged | PASS. E1 uses Rust's standard library and existing native tools. Both tool sentinels recorded zero calls in the two installed matrices. |
| 12 | Shared representation usable by M2 | PASS. The private probe read declared env files via the same parser as the driver. The validated map is available through `CompileArgs::environment.values()`. |
| §5 | Approved process boundary | PASS. Direct native tools saw ambient values. rustc-launched linkers saw the declared overlay. The same-process and unrelated-crate controls passed. |

The E1 and M1 integration matrices used CMake 3.25.0 and 4.5.1 on Ninja,
Unix Makefiles and Ninja Multi-Config with Debug and Release. M1 covered
Rust 1.85.0 and 1.100.0. The E1 and v0.2 CTest runs also covered stable
Rust 1.99.1, with six CMake/Rust pairs and 36 E1 runtime cases in total.
Every case passed the revised native tool and rustc descendant assertions.
The driver unit suite passed 68/68 tests on each Rust endpoint.

The supplemental path audit passed 42 supported cases and confirmed 18
documented stock-generator limitations. The archive audit passed 10 checks
including GNU and LLVM archives. The historical preprocessing graph ran on
both Rust endpoints with CMake 3.25.0 and 4.5.0 and passed all four pairs,
including 168 explicit-output deletion recoveries and the negative controls.
A direct link with a v3 member larger than 16 MiB failed before replay.

E1 closure authorizes M2 to consume the same declared map alongside the
evaluated compiler flags, under the approved rust-analyzer compatibility
contract.
