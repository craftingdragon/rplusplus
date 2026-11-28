#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Test explicit compiler environments with relocated tools and real stable rustc."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from project_export import CONFIGS, GENERATORS, ROOT, clear, records, run

CANARY = 'RPP_E1_UNDECLARED_SECRET'
SECRET = 'unique-ambient-secret-canary-e1'
MORE = r''' café 🦀 = [a;b]; $HOME `literal` "q" '''


def ambient(value):
    return {f'RPP_E1_{key}': value for key in ('VALUE', 'EMPTY', 'OPT')}


RECORDER = '''#!/usr/bin/python3
import json
import os
from pathlib import Path
import sys

role = Path(sys.argv[0]).name
args = sys.argv[1:]
if role == 'RPP':
    stage = 'final ambient' if args and args[0] == 'link' else 'initial ambient'
    os.environ['RPP_E1_VALUE'] = stage
    os.environ['RPP_E1_EMPTY'] = stage
    os.environ['RPP_E1_OPT'] = stage
    if '--rustc' in args:
        args[args.index('--rustc') + 1] = os.environ['E1_TEST_RUSTC_WRAPPER']
observed = {key: value for key, value in os.environ.items()
            if key.startswith('RPP_E1_') and key != 'RPP_E1_UNDECLARED_SECRET'}
record = {'role': role, 'argv': args, 'env': observed}
Path(os.environ['E1_TEST_EVENTS'], f'{os.getpid()}.json').write_text(json.dumps(record))
real = os.environ[f'E1_REAL_{role}']
os.execv(real, [real, *args])
'''


def record_payload(path):
    archive = path.read_bytes()
    assert archive.startswith(b'!<arch>\n')
    offset = 8
    while offset < len(archive):
        header = archive[offset:offset + 60]
        assert header[58:] == b'`\n'
        size = int(header[48:58])
        offset += 60
        if header.startswith(b'rpp-args/'):
            payload = archive[offset:offset + size]
            assert SECRET.encode() not in payload
            return payload
        offset += size + size % 2
    raise AssertionError(f'missing rpp-args in {path}')


def prepare(base, cmake, rustc):
    tools = base / 'trace tools'
    tools.mkdir()
    events = base / 'events'
    events.mkdir()
    for name in ('RPP', 'RUSTC', 'CXX', 'AR'):
        wrapper = tools / name
        wrapper.write_text(RECORDER)
        wrapper.chmod(0o755)
    forbidden = base / 'forbidden'
    for name in ('cargo', 'rustup'):
        sentinel = tools / name
        sentinel.write_text('#!/bin/sh\nprintf "%s\n" "$0" >> "$E1_TEST_FORBIDDEN"\nexit 99\n')
        sentinel.chmod(0o755)
    build, prefix = base / 'bootstrap', base / 'prefix'
    installed = base / 'relocated tools Ω'
    clean_env = {key: value for key, value in os.environ.items() if not key.startswith('RPP_E1_')}
    env = dict(clean_env, PATH=f'{tools}{os.pathsep}{os.environ["PATH"]}',
               E1_TEST_EVENTS=str(events), E1_TEST_FORBIDDEN=str(forbidden),
               E1_TEST_RUSTC_WRAPPER=str(tools / 'RUSTC'),
               E1_REAL_RPP=str(installed / 'bin/rpp'), E1_REAL_RUSTC=str(rustc),
               E1_REAL_CXX=shutil.which('c++'), E1_REAL_AR=shutil.which('ar'),
               RPP_E1_VALUE='native ambient', RPP_E1_EMPTY='native ambient',
               RPP_E1_OPT='native ambient', **{CANARY: SECRET})
    run([cmake, '-S', ROOT, '-B', build, '-G', 'Ninja', '-DBUILD_TESTING=OFF',
         f'-DRPP_RUSTC_EXECUTABLE={rustc}'], env)
    run([cmake, '--build', build], env)
    run([cmake, '--install', build, '--prefix', prefix], env)
    prefix.rename(installed)
    shutil.rmtree(build)
    run([rustc, '--edition=2024', ROOT / 'tests/project_export_probe.rs', '-o', base / 'probe'], env)
    return installed, tools, events, forbidden, env


