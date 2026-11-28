#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate installed Rpp project export, publication and recovery on Linux."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import traceback

from project_export import CONFIGS, GENERATORS, clear, prepare, records
from generators import ROOT

PROJECT = '''cmake_minimum_required(VERSION 3.25)
if(FAIL_EARLY)
  message(FATAL_ERROR "requested early failure")
endif()
find_package(Rplusplus CONFIG REQUIRED)
set(RPP_RUSTC_EXECUTABLE "${TEST_RUSTC}")
project(ProjectLifecycle LANGUAGES CXX Rpp)
if(FAIL_GENERATE)
  file(GENERATE OUTPUT "${CMAKE_BINARY_DIR}/invalid" CONTENT "$<UNKNOWN_RPP_TEST_EXPRESSION>")
endif()
if(TARGET_COLLISION)
  add_custom_target(rpp-rust-project)
endif()
if(NO_CRATES)
  return()
endif()
add_executable(app app.rs native.cc)
target_compile_options(app PRIVATE
    "$<$<COMPILE_LANGUAGE:Rpp>:--cfg=revision_${REVISION}>"
    "$<$<AND:$<COMPILE_LANGUAGE:Rpp>,$<BOOL:${BAD_CFG}>>:-Cpanic=abort>")
set_target_properties(app PROPERTIES RPP_RUSTC_ENV "TAG=${REVISION}-$<CONFIG>;EMPTY=")
if(HAS_DEP)
  add_subdirectory(dep)
  target_link_libraries(app PRIVATE dependency)
endif()
'''

RECORDER = '''#!/usr/bin/python3
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
role = Path(sys.argv[0]).name
Path(os.environ['RPP_EXPORT_EVENTS'], f'{os.getpid()}.json').write_text(
    json.dumps(dict(role=role, argv=args)))
if role == 'trace-rustc':
    pause = os.getenv('LIFECYCLE_PAUSE')
    if pause and args[:2] == ['--print', 'cfg']:
        ready = Path(pause)
        ready.touch()
        while not ready.with_suffix('.resume').is_file():
            time.sleep(.02)
    if os.getenv('LIFECYCLE_CHANGED_COMPILER') and args == ['-vV']:
        import subprocess
        identity = subprocess.check_output([os.environ['RPP_EXPORT_REAL_RUSTC'], '-vV'], text=True)
        print(identity.replace('commit-hash:', 'unrecognized-commit-hash:'))
        sys.exit(0)
tool = os.environ['RPP_EXPORT_REAL_RUSTC'] if role == 'trace-rustc' else sys.argv[0] + '.real'
os.execv(tool, [tool, *args])
'''

# Linux process interruption with no Rpp test flags. Stop the real publisher
# immediately after its first successful manifest rename, then kill it.
PRELOAD = '''
#define _GNU_SOURCE
#include <dlfcn.h>
#include <signal.h>
#include <string.h>
#include <stdlib.h>
#include <unistd.h>

int rename(const char *src, const char *dst) {
    int (*real_rename)(const char *, const char *) = dlsym(RTLD_NEXT, "rename");
    int result = real_rename(src, dst);
    if (result == 0 && strstr(dst, "/rust-project.json") && getenv("RPP_TEST_INTERRUPT")) {
        raise(SIGSTOP);
    }
    return result;
}
'''


def invoke(args, env, *, cwd=None, error=None):
    result = subprocess.run(list(map(str, args)), env=env, cwd=cwd, capture_output=True,
                            text=True, timeout=180)
    if error is None:
        assert result.returncode == 0, (result.args, result.stdout, result.stderr)
    else:
        assert result.returncode != 0 and error in (result.stdout + result.stderr), (
            result.args, error, result.returncode, result.stdout, result.stderr)
    return result


def observed(paths):
    return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}


def make_fixture(source):
    (source / 'dep').mkdir(parents=True)
    (source / 'CMakeLists.txt').write_text(PROJECT)
    (source / 'app.rs').write_text('fn main() { println!("{}", env!("TAG")); }\n')
    (source / 'native.cc').write_text('int unused() { return 0; }\n')
    (source / 'dep/lib.rs').write_text('pub fn answer() -> u32 { 42 }\n')
    (source / 'dep/CMakeLists.txt').write_text(
        'add_library(dependency STATIC lib.rs)\n'
        'set_target_properties(dependency PROPERTIES RPP_CRATE_TYPE rlib OUTPUT_NAME real_dep)\n'
    )


