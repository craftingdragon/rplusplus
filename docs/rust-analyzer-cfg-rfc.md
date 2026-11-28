# Support authoritative per-crate cfg sets in `rust-project.json`

## Problem

External build systems can query `rustc --print cfg` with each crate's
effective compiler options. rust-analyzer currently adds a compiler baseline
to the cfg supplied in `rust-project.json`. Two crates targeting the same
triple can have different compiler cfg sets, so this union can activate
branches that rustc excludes.

## Reproduction

Use standalone rust-analyzer and Rust **1.85.0 or newer** for edition 2024.
The example uses native `x86_64-unknown-linux-gnu`, where the default panic
strategy is unwind. Put only these three files in a fresh directory.

`abort.rs`

```rust
#[cfg(panic = "abort")]
pub fn abort_branch() {}

#[cfg(panic = "unwind")]
pub fn unwind_branch() {}

pub fn probe() {
    abort_branch(); // should resolve
    unwind_branch(); // should be unresolved
}
```

`unwind.rs`

```rust
#[cfg(panic = "abort")]
pub fn abort_branch() {}

#[cfg(panic = "unwind")]
pub fn unwind_branch() {}

pub fn probe() {
    abort_branch(); // should be unresolved
    unwind_branch(); // should resolve
}
```

`rust-project.json` (only the panic cfg entries are shown)

```json
{
  "crates": [
    {
      "display_name": "abort_crate",
      "root_module": "abort.rs",
      "edition": "2024",
      "target": "x86_64-unknown-linux-gnu",
      "cfg": ["panic=\"abort\""],
      "deps": []
    },
    {
      "display_name": "unwind_crate",
      "root_module": "unwind.rs",
      "edition": "2024",
      "target": "x86_64-unknown-linux-gnu",
      "cfg": ["panic=\"unwind\""],
      "deps": []
    }
  ]
}
```

From that directory, set `RUSTC` to the actual native compiler executable
and run both queries. Each prints exactly one `panic` entry, matching its
`-Cpanic` setting.

```sh
export RUSTC=/absolute/path/to/toolchain/bin/rustc
export PATH="$(dirname "$RUSTC"):$PATH"
"$RUSTC" --version --verbose
"$RUSTC" --edition=2024 --crate-type=rlib --target=x86_64-unknown-linux-gnu -Cpanic=abort --print cfg abort.rs
"$RUSTC" --edition=2024 --crate-type=rlib --target=x86_64-unknown-linux-gnu -Cpanic=unwind --print cfg unwind.rs
```

Launch the LSP client from this environment so its standalone rust-analyzer
process inherits `RUSTC` and `PATH`. Open the fixture directory as the
workspace and use these client settings. A client that sends raw LSP
initialization options should use the equivalent nested keys under
`initializationOptions` without the `rust-analyzer.` prefix.

```json
{
  "rust-analyzer.linkedProjects": ["rust-project.json"],
  "rust-analyzer.cfg.setTest": false,
  "rust-analyzer.cargo.cfgs": [],
  "rust-analyzer.checkOnSave": false,
  "rust-analyzer.procMacro.enable": false
}
```

After loading, invoke go-to-definition on each call inside `probe` in both
files. The fixture requires only local definitions. The tested setup used
neither `sysroot` nor `sysroot_src` in the JSON and had no rust-src, Cargo,
rustup or network access.

| Case | Definitions resolved in `abort.rs` | Definitions resolved in `unwind.rs` |
| --- | --- | --- |
| Expected from the compiler cfg | `abort_branch` | `unwind_branch` |
| Observed with the JSON above | Both | `unwind_branch` |
| Observed with `cargo.cfgs: ["!panic=unwind"]` | `abort_branch` | Neither |
| Observed with `"!panic=\"unwind\""` appended to the abort crate's JSON `cfg` | Both | `unwind_branch` |
| Observed with each `cfg` replaced by all lines from its compiler query | Both | `unwind_branch` |

Restart the server between variants and restore the original files and
settings before trying the next one. To supply the full set, use one JSON
string per output line in the corresponding crate's `cfg` array.

