#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise private semantic project export against real CMake and rustc."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import json
import os
from pathlib import Path
import subprocess
import tempfile

from project_export import CONFIGS, GENERATORS, clear, prepare, records, run

CANARY = 'RPP_M2_AMBIENT_CANARY'
SECRET = 'undeclared-m2-secret-data-never-export'
PUBLIC = '  東京 = 001  '
APP = r'''
use std::vec::Vec;
mod child;
mod outside;
mod generated { include!(concat!(env!("OUT_DIR"), "/module.rs")); }
#[cfg(feature = "debug branch")] fn selected() -> u8 { 1 }
#[cfg(feature = "release branch")] fn selected() -> u8 { 2 }
#[cfg(debug_assertions)] fn assertion_mode() -> u8 { 3 }
#[cfg(not(debug_assertions))] fn assertion_mode() -> u8 { 4 }
#[cfg(feature = "  Ω = 001  ")] fn common_value() -> u8 { 5 }
#[cfg(feature = "")] fn empty_value() -> u8 { 6 }
#[cfg(feature = "001")] fn numeric_value() -> u8 { 7 }
macro_rules! value_macro { () => { 42_u8 } }
fn main() {
    let _: Vec<u8> = Vec::new();
    let result = dependency::answer();
    let tag = env!("BUILD_TAG");
    let optional = option_env!("EMPTY");
    let expanded = value_macro!();
    println!("{result} {tag} {optional:?} {expanded}");
    let _ = (
        selected(), assertion_mode(), common_value(), empty_value(), numeric_value(),
        child::value(), outside::value(), generated::ready(),
    );
}
'''
# Include the out-of-tree module by its declared path without moving its identity.
APP = APP.replace('mod outside;', '#[path="../shared/declared.rs"] mod outside;')
DEP = r'''
#![no_std]
pub fn answer() -> u32 { core::cmp::max(41, 42) }
pub fn tag() -> &'static str { env!("BUILD_TAG") }
'''
WRAPPER = '''#!/usr/bin/python3
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
role = 'identity' if args == ['-vV'] else 'query' if '--print' in args and 'cfg' in args else (
    'sysroot' if args == ['--print', 'sysroot'] else 'build')
seen = {key: os.environ[key] for key in
        ('BUILD_TAG', 'OUT_DIR', 'PUBLIC_VALUE', 'EMPTY', 'SIDE', 'PATH') if key in os.environ}
Path(os.environ['SEMANTIC_EVENTS'], f'{os.getpid()}.json').write_text(json.dumps(
    dict(role=role, argv=args, cwd=os.getcwd(), env=seen)))
real = os.environ['SEMANTIC_RUSTC']
if os.environ.get('M2_SWAP_COMPILER'):
    real = os.environ['SEMANTIC_OTHER_RUSTC']
if os.environ.get('M2_STAGE_DIFFERENCE') and '--crate-type=bin' in args:
    args.append('--cfg=final_stage_only')
if role == 'query' and os.environ.get('M2_FAIL_QUERY'):
    print(os.environ['RPP_M2_AMBIENT_CANARY'], file=sys.stderr)
    sys.exit(2)
os.execv(real, [real, *args])
'''