def wait_until(predicate):
    deadline = time.monotonic() + 25
    while not predicate():
        assert time.monotonic() < deadline, 'timed out waiting for child'
        time.sleep(.02)


def map_manifest(build, generator, configs):
    return [build / config / 'rust-project.json' if generator == 'Ninja Multi-Config'
            else build / 'rust-project.json' for config in configs]


def prepare_matrix(base, cmake, rustc):
    producer = base / 'isolated producer'
    producer.mkdir()
    for src in ('cmake', 'docs', 'src', 'LICENSES', 'README.md', 'LICENSE', 'CMakeLists.txt'):
        path = ROOT / src
        if path.is_dir():
            shutil.copytree(path, producer / src)
        else:
            shutil.copy2(path, producer)
    probe, prefix, rpp_recorder, forbidden, env = prepare(base, cmake, rustc, producer=producer)
    shutil.rmtree(producer)
    shutil.rmtree(base / 'bootstrap')
    tools = base / 'capture'
    for name, real in [('trace-rustc', None), ('trace-cxx', '/usr/bin/c++'),
                       ('trace-ar', '/usr/bin/ar')]:
        tool = tools / name
        tool.write_text(RECORDER)
        tool.chmod(0o755)
        if real:
            tool.with_suffix('.real').symlink_to(real)
    events_dir = base / 'events'
    events_dir.mkdir()
    env.update(RPP_EXPORT_EVENTS=str(events_dir), RPP_EXPORT_RECORD_RUSTC=str(tools / 'trace-rustc'),
               M3_AMBIENT_CANARY='m3-not-declared-Ω-private')
    return probe, prefix, rpp_recorder, forbidden, env, events_dir, tools


