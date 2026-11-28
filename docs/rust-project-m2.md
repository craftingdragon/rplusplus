# Native rust-analyzer integration — M2 semantics

M2 adds a semantic mode to the private probe. It uses the existing M1 crate
indices, extern aliases, source identities and exclusions. The installed
driver and native build rules have no exporter entry point. This milestone
does not schedule export during configuration or normal builds.

## Compiler identity and queries

`CMakeRppInformation.cmake` records the compiler path bound to the native
object and link rules in the internal `RPP_RULE_RUSTC` cache entry. This is
the evaluated path used in the rule, which can differ from the user-facing
cache variable when CMake uses a normal variable override. The private probe
reads that entry and `RPP_TOOLCHAIN_HASH` through `cache-v2` from the same File
API index as `codemodel-v2`. It requires an absolute executable and verifies
the unchanged Rpp fingerprint, SHA-256 of the `-vV` output followed by
`\nsysroot: ` and the sysroot reported by that compiler. It reports the actual
version, commit identity, host triple and path in private probe diagnostics.
A mismatch requires configuring a fresh build with the intended compiler.
No exporter lookup uses `PATH` to choose rustc. [CMake File API v1](https://cmake.org/cmake/help/v3.25/manual/cmake-file-api.7.html)

Each semantic query is a direct process invocation, using the native
compilation working directory and E1's validated explicit map. The probe
checks the toolchain fingerprint in every distinct directory and overlay
context. This catches a launcher that selects another toolchain in response
to an environment value. Compiler stderr is retained by the subprocess
capture and omitted from exporter failures because arbitrary wrappers can
print ambient credentials. Compiler responses and flags still need to come
from a trusted installation. Arbitrary wrappers that interpret source or
output arguments to rewrite compilation semantics are outside the verified
native rule model.

```text
<selected-rustc> --print cfg --edition=<edition> --crate-type=rlib <classified flags>
<selected-rustc> --print cfg --edition=<edition> --crate-type=<replay kind> <classified flags>
<selected-rustc> --print cfg -O --target <host>
```

Every crate starts as an rlib. Its final kind is the one chosen by the shared
driver replay policy. Standalone Rust executables replay as `bin`, C++ entry
points and static library boundaries replay as `staticlib`, and `rlib` targets
reuse the initial archive. The probe compares the two structured cfg sets
when replay compiles Rust. A difference rejects the export with target,
configuration and an example differing atom. Queries take no source,
dependency artifact or output destination and open stdin as null.

The per-export cache scopes all queries to the validated compiler and host.
Within that scope, edition, kind, ordered semantic flags, working directory
and the explicit E1 map identify equivalent queries. The private probe
reports the number of cfg queries, all compiler process invocations and
cache hits. A separate context caches the identity check. Nothing is cached
persistently.

### Flag classification

The M1 argument model and E1 parser still define the effective compile
arguments. One rustc option reader consumes operand boundaries for both
extern resolution and cfg classification. Split, combined and supported
compound short flags retain their effective order. Existing Rpp response
files are expanded through the shared reader.

| Treatment | Options |
|---|---|
| Preserve for the query | `--cfg`, `-O`, `-g`, short and long lint controls, `--force-warn`, `--cap-lints` |
| Preserve codegen settings | `opt-level`, `debug-assertions`, `panic`, `target-cpu`, `target-feature`, `overflow-checks`, `relocation-model`, `code-model`, `debuginfo` |
| Omit after classifying | Explicit externs, typed library search and native libraries, `--check-cfg`, presentation/verbosity, path remapping and output directories |
| Omit classified codegen settings | Metadata and output names, linker selection and arguments, link self-contained and dead-code settings, dynamic preference, codegen units, LTO, bitcode, incremental directories, stripping, split debuginfo, rpath, red zone, frame pointers, unwind tables and symbol mangling |
| Reject | Unclassified flags, codegen settings outside the allowlist, test harness or alternate compilation modes, implicit Rust crate search, nested responses, and native-rule target or sysroot overrides |

The exporter verifies cfg fidelity for the declared compilation. Build-only
settings such as an invalid linker or output directory still receive their
ordinary diagnostics during the build.

### rust-analyzer compatibility

The two pinned servers query the native default with
`rustc --print cfg -O --target <host>` and union those compiler atoms with
the project cfg. M2 requires the baseline compiler set to be a subset of the
effective set. It compares flags and key/value atoms separately. Multiple
legitimate values of a key, such as target features and crate features, stay
distinct. An actual missing baseline atom rejects the export. For example,
`-Cpanic=abort` removes `panic="unwind"`, and `-Ctarget-feature=-sse2` can remove
the default SSE2 atom. The Rust target itself remains valid. This check
covers the compiler baseline. The servers retain intentional analysis atoms
such as `rust_analyzer` and their standard-library modeling flags.
[2025 source](https://github.com/rust-lang/rust-analyzer/blob/2025-06-23/crates/project-model/src/toolchain_info/rustc_cfg.rs) · [2026 source](https://github.com/rust-lang/rust-analyzer/blob/2026-11-23/crates/project-model/src/toolchain_info/rustc_cfg.rs)

Use this client profile for the verified compiler cfg behavior.

```json
{
  "cargo": {"cfgs": []},
  "cfg": {"setTest": false},
  "checkOnSave": false,
  "procMacro": {"enable": false}
}
```

Rust string spelling and JSON encoding are separate. The exporter first
checks explicit Rust literals for decoded characters outside the common
subset, then queries rustc with the original literal. rustc prints decoded
values without escaping them. In particular, embedded line breaks could
look like additional atoms. The output parser retains numeric-looking
strings, empty strings, Unicode and spaces. It rejects embedded double
quotes, backslashes and control characters. A supplemental LSP trial
confirmed that a literal tab could not be treated as a faithful plain
string by the 2025 pin. The release subset diagnoses it before generating
JSON. For accepted data, the renderer produces rust-analyzer cfg strings
and applies the ordinary JSON escape layer once. No legacy alternative
spelling or experimental field is emitted.

## Environment, sysroot and sources

`env` contains the exact E1 declared map when nonempty. Values are public
build metadata. Undeclared ambient variables are outside the guarantee.
Changing the environment can influence the selected compiler process and
its descendants. The overlay is applied to an absolute compiler path and
identity checks detect a different underlying toolchain. The schema has no
project rustc-executable field. Both pinned servers prefer
`<sysroot>/bin/rustc` when present, so the probe verifies its identity and
baseline if it differs from the configured executable. When this bin is
missing, start the server with the reported absolute `RUSTC` and a Cargo
home free of an alternative rustc proxy.
[2025 schema](https://github.com/rust-lang/rust-analyzer/blob/2025-06-23/crates/project-model/src/project_json.rs) · [2026 schema](https://github.com/rust-lang/rust-analyzer/blob/2026-11-23/crates/project-model/src/project_json.rs)

`sysroot` comes from the bound compiler. The private `--sysroot-src PATH`
input implements the planned `RPP_RUST_ANALYZER_SYSROOT_SRC` override. It
requires an absolute library directory with `core`, `alloc` and `std` sources.
Choose sources matching the selected compiler. Without an override the
probe tries `<sysroot>/lib/rustlib/src/rust/library`. Missing conventional
sources produce a warning and permit export with reduced standard-library
navigation. M3 owns the production override wiring.

Source coverage defaults to the crate root's directory. A declared
out-of-directory Rust source adds its containing directory. An explicitly
declared, nonempty `OUT_DIR` must be absolute and adds source coverage if
outside the default. Its environment string is preserved. An empty
`OUT_DIR` value supplies an empty string and adds no directory. These rules
support configure-generated roots already accepted by the native build and
declared or OUT_DIR-based modules that are generated later. The probe
creates no source files. Explicitly declare a cross-directory Rust source
in CMake or through an absolute `OUT_DIR` when it is outside normal root
coverage. Arbitrary compile-time computed source discovery and missing
crate roots remain outside the native M1 model. Preprocessed crates and
their dependent closure retain the M1 exclusion policy.

## Example graph

This is an excerpt with compiler cfg atoms omitted for readability. The
emitted graph has the complete representable cfg set on each crate.

```json
{
  "sysroot": "/tools/rust",
  "sysroot_src": "/tools/rust/lib/rustlib/src/rust/library",
  "crates": [
    {
      "display_name": "app",
      "root_module": "/work/src/app/main.rs",
      "edition": "2024",
      "is_workspace_member": true,
      "deps": [{"crate": 1, "name": "dependency"}],
      "target": "x86_64-unknown-linux-gnu",
      "cfg": ["feature=\"debug branch\"", "panic=\"unwind\""],
      "env": {"BUILD_TAG": "Debug", "EMPTY": "", "OUT_DIR": "/work/build/generated"},
      "source": {
        "include_dirs": ["/work/build/generated", "/work/src/app", "/work/src/shared"],
        "exclude_dirs": []
      }
    },
    {
      "display_name": "dependency",
      "root_module": "/work/src/dep.rs",
      "edition": "2021",
      "is_workspace_member": true,
      "deps": [],
      "target": "x86_64-unknown-linux-gnu",
      "cfg": ["panic=\"unwind\""],
      "env": {"BUILD_TAG": "dependency value"}
    }
  ]
}
```