def fixture(source):
    for part in ('app', 'shared', 'first', 'second'):
        (source / part).mkdir(parents=True, exist_ok=True)
    (source / 'app/main.rs').write_text(APP)
    (source / 'app/child.rs').write_text('pub fn value() -> u8 { 11 }\n')
    (source / 'shared/declared.rs').write_text('pub fn value() -> u8 { 12 }\n')
    (source / 'shared.rs').write_text('pub fn side()->&\'static str { env!("SIDE") }\n')
    (source / 'dep.rs').write_text(DEP)
    (source / 'empty.rs').write_text('pub fn leaf() {}\n')
    (source / 'module.rs.in').write_text('pub fn ready() -> u8 { 13 }\n')
    (source / 'native.cc').write_text('int external() { return 5; }\n')
    (source / 'bridge.rs').write_text('#[unsafe(no_mangle)] pub extern "C" fn bridge() -> u32 { 42 }\n')
    (source / 'skip.rs').write_text('#define VALUE 1\npub const X: u8 = VALUE;\n')
    for target in ('first', 'second'):
        (source / target / 'CMakeLists.txt').write_text(f'''
add_library({target}_lib STATIC ../shared.rs)
set_target_properties({target}_lib PROPERTIES
    RPP_CRATE_TYPE rlib RPP_CRATE_NAME shared_identity RPP_RUSTC_ENV "SIDE={target}")
target_compile_options({target}_lib PRIVATE --cfg={target}_view)
''')
    (source / 'CMakeLists.txt').write_text(r'''
cmake_minimum_required(VERSION 3.25)
list(PREPEND CMAKE_MODULE_PATH "${MODULES}")
if(SELECTED_RUSTC)
  set(RPP_RUSTC_EXECUTABLE "${SELECTED_RUSTC}")
endif()
project(Semantics LANGUAGES CXX Rpp)
if(BULK)
  foreach(i RANGE 1 128)
    configure_file(empty.rs "${CMAKE_CURRENT_BINARY_DIR}/bulk${i}.rs" COPYONLY)
    add_library(bulk${i} STATIC "${CMAKE_CURRENT_BINARY_DIR}/bulk${i}.rs")
    set_target_properties(bulk${i} PROPERTIES RPP_CRATE_TYPE rlib)
    if(BULK_ENV AND (i EQUAL 1 OR i EQUAL 2))
      set_property(TARGET bulk${i} PROPERTY RPP_RUSTC_ENV "SIDE=scope${i}")
    endif()
  endforeach()
  return()
endif()
add_library(dependency STATIC dep.rs)
set_target_properties(dependency PROPERTIES
    RPP_CRATE_TYPE rlib RPP_CRATE_EDITION 2021 RPP_RUSTC_ENV "BUILD_TAG=dependency value")
add_library(bridge STATIC bridge.rs native.cc)
add_library(skipped STATIC skip.rs)
set_target_properties(skipped PROPERTIES RPP_CRATE_TYPE rlib RPP_PREPROCESS ON)
configure_file(empty.rs "${CMAKE_CURRENT_BINARY_DIR}/configured.rs" COPYONLY)
add_library(configured STATIC "${CMAKE_CURRENT_BINARY_DIR}/configured.rs")
set_property(TARGET configured PROPERTY RPP_CRATE_TYPE rlib)
if(NOT DEFINED GEN_DIR)
  set(GEN_DIR "${CMAKE_CURRENT_BINARY_DIR}/generated Ω")
endif()
set(generated "${CMAKE_CURRENT_BINARY_DIR}/generated Ω/module.rs")
add_custom_command(OUTPUT "${generated}"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${CMAKE_CURRENT_BINARY_DIR}/generated Ω"
    COMMAND "${CMAKE_COMMAND}" -E copy "${CMAKE_CURRENT_SOURCE_DIR}/module.rs.in" "${generated}"
    DEPENDS module.rs.in VERBATIM)
add_custom_target(make_module DEPENDS "${generated}")
add_executable(app app/main.rs shared/declared.rs)
add_dependencies(app make_module)
target_link_libraries(app PRIVATE dependency)
set_target_properties(app PROPERTIES RPP_CRATE_ROOT app/main.rs
    RPP_RUSTC_ENV "BUILD_TAG=$<CONFIG>;EMPTY=;PUBLIC_VALUE=  東京 = 001  ;OUT_DIR=${GEN_DIR}${ENV_EXTRA}")
target_compile_options(app PRIVATE -Ctarget-cpu=x86-64 -Ctarget-feature=+sse3
    "$<$<CONFIG:Debug>:-Cdebug-assertions=no>"
    "$<$<CONFIG:Release>:-Cdebug-assertions=yes>")
set_property(SOURCE app/main.rs APPEND PROPERTY COMPILE_OPTIONS
    "$<IF:$<CONFIG:Debug>,--cfg=feature=\"debug branch\",--cfg=feature=\"release branch\">"
    "--cfg=feature=\"  Ω = 001  \"" "--cfg=feature=\"\"" "--cfg=feature=\"001\""
    "@semantic options.rsp")
set_property(SOURCE app/main.rs APPEND PROPERTY OBJECT_DEPENDS
    "${generated}" "${CMAKE_CURRENT_BINARY_DIR}/semantic options.rsp")
add_subdirectory(first)
add_subdirectory(second)
''')


