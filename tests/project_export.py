#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare the private File API exporter with actual installed Rpp compiler commands."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import tempfile

from generators import ROOT
from project_export_fixture import fixture

GENERATORS = ('Ninja', 'Unix Makefiles', 'Ninja Multi-Config')
CONFIGS = ('Debug', 'Release')
TARGETS = ['app', 'dep', 'first_lib', 'second_lib']


def run(args, env=None):
    result = subprocess.run(list(map(str, args)), env=env, capture_output=True, text=True, timeout=180)
    if result.returncode:
        raise RuntimeError(f'{result.args}\n{result.stdout}\n{result.stderr}')
    return result.stdout


def prepare(work, cmake, rustc, *, producer=ROOT):
    # Any attempt by the producer, consumer or probe to use either tool is fatal.
    tools = work / 'capture'
    tools.mkdir()
    forbidden = work / 'forbidden-tools'
    recorder = '''#!/usr/bin/python3
import json
import os
from pathlib import Path
import sys

argv = sys.argv[1:]
role = Path(sys.argv[0]).name
event = {'role': role, 'cwd': os.getcwd(), 'argv': argv}
Path(os.environ['RPP_EXPORT_EVENTS'], f'{os.getpid()}.json').write_text(json.dumps(event))
if role == 'record-rpp':
    if '--rustc' in argv:
        argv[argv.index('--rustc') + 1] = os.environ['RPP_EXPORT_RECORD_RUSTC']
    real = os.environ['RPP_EXPORT_REAL_RPP']
else:
    real = os.environ['RPP_EXPORT_REAL_RUSTC']
os.execv(real, [real, *argv])
'''
    for name in ('record-rpp', 'record-rustc'):
        path = tools / name
        path.write_text(recorder)
        path.chmod(0o755)
    for name in ('cargo', 'rustup'):
        path = tools / name
        path.write_text('#!/bin/sh\nprintf "%s\\n" "$0" >> "$RPP_EXPORT_FORBIDDEN"\nexit 99\n')
        path.chmod(0o755)
    build = work / 'bootstrap'
    prefix = work / 'package'
    relocated = work / 'relocated package'
    env = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ['PATH'],
               RPP_EXPORT_FORBIDDEN=str(forbidden), RPP_EXPORT_REAL_RUSTC=str(rustc),
               RPP_EXPORT_REAL_RPP=str(relocated / 'bin/rpp'),
               RPP_EXPORT_RECORD_RUSTC=str(tools / 'record-rustc'))
    run([cmake, '-S', producer, '-B', build, '-G', 'Ninja',
         '-DBUILD_TESTING=OFF', f'-DRPP_RUSTC_EXECUTABLE={rustc}'], env)
    run([cmake, '--build', build], env)
    run([cmake, '--install', build, '--prefix', prefix], env)
    prefix.rename(relocated)
    probe = work / 'probe'
    run([rustc, '--edition=2024', ROOT / 'tests/project_export_probe.rs', '-o', probe], env)
    return probe, relocated, tools / 'record-rpp', forbidden, env


def configure(cmake, rustc, source, build, generator, config, prefix, driver, env, unsupported=False):
    query = build / '.cmake/api/v1/query/client-rpp-test'
    query.mkdir(parents=True, exist_ok=True)
    (query / 'codemodel-v2').touch()
    response = build / 'consumer/relative response.args'
    response.parent.mkdir(exist_ok=True)
    response.write_bytes(b'--cfg\0relative_response_cfg\0')
    config_arg = (f'-DCMAKE_CONFIGURATION_TYPES={";".join(CONFIGS)}'
                  if generator == 'Ninja Multi-Config' else f'-DCMAKE_BUILD_TYPE={config}')
    run([cmake, '-S', source, '-B', build, '-G', generator, config_arg,
         '-DCMAKE_EXPORT_COMPILE_COMMANDS=OFF',
         f'-DCMAKE_PREFIX_PATH={prefix / "share/rplusplus/cmake"}',
         f'-DCMAKE_Rpp_COMPILER={driver}', f'-DRPP_RUSTC_EXECUTABLE={rustc}',
         f'-DTEST_UNSUPPORTED={"ON" if unsupported else "OFF"}'], env)