def fixture(source):
    source.mkdir()
    (source / 'isolated').mkdir()
    (source / 'CMakeLists.txt').write_text(r'''
cmake_minimum_required(VERSION 3.25)
list(PREPEND CMAKE_MODULE_PATH "${MODULES}")
project(Env LANGUAGES CXX Rpp)
add_library(dependency STATIC dep.rs)
set_target_properties(dependency PROPERTIES RPP_CRATE_TYPE rlib RPP_RUSTC_ENV "RPP_E1_VALUE=dep")
add_executable(app main.rs)
target_link_libraries(app PRIVATE dependency)
set_property(TARGET app PROPERTY RPP_RUSTC_ENV
  "RPP_E1_VALUE=$<IF:$<CONFIG:Debug>,${DEBUG_VALUE},release>;$<$<CONFIG:Debug>:${OPTIONAL_ENTRY}>")
add_subdirectory(isolated)
add_executable(snapshot pp.rs)
set_property(TARGET snapshot PROPERTY RPP_PREPROCESS ON)
set(SNAPSHOT_VALUE "snapshot" CACHE STRING "Snapshot compiler value")
set_property(TARGET snapshot PROPERTY RPP_RUSTC_ENV
  "RPP_E1_VALUE=$<IF:$<CONFIG:Debug>,${SNAPSHOT_VALUE},snapshot>;RPP_E1_EMPTY=;RPP_E1_CONFIG=$<CONFIG>")
add_library(backend STATIC backend.rs native.cc)
set_target_properties(backend PROPERTIES RPP_PREPROCESS ON
    RPP_RUSTC_ENV "RPP_E1_VALUE=backend;RPP_E1_CONFIG=$<CONFIG>")
add_executable(cpp main.cc)
target_link_libraries(cpp PRIVATE backend)
add_executable(noenv noenv.rs)
set_property(TARGET noenv PROPERTY RPP_RUSTC_ENV "${LEGACY_ENV}")
''')
    (source / 'isolated/CMakeLists.txt').write_text(r'''
add_executable(other ../main.rs)
target_link_libraries(other PRIVATE dependency)
set_property(TARGET other PROPERTY RPP_RUSTC_ENV
  [=[RPP_E1_VALUE=other;RPP_E1_MORE= café 🦀 = [a;b]\; $HOME `literal` "q" ;RPP_E1_EMPTY=;RPP_E1_CONFIG=$<CONFIG>;$<$<CONFIG:Debug>:RPP_E1_OPT=debug only>]=])
''')
    (source / 'main.rs').write_text('''
fn main() {
    println!("{}", env!("RPP_E1_VALUE"));
    println!("{}", env!("RPP_E1_EMPTY"));
    println!("{}", option_env!("RPP_E1_MORE").unwrap_or("-"));
    println!("{}", option_env!("RPP_E1_CONFIG").unwrap_or("-"));
    println!("{}", option_env!("RPP_E1_OPT").unwrap_or("-"));
    println!("{}", dependency::value());
    println!("{}", include_str!("data.txt"));
}
''')
    (source / 'dep.rs').write_text('pub fn value() -> &\'static str { env!("RPP_E1_VALUE") }\n')
    (source / 'data.txt').write_text('asset')
    (source / 'pp.rs').write_text('''
#define CHECK 42
fn main() {
    let check = CHECK;
    assert_eq!(check, 42);
    println!("{}|{}|{}", env!("RPP_E1_VALUE"), env!("RPP_E1_EMPTY"), env!("RPP_E1_CONFIG"));
}
''')
    (source / 'backend.rs').write_text('''
#define KEY RPP_E1_VALUE
static VALUE: &str = concat!(env!("RPP_E1_VALUE"), ":", env!("RPP_E1_CONFIG"), "\\0");
#[unsafe(no_mangle)]
pub extern "C" fn e1_value() -> *const u8 { VALUE.as_ptr() }
''')
    (source / 'native.cc').write_text('int e1_unused() { return 123; }\n')
    (source / 'main.cc').write_text('''
#include <cstdio>
extern "C" const char* e1_value();
int main() { std::puts(e1_value()); }
''')
    (source / 'noenv.rs').write_text('fn main() { print!("{}", option_env!("RPP_E1_LEGACY").unwrap_or("-")); }\n')