def configure(cmake, rustc, installed, source, build, generator, config, env, extra=(), rsp=None):
    query = build / '.cmake/api/v1/query/client-rpp-m2'
    query.mkdir(parents=True, exist_ok=True)
    for request in ('codemodel-v2', 'cache-v2'):
        (query / request).touch()
    if rsp is None:
        rsp = ('--cfg\0response_cfg\0--codegen\0opt-level=1\0-Copt-level=2\0'
               '--cfg=feature="escaped caf\\u{e9}"\0').encode()
    (build / 'semantic options.rsp').write_bytes(rsp)
    config_arg = (f'-DCMAKE_CONFIGURATION_TYPES={";".join(CONFIGS)}'
                  if generator == 'Ninja Multi-Config' else f'-DCMAKE_BUILD_TYPE={config}')
    run([cmake, '-S', source, '-B', build, '-G', generator, config_arg,
         f'-DMODULES={installed / "share/rplusplus/cmake"}',
         f'-DCMAKE_Rpp_COMPILER={installed / "bin/rpp"}',
         f'-DRPP_RUSTC_EXECUTABLE={rustc}', *extra], env)


def export(probe, build, config, env, sources=None):
    args = [probe, build, config, '--semantic']
    if sources is not None:
        args.extend(['--sysroot-src', sources])
    text = run(args, env)
    assert SECRET not in text and CANARY not in text
    return text, json.loads(text)


def reject(probe, build, env, substrings, extra=()):
    p = subprocess.run(list(map(str, [probe, build, 'Debug', '--semantic', *extra])),
                        env=env, text=True, capture_output=True, timeout=30)
    assert p.returncode != 0 and not p.stdout, p
    assert SECRET not in p.stderr and CANARY not in p.stderr, p
    assert all(text in p.stderr for text in substrings), (substrings, p.stderr)
    return p.stderr.strip()


def graphs(output):
    units = {unit['target']: unit for unit in output['units']}
    by_name = {crate['display_name']: crate for crate in output['graph']['crates']}
    return units, by_name


def validate(output, rustc, build, config):
    compiler = output['compiler']
    assert Path(compiler['path']) == rustc
    assert compiler['version'] in ('1.85.0', '1.99.1', '1.100.0') and len(compiler['commit']) == 40
    assert len(compiler['fingerprint']) == 64
    units, by_name = graphs(output)
    app, dep = by_name['app'], by_name['dependency']
    assert app['edition'] == '2024' and dep['edition'] == '2021'
    assert all(crate['target'] == compiler['host'] for crate in output['graph']['crates'])
    assert output['excluded'] == {'skipped': 'Rpp preprocessing snapshot'}
    required = ['feature="  Ω = 001  "', 'feature="001"', 'feature=""', 'response_cfg',
                'feature="escaped café"', f'feature="{config.lower()} branch"']
    assert set(required) <= set(app['cfg']), app
    assert ('debug_assertions' in app['cfg']) == (config == 'Release'), app
    assert ('feature="debug branch"' in app['cfg']) == (config == 'Debug'), app
    assert 'panic="unwind"' in app['cfg']
    assert app['env'] == units['app']['declared_env'] == {
        'BUILD_TAG': config, 'EMPTY': '', 'PUBLIC_VALUE': PUBLIC, 'OUT_DIR': str(build / 'generated Ω')}
    assert dep['env'] == {'BUILD_TAG': 'dependency value'}
    assert 'source' not in dep
    assert set(app['source']['include_dirs']) == {
        str(Path(app['root_module']).parent), str(build / 'generated Ω'),
        str(Path(app['root_module']).parent.parent / 'shared')}
    assert by_name['configured']['root_module'] == str(build / 'configured.rs')
    shared = [crate for crate in output['graph']['crates'] if crate['display_name'] == 'shared_identity']
    assert [crate['env']['SIDE'] for crate in shared] == ['first', 'second']
    assert len({crate['root_module'] for crate in shared}) == 1 and shared[0]['cfg'] != shared[1]['cfg']
    assert 'cfg_is_complete' not in json.dumps(output)
    assert 'CARGO_' not in json.dumps(output['graph'])