def suite(cmake, rustc):
    with tempfile.TemporaryDirectory(prefix='rpp M3 Ω ') as tmp:
        base = Path(tmp)
        probe, prefix, driver, forbidden, env, events, tools = prepare_matrix(base, cmake, rustc)
        installed = prefix / 'bin/rpp'
        modules = prefix / 'share/rplusplus/cmake'
        version = invoke([cmake, '--version'], env).stdout.split()[2]
        invoke([installed, 'rust-project', '--help'], env)
        invoke([installed, 'rust-project'], env, error='invalid rust-project arguments')
        invoke([installed, 'rust-project', '--build-dir', base / 'missing'], env,
               error='cannot open CMake build directory')
        good = ['-DREVISION=first', '-DHAS_DEP=ON']
        settings = [f'-DRplusplus_DIR={modules}', f'-DCMAKE_Rpp_COMPILER={driver}',
                    f'-DTEST_RUSTC={tools / "trace-rustc"}',
                    f'-DCMAKE_CXX_COMPILER={tools / "trace-cxx"}', f'-DCMAKE_AR={tools / "trace-ar"}',
                    '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON']
        rust_version = invoke([rustc, '--version'], env).stdout.strip()
        results = []
        for gen in GENERATORS:
            multi = gen == 'Ninja Multi-Config'
            for config in (('Debug',) if multi else CONFIGS):
                source = base / f'{gen} {config} source'
                make_fixture(source)
                build = source / 'current build Ω'
                sibling = source / 'other tree'
                sibling.mkdir()
                (sibling / 'private.rs').write_text('fn independent() {}')
                export = [installed, 'rust-project', '--build-dir', build]
                opts = ([f'-DCMAKE_CONFIGURATION_TYPES={";".join((*CONFIGS, "Research"))}']
                        if multi else [f'-DCMAKE_BUILD_TYPE={config}'])
                args = ['-S', source, '-G', gen, *settings, *opts, *good]
                configure = [cmake, *args, '-B', build]
                wrapper = [*export, '--configure', '--', cmake, *args]
                configs = (*CONFIGS, 'Research') if multi else (config,)
                manifests = map_manifest(build, gen, configs)
                cmake_export = [cmake, '--build', build, '--target', 'rpp-rust-project',
                                '--config', config]
                # Disabled until opt-in. Configure and query state are distinct.
                invoke(configure, env)
                assert not (build / 'CMakeFiles/rpp-project-attempt').exists()
                assert not (build / '.cmake/api/v1/query/client-rpp').exists()
                invoke(export, env, error='no Rpp export generation')
                invoke(cmake_export, env, error='rpp-rust-project')
                # Another File API client can select a different object.
                other_query = build / '.cmake/api/v1/query/client-other/cmakeFiles-v1'
                other_query.parent.mkdir(parents=True, exist_ok=True)
                other_query.touch()
                invoke([*configure, '-DRPP_EXPORT_RUST_PROJECT=ON'], env)
                if version == '3.25.0':
                    invoke(cmake_export, env, error='configure')
                    assert not any(path.exists() for path in manifests)
                    invoke(configure, env)
                    assert (build / '.cmake/api/v1/query/client-rpp/codemodel-v2').is_file()
                else:
                    assert not (build / '.cmake/api/v1/query/client-rpp').exists()

                clear(events)
                invoke(cmake_export, env)
                export_events = records(events)
                assert [item['argv'][0] for item in export_events if item['role'] == 'record-rpp'] == ['rust-project']
                rust_queries = [item['argv'] for item in export_events if item['role'] == 'trace-rustc']
                assert rust_queries and all(q == ['-vV'] or q[:1] == ['--print'] for q in rust_queries)
                assert not any(item['role'] in ('trace-cxx', 'trace-ar') for item in export_events)
                assert not list(build.rglob('*.rlib')) and not list(build.rglob('*.o'))
                assert (build / 'compile_commands.json').is_file()
                for path, name in zip(manifests, configs):
                    document = json.loads(path.read_text())
                    private = json.loads(invoke([probe, build, name, '--semantic'], env).stdout)
                    assert document == private['graph']
                    app = next(krate for krate in document['crates'] if krate['display_name'] == 'app')
                    assert app['env'] == {'EMPTY': '', 'TAG': f'first-{name}'}
                    assert app['deps'][0]['name'] == 'dependency'
                    assert 'revision_first' in app['cfg']
                    assert app['source'] == {'include_dirs': [str(source)], 'exclude_dirs': [str(build)]}
                    assert env['M3_AMBIENT_CANARY'] not in path.read_text()

                baseline = observed(manifests)
                invoke([installed, 'rust-project', '--build-dir', build.relative_to(source)], env, cwd=source)
                invoke(wrapper, env)
                assert observed(manifests) == baseline
                assert other_query.is_file()
                for name in (('-B', 'unexpected'), ('-Bunexpected',),
                             ('-D', 'RPP_EXPORT_RUST_PROJECT:BOOL=OFF')):
                    invoke([*wrapper, *name], env, error='wrapper owns')
                assert observed(manifests) == baseline

                # Generation and compiler failures preserve the prior manifests.
                expect = 'generation changed' if version == '3.25.0' else 'generation failed'
                invoke([*configure, '-DFAIL_GENERATE=ON'], env, error='UNKNOWN_RPP_TEST_EXPRESSION')
                invoke(export, env, error=expect)
                assert observed(manifests) == baseline
                invoke([*configure, '-DFAIL_GENERATE=OFF'], env)
                if config == 'Debug':
                    invoke([*configure, '-DFAIL_EARLY=ON'], env, error='requested early failure')
                    if version == '3.25.0':
                        # The old generator leaves only the previous success.
                        invoke(export, env)
                    else:
                        invoke(export, env, error='generation failed')
                    assert observed(manifests) == baseline
                    invoke([*configure, '-DFAIL_EARLY=OFF'], env)
                invoke([*wrapper, '-DFAIL_EARLY=ON'], env, error='kept previous')
                invoke(export, env, error='generation')
                assert observed(manifests) == baseline
                invoke([*configure, '-DFAIL_EARLY=OFF'], env)
                invoke(export, dict(env, LIFECYCLE_CHANGED_COMPILER='1'), error='rustc')
                attempt = build / 'CMakeFiles/rpp-project-attempt'
                original = attempt.read_bytes()
                attempt.write_text('0' * 32 + '\n')
                invoke(export, env, error='generation changed')
                attempt.write_bytes(original)
                if config == 'Debug':
                    reply = build / '.cmake/api/v1/reply'
                    model = json.loads(next(reply.glob('codemodel-v2-*.json')).read_text())
                    target = next(t for t in model['configurations'][0]['targets']
                                  if t['name'] == 'rpp-rust-project')
                    utility = reply / target['jsonFile']
                    original_utility = utility.read_bytes()
                    utility.write_bytes(original_utility.replace(b'/rpp-project-' + original.strip(),
                                                                  b'/rpp-project-' + b'0' * 32))
                    try:
                        invoke(export, env, error='generation identity does not match')
                    finally:
                        utility.write_bytes(original_utility)
                    index = next(reply.glob('index-*.json'))
                    saved = index.with_suffix('.held')
                    index.rename(saved)
                    try:
                        invoke(export, env, error='no File API reply index')
                    finally:
                        saved.rename(index)
                invoke([*wrapper, '-DREVISION=second', '-DBAD_CFG=ON'], env, error='baseline atom')
                assert observed(manifests) == baseline
                # Correct semantic change, with a dependency removal and no build.
                invoke([*configure, '-DREVISION=second', '-DHAS_DEP=OFF', '-DBAD_CFG=OFF'], env)
                conflict = manifests[-1]
                saved = conflict.read_bytes()
                conflict.write_text('user edit')
                untouched = observed(manifests)
                invoke(export, env, error='unowned or modified manifest')
                assert observed(manifests) == untouched
                conflict.write_bytes(saved)
                invoke(export, env)
                for path, name in zip(manifests, configs):
                    app, = json.loads(path.read_text())['crates']
                    assert app['env']['TAG'] == f'second-{name}' and not app['deps']
                    assert 'revision_second' in app['cfg']
                if multi:
                    check_interruption(base, configure, export, manifests, env)
                    # A modified obsolete file blocks all changes until moved aside.
                    old = manifests[-1]
                    old_contents = old.read_bytes()
                    old.write_text('modified obsolete')
                    reduced = [*configure, '-DCMAKE_CONFIGURATION_TYPES=Debug;Release', '-DREVISION=fourth']
                    invoke(reduced, env)
                    invoke(export, env, error='unowned or modified manifest')
                    assert old.read_text() == 'modified obsolete'
                    old.write_bytes(old_contents)
                    invoke(export, env)
                    assert not old.exists()
                    manifests = manifests[:-1]

                snapshot = observed(manifests)
                invoke([*configure, '-DRPP_EXPORT_RUST_PROJECT=OFF'], env)
                invoke(export, env, error='disabled')
                invoke(cmake_export, env, error='rpp-rust-project')
                assert observed(manifests) == snapshot
                reduced_opts = ['-DCMAKE_CONFIGURATION_TYPES=Debug;Release'] if multi else []
                invoke([*configure, *reduced_opts, '-DRPP_EXPORT_RUST_PROJECT=ON'], env)
                invoke(export, env)
                check_build(cmake, build, tuple(CONFIGS) if multi else (config,), env, events)

                # The exporter refuses an unowned destination even if its bytes match.
                own_path = build / '.rpp-rust-project/ownership'
                keep = own_path.with_suffix('.saved')
                own_path.rename(keep)
                try:
                    invoke(export, env, error='unowned or modified manifest')
                finally:
                    keep.rename(own_path)
                deleted = manifests[0]
                contents = deleted.read_bytes()
                deleted.unlink()
                external = base / 'unowned-external.json'
                external.write_text('outside build')
                deleted.symlink_to(external)
                invoke(export, env, error='no symlink')
                assert external.read_text() == 'outside build'
                deleted.unlink()
                invoke(export, env)
                assert deleted.read_bytes() == contents
                if multi:
                    child = deleted.parent
                    renamed = child.with_name('saved config')
                    child.rename(renamed)
                    child.symlink_to(renamed, target_is_directory=True)
                    try:
                        invoke(export, env, error='no symlink')
                    finally:
                        child.unlink()
                        renamed.rename(child)

                # Real compiler query pauses while an independent raw configure
                # completes. The old snapshot must never be published.
                if config == 'Debug':
                    check_concurrency(base, [*configure, *reduced_opts], export, manifests, env)

                results.extend(dict(generator=gen, configuration=name, status='passed',
                                    prebuild_compiler_queries=len(rust_queries))
                               for name in configs)
        check_special_workflows(base, cmake, installed, settings, env)
        assert not forbidden.exists(), forbidden.read_text()
        return dict(cmake=version, rustc=rust_version, status='passed', cases=results,
                    special=['presets', 'empty build type', 'no Rust crate', 'no Rpp',
                             'try_compile', 'nested local FetchContent', 'target conflict'])


