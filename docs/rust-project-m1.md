# Native rust-analyzer integration — M1 graph

M1 implements the structural crate graph. The installed driver, CMake language
modules and normal build workflow still have no project export command. The
private test probe compiles directly with rustc. It reads a completed CMake
File API reply and writes the graph and normalized inputs to stdout.

## Compilation metadata

`src/compile_args.rs` extracts exactly the driver options previously parsed in
`main.rs`. The driver and graph reader use the same one-level, NUL-delimited
response-file expansion. The compile and link staging, archive records,
snapshot validation and error presentation retain their existing behavior.

The reader selects one configuration from a File API v2 codemodel. It reads
the Rpp compile groups and their source indices, then decodes the evaluated
compile option fragments without running a shell. Ninja and Ninja Multi-Config
use the top-level binary directory as the compilation working directory. Unix
Makefiles uses the target binary directory. Relative response files and
`--extern` paths are interpreted from that directory. The decoder handles
CMake's escaped literal dollars before shell quoting and rejects expansion
syntax it cannot reproduce. Native-only targets and CMake compile definitions
do not become Rust metadata.

The graph keys crates by the CMake target identity. It resolves each direct
`--extern` name to the configured rlib artifact slot, keeping artifact basename,
Rust crate name and import alias separate. An artifact's contents and existence
are unnecessary. Target source directory, name and identity define the order.
Aliases to the same artifact share an index. Distinct targets retain distinct
indices even when they compile the same root with the same Rust crate name.
Search paths and raw target link relationships supply no direct Rust edges.
Export rejects untyped `-L`, `-Lall` and `-Lcrate` paths because rustc can
resolve otherwise undeclared direct crates through them. Use explicit
`--extern` bindings and typed search paths such as `-Lnative` or `-Ldependency`.

The structural JSON contains the crate name, root, edition, workspace
membership and direct dependency indices. The probe also reports the evaluated
options and the forwarded compiler sequence, preserving order. It emits no
experimental rust-analyzer fields.

## Deliberate limits

- Supply a completed reply for the selected configuration. M3 owns query
  preparation, the explicit post-generation export target and configure
  wrapper, publication and stale-generation checks.
- Preprocessed crates and crates with an extern that has no source-owning
  local Rpp artifact are excluded. The exclusion also removes Rust consumers
  along direct edges. Reports retain the reason or immediate excluded
  dependency. Export fails if every Rust crate is excluded. Invalid or
  ambiguous roots, artifact owners, bindings or cycles fail explicitly.
- Editable response files need `OBJECT_DEPENDS` on the crate root. The verifier
  rereads them on each invocation. Nested rustc response expansion, unresolved
  shell expressions and unclassified compiler options are diagnosed.
- The private graph is structural. M2 must validate compiler cfg and sysroot
  fidelity before it can publish IDE metadata. The v0.3 contract excludes
  unsupported per-crate cfg subtraction and cfg spellings incompatible with the
  pinned servers. Environment propagation belongs to E1. Preprocessing-aware
  original-source editing, procedural macros, cross-compilation, compiler
  diagnostics on save and IDE run/debug integration are outside this milestone.

## Reproduction

From the repository, pass absolute paths to the installed stable compiler
and CMake executables. The integration harness boots and relocates the
installed tools for each pair. It generates fixtures in temporary directories
and records the Rpp and rustc argv and working directories. The test uses
CMake's File API with the compile database disabled and gives Cargo and rustup
failing sentinels.

```sh
python3 tests/project_export.py \
  --cmake /path/to/cmake-3.25.0/bin/cmake \
  --cmake /path/to/cmake-4.5.1/bin/cmake \
  --rustc /path/to/rust-1.85.0/bin/rustc \
  --rustc /path/to/rust-1.100.0/bin/rustc \
  --jobs 3 --output /tmp/rpp-project-export.json
```

The fixture covers both configurations on Ninja, Unix Makefiles and Ninja
Multi-Config. It compares the structural graph and the normalized input to
actual compiler commands, checks graph creation before artifacts exist, and
checks byte stability across repeat reads and compilation. It verifies a
zero-command no-op and compares the edited response file's arguments with the
next compiler invocation. Unit cases are part of the existing `driver-unit`
gate. The exact v0.2 CTest inventory is unchanged.
