# Editor setup for CMake Rust and C++

Install the optional language servers separately. Rpp validates its static Rust
project model against standalone rust-analyzer 2025-06-23
(`0.3.2509-standalone`) and 2026-11-23 (`0.3.3130-standalone`). Use matching
Rust library sources for standard-library navigation and completion. clangd
uses CMake's separate C++ compilation database. C++ navigation and Rust
navigation each stay in their own language server. [rust-analyzer non-Cargo projects](https://rust-analyzer.github.io/book/non_cargo_based_projects.html) · [clangd setup](https://clangd.llvm.org/installation)

Start with the [mixed sensor example](../examples/ide) and open
`examples/ide` as the workspace root. Configure with either example preset,
or use the wrapper for single-command preparation on CMake 3.25 and 3.26.

```sh
cd examples/ide
rpp rust-project --build-dir build/Debug --configure -- \
  cmake --preset ide-debug -DRplusplus_DIR=/path/to/prefix/share/rplusplus/cmake \
  -DRPP_RUSTC_EXECUTABLE=/absolute/path/to/rustc
cmake --build build/Debug
ctest --test-dir build/Debug --output-on-failure
```

Use `build/Debug/rust-project.json` as the linked Rust project and
`build/Debug` as the clangd compilation database directory. For Release,
configure `ide-release` in `build/Release` and change both editor settings.
For an actual Ninja Multi-Config tree, Rust manifests live directly under
the respective configuration directories. Point clangd at the directory
containing its CMake-generated `compile_commands.json`. Link one Rust
manifest at a time.

## KDE Kate

Enable **LSP Client** under **Settings → Configure Kate → Plugins** and
open **LSP Client → User Server Settings**. Merge the entries below into
your user settings and replace the absolute paths. Use Kate's project
workspace or open the example directory. The explicit server root keeps
the server in the example for a project without Cargo manifests. Kate's
`cpp` mode inherits the `c` configuration, so override clangd under `c`.
[KDE Kate LSP settings](https://github.com/KDE/kate/blob/master/addons/lspclient/settings.json)

```json
{
  "servers": {
    "rust": {
      "servers": {
        "rust-analyzer": {
          "root": "/path/to/examples/ide",
          "command": ["/path/to/standalone/rust-analyzer"],
          "initializationOptions": {
            "linkedProjects": ["/path/to/examples/ide/build/Debug/rust-project.json"],
            "cargo": { "cfgs": [] },
            "cfg": { "setTest": false },
            "checkOnSave": false,
            "procMacro": { "enable": false }
          }
        }
      }
    },
    "c": {
      "servers": {
        "clangd": {
          "root": "/path/to/examples/ide",
          "command": ["clangd", "--compile-commands-dir=/path/to/examples/ide/build/Debug"]
        }
      }
    }
  }
}
```

If Kate asks to authorize the configured server commands, inspect and
approve the two expected executables. After a CMake refresh, use the LSP
Client restart action if Kate has not reloaded the new graph.

## Neovim 0.11 or later

Open the example root first. Use native LSP configuration, with standalone
executables and the workspace root fixed before enabling the clients.
[Neovim LSP documentation](https://neovim.io/doc/user/lsp.html)

```lua
local root = "/path/to/examples/ide"
local build = root .. "/build/Debug"
local rust = {
  linkedProjects = { build .. "/rust-project.json" },
  cargo = { cfgs = {} },
  cfg = { setTest = false },
  checkOnSave = false,
  procMacro = { enable = false },
}
vim.lsp.config("rpp_rust", {
  cmd = { "/path/to/standalone/rust-analyzer" },
  filetypes = { "rust" },
  root_dir = root,
  init_options = rust,
  settings = { ["rust-analyzer"] = rust },
})
vim.lsp.config("rpp_cpp", {
  cmd = { "clangd", "--compile-commands-dir=" .. build },
  filetypes = { "c", "cpp" },
  root_dir = root,
})
vim.lsp.enable({ "rpp_rust", "rpp_cpp" })
```

After configuring both clients, use the built-in LSP health check to confirm
the attached clients. Restart the Rust client after switching manifests.

## VS Code and VSCodium

Open the example as a folder. Install the `rust-lang.rust-analyzer` and
`llvm-vs-code-extensions.vscode-clangd` extensions from the editor's registry,
or use locally provisioned compatible extensions. VS Code and VSCodium
use the same settings keys once those extensions are available. Select
existing server executables for an offline setup.
[rust-analyzer extension settings](https://github.com/rust-lang/rust-analyzer/blob/2026-11-23/editors/code/package.json) · [rust-analyzer on Open VSX](https://open-vsx.org/extension/rust-lang/rust-analyzer) · [clangd editor setup](https://clangd.llvm.org/installation)

```json
{
  "rust-analyzer.server.path": "/path/to/standalone/rust-analyzer",
  "rust-analyzer.linkedProjects": ["build/Debug/rust-project.json"],
  "rust-analyzer.cargo.cfgs": [],
  "rust-analyzer.cfg.setTest": false,
  "rust-analyzer.checkOnSave": false,
  "rust-analyzer.procMacro.enable": false,
  "clangd.path": "/usr/bin/clangd",
  "clangd.arguments": ["--compile-commands-dir=/path/to/examples/ide/build/Debug"]
}
```

Use the extension's restart or workspace reload action after changing the
linked manifest if the graph does not update. Avoid attaching another C++
language server to the same file while checking clangd.

## Generic LSP clients and refresh behaviour

Use the workspace URI for the source root, the nested
[rust-analyzer initialization profile](rust-project.md#editor-and-toolchain-settings),
and the absolute path of the selected manifest. Respond consistently to
`workspace/configuration` requests. Empty `cargo.cfgs` and disabled synthetic
test cfg prevent IDE defaults from adding cfg values beyond the approved
compiler baseline. Disabled check-on-save and proc-macro support keep the
client within the documented feature scope. Native rust-analyzer semantic
diagnostics still work.

After changing CMake dependencies, flags or declared environment, configure
and export again. The release tests sent a watched-file change notification
for an actual replaced manifest and checked the new graph on both pins.
A client must actually deliver that notification or provide its own reload
mechanism. Use `rust-analyzer/reloadWorkspace` or restart the client if the
loaded manifest has changed and the editor still shows its old state.
Switch the linked path, then reload or restart, when selecting a different
configuration.

## Desktop checklist

Record the exact candidate, editor, server versions, OS and display
backend. Run the example and use a disposable workspace copy.

1. Open `cpp/main.cpp` and `rust/stats.rs`. Confirm the expected clangd and
   standalone rust-analyzer processes start.
2. Complete `readings::expected_average` in C++ and
   `units::celsius_to_milli` in Rust. Navigate to `cpp/sensor.hpp` and
   `rust/units.rs` respectively.
3. Navigate from a Rust standard library name such as `Vec` to the
   installed matching sources. Preview renaming `celsius_to_milli` and
   verify locations in the original source files. Cancel the edit.
4. Add an unsaved missing Rust module and verify the Rust diagnostic;
   discard the change.
5. Reconfigure and export after changing a CMake Rust dependency. Verify
   the new graph after watched refresh or explicit reload.
6. Switch from Debug to Release. Verify `BUILD_CONFIGURATION` and the
   selected branch of `stats::mode`. Reload clangd against the selected
   compilation database as necessary.

Graphical editor checks are supplemental to the mandatory automated
language-server protocol gates. The separate Qt application desktop
signoff remains a mandatory release gate.