def check_build(cmake, build, configs, env, events):
    for config in configs:
        command = [cmake, '--build', build, '--config', config, '--parallel', '3']
        clear(events)
        invoke(command, env)
        built = records(events)
        rpp = [item['argv'][0] for item in built if item['role'] == 'record-rpp']
        assert 'compile' in rpp and 'link' in rpp and 'rust-project' not in rpp, built
        assert any(item['role'] == 'trace-cxx' for item in built)
        assert not any(item['argv'][:2] == ['--print', 'cfg'] for item in built)
        clear(events)
        invoke(command, env)
        assert records(events) == []


def check_interruption(base, configure, export, manifests, env):
    invoke([*configure, '-DREVISION=third', '-DHAS_DEP=OFF'], env)
    src = base / 'interrupt.c'
    src.write_text(PRELOAD)
    before = observed(manifests)
    # The dynamic loader splits LD_PRELOAD on spaces even in an absolute path.
    with tempfile.TemporaryDirectory(prefix='rpp-m3-interrupt-') as directory:
        lib = Path(directory) / 'interrupt.so'
        invoke(['/usr/bin/cc', '-shared', '-fPIC', src, '-o', lib, '-ldl'], env)
        process = subprocess.Popen(list(map(str, export)), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, env=dict(env, LD_PRELOAD=str(lib),
                                                                  RPP_TEST_INTERRUPT='1'))
        def stopped():
            assert process.poll() is None, process.communicate()
            return '\nState:\tT' in Path(f'/proc/{process.pid}/status').read_text()

        try:
            wait_until(stopped)
            now = observed(manifests)
            assert sum(now[path] != before[path] for path in manifests) == 1
            for path in manifests:
                assert json.loads(path.read_text())['crates']
            invoke(export, env, error='another Rpp configure/export is active')
        finally:
            process.kill()
            process.communicate(timeout=15)
    assert process.returncode == -signal.SIGKILL
    recovered = invoke(export, env)
    assert 'recovering an interrupted' in recovered.stderr
    for path in manifests:
        assert 'revision_third' in json.loads(path.read_text())['crates'][0]['cfg']
    assert not list((manifests[0].parent.parent / '.rpp-rust-project').glob('stage-*'))


