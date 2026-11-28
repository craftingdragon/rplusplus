#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure installed metadata export separately from configuration and tracing."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
import time

from project_export import run
from project_lifecycle import prepare_matrix

PROJECT = '''
cmake_minimum_required(VERSION 3.25)
find_package(Rplusplus CONFIG REQUIRED)
project(ExportScale LANGUAGES Rpp)
foreach(i RANGE 1 ${CRATE_COUNT})
  configure_file(input.rs "${CMAKE_CURRENT_BINARY_DIR}/crate${i}.rs" COPYONLY)
  add_library(crate${i} STATIC "${CMAKE_CURRENT_BINARY_DIR}/crate${i}.rs")
  set_target_properties(crate${i} PROPERTIES RPP_CRATE_TYPE rlib)
  if(SPLIT)
    math(EXPR group "${i} % 10")
    target_compile_options(crate${i} PRIVATE "--cfg=context_${group}")
  endif()
endforeach()
'''


def measured(command, env, target):
    start = time.perf_counter()
    run(['/usr/bin/time', '-f', '%M', '-o', target, *command], env)
    return dict(wall_seconds=round(time.perf_counter() - start, 4),
                peak_rss_kib=int(target.read_text().strip()))


def benchmark(args):
    with tempfile.TemporaryDirectory(prefix='rpp export scale ') as tmp:
        root = Path(tmp)
        _, prefix, _, forbidden, env, _, _ = prepare_matrix(root, args.cmake, args.rustc)
        source = root / 'source'
        source.mkdir()
        (source / 'CMakeLists.txt').write_text(PROJECT)
        (source / 'input.rs').write_text('pub fn reading() -> u8 { 42 }\n')
        measurements = []
        raw = root / 'rss'
        compiler = re.escape(str(args.rustc.resolve()))
        for multi in (False, True):
            generator = 'Ninja Multi-Config' if multi else 'Ninja'
            config = '-DCMAKE_CONFIGURATION_TYPES=Debug;Release' if multi else '-DCMAKE_BUILD_TYPE=Debug'
            for count in (1, 10, 100, 1000):
                for split in ((False, True) if count > 1 else (False,)):
                    build = root / f'{multi}-{count}-{split}'
                    query = build / '.cmake/api/v1/query/client-rpp'
                    query.mkdir(parents=True)
                    for name in ('codemodel-v2', 'cache-v2'):
                        (query / name).touch()
                    configure = [args.cmake, '-S', source, '-B', build, '-G', generator, config,
                                 f'-DCRATE_COUNT={count}', f'-DSPLIT={"ON" if split else "OFF"}',
                                 f'-DRplusplus_DIR={prefix / "share/rplusplus/cmake"}',
                                 f'-DRPP_RUSTC_EXECUTABLE={args.rustc}', '-DRPP_EXPORT_RUST_PROJECT=ON']
                    configuration = measured(configure, env, raw)
                    export = [prefix / 'bin/rpp', 'rust-project', '--build-dir', build]
                    initial = measured(export, env, raw)
                    manifests = sorted(build.rglob('rust-project.json'))
                    assert len(manifests) == (2 if multi else 1)
                    assert all(len(json.loads(path.read_text())['crates']) == count for path in manifests)
                    sizes = [path.stat().st_size for path in manifests]
                    mtimes = [path.stat().st_mtime_ns for path in manifests]
                    repeated = measured(export, env, raw)
                    trace = root / 'compiler.trace'
                    run(['strace', '-f', '-qq', '-e', 'trace=execve', '-s', '500', '-o', trace, *export], env)
                    assert [path.stat().st_mtime_ns for path in manifests] == mtimes
                    calls = [line for line in trace.read_text().splitlines()
                             if re.search(rf'execve\("{compiler}"', line) and line.endswith('= 0')]
                    cfg = sum('"cfg"' in call and '"--print"' in call for call in calls)
                    identity = sum('"-vV"' in call for call in calls)
                    sysroot = sum('"sysroot"' in call for call in calls)
                    configs = len(manifests)
                    contexts = min(count, 10) if split else 1
                    assert (cfg, identity, sysroot) == ((contexts + 1) * configs,
                                                         configs, configs), calls
                    measurements.append(dict(generator=generator, crates_per_config=count,
                                             contexts_per_config=contexts, configure=configuration,
                                             initial_export=initial, repeated_export=repeated,
                                             compiler_identity_queries=identity, sysroot_queries=sysroot,
                                             cfg_queries=cfg, cfg_cache_hits=(count-contexts)*configs,
                                             manifest_bytes=sizes))
                    print(generator, count, contexts, initial['wall_seconds'],
                          repeated['wall_seconds'], flush=True)
        assert not forbidden.exists()
        return dict(status='passed', machine=platform.platform(), cpu_count=os.cpu_count(),
                    cmake=run([args.cmake, '--version']).splitlines()[0],
                    rustc=run([args.rustc, '-vV']), measurements=measurements)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('cmake', 'rustc', 'output'):
        parser.add_argument('--' + name, required=True, type=Path)
    args = parser.parse_args()
    try:
        result = benchmark(args)
    except FileNotFoundError as error:
        result = dict(status='blocked', error=str(error))
    except Exception as error:
        result = dict(status='failed', error=repr(error))
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    return int(result['status'] != 'passed')


if __name__ == '__main__':
    raise SystemExit(main())