def records(events):
    return [json.loads(file.read_text()) for file in sorted(events.glob('*.json'))]


def clear(events):
    for file in events.glob('*.json'):
        file.unlink()


def check_structure(output, source):
    assert output['excluded'] == {}, output
    units = output['units']
    assert [unit['target'] for unit in units] == TARGETS, units
    graph = output['graph']['crates']
    assert [item['display_name'] for item in graph] == ['app', 'actual_name', 'shared_name', 'shared_name']
    assert [item['edition'] for item in graph] == ['2024', '2021', '2024', '2024']
    assert [item['root_module'] for item in graph] == [
        str(source / 'consumer/main.rs'), str(source / 'core/lib.rs'),
        str(source / 'shared.rs'), str(source / 'shared.rs'),
    ]
    assert len({unit['id'] for unit in units}) == 4
    assert Path(units[1]['rlib']).name == 'libdistinct_artifact.rlib'
    assert units[2]['rlib'] != units[3]['rlib']
    assert graph[0]['deps'] == [
        {'crate': 1, 'name': 'actual_name'}, {'crate': 2, 'name': 'first_import'},
        {'crate': 1, 'name': 'renamed'}, {'crate': 3, 'name': 'second_import'},
    ]
    assert all(item['deps'] == [] for item in graph[1:])
    assert all(set(item) == {'display_name', 'root_module', 'edition', 'is_workspace_member', 'deps'}
               for item in graph)


def compare(output, trace, rustc, config, targets=TARGETS):
    driver = [event for event in trace if event['role'] == 'record-rpp' and event['argv'][0] == 'compile']
    rust = [event for event in trace if event['role'] == 'record-rustc']
    assert len(driver) == len(targets), driver
    units = {unit['target']: unit for unit in output['units']}
    for target in targets:
        unit = units[target]
        match, = [event for event in driver if f'CMakeFiles/{target}.dir/' in event['argv'][-2]]
        argv = match['argv']
        assert argv[:4] == ['compile', '--rustc', str(rustc), '--depfile']
        assert argv[-3] == '-o' and argv[-1] == unit['root']
        assert argv[5:-3] == unit['flags'], (target, argv[5:-3], unit['flags'])
        assert match['cwd'] == unit['cwd'], (target, match['cwd'], unit['cwd'])
        object_path = argv[-2] + '.rpp-stage.rlib'
        compile, = [event for event in rust if event['argv'][-2:] == ['-o', object_path]]
        assert compile['cwd'] == unit['cwd']
        rust_argv = compile['argv']
        assert rust_argv[:2] == [f'--edition={unit["edition"]}', f'--crate-name={unit["name"]}']
        assert rust_argv[2].startswith('-Cmetadata=')
        forwarded = unit['passthrough']
        assert rust_argv[3:3 + len(forwarded)] == forwarded, (target, rust_argv, forwarded)
        assert forwarded[-1] == unit['root']
        if target == 'app':
            final, = [event for event in rust if '--crate-type=bin' in event['argv']]
            assert final['argv'][:3 + len(forwarded)] == rust_argv[:3 + len(forwarded)]
            assert ('--cfg=debug_cfg' in forwarded) == (config == 'Debug')
            assert ('--cfg=release_cfg' in forwarded) == (config == 'Release')
            assert ('inherited' in forwarded) == (config == 'Debug')
            assert 'response_cfg' in forwarded and 'relative_response_cfg' in forwarded
            assert not any('NOT_RUST_CFG' in arg for arg in forwarded)


