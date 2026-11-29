# R++

Rust, just better. R++ brings Rust to native CMake targets with upstream
`rustc`. Builds require neither Cargo nor rustup.

## What's new in v0.3.0

- Export `rust-project.json` for rust-analyzer before compiling project
  targets. Mixed projects can also export `compile_commands.json` for clangd.
- Use configuration-specific Rust crate graphs and compiler cfg values in the
  editor. Install matching Rust standard library sources for stdlib navigation.
- Set public build inputs with `RPP_RUSTC_ENV`. Rpp applies these values
  during compilation and replay and includes them in the Rust project export.

[Release notes](docs/release-0.3.0.md) · [Editor setup](docs/editor-setup.md) ·
[Compiler environments](docs/rustc-environment.md)

## Build and install

The validated platform is Linux with CMake 3.25 or later, stable Rust 1.85 or
later, and Ninja, Unix Makefiles, or Ninja Multi-Config. Mixed projects use a
native C++ compiler and archiver. Python is used by the regression suite.

```sh
rustc_path=/absolute/path/to/stable/rustc
prefix="$HOME/.local"

cmake -S . -B build -G Ninja -DBUILD_TESTING=OFF \
  -DRPP_RUSTC_EXECUTABLE="$rustc_path"
cmake --build build
cmake --install build --prefix "$prefix"
```

### Try a mixed C++/Rust project

The [sensor example](examples/ide) uses a C++ executable and local Rust
libraries with an explicit dependency chain. CMake writes the C++ compilation
database and the Rpp wrapper exports the Rust project. The wrapper also
handles first-run File API preparation on CMake 3.25 and 3.26.

```sh
"$prefix/bin/rpp" rust-project --build-dir build-ide --configure -- \
  cmake -S examples/ide -G Ninja -DCMAKE_BUILD_TYPE=Debug \
  -DRplusplus_DIR="$prefix/share/rplusplus/cmake" \
  -DRPP_RUSTC_EXECUTABLE="$rustc_path" \
  -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
cmake --build build-ide
ctest --test-dir build-ide --output-on-failure
```

Point clangd at `build-ide/compile_commands.json` and rust-analyzer at
`build-ide/rust-project.json`. After reconfiguring, run
`"$prefix/bin/rpp" rust-project --build-dir build-ide` to refresh.
For a regular CMake configure, enable `RPP_EXPORT_RUST_PROJECT` and build the
`rpp-rust-project` target. On CMake 3.25 and 3.26, run the first opt-in
configure twice if you did not use the wrapper. The Rust export is off by
default. With Ninja Multi-Config, select a manifest such as
`build-ide/Debug/rust-project.json`.
[Export workflows and limitations](docs/rust-project.md)

## Why CMake uses `Rpp`

R++ is the project name. **`Rpp` is the public CMake language identifier.**

```cmake
find_package(Rplusplus CONFIG REQUIRED)
project(MyApp LANGUAGES CXX Rpp)
```

CMake embeds language identifiers in generated Ninja rule names. Literal
`R++` produces names such as `R++_COMPILER__...`, which Ninja rejects
because `+` is invalid in a rule identifier. `Rpp` works with unmodified
CMake and Ninja. [Compatibility investigation](docs/cmake-compatibility.md)

## More examples

- [Native targets and linking](docs/driver.md) covers local `rlib`
  dependencies, `staticlib` C++ boundaries, and Rust or C++ entry points.
  [Multicrate example](examples/multicrate)
- [Rust-aware preprocessing](docs/preprocessing.md) covers standalone files,
  declared crate trees, and native CMake targets with `RPP_PREPROCESS ON`.
- The [Qt Notes example](examples/qt-notes) uses system Qt 6 Widgets and
  SQLite. [Qt Notes instructions](docs/preprocessing.md#qt-notes-example-v02-m7)

[Release validation procedure](docs/release-v0.3-procedure.md)

## License

GPL-3.0-or-later. See [LICENSE](LICENSE). Unicode identifier property data
retains the notices in [LICENSES](LICENSES).
