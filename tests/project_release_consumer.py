#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the maintained example from an extracted and relocated release."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile
from urllib.parse import unquote

from generators import ROOT
from project_export import run
from project_lifecycle import prepare_matrix
from project_lsp import SERVERS, Session, absent_tools, locations, make_root, position, wait_for


def analyzers(clangd, workspace, build, env):
    app = workspace / 'cpp/main.cpp'
    header = workspace / 'cpp/sensor.hpp'
    body = app.read_text()
    # Initialize the generic stdio session with clangd's compilation database.
    with tempfile.TemporaryDirectory(prefix='rpp clangd ') as temporary:
        logfile = Path(temporary) / 'clangd.log'
        session = Session([clangd, f'--compile-commands-dir={build}', '--log=verbose'],
                          workspace, build / 'rust-project.json', env, logfile)
        session.options = {}
        success = False
        try:
            version = session.initialize()
            session.notify('textDocument/didOpen', {'textDocument': {
                'uri': app.as_uri(), 'languageId': 'cpp', 'version': 1, 'text': body}})
            at = position(app, body, 'const auto average', 'sensor_average')
            result = wait_for(lambda: locations(session.request('textDocument/definition', at)))
            assert any(uri == unquote(header.as_uri()) for uri, _ in result), result
            incomplete = body.replace('return average ==', 'return aver ==')
            session.notify('textDocument/didChange', {'textDocument': {'uri': app.as_uri(), 'version': 2},
                                                     'contentChanges': [{'text': incomplete}]})
            at = position(app, incomplete, 'return aver', 'aver', 4)
            completed = session.request('textDocument/completion', {**at, 'context': {'triggerKind': 1}})
            items = completed['items'] if isinstance(completed, dict) else completed
            assert any('average' in item['label'] for item in items), logfile.read_text()[-4000:]
            success = True
            return dict(version=version, completion=True, include_resolution=True, definition=True)
        finally:
            session.close(success)


def rust_analysis(work, template, rustc, workspace, build):
    root = work / 'language server root'
    tool = rustc.parent.parent
    make_root(root, template, (workspace, build, tool))
    assert absent_tools(root) and absent_tools(workspace) and absent_tools(tool)
    date = '2026-11-23'
    command = ['unshare', '-Urmn', 'sh', '-ec', '''
mount --bind /dev/null "$1/dev/null"
for path in "$2" "$3" "$4"; do mount --bind "$path" "$1$path"; done
exec chroot "$1" "$5"
''', 'sh', str(root), str(workspace), str(build), str(tool), f'/ra/{date}']
    clean = dict(PATH='/usr/bin:/bin', HOME='/home/test', RUSTC=str(rustc),
                 CARGO_HOME='/home/test/.cargo', LD_LIBRARY_PATH=f'{tool}/lib:/usr/lib')
    session = Session(command, workspace, build / 'rust-project.json', clean, work / 'rust-analyzer.log')
    success = False
    try:
        assert SERVERS[date] in session.initialize()
        stats = workspace / 'rust/stats.rs'
        body = stats.read_text()
        session.open(stats, body)
        at = position(stats, body, 'units::celsius_to_milli', 'celsius_to_milli')
        found = wait_for(lambda: locations(session.request('textDocument/definition', at)))
        assert any(uri == unquote((workspace / 'rust/units.rs').as_uri()) for uri, _ in found)
        success = True
        return dict(version=SERVERS[date], cross_crate_definition=True)
    finally:
        session.close(success)


def consumer(cmake, rustc, clangd, template):
    with tempfile.TemporaryDirectory(prefix='rpp v0.3 consumer ') as tmp:
        work = Path(tmp)
        _, prefix, _, forbidden, env, _, _ = prepare_matrix(work, cmake, rustc)
        exporter = prefix / 'bin/rpp'
        workspace, build = work / 'consumer', work / 'build'
        shutil.copytree(ROOT / 'examples/ide', workspace)
        command = [exporter, 'rust-project', '--build-dir', build]
        configure = [*command, '--configure', '--', cmake, '-S', workspace, '-G', 'Ninja',
                     f'-DRplusplus_DIR={prefix / "share/rplusplus/cmake"}',
                     f'-DRPP_RUSTC_EXECUTABLE={rustc}', '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON']
        run([*configure, '-DCMAKE_BUILD_TYPE=Debug'], env)
        assert not list(build.rglob('*.o')) and not list(build.rglob('*.rlib'))
        lookup = json.loads((build / 'compile_commands.json').read_text())
        assert any(command['file'] == str(workspace / 'cpp/main.cpp') for command in lookup)
        model = json.loads((build / 'rust-project.json').read_text())
        crate = next(krate for krate in model['crates'] if krate['display_name'] == 'stats')
        assert crate['env'] == {'BUILD_CONFIGURATION': 'Debug'} and 'sensor_debug' in crate['cfg']
        assert model['crates'][crate['deps'][0]['crate']]['display_name'] == 'units'
        assert all(str(workspace) in krate['root_module'] for krate in model['crates'])
        cpp = analyzers(clangd, workspace, build, env)
        run([cmake, '--build', build, '--parallel', '3'], env)
        assert run([build / 'sensor'], env).strip() == '21000 m°C'
        run([cmake.with_name('ctest'), '--test-dir', build, '--output-on-failure', '--no-tests=error'], env)
        run([*configure, '-DCMAKE_BUILD_TYPE=Release'], env)
        run(command, env)
        model = json.loads((build / 'rust-project.json').read_text())
        crate = next(krate for krate in model['crates'] if krate['display_name'] == 'stats')
        assert crate['env'] == {'BUILD_CONFIGURATION': 'Release'} and 'sensor_debug' not in crate['cfg']
        assert not forbidden.exists()
        assert not (work / 'isolated producer').exists() and not (work / 'bootstrap').exists()
        # Use the exact compiler path recorded by the manifest when starting the
        # server. The full traced protocol gate exercises the offline tool root.
        rust = rust_analysis(work, template, rustc, workspace, build)
        return dict(cmake=run([cmake, '--version']).splitlines()[0], rust=run([rustc, '-vV']),
                    installed_relocated=True, clangd=cpp, rust_analyzer=rust,
                    native_program=True, refresh=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('cmake', 'rustc', 'clangd', 'offline-tools', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        result = dict(status='passed', **consumer(args.cmake, args.rustc, args.clangd, args.offline_tools))
    except FileNotFoundError as error:
        result = dict(status='blocked', error=str(error))
    except Exception as error:
        result = dict(status='failed', error=repr(error))
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(result['status'], result.get('error', ''), flush=True)
    return int(result['status'] != 'passed')


if __name__ == '__main__':
    raise SystemExit(main())