def exercise_pair(base, cmake, rustc):
    with tempfile.TemporaryDirectory(prefix='installed ', dir=base) as temp:
        work = Path(temp)
        probe, prefix, rpp, forbidden, env = prepare(work, cmake, rustc)
        source = work / 'source Ω space'
        fixture(source)
        environment = {
            'cmake': run([cmake, '--version']).splitlines()[0],
            'rustc': run([rustc, '--version']).strip(),
            'ninja': run(['ninja', '--version']).strip(),
            'make': run(['make', '--version']).splitlines()[0],
        }
        results = []
        for generator in GENERATORS:
            multi = generator == 'Ninja Multi-Config'
            traces = work / generator / 'trace'
            traces.mkdir(parents=True)
            env['RPP_EXPORT_EVENTS'] = str(traces)
            for config in CONFIGS:
                build = work / generator / ('build both' if multi else f'build {config}')
                if not multi or config == 'Debug':
                    configure(cmake, rustc, source, build, generator, config, prefix, rpp, env)
                clear(traces)
                before = run([probe, build, config], env)
                output = json.loads(before)
                check_structure(output, source)
                assert not (build / 'compile_commands.json').exists()
                assert not any(Path(unit['rlib']).exists() for unit in output['units'] if unit['rlib'])
                assert not records(traces), 'export invoked the compiler before build'
                assert run([probe, build, config], env) == before
                command = [cmake, '--build', build, '--config', config, '--parallel', '4']
                run(command, env)
                executable = build / 'consumer' / config / 'app' if multi else build / 'consumer/app'
                run([executable], env)
                compare(output, records(traces), rustc, config)
                assert run([probe, build, config], env) == before
                clear(traces)
                run(command, env)
                assert not records(traces), 'ordinary no-op invoked Rpp or rustc'
                response = build / 'consumer/relative response.args'
                original = response.read_bytes()
                response.write_bytes(original + b'--cfg=edited_response_cfg\0')
                refreshed = json.loads(run([probe, build, config], env))
                assert refreshed['graph'] == output['graph']
                assert '--cfg=edited_response_cfg' in refreshed['units'][0]['passthrough']
                assert not records(traces), 'response-file export invoked the compiler'
                run(command, env)
                compare(refreshed, records(traces), rustc, config, ('app',))
                response.write_bytes(original)
                results.append({'generator': generator, 'configuration': config,
                                'groups_compared': len(TARGETS), 'prebuild': 'passed',
                                'deterministic': 'passed', 'noop_calls': 0,
                                'response_edit': 'passed'})
            # Configure unrecoverable source views alongside real ordinary crates.
            # Neither excluded target is built, so artifact existence cannot bias the graph.
            negative = work / generator / 'exclude'
            configure(cmake, rustc, source, negative, generator, 'Debug', prefix, rpp, env, unsupported=True)
            clear(traces)
            output = json.loads(run([probe, negative, 'Debug'], env))
            assert len(output['graph']['crates']) == 4
            excluded = output['excluded']
            assert list(excluded) == ['opaque', 'opaque_consumer', 'pre', 'pre_consumer']
            assert 'no local Rpp source owner' in excluded['opaque']
            assert excluded['opaque_consumer'] == 'depends on excluded Rust target opaque'
            assert excluded['pre'] == 'Rpp preprocessing snapshot'
            assert excluded['pre_consumer'] == 'depends on excluded Rust target pre'
            assert not records(traces)
            failure = subprocess.run([probe, negative, 'not a configuration'], env=env, capture_output=True, text=True)
            assert failure.returncode != 0 and 'expected one File API configuration' in failure.stderr
            results[-1]['unsupported_closure'] = 'passed'
        assert not forbidden.exists(), forbidden.read_text() if forbidden.exists() else ''
        return {**environment, 'status': 'passed', 'results': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cmake', type=Path, action='append', required=True)
    parser.add_argument('--rustc', type=Path, action='append', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=1)
    args = parser.parse_args()
    base = args.output.resolve().parent
    base.mkdir(parents=True, exist_ok=True)
    cases = [(cmake.absolute(), rustc.absolute()) for cmake in args.cmake for rustc in args.rustc]

    def run_case(tools):
        try:
            return exercise_pair(base, *tools)
        except FileNotFoundError as error:
            return {'status': 'blocked', 'tools': list(map(str, tools)), 'error': str(error)}
        except (RuntimeError, AssertionError, subprocess.TimeoutExpired) as error:
            return {'status': 'failed', 'tools': list(map(str, tools)), 'error': repr(error)}

    results = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for result in pool.map(run_case, cases):
            results.append(result)
            args.output.write_text(json.dumps(results, indent=2) + '\n')
            print(result.get('cmake'), result.get('rustc'), result['status'], result.get('error', ''), flush=True)
    if any(result['status'] != 'passed' for result in results):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
