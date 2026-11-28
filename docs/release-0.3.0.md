# R++ v0.3.0 — experimental release candidate

R++ adds opt-in, native rust-analyzer project export for Rust crates built
through CMake. The exporter reads the evaluated build graph, uses the
configured rustc, and exports before compiling project targets.

- Enable `RPP_EXPORT_RUST_PROJECT` and build `rpp-rust-project`, or use
  `rpp rust-project --build-dir build`. The configure wrapper primes
  older CMake versions and exports after a successful generation.
- Use a separate `rust-project.json` for each Ninja Multi-Config
  configuration. Mixed projects can also export `compile_commands.json`
  for clangd.
- Rpp exports compiler-derived cfg, matching sysroot and source paths,
  editions and explicitly resolved Rust dependencies. Optional matching
  Rust library sources enable standard-library IDE features.
- Declare per-target, configuration-aware values with `RPP_RUSTC_ENV`.
  The selected rustc and its descendants inherit those values, and Rust
  replay uses the same recorded map. The exporter carries the declared
  values into the Rust project. Treat them as public build metadata.

The minimums remain CMake 3.25 and stable Rust 1.85 on Linux. Ninja,
Unix Makefiles and Ninja Multi-Config are supported. Rpp needs neither
Cargo nor rustup. IDE features use an optional compatible standalone
rust-analyzer with the documented client profile.

The supported rust-analyzer versions add their own compiler baseline,
so some configurations that remove cfg atoms cannot be exported
faithfully. Rpp diagnoses those cases while preserving ordinary native
builds. Procedural macros, preprocessing-aware editing, compiler
diagnostics on save, IDE run/debug integration and dynamic project
discovery remain outside v0.3.0.

[Build instructions](../README.md) · [Export guide](rust-project.md) ·
[Editor setup](editor-setup.md) · [Release validation](release-v0.3-procedure.md)

GPL-3.0-or-later. A local source candidate requires separate release approval.