def assert_compilers(events, expected, exact=False):
    trace = records(events)
    seen = {}
    for event in trace:
        if event['role'] != 'RUSTC':
            continue
        args = event['argv']
        names = [arg.removeprefix('--crate-name=') for arg in args if arg.startswith('--crate-name=')]
        if not names:
            continue
        name, = names
        assert name in expected, (name, expected)
        assert not any(arg.startswith('--rpp-env') for arg in args)
        kind, = [arg.split('=', 1)[1] for arg in args if arg.startswith('--crate-type=')]
        assert kind not in seen.setdefault(name, set()), (kind, seen)
        seen[name].add(kind)
        if expected[name] == 'legacy':
            continue
        values = expected[name]
        if exact:
            stage = 'initial ambient' if kind == 'rlib' else 'final ambient'
            assert event['env'] == {**ambient(stage), **values}, (name, kind, event['env'])
        for key, value in values.items():
            assert event['env'].get(key) == value, (name, kind, event['env'], values)
    assert set(seen) == set(expected), (seen, expected, trace)
    for name, kinds in seen.items():
        assert kinds == {
            'backend': {'rlib', 'staticlib'}, 'dependency': {'rlib'}
        }.get(name, {'rlib', 'bin'}), seen
    return trace


def assert_native_boundary(trace, expected):
    compiled, linked, archived, rustc_linked = set(), set(), set(), set()
    for event in trace:
        args = event['argv']
        if event['role'] == 'AR':
            archived.add('backend')
            assert event['env'] == ambient('final ambient'), event
        if event['role'] != 'CXX':
            continue
        output = Path(args[args.index('-o') + 1]).name
        if '-c' in args:
            compiled.add(output)
            assert event['env'] == ambient('native ambient'), event
        elif output == 'cpp.rpp-stage.rlib':
            linked.add(output)
            assert event['env'] == ambient('final ambient'), event
        else:
            target = output.removesuffix('.rpp-stage.rlib')
            assert target in ('app', 'other', 'snapshot', 'noenv'), event
            overlay = {} if target == 'noenv' else expected[target]
            assert event['env'] == {**ambient('final ambient'), **overlay}, event
            rustc_linked.add(target)
    assert compiled == {'main.cc.o', 'native.cc.o'} and linked and archived
    assert rustc_linked == {'app', 'other', 'snapshot', 'noenv'}


