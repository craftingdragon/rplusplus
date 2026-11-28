# Target-scoped Rust compiler environment (E1)

The [E1 validation report](rustc-environment-e1.md) records the approved
process boundary and the compatibility tests.

## CMake property

Declare public compiler inputs on each Rust target.

```cmake
set_target_properties(my_crate PROPERTIES
    RPP_RUSTC_ENV "BUILD_VERSION=1.2.3;BUILD_PROFILE=production;BUILD_CONFIGURATION=$<CONFIG>"
)
```

```rust
const VERSION: &str = env!("BUILD_VERSION");
const PROFILE: &str = env!("BUILD_PROFILE");
const CONFIGURATION: Option<&str> = option_env!("BUILD_CONFIGURATION");
```

The property is a CMake list evaluated in the target's context for each
configuration. It applies to that target's Rust compilation, including the
compilation of a preprocessing snapshot and the final Rust replay. Other
targets have separate environments, even when configurations or crate roots
are shared. A Rust dependency uses its own property. The property has no
transitive inheritance or project-wide default.

Each nonempty list entry is `KEY=value`. Rpp splits at the first equals sign.
`KEY=` supplies an empty value. ASCII keys match `[A-Za-z_][A-Za-z0-9_]*` and
are case-sensitive on Linux. Rpp rejects invalid keys and duplicates, including
duplicates with the same value. UTF-8 values preserve spaces, leading and
trailing whitespace, and further equals signs. NUL bytes are invalid.

Use CMake's list encoding for values with semicolons. In this bracket argument,
a literal semicolon is spelled `\;`, so the compiler receives `left;right=🦀`.
Unescaped semicolons delimit entries outside balanced square brackets. A
conditional generator expression can omit an entry by evaluating to an empty
list element. Reconfigure after property or generator expression changes.

```cmake
set_property(TARGET my_crate PROPERTY RPP_RUSTC_ENV
    [=[LABEL=left\;right=🦀;BUILD_CONFIGURATION=$<CONFIG>;$<$<CONFIG:Debug>:VERBOSE_BUILD=1>]=])
```

Rpp overlays the declared values on the child rustc process environment.
Declared values take precedence over ambient values of the same key. A missing
key still comes from the ambient process environment, which can differ between
initial and final compilation. Rpp applies no process-wide environment mutation.
Toolchain probing and CMake's selection of the compiler use the normal ambient
environment. Rpp's direct native linker and archiver invocations use that
environment as well. This property configures the compiler process itself.
The same values can influence compiler behavior and subprocesses it launches,
including native linkers. Use it for trusted public build configuration,
including values consumed by `env!` and `option_env!`.

The property is for public build inputs. Explicit values are written to the
build tree and embedded in Rpp replay records. They can also occur in command
lines, CMake metadata, File API replies, compiler outputs or future
`rust-project.json` files. Rpp records only declared environment entries.
Rust source that explicitly reads an ambient value can embed that value in
compiler outputs. Undeclared ambient values remain outside E1's reproducibility
guarantee.

## Driver and build integration

The private repeatable option `--rpp-env=KEY=value` accepts one entry per
argument. It works inside Rpp's existing one-level, NUL-delimited response
files. For direct invocations use the selected compiler's absolute path when
setting process variables such as `PATH`.

CMake uses `--rpp-env-file=PATH` to supply the evaluated UTF-8 list. The file
starts with `rpp-rustc-env-v1` and a newline, followed by the evaluated CMake
list. This avoids a second round of splitting and quoting by the generator.
Relative paths are evaluated from the compile working directory. Both options
use the same duplicate and value validation, with up to 1,024 entries and
1 MiB of decoded assignments. The options are consumed by Rpp and omitted
from rustc arguments. The private File API probe uses the same parser.

The generated input is owned by one target and configuration. CMake rewrites
it only when its evaluated list bytes change. Reordering a list may therefore
rebuild its target even when the sorted replay map is equal. A
single-configuration build also has a concrete source `OBJECT_DEPENDS` on the file. The driver records it in
published compiler dependencies, which Ninja Multi-Config tracks separately
for each configuration. If the CMake-generated file is missing, reconfigure to
recreate it. Make's compiler depfile co-output and preprocessing snapshot
ownership rules still apply.

Rpp removes rustc's `# env-dep:` records from the generated GCC-format depfile.
CMake's Make dependency reader rejects those records. The generated environment
input supplies the actual file-level dependency. Ninja can consume and remove
the compiler depfile as usual.

## Replay archive compatibility

The `rpp-args/` member uses UTF-8 fields separated by NUL, with no trailing
delimiter. With no declared entries, Rpp writes `rpp-record-v1` for an ordinary
crate and `rpp-record-v2` for a snapshot. Both legacy formats remain readable.
Neither stores an environment overlay.

When declared entries are present, the `rpp-record-v3` payload contains these
fields in order.

| Field | Content |
|---|---|
| Version | `rpp-record-v3` |
| Crate kind | `bin`, `rlib` or `staticlib` |
| Entry language | `Rpp` or `CXX` |
| Input variant | `ordinary` or `snapshot` |
| Snapshot tuple | Present only for `snapshot`. Absolute directory, manifest SHA-256 and absolute original source directory, in v2 order. |
| Environment count | Decimal number of environment entries, from 1 to 1,024. |
| Environment entries | `KEY=value` fields sorted by key on write. Empty values retain their equals sign. |
| Compiler argument count | Positive decimal number of remaining fields. |
| Compiler arguments | Ordered replay arguments, with the validated environment carried separately. |

The v3 payload is limited to 16 MiB. Missing fields, mismatched counts, invalid
UTF-8, invalid or duplicate entries and an invalid snapshot identity fail
before launching replay. Rpp continues verifying the snapshot contents and
keeps native runtime metadata in its existing archive member and format.

A v0.2 driver rejects a v3 compile record if asked to replay it. Use matching
driver and CMake modules and rebuild intermediate Rust objects when downgrading.
The final C++-facing archive keeps the existing native runtime format.
