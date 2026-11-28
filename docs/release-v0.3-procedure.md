# Experimental v0.3.0 release procedure

The signed source candidate, extracted-source validation and publication
steps remain separate. This procedure adds to the historical
[v0.2.0 gates](release-procedure.md); those reports and CTest inventory
remain unchanged. No command here tags, pushes or publishes.

## Validate an extracted candidate

1. Use a clean checkout of the signed candidate and run
   `python3 tests/source_bundle.py --output /absolute/path/to/candidate`.
   Generate it independently a second time and compare archive and
   checksum bytes. Keep local notes and test output outside the checkout.
2. Extract the archive into an unrelated directory. Run the following
   from its source root. The gate verifies all extracted file bytes
   and executable bits against the archive and checks the archive's
   Git revision. It records identities and file hashes for the frozen
   tools and the matching standard-library source inventories.
3. Run on a Linux host supporting syscall tracing, user and network
   namespaces, bind mounts and chroot. Prepare the offline binary and
   library layout described in the [M2 validation instructions](rust-project-m2-validation.md)
   before running the gate. The two standalone rust-analyzer releases
   are tested with the matching Rust endpoints. The middle Rust release
   remains mandatory for native compatibility and lifecycle gates.

```sh
python3 tests/release_gate.py \
  --minimum-cmake /tools/cmake-3.25.0/bin/cmake \
  --current-cmake /tools/cmake-4.5.1/bin/cmake \
  --minimum-rustc /tools/rust-1.85.0/bin/rustc \
  --previous-rustc /tools/rust-1.99.1/bin/rustc \
  --current-rustc /tools/rust-1.100.0/bin/rustc \
  --offline-tools /tools/rpp-offline \
  --clangd /usr/bin/clangd \
  --source-manifest /absolute/path/to/candidate/manifest.json \
  --output /absolute/path/to/evidence/release-gate.json --jobs 3
```

The mandatory automated gate retains all 11 CTest checks per native
toolchain pair, including Qt/SQLite, and runs archive/runtime and path
audits, preprocessing deletion recovery, M1/E1/M2/M3, production
negative cases, relocated mixed consumers, and standalone semantic
validation. It reports missing tools or sandbox capabilities as
BLOCKED. Failed or incomplete assertions prevent a pass.

## Benchmarks, UI and manual approval

Measure export from the same extracted candidate with
`tests/project_export_benchmark.py` and preinstalled current CMake and
Rust. Use a host permitting tracing. Run the historical Cargo
comparison separately and sequentially, with explicit toolchains,
as described in the v0.2 procedure. Cargo is a comparator for that
benchmark. Benchmark timings record performance, with no elapsed
time threshold for release.

The candidate-specific Qt desktop signoff remains required. Follow
the prior procedure for both count modes, Unicode create/edit/restart,
durable deletion, resizing and the database failure. Record the
candidate revision and archive digest, binary digest, tester, and
desktop/backend information. An offscreen CTest result cannot provide
desktop signoff. The [editor desktop checklist](editor-setup.md#desktop-checklist)
adds supplemental coverage for Kate and other editor clients.

Keep all source and validation evidence, including test failures that
were fixed, outside the public source archive. Final candidate
approval also requires verifying its signed commit, independent archive
reproduction, and approved signing identity. The artifact signature and
tagging procedure remains the prior manual procedure with the name
`v0.3.0`. Approval and publication are separate.

## Optional Arch package

The generated PKGBUILD accepts a preprovided source archive and checks
its digest. Use preinstalled dependencies and a specific rustc via
`RPP_RUSTC_EXECUTABLE` if needed. Run makepkg without dependency-install
or download options. Validate the package with namcap. The recipe retains
the unversioned `rust` provider dependency so Arch's rustup package can
satisfy it. When using a rustup-managed installation, select an already
installed real compiler by absolute path for an offline build. The Rpp
runtime does not use Python. The package tests do.

Arch's `rust` package provides Cargo in the same package. Arch's rustup
package also advertises virtual rust, Cargo, rust-src and rust-analyzer
providers. The virtual provider alone does not establish that a standalone
server or matching sources are available. The repository versions of
`rust-analyzer` and `rust-src` are separate packages; rust-analyzer
depends on rust-src and rust-src depends on rust. Follow the Rpp tested
server pins for release validation. The `clang` package supplies clangd.
These are optional IDE additions.
[Arch rust](https://archlinux.org/packages/extra/x86_64/rust/) · [Arch rustup](https://archlinux.org/packages/extra/x86_64/rustup/) · [Arch rust-analyzer](https://archlinux.org/packages/extra/x86_64/rust-analyzer/) · [Arch rust-src](https://archlinux.org/packages/extra/x86_64/rust-src/)