def exercise_generator(base, cmake, rustc, installed, tools, events, env, generator):
    source = base / 'source Ω'
    fixture(source)
    multi = generator == 'Ninja Multi-Config'
    results = []
    for config in CONFIGS:
        build = base / ('both configs' if multi else config)
        config_arg = ('-DCMAKE_CONFIGURATION_TYPES=Debug;Release' if multi
                      else f'-DCMAKE_BUILD_TYPE={config}')
        configure = [cmake, '-S', source, '-B', build, '-G', generator, config_arg,
                     f'-DMODULES={installed / "share/rplusplus/cmake"}',
                     f'-DCMAKE_Rpp_COMPILER={tools / "RPP"}',
                     f'-DRPP_RUSTC_EXECUTABLE={rustc}',
                     f'-DCMAKE_CXX_COMPILER={tools / "CXX"}', f'-DCMAKE_AR={tools / "AR"}']
        command = [cmake, '--build', build, '--config', config, '--parallel', '4']
        out = build / config if multi else build
        other = build / 'isolated' / config if multi else build / 'isolated'
        check_model = generator == 'Ninja' and config == 'Debug'
        if check_model:
            query = build / '.cmake/api/v1/query/client-e1-test'
            query.mkdir(parents=True)
            (query / 'codemodel-v2').touch()
        if not multi or config == 'Debug':
            run([*configure, '-DDEBUG_VALUE=debug one', '-DOPTIONAL_ENTRY=', '-DLEGACY_ENV='], env)
        elif multi:
            run([cmake, '--build', build, '--config', config, '--target', 'clean'], env)
        clear(events)
        value = 'debug one' if config == 'Debug' else 'release'
        expected = {
            'app': {'RPP_E1_VALUE': value}, 'other': {'RPP_E1_VALUE': 'other', 'RPP_E1_MORE': MORE,
                    'RPP_E1_EMPTY': '', 'RPP_E1_CONFIG': config},
            'snapshot': {'RPP_E1_VALUE': 'snapshot', 'RPP_E1_EMPTY': '', 'RPP_E1_CONFIG': config},
            'backend': {'RPP_E1_VALUE': 'backend', 'RPP_E1_CONFIG': config},
            'dependency': {'RPP_E1_VALUE': 'dep'}, 'noenv': {},
        }
        if config == 'Debug':
            expected['other']['RPP_E1_OPT'] = 'debug only'
        if check_model:
            model = run([base.parent / 'probe', build, config], env)
            assert CANARY not in model and SECRET not in model
            assert {node['target']: node['declared_env'] for node in json.loads(model)['units']} == expected
            assert not records(events)
        run(command, env)
        trace = assert_compilers(events, expected, exact=True)
        assert run([out / 'app'], env).splitlines() == [value, 'final ambient', '-', '-',
                                                     'final ambient', 'dep', 'asset']
        assert run([other / 'other'], env).splitlines() == [
            'other', '', MORE, config, 'debug only' if config == 'Debug' else 'final ambient', 'dep', 'asset']
        assert run([out / 'snapshot'], env).strip() == f'snapshot||{config}'
        assert run([out / 'cpp'], env).strip() == f'backend:{config}'
        assert_native_boundary(trace, expected)
        for target in ('app', 'other', 'snapshot', 'backend', 'dependency', 'noenv'):
            directory = build / ('isolated' if target == 'other' else '') / f'CMakeFiles/{target}.dir'
            objects = [p for p in directory.rglob('*.rlib')
                       if not multi or config in p.relative_to(directory).parts]
            obj, = objects
            if target in ('app', 'snapshot'):
                if generator == 'Unix Makefiles':
                    dependencies = Path(str(obj) + '.d').read_text()
                else:
                    dependencies = run(['ninja', '-C', build, '-t', 'deps', obj.relative_to(build)], env)
                assert f'rpp-env-{config}.txt' in dependencies
                assert '# env-dep:' not in dependencies
                if target == 'app':
                    assert 'main.rs' in dependencies and 'data.txt' in dependencies and 'libdependency.rlib' in dependencies
                else:
                    assert 'pp.rs' in dependencies and '.rpp/manifest' in dependencies and '.rpp/source-map.json' in dependencies
            payload = record_payload(obj).split(b'\0')
            if target == 'noenv':
                assert payload[0] == b'rpp-record-v1'
            else:
                assert payload[0] == b'rpp-record-v3'
                expected_variant = b'snapshot' if target in ('snapshot', 'backend') else b'ordinary'
                assert payload[3] == expected_variant
        clear(events)
        run(command, env)
        assert not records(events), 'unchanged build invoked compiler or linker'
        run([*configure, '-DDEBUG_VALUE=debug one', '-DOPTIONAL_ENTRY='], env)
        clear(events)
        run(command, env)
        assert not records(events), 'identical reconfigure rebuilt'
        if config == 'Debug':
            release_command = [cmake, '--build', build, '--config', 'Release', '--parallel', '4']
            if multi:
                run(release_command, env)
            for debug, entry, runtime_optional in (
                ('debug two', '', 'final ambient'),
                ('debug two', 'RPP_E1_OPT=', ''),
                ('debug two', '', 'final ambient'),
            ):
                run([*configure, f'-DDEBUG_VALUE={debug}', f'-DOPTIONAL_ENTRY={entry}'], env)
                clear(events)
                run(command, env)
                assert_compilers(events, {'app': {'RPP_E1_VALUE': debug}})
                assert run([out / 'app'], env).splitlines()[0] == debug
                assert run([out / 'app'], env).splitlines()[4] == runtime_optional
                clear(events)
                if multi:
                    run(release_command, env)
                    assert not records(events), (debug, entry, 'Debug env edit invalidated Release')
                run(command, env)
                assert not records(events)
            run([*configure, '-DDEBUG_VALUE=debug one', '-DOPTIONAL_ENTRY='], env)
            run(command, env)
            for declared, legacy_value in [('RPP_E1_LEGACY=present', 'present'), ('', '-')]:
                run([*configure, f'-DLEGACY_ENV={declared}'], env)
                clear(events)
                run(command, env)
                assert_compilers(events, {'noenv': {'RPP_E1_LEGACY': legacy_value if declared else None}})
                assert run([out / 'noenv'], env) == legacy_value
                clear(events)
                run(command, env)
                assert not records(events)
            for snapshot_value in ('changed snapshot', 'snapshot'):
                run([*configure, f'-DSNAPSHOT_VALUE={snapshot_value}'], env)
                clear(events)
                run(command, env)
                trace = assert_compilers(events, {'snapshot': {'RPP_E1_VALUE': snapshot_value}})
                assert not any(event['argv'][0:1] == ['preprocess'] for event in trace)
                assert run([out / 'snapshot'], env).strip() == f'{snapshot_value}||Debug'
            source_map = build / '.rpp-preprocess/snapshot/cfg-Debug/tree/.rpp/source-map.json'
            source_map.unlink()
            clear(events)
            run(command, env)
            trace = assert_compilers(events, {'snapshot': {'RPP_E1_VALUE': 'snapshot'}})
            assert any(event['argv'][0:1] == ['preprocess'] for event in trace)
            assert source_map.is_file()
            assert run([out / 'snapshot'], env).strip() == 'snapshot||Debug'
            if generator == 'Unix Makefiles':
                rust_dep, = (build / 'CMakeFiles/app.dir').rglob('*.rlib.d')
                rust_dep.unlink()
                app_command = [*command, '--target', 'app']
                clear(events)
                run(app_command, env)
                assert_compilers(events, {'app': {'RPP_E1_VALUE': value}})
                (source / 'data.txt').write_text('dependency edit')
                clear(events)
                run(app_command, env)
                assert_compilers(events, {'app': {'RPP_E1_VALUE': value}})
                assert run([out / 'app'], env).splitlines()[-1] == 'dependency edit'
                (source / 'data.txt').write_text('asset')
                run(app_command, env)
        run([cmake, '--build', build, '--config', config, '--target', 'clean'], env)
        clear(events)
        run(command, env)
        assert_compilers(events, {
            'app': {'RPP_E1_VALUE': value}, 'other': {'RPP_E1_VALUE': 'other'},
            'snapshot': {'RPP_E1_VALUE': 'snapshot'}, 'backend': {'RPP_E1_VALUE': 'backend'},
            'dependency': {'RPP_E1_VALUE': 'dep'}, 'noenv': 'legacy',
        })
        clear(events)
        run(command, env)
        assert not records(events)
        results.append(dict(generator=generator, config=config, replay='passed',
                            no_op_calls=0, process_boundary='passed',
                            snapshot_recovery='passed' if config == 'Debug' else 'not exercised',
                            depfile_inputs='passed'))
    return results