def actual_oracle(output, trace, rustc, env):
    # Remove only rustc's output controls and positional root from the
    # independent recorded compiler commands. Keep all native options.
    by_root_and_env = {(crate['root_module'], tuple(crate.get('env', {}).items())): crate
                       for crate in output['graph']['crates']}
    comparisons = 0
    for event in trace:
        if event['role'] != 'build' or not any(a.startswith('--crate-type=') for a in event['argv']):
            continue
        args = event['argv']
        root = next((arg for arg in args if Path(arg).is_absolute() and arg.endswith('.rs')), None)
        if root is None:
            root = next((str(Path(event['cwd']) / arg) for arg in args if not arg.startswith('-') and arg.endswith('.rs')), None)
        key = next((key for key in by_root_and_env if root == key[0]
                    and all(event['env'].get(name) == value for name, value in key[1])), None)
        if key is None:  # The excluded preprocessing snapshot uses its own test suite.
            continue
        expected = by_root_and_env[key]
        cfg_args = []
        items = iter(args)
        for arg in items:
            if arg == '-o':
                next(items)
            elif arg.startswith(('--emit=', '--print=', '-Cincremental=')):
                continue
            elif arg.endswith('.rs') and str(Path(event['cwd']) / arg) == root:
                continue
            else:
                cfg_args.append(arg)
        p = subprocess.run([rustc, '--print', 'cfg', *cfg_args], cwd=event['cwd'],
                           env=dict(env, **expected.get('env', {})),
                           text=True, capture_output=True, timeout=20, check=True)
        assert set(p.stdout.splitlines()) == set(expected['cfg']), (cfg_args, p.stdout, expected)
        comparisons += 1
    assert comparisons == 8, comparisons
    return comparisons


