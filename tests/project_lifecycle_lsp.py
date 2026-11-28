#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise installed project export and reload in both offline standalone servers."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile
import traceback

from project_export import prepare, run
from project_lsp import RUST, SERVERS, Session, absent_tools, make_root, position, validate, wait_for
from project_semantics import APP, fixture
from project_editor_checks import expand_tag, release_fixture, release_checks, reload_checks


def project_session(cmake, template, base, version, multi, output, release=False, single_config="Debug"):
    tool = template / 'tools' / version
    rustc = tool / 'bin/rustc'
    assert absent_tools(tool)
    _, prefix, _, forbidden, env = prepare(base, cmake, rustc)
    source = base / 'source Ω'
    fixture(source)
    app_text = release_fixture(source) if release else APP
    # Exercise an in-workspace build under the broad root of a real crate.
    build = source / 'app' / 'build tree'
    build.mkdir()
    (build / 'semantic options.rsp').write_bytes(b'--cfg\0response_cfg\0')
    (source / 'CMakeLists.txt').open('a').write('''
if(M3_RELOADED)
  get_property(declared TARGET app PROPERTY RPP_RUSTC_ENV)
  string(REPLACE "BUILD_TAG=$<CONFIG>" "BUILD_TAG=reloaded-$<CONFIG>" declared "${declared}")
  set_property(TARGET app PROPERTY RPP_RUSTC_ENV "${declared}")
endif()
''')
    library = tool / 'lib/rustlib/src/rust/library'
    separate = base / 'separate sources/library'
    separate.parent.mkdir()
    separate.symlink_to(library)
    config_args = (['-G', 'Ninja Multi-Config', '-DCMAKE_CONFIGURATION_TYPES=Debug;Release',
                    f'-DRPP_RUST_ANALYZER_SYSROOT_SRC={separate}'] if multi
                   else ['-G', 'Ninja', f'-DCMAKE_BUILD_TYPE={single_config}'])
    standalone = [prefix / 'bin/rpp', 'rust-project', '--build-dir', build]
    wrapper = [*standalone, '--configure', '--', cmake, '-S', source, *config_args,
               f'-DMODULES={prefix / "share/rplusplus/cmake"}',
               f'-DCMAKE_Rpp_COMPILER={prefix / "bin/rpp"}', f'-DRPP_RUSTC_EXECUTABLE={rustc}']
    run(wrapper, env)
    assert not list(build.rglob('*.rlib')) and not (build / 'generated Ω/module.rs').exists()
    run([cmake, '--build', build, '--target', 'make_module'], env)
    root = base / 'offline root'
    make_root(root, template, (source, build, tool, separate))
    assert absent_tools(root) and absent_tools(source)
    expected_library = separate if multi else library
    result = []
    for config in (('Debug', 'Release') if multi else (single_config,)):
        manifest = build / config / 'rust-project.json' if multi else build / 'rust-project.json'
        for tag, pinned in SERVERS.items():
            case = dict(server=pinned, rust=version, config=config, multi=multi)
            key = f'{tag}-{version}-{"multi" if multi else "single"}-{config}'
            log, trace = output / f'{key}.log', output / f'{key}.strace'
            command = ['strace', '-f', '--seccomp-bpf', '-qq', '-e', 'trace=execve,execveat,connect',
                       '-s', '300', '-o', str(trace), 'unshare', '-Urmn', 'sh', '-ec', '''
mount --bind /dev/null "$1/dev/null"
for path in "$2" "$3" "$4"; do mount --bind "$path" "$1$path"; done
cat /proc/net/dev >&2
exec chroot "$1" "$5"
''', 'sh', str(root), str(source), str(tool), str(separate), f'/ra/{tag}']
            clean = {'PATH': '/usr/bin:/bin', 'HOME': '/home/test', 'CARGO_HOME': '/home/test/.cargo',
                     'RUSTC': str(rustc), 'LANG': 'C.UTF-8',
                     'LD_LIBRARY_PATH': f'{tool}/lib:/usr/lib',
                     'RA_LOG': 'rust_analyzer::reload=debug,project_model=debug'}
            run([*wrapper, '-DM3_RELOADED=OFF', '-DM4_CHANGED=OFF'] if release
                else [*wrapper, '-DM3_RELOADED=OFF'], env)
            run([cmake, '--build', build, '--target', 'rpp-rust-project'], env)
            graph = json.loads(manifest.read_text())
            assert graph['sysroot_src'] == str(expected_library)
            app = next(krate for krate in graph['crates'] if krate['display_name'] == 'app')
            exclusions = app['source']['exclude_dirs']
            assert str(build / 'CMakeFiles') in exclusions
            assert str(build) not in exclusions and str(build / 'generated Ω') not in exclusions
            (output / f'{key}.json').write_bytes(manifest.read_bytes())
            session = Session(command, source, manifest, clean, log)
            try:
                assert pinned in session.initialize()
                case.update(validate(session, source, config, expected_library, app_text))
                if release:
                    case.update(release_checks(session, source, app_text))
                    case.update(reload_checks(session, source, config, manifest, wrapper, env, app_text))
                else:
                    run([*wrapper, '-DM3_RELOADED=ON'], env)
                    session.request('rust-analyzer/reloadWorkspace', None)
                    wait_for(lambda: expand_tag(session, source, app_text, f'reloaded-{config}'))
                case.update(status='passed', reload=True)
            except Exception as error:
                case.update(status='failed', error=repr(error), traceback=traceback.format_exc())
            finally:
                try:
                    session.close(case.get('status') == 'passed')
                except Exception as error:
                    case.update(status='failed', error=repr(error), traceback=traceback.format_exc())
            if trace.is_file():
                calls = trace.read_text().splitlines()
                executions = [line for line in calls if 'execve' in line and line.endswith('= 0')]
                case['cargo_probe_enoent'] = any('cargo"' in line and 'ENOENT' in line for line in calls)
                case['successful_cargo_or_rustup_execs'] = sum(
                    '/cargo"' in line or '/rustup"' in line for line in executions)
                case['connect_syscalls'] = sum('connect(' in line for line in calls)
                if case['successful_cargo_or_rustup_execs'] or case['connect_syscalls']:
                    case.update(status='failed', error='unexpected execution or network call')
            else:
                case.update(status='failed', error='missing syscall trace')
            print(key, case['status'], case.get('error', ''), flush=True)
            result.append(case)
    assert not forbidden.exists()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cmake', type=Path, required=True)
    parser.add_argument('--offline-tools', type=Path, required=True)
    parser.add_argument('--output-directory', type=Path, required=True)
    parser.add_argument('--release', action='store_true', help='require extended semantic and refresh checks')
    args = parser.parse_args()
    template = args.offline_tools.absolute()
    output = args.output_directory.absolute()
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'results.json'
    required = [args.cmake, *(template / 'ra' / tag for tag in SERVERS)]
    for rust in RUST:
        required.extend(template / 'tools' / rust / path for path in (
            'bin/rustc', 'lib/rustlib/src/rust/library/core/src/lib.rs'))
    missing = [str(path) for path in required if not path.is_file()]
    missing += [tool for tool in ('unshare', 'mount', 'chroot', 'strace') if not shutil.which(tool)]
    if missing:
        report.write_text(json.dumps({'status': 'blocked', 'missing': missing}))
        return 1
    results = []
    for version in RUST:
        layouts = ((False, "Debug"), (False, "Release"), (True, "Debug")) if args.release else ((False, "Debug"), (True, "Debug"))
        for multi, single in layouts:
            try:
                with tempfile.TemporaryDirectory(prefix='rpp M3 lsp ') as tmp:
                    results.extend(project_session(args.cmake, template, Path(tmp), version, multi, output, args.release, single))
            except Exception as error:
                results.append(dict(rust=version, multi=multi, config=single, status='failed',
                                    error=repr(error), traceback=traceback.format_exc()))
            report.write_text(json.dumps(results, indent=2) + '\n')
    return int(any(case['status'] != 'passed' for case in results))


if __name__ == '__main__':
    raise SystemExit(main())