def direct_cases(base, installed, tools, env):
    base.mkdir()
    driver = installed / 'bin/rpp'
    compiler = tools / 'RUSTC'
    source, obj, dep = base / 'main.rs', base / 'input.rlib', base / 'input.d'
    source.write_text('fn main() { print!("{}|{}", env!("RPP_E1_VALUE"), option_env!("RPP_E1_OPT").unwrap_or("-")); }')
    response = base / 'rust args'
    out = base / 'app'
    compile_args = ['compile', '--rustc', compiler, '--kind', 'bin', '--depfile', dep, '-o', obj]
    link = [driver, 'link', '--rustc', compiler, '--cxx', tools / 'CXX', '-o', out, obj]
    initial = dict(env, RPP_E1_VALUE='initial ambient', RPP_E1_OPT='initial ambient')
    final = dict(env, RPP_E1_VALUE='final ambient', RPP_E1_OPT='final ambient')
    payload = None
    for entries in (['--rpp-env=RPP_E1_VALUE=has = equals', '--rpp-env=RPP_E1_OPT='],
                    ['--rpp-env=RPP_E1_OPT=', '--rpp-env=RPP_E1_VALUE=has = equals']):
        response.write_bytes(('\0'.join(map(str, [*compile_args, *entries, source])) + '\0').encode())
        run([driver, '@' + str(response)], initial)
        current = record_payload(obj)
        assert payload is None or current == payload
        payload = current
        run(link, final)
        assert run([out], final) == 'has = equals|'
    originals = payload.split(b'\0')
    invalid = [
        originals[:-1],
        [*originals[:4], b'9999', *originals[5:]],
        [*originals[:5], b'RPP_E1_VALUE=', b'RPP_E1_VALUE=other', *originals[7:]],
        [*originals[:5], b'not a name=val', *originals[6:]],
        [*originals[:5], b'RPP_E1_OPT=\xff', *originals[6:]],
        [b'rpp-record-v4', *originals[1:]],
    ]
    for fields in invalid:
        # The linker only needs the compile record to reject these inputs.
        data = b'\0'.join(fields)
        header = f'{"rpp-args/":16}{0:<12}{0:<6}{0:<6}{"644":8}{len(data):<10}`\n'.encode()
        obj.write_bytes(b'!<arch>\n' + header + data + (b'\n' if len(data) % 2 else b''))
        reject(link, final)
    obj.write_bytes(obj.read_bytes()[:-3])
    reject(link, final)
    for key in ('NO_EQUALS', '=value', 'BAD KEY=x'):
        reject([driver, *compile_args, f'--rpp-env={key}', source], initial)
    reject([driver, *compile_args, '--rpp-env=NAME=1', '--rpp-env=NAME=2', source], initial)
    # Replay legacy ordinary and snapshot records with the receiving process
    # environment. The new feature should only pin explicitly declared keys.
    run([driver, *compile_args, source], initial)
    assert record_payload(obj).startswith(b'rpp-record-v1\0')
    run(link, final)
    assert run([out], env) == 'final ambient|final ambient'
    static = base / 'static.rs'
    static.write_text(
        'static TEXT: &str = concat!(env!("RPP_E1_VALUE"), "\\0"); '
        '#[unsafe(no_mangle)] pub extern "C" fn e1_test() -> *const u8 { TEXT.as_ptr() }')
    run([driver, 'compile', '--rustc', compiler, '--depfile', dep, '-o', obj,
         '--kind', 'staticlib', '--rpp-env=RPP_E1_VALUE=ordinary native bridge', static], initial)
    library = base / 'libbridge.a'
    run([driver, 'link', '--rustc', compiler, '-o', library, obj], final)
    cc, native_object = base / 'main.cc', base / 'main.o'
    cc.write_text('#include <cstdio>\nextern "C" const char* e1_test();\n'
                  'int main() { std::puts(e1_test()); }\n')
    run([tools / 'CXX', '-c', cc, '-o', native_object], final)
    run([driver, 'link', '--cxx', tools / 'CXX', '-o', out, native_object, '--libraries', library], final)
    assert run([out], env).strip() == 'ordinary native bridge'
    # Both rustc and the direct native linker execute within one Rpp invocation.
    run([driver, 'compile', '--rustc', compiler, '--depfile', dep, '-o', obj,
         '--kind', 'bin', '--entry', 'CXX', '--rpp-env=RPP_E1_VALUE=same process', static], initial)
    events = Path(env['E1_TEST_EVENTS'])
    clear(events)
    run([driver, 'link', '--rustc', compiler, '--cxx', tools / 'CXX',
         '-o', out, obj, native_object], final)
    trace = {event['role']: event for event in records(events)}
    assert trace['RUSTC']['env']['RPP_E1_VALUE'] == 'same process'
    assert trace['CXX']['env']['RPP_E1_VALUE'] == 'final ambient'
    assert run([out], env).strip() == 'same process'
    tree = base / 'generated'
    run([driver, 'preprocess', source, '--source-root', base, '--output-dir', tree], env)
    run([driver, *compile_args, '--rpp-snapshot', tree, source], initial)
    assert record_payload(obj).startswith(b'rpp-record-v2\0')
    run(link, final)
    assert run([out], env) == 'final ambient|final ambient'