def exercise(cmake, rustc, alternate, temporary):
    base = Path(temporary)
    probe, installed, _, forbidden, env = prepare(base, cmake, rustc)
    events = base / 'semantic events'
    events.mkdir()
    selected = base / 'selected rustc'
    selected.write_text(WRAPPER)
    selected.chmod(0o755)
    # An executable decoy would fail a query that resolved rustc through PATH.
    decoy = base / 'capture/rustc'
    decoy.write_text('#!/bin/sh\nprintf "decoy rustc\n" >> "$RPP_EXPORT_FORBIDDEN"\nexit 99\n')
    decoy.chmod(0o755)
    env = dict(env, SEMANTIC_RUSTC=str(rustc), SEMANTIC_OTHER_RUSTC=str(alternate),
               SEMANTIC_EVENTS=str(events), **{CANARY: SECRET})
    source = base / 'source Ω'
    fixture(source)
    results = []
    for generator in GENERATORS:
        multi = generator == 'Ninja Multi-Config'
        for config in CONFIGS:
            build = base / generator / ('both configs' if multi else config)
            if not multi or config == 'Debug':
                configure(cmake, rustc, installed, source, build, generator, config, env,
                          [f'-DSELECTED_RUSTC={selected}'])
            clear(events)
            first, output = export(probe, build, config, env)
            assert not any(Path(unit['rlib']).exists()
                           for unit in output['units'] if unit['rlib'] and unit['target'] != 'skipped')
            if not multi or config == 'Debug':
                assert not list(build.rglob('*.rlib'))
                assert not (build / 'generated Ω/module.rs').exists()
            assert output['graph']['sysroot'] == run([rustc, '--print', 'sysroot']).strip()
            conventional = Path(output['graph']['sysroot']) / 'lib/rustlib/src/rust/library'
            if (conventional / 'core/src/lib.rs').exists():
                assert output['graph']['sysroot_src'] == str(conventional)
            else:
                assert 'sysroot_src' not in output['graph'] and output['warnings']
            validate(output, selected, build, config)
            observed = records(events)
            selected_queries = [e for e in observed if e['role'] == 'query']
            assert selected_queries and all(
                not any(a.startswith(('--emit', '--extern', '-o', '@')) or a.endswith('.rs') for a in event['argv'])
                for event in selected_queries)
            assert any(e['env'].get('BUILD_TAG') == config and e['env'].get('EMPTY') == ''
                       and e['env'].get('PUBLIC_VALUE') == PUBLIC for e in selected_queries)
            assert any(e['env'].get('BUILD_TAG') == 'dependency value' for e in selected_queries)
            assert not any(event['role'] == 'build' for event in observed)
            assert export(probe, build, config, env)[0] == first
            clear(events)
            run([cmake, '--build', build, '--config', config, '--parallel', '4'], env)
            build_trace = records(events)
            assert not any(event['role'] == 'query' for event in build_trace)
            comparisons = actual_oracle(output, build_trace, rustc, env)
            assert export(probe, build, config, env)[0] == first
            results.append(dict(generator=generator, configuration=config,
                                queries=output['queries'], recorded_argv_comparisons=comparisons))
    build = base / 'negative'
    configure(cmake, rustc, installed, source, build, 'Ninja', 'Debug', env,
              [f'-DSELECTED_RUSTC={selected}'])
    rsp = build / 'semantic options.rsp'
    normal = rsp.read_bytes()
    failures = {}
    for label, arg, diagnostic in (
        ('panic', b'-Cpanic=abort', 'removes panic="unwind"'),
        ('feature', b'-Ctarget-feature=-sse2', 'removes target_feature="sse2"'),
        ('quotes', br'--cfg=feature="say \"hi\""', 'representable in both'),
        ('backslashes', br'--cfg=feature="some\\path"', 'representable in both'),
        ('controls', br'--cfg=feature="\u{a}"', 'representable in both'),
        ('tab', br'--cfg=feature="tab\tvalue"', 'representable in both'),
        ('unknown', b'-Cllvm-args=raw', 'unsupported rustc codegen option -C llvm-args'),
        ('stage', b'--rpp-env=M2_STAGE_DIFFERENCE=1', 'different cfg sets'),
        ('overlay-compiler', b'--rpp-env=M2_SWAP_COMPILER=1', 'no longer matches'),
        ('overlay-query', b'--rpp-env=M2_FAIL_QUERY=1', 'cfg query (rlib) failed'),
    ):
        rsp.write_bytes(normal + arg + b'\0')
        failures[label] = reject(probe, build, env, ['target app (Debug)', diagnostic])
    rsp.write_bytes(normal)
    failures['changed-compiler'] = reject(probe, build, dict(env, M2_SWAP_COMPILER='1'),
                                            ['no longer matches the Rpp toolchain fingerprint'])
    failures['source-override'] = reject(probe, build, env, ['RPP_RUST_ANALYZER_SYSROOT_SRC'],
                                          ['--sysroot-src', base / 'missing sources'])
    # An explicit source override must be a usable Rust library source directory.
    separate = base / 'separate sources'
    for library in ('core', 'alloc', 'std'):
        path = separate / library / 'src/lib.rs'
        path.parent.mkdir(parents=True)
        path.write_text('')
    assert export(probe, build, 'Debug', env, separate)[1]['graph']['sysroot_src'] == str(separate)
    configure(cmake, rustc, installed, source, build, 'Ninja', 'Debug', env,
              ['-DGEN_DIR=relative generated'])
    failures['relative-out-dir'] = reject(probe, build, env, ['target app (Debug)', 'absolute declared OUT_DIR'])
    bulk = base / 'bulk'
    configure(cmake, rustc, installed, source, bulk, 'Ninja', 'Debug', env,
              ['-DBULK=ON', f'-DSELECTED_RUSTC={selected}'])
    _, report = export(probe, bulk, 'Debug', env)
    assert len(report['graph']['crates']) == 128
    assert report['queries']['cfg'] == 3 and report['queries']['cache_hits'] == 127, report['queries']
    assert not list(bulk.rglob('*.rlib'))
    configure(cmake, rustc, installed, source, bulk, 'Ninja', 'Debug', env,
              ['-DBULK_ENV=ON', f'-DSELECTED_RUSTC={selected}'])
    clear(events)
    _, split = export(probe, bulk, 'Debug', env)
    assert split['queries']['cfg'] == 5 and split['queries']['cache_hits'] == 125, split['queries']
    assert {event['env'].get('SIDE') for event in records(events) if event['role'] == 'query'} == {
        None, 'scope1', 'scope2'}
    empty_source = base / 'empty source'
    empty_source.mkdir()
    (empty_source / 'CMakeLists.txt').write_text('cmake_minimum_required(VERSION 3.25)\nproject(Empty NONE)\n')
    empty_build = base / 'empty build'
    query = empty_build / '.cmake/api/v1/query'
    query.mkdir(parents=True)
    (query / 'codemodel-v2').touch()
    run([cmake, '-S', empty_source, '-B', empty_build, '-G', 'Ninja', '-DCMAKE_BUILD_TYPE=Debug'], env)
    _, empty = export(probe, empty_build, 'Debug', env)
    assert empty['graph'] == {'crates': []} and empty['queries']['processes'] == 0
    assert not forbidden.exists()
    return dict(cmake=run([cmake, '--version']).splitlines()[0], rustc=run([rustc, '-vV']).strip(),
                status='passed', cases=results, negative=failures, bulk=report['queries'],
                bulk_with_distinct_environments=split['queries'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cmake', type=Path, action='append', required=True)
    parser.add_argument('--rustc', type=Path, action='append', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=1)
    args = parser.parse_args()

    def pair(inputs):
        cmake, rustc = map(Path.absolute, inputs)
        alternate = next((path.absolute() for path in args.rustc if path.absolute() != rustc), None)
        if alternate is None or not all(path.is_file() for path in (cmake, rustc, alternate)):
            return dict(cmake=str(cmake), rustc=str(rustc), status='blocked', error='missing compiler endpoint or CMake')
        try:
            with tempfile.TemporaryDirectory(prefix='rpp m2 Ω ') as temporary:
                return exercise(cmake, rustc, alternate, temporary)
        except (AssertionError, RuntimeError, subprocess.SubprocessError, OSError) as error:
            return dict(cmake=str(cmake), rustc=str(rustc), status='failed', error=repr(error))

    report = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for entry in pool.map(pair, product(args.cmake, args.rustc)):
            report.append(entry)
            print(entry['cmake'], entry['rustc'].splitlines()[0], entry['status'], entry.get('error', ''), flush=True)
            args.output.write_text(json.dumps(report, indent=2) + '\n')
    return int(any(entry['status'] != 'passed' for entry in report))


if __name__ == '__main__':
    raise SystemExit(main())
