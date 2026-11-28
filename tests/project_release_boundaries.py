#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify the public exporter diagnoses configurations rejected by the model."""
import argparse
import json
from pathlib import Path
import tempfile

from project_export import prepare, run
from project_lifecycle import invoke, observed
from project_semantics import fixture


def check(cmake, rustc):
    with tempfile.TemporaryDirectory(prefix='rpp production boundaries ') as tmp:
        root = Path(tmp)
        _, installed, _, forbidden, env = prepare(root, cmake, rustc)
        source, build = root / 'source', root / 'build'
        fixture(source)
        build.mkdir()
        rsp = build / 'semantic options.rsp'
        rsp.write_bytes(b'')
        driver = installed / 'bin/rpp'
        command = [driver, 'rust-project', '--build-dir', build]
        configure = [*command, '--configure', '--', cmake, '-S', source, '-G', 'Ninja',
                     '-DCMAKE_BUILD_TYPE=Debug', f'-DMODULES={installed / "share/rplusplus/cmake"}',
                     f'-DCMAKE_Rpp_COMPILER={driver}', f'-DRPP_RUSTC_EXECUTABLE={rustc}']
        clean = invoke(configure, env)
        assert 'excluding target skipped' in clean.stderr and 'preprocessing snapshot' in clean.stderr
        manifest = build / 'rust-project.json'
        snapshot = observed([manifest])
        checks = {}
        for name, args, error in (
            ('panic strategy', [b'-Cpanic=abort'], 'removes panic="unwind"'),
            ('target features', [b'-Ctarget-feature=-sse2'], 'removes target_feature="sse2"'),
            ('quoted cfg', [br'--cfg=feature="say \"hi\""'], 'representable in both'),
            ('escaped cfg', [br'--cfg=feature="some\\path"'], 'representable in both'),
            ('unclassified codegen', [b'-Cllvm-args=raw'], 'unsupported rustc codegen option'),
            ('implicit crate search', [b'-L', str(build).encode()], 'may discover direct crates'),
            ('conflicting extern', [f'--extern=dependency={build}/absent.rlib'.encode()],
             'conflicting --extern bindings'),
        ):
            rsp.write_bytes(b'\0'.join(args) + b'\0')
            failed = invoke(command, env, error=error)
            assert observed([manifest]) == snapshot
            checks[name] = failed.stderr.strip()
            if name in ('target features', 'quoted cfg', 'escaped cfg', 'implicit crate search'):
                # These flags are valid for the existing native compiler contract.
                run([cmake, '--build', build, '--target', 'app'], env)
        rsp.write_bytes(b'')
        with (source / 'CMakeLists.txt').open('a') as cm:
            cm.write('''
target_compile_options(dependency PRIVATE "--extern=without_sources=${CMAKE_BINARY_DIR}/opaque.rlib")
''')
        result = invoke(configure, env)
        model = json.loads(manifest.read_text())
        assert 'excluding target dependency' in result.stderr and 'excluding target app' in result.stderr
        assert all(krate['display_name'] not in ('dependency', 'app', 'skipped') for krate in model['crates'])
        checks['binary-only extern and dependent closure'] = result.stderr.strip()
        assert not forbidden.exists()
        return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('cmake', 'rustc', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        result = dict(status='passed', checks=check(args.cmake, args.rustc))
    except FileNotFoundError as error:
        result = dict(status='blocked', error=str(error))
    except Exception as error:
        result = dict(status='failed', error=repr(error))
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(result['status'], result.get('error', ''), flush=True)
    return int(result['status'] != 'passed')


if __name__ == '__main__':
    raise SystemExit(main())