All rows were observed for all four combinations of Rust 1.85.0
(`4d91de4e4`) and 1.100.0 (`0ef1bc386`) with standalone rust-analyzer
[2025-06-23 (`0.3.2509-standalone`)](https://github.com/rust-lang/rust-analyzer/releases/tag/2025-06-23)
and [2026-11-23 (`0.3.3130-standalone`)](https://github.com/rust-lang/rust-analyzer/releases/tag/2026-11-23).

## Related issues

- Adding `panic=abort` could leave both panic branches active. The fix added
  removal through the existing `cargo.cfgs` setting. That workspace-wide
  diff is useful when all crates need the same override. Removing unwind
  also removes it from crates that need it, as the reproduction shows.
  [#11794](https://github.com/rust-lang/rust-analyzer/issues/11794) ·
  [#5421](https://github.com/rust-lang/rust-analyzer/issues/5421) ·
  [#19243](https://github.com/rust-lang/rust-analyzer/pull/19243)
- The target triple supplies a baseline. Shared cfg groups add atoms to the
  supplied crate cfg. Each mechanism remains useful for legacy crates and
  neither can express a complete per-crate compiler set.
  [#4840](https://github.com/rust-lang/rust-analyzer/issues/4840) ·
  [#17815](https://github.com/rust-lang/rust-analyzer/issues/17815) ·
  [#17857](https://github.com/rust-lang/rust-analyzer/pull/17857)

## Proposed semantics

Allow a JSON crate to declare that its supplied compiler cfg is complete.
One possible spelling is an optional Boolean `cfg_is_complete`, defaulting
to false.

1. Form the supplied set from explicit per-crate `cfg` and expanded
   `cfg_groups`. With the field absent or false, keep the existing union
   with the queried target cfg. With it true, use just the supplied set as
   the compiler cfg for that crate. An empty supplied set is meaningful.
2. Keep intentional analysis cfg separate from the compiler set. Preserve
   workspace-member `rust_analyzer` and synthetic `test` for workspace
   members outside the sysroot when `cfg.setTest` is enabled. Disabling
   synthetic `test` leaves any supplied compiler `test` in place.
   Language semantics such as `cfg(true)` and the query helper's modelling
   support for the standard library are independent of replacement.
3. Apply overrides afterward using the existing order, global first and
   selective second where supplied. The usual client `cargo.cfgs` setting
   supplies a global diff, including `debug_assertions` and `miri` when
   left at its default. The internal selective map uses the canonical
   crate name and is empty in the tested LSP configuration path.
4. Keep target layout, toolchain selection and sysroot loading independent
   of the cfg mode. Crates sharing a target, name or root can independently
   select a cfg mode.

Both tested releases merge the target cfg and JSON cfg before adding
workspace-member atoms and applying overrides. JSON expands group
references into the supplied cfg before lowering.
[2026 group expansion](https://github.com/rust-lang/rust-analyzer/blob/2026-11-23/crates/project-model/src/project_json.rs#L142-L159) ·
[2025 lowering](https://github.com/rust-lang/rust-analyzer/blob/2025-06-23/crates/project-model/src/workspace.rs#L1042-L1073) ·
[2026 lowering](https://github.com/rust-lang/rust-analyzer/blob/2026-11-23/crates/project-model/src/workspace.rs#L1163-L1194) ·
[2026 query helper](https://github.com/rust-lang/rust-analyzer/blob/2026-11-23/crates/project-model/src/toolchain_info/rustc_cfg.rs#L13-L48) ·
[2026 client overrides](https://github.com/rust-lang/rust-analyzer/blob/2026-11-23/crates/rust-analyzer/src/config.rs#L2460-L2491)

Example using the proposed field, **abbreviated to show only panic cfg**.
A real complete set would contain all applicable entries from the compiler
queries.

```json
{
  "crates": [
    {
      "root_module": "abort.rs",
      "edition": "2024",
      "target": "x86_64-unknown-linux-gnu",
      "deps": [],
      "cfg": ["panic=\"abort\""],
      "cfg_is_complete": true
    },
    {
      "root_module": "unwind.rs",
      "edition": "2024",
      "target": "x86_64-unknown-linux-gnu",
      "deps": [],
      "cfg": ["panic=\"unwind\""],
      "cfg_is_complete": true
    }
  ]
}
```

### Design and compatibility

A subtraction syntax such as `["!panic=\"unwind\"", "panic=\"abort\""]` would
require the producer to know the baseline rust-analyzer introduces and
compute a difference. Replacement lets the producer supply its compiler
query result directly. This matters for panic strategy, target CPU, enabled
or disabled target features, optimization-dependent cfg such as
`debug_assertions`, and other compiler options affecting cfg.

This complements interactive overrides and is limited to compiler cfg
fidelity. Feedback on an equivalent per-crate representation, including
other field names, is welcome. Existing documents retain their behaviour.
The tested older readers ignore unknown crate fields, so producers would
need to know a consumer supports the chosen representation before relying
on it.

## Proposed regression tests

Extend the [project-model JSON fixture and crate graph snapshot tests](https://github.com/rust-lang/rust-analyzer/blob/2026-11-23/crates/project-model/src/tests.rs#L110-L213).
Inject a known compiler baseline in the graph test so it is independent of
the host and compiler. Use dependency edges or crate indices to assert
identity when roots or names are shared. The existing fixture helper starts
with no compiler cfg. A same-target fixture would also need to seed the
per-target lookup.

- Same-target crates retain their distinct panic strategies. Include a
  legacy crate in the same graph and compare absent and false fields.
- An opt-in crate omits a baseline target feature, retains multiple values
  of one key and includes atoms from expanded cfg groups.
- An empty opt-in set excludes compiler baseline atoms while preserving
  intentional analysis atoms. Check workspace-member and non-member
  behaviour and both synthetic test settings, including an explicit
  compiler `test` atom with injection disabled.
- Global and selective diffs still apply in order, including removal and
  addition of atoms. Keep a JSON-specific test alongside the existing
  Cargo override coverage.
- Target layout and sysroot dependencies are unchanged in paired runs with
  and without opt-in. Include a sysroot source gated on a modelling atom.
- Crate entries sharing a display name or a source root keep distinct cfg
  sets and dependency edges.