def check_concurrency(base, configure, export, manifests, env):
    pause = base / 'query-paused'
    pause.unlink(missing_ok=True)
    pause.with_suffix('.resume').unlink(missing_ok=True)
    old = observed(manifests)
    process = subprocess.Popen(list(map(str, export)), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env=dict(env, LIFECYCLE_PAUSE=str(pause)))
    try:
        wait_until(pause.is_file)
        invoke(export, env, error='another Rpp configure/export is active')
        invoke([*configure, '-DREVISION=concurrent'], env)
    finally:
        pause.with_suffix('.resume').touch()
        _, stderr = process.communicate(timeout=20)
    assert process.returncode != 0 and 'generation changed' in stderr, stderr
    assert observed(manifests) == old
    invoke(export, env)
    assert 'revision_concurrent' in manifests[0].read_text()


def check_special_workflows(base, cmake, rpp, settings, env):
    source = base / 'preset source'
    make_fixture(source)
    (source / 'CMakePresets.json').write_text(json.dumps({
        'version': 3,
        'configurePresets': [{'name': 'test', 'generator': 'Ninja',
                              'binaryDir': '${sourceDir}/preset ignored',
                              'cacheVariables': {'RPP_EXPORT_RUST_PROJECT': False}}]}))
    build = base / 'preset output'
    wrapper = [rpp, 'rust-project', '--build-dir', Path('..') / build.name, '--configure', '--', cmake]
    invoke([*wrapper, '--preset', 'test', '-S', '.', *settings, '-DREVISION=preset'], env, cwd=source)
    assert not (source / 'preset ignored').exists()
    (app,) = json.loads((build / 'rust-project.json').read_text())['crates']
    assert app['env']['TAG'] == 'preset-'
    manifest = build / 'rust-project.json'
    baseline = observed([manifest])
    invoke([*wrapper, '--preset', 'test', *settings,
            f'-DRPP_RUST_ANALYZER_SYSROOT_SRC={base / "missing sysroot sources"}'],
           env, cwd=source, error='absolute library directory')
    assert observed([manifest]) == baseline
    invoke([*wrapper, '--preset', 'test', *settings, '-DRPP_RUST_ANALYZER_SYSROOT_SRC='],
           env, cwd=source)
    with (source / 'CMakeLists.txt').open('a') as file:
        file.write('\nif(TARGET app)\n  target_compile_options(app PRIVATE '
                   '"$<$<COMPILE_LANGUAGE:Rpp>:--cfg=automatic_regenerate>")\nendif()\n')
    invoke([cmake, '--build', build, '--target', 'rpp-rust-project'], env)
    assert 'automatic_regenerate' in manifest.read_text()
    invoke([*wrapper, '--preset', 'test', *settings, '-DNO_CRATES=ON'], env, cwd=source)
    assert json.loads((build / 'rust-project.json').read_text()) == {'crates': []}
    invoke([*wrapper, '--preset', 'test', *settings, '-DTARGET_COLLISION=ON'],
           env, cwd=source, error='reserves the target')

    other = base / 'CXX-only'
    other.mkdir()
    (other / 'CMakeLists.txt').write_text('cmake_minimum_required(VERSION 3.25)\nproject(Plain LANGUAGES CXX)\n')
    plain = base / 'plain build'
    invoke([cmake, '-S', other, '-B', plain, '-G', 'Ninja', '-DRPP_EXPORT_RUST_PROJECT=ON'], env)
    assert not (plain / 'CMakeFiles/rpp-project-attempt').exists()
    assert not (plain / '.rpp-rust-project').exists()
    invoke([rpp, 'rust-project', '--build-dir', plain], env, error='enable the Rpp language')

    nested = base / 'nested project'
    (nested / 'local').mkdir(parents=True)
    (nested / 'local/lib.rs').write_text('pub fn go() {}\n')
    (nested / 'local/CMakeLists.txt').write_text('''project(Fetched LANGUAGES Rpp)
add_library(fetched STATIC lib.rs)
set_target_properties(fetched PROPERTIES RPP_CRATE_TYPE rlib)
''')
    (nested / 'CMakeLists.txt').write_text('''cmake_minimum_required(VERSION 3.25)
find_package(Rplusplus CONFIG REQUIRED)
project(Outer LANGUAGES CXX)
set(RPP_EXPORT_RUST_PROJECT ON)
set(RPP_RUSTC_EXECUTABLE "${TEST_RUSTC}")
set(CMAKE_TRY_COMPILE_NO_PLATFORM_VARIABLES OFF)
enable_language(Rpp)
file(WRITE "${CMAKE_BINARY_DIR}/probe.rs" "fn main() {}")
try_compile(probe "${CMAKE_BINARY_DIR}/try" "${CMAKE_BINARY_DIR}/probe.rs"
    CMAKE_FLAGS "-DCMAKE_MODULE_PATH=${Rplusplus_DIR}" -DRPP_EXPORT_RUST_PROJECT=ON)
if(NOT probe)
  message(FATAL_ERROR "try_compile probe failed")
endif()
include(FetchContent)
FetchContent_Declare(local SOURCE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/local")
FetchContent_MakeAvailable(local)
''')
    nb = base / 'nested build'
    invoke([rpp, 'rust-project', '--build-dir', nb, '--configure', '--', cmake,
            '-S', nested, '-G', 'Ninja', *settings, '-DFETCHCONTENT_FULLY_DISCONNECTED=ON'], env)
    assert len(json.loads((nb / 'rust-project.json').read_text())['crates']) == 1
    assert not list((nb / 'try').rglob('rpp-project-attempt'))
    assert not list((nb / 'try').rglob('client-rpp'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cmake', action='append', type=Path, required=True)
    parser.add_argument('--rustc', action='append', type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=2)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()

    def test(pair):
        cmake, rustc = pair
        missing = [str(path) for path in (cmake, rustc, Path('/usr/bin/cc'),
                                          Path('/usr/bin/c++'), Path('/usr/bin/ar'))
                   if not path.is_file()]
        missing.extend(tool for tool in ('ninja', 'make') if not shutil.which(tool))
        if missing:
            return dict(cmake=str(cmake), rustc=str(rustc), status='blocked', missing=missing)
        try:
            return suite(cmake, rustc)
        except Exception as error:
            return dict(cmake=str(cmake), rustc=str(rustc), status='failed', error=repr(error),
                        traceback=traceback.format_exc())

    report = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for entry in pool.map(test, [(cm, rs) for cm in args.cmake for rs in args.rustc]):
            report.append(entry)
            print(entry['cmake'], entry['rustc'], entry['status'], entry.get('error', ''), flush=True)
            args.output.write_text(json.dumps(report, indent=2) + '\n')
    return int(any(case['status'] != 'passed' for case in report))


if __name__ == '__main__':
    raise SystemExit(main())