def reject(command, env):
    result = subprocess.run(list(map(str, command)), capture_output=True, text=True, env=env, timeout=40)
    assert result.returncode != 0 and 'rpp:' in result.stderr, (command, result)


def exercise_pair(cmake, rustc):
    with tempfile.TemporaryDirectory(prefix='rpp e1 Ω ') as temp:
        base = Path(temp)
        installed, tools, events, forbidden, env = prepare(base, cmake, rustc)
        direct_cases(base / 'direct', installed, tools, env)
        cases = []
        for generator in GENERATORS:
            work = base / generator
            work.mkdir()
            cases.extend(exercise_generator(work, cmake, rustc, installed, tools, events, env, generator))
        assert not forbidden.exists()
        return dict(cmake=run([cmake, '--version']).splitlines()[0], rustc=run([rustc, '-vV']).strip(),
                    direct='passed', cargo_rustup_calls=0, status='passed',
                    results=cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cmake', type=Path, action='append', required=True)
    parser.add_argument('--rustc', type=Path, action='append', required=True)
    parser.add_argument('--jobs', type=int, default=1)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()

    def test_pair(pair):
        cmake, rustc = map(Path.absolute, pair)
        if not cmake.is_file() or not rustc.is_file():
            return dict(cmake=str(cmake), rustc=str(rustc), status='blocked')
        absent = [tool for tool in ('ninja', 'make', 'c++', 'ar') if not shutil.which(tool)]
        if absent:
            return dict(cmake=str(cmake), rustc=str(rustc), status='blocked',
                        error=f'missing tools {absent}')
        try:
            return exercise_pair(cmake, rustc)
        except (AssertionError, RuntimeError, subprocess.TimeoutExpired) as error:
            return dict(cmake=str(cmake), rustc=str(rustc), status='failed', error=repr(error))

    results = []
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        for result in executor.map(test_pair, product(args.cmake, args.rustc)):
            print(result['cmake'], result['rustc'].splitlines()[0], result['status'],
                  result.get('error', ''), flush=True)
            results.append(result)
            args.output.write_text(json.dumps(results, indent=2) + '\n')
    return int(any(result['status'] != 'passed' for result in results))


if __name__ == '__main__':
    raise SystemExit(main())
