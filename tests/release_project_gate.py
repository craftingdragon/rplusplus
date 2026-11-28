# SPDX-License-Identifier: GPL-3.0-or-later
"""v0.3 extensions of the signed-source release gate."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time

from generators import ROOT
from project_lsp import RUST, SERVERS


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def extracted_identity(archive, revision, version):
    prefix = f'rplusplus-{version}/'
    expected = set()
    with tarfile.open(archive, 'r:gz') as stream:
        if stream.pax_headers.get('comment') != revision:
            raise ValueError('source archive Git revision does not match the manifest')
        for entry in stream:
            if entry.isdir():
                continue
            if not entry.isfile() or not entry.name.startswith(prefix):
                raise ValueError(f'unsupported source archive member: {entry.name}')
            name = entry.name.removeprefix(prefix)
            path = Path(name)
            if path.is_absolute() or '..' in path.parts or name in expected:
                raise ValueError(f'unsafe or duplicated source archive member: {name}')
            expected.add(name)
            source = ROOT / path
            data = stream.extractfile(entry)
            if source.is_symlink() or not source.is_file() or source.read_bytes() != data.read():
                raise ValueError(f'extracted source differs from its archive: {name}')
            if source.stat().st_mode & 0o111 != entry.mode & 0o111:
                raise ValueError(f'extracted executable mode differs from its archive: {name}')
    actual = {str(path.relative_to(ROOT)) for path in ROOT.rglob('*')
              if not path.is_dir() or path.is_symlink()}
    if actual != expected:
        raise ValueError(f'run from a clean extraction, unexpected source members: {sorted(actual ^ expected)[:12]}')
    if any(name == 'PLAN.md' or name.split('/')[0].startswith('build') for name in actual):
        raise ValueError('source archive contains local planning or build artifacts')
    return len(expected)


def checked_output(args):
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT, timeout=15).strip()


def executable(path):
    if not path or not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise FileNotFoundError(f'expected an absolute installed executable: {path}')
    return dict(path=str(path), sha256=checksum(path))


def inventory(template, clangd):
    frozen = {}
    for tool in ('ninja', 'make', 'strace', 'unshare', 'mount', 'chroot',
                 'ar', 'llvm-ar', 'c++', 'pkg-config'):
        found = shutil.which(tool)
        path = Path(found).absolute() if found else None
        frozen[tool] = executable(path)
        if tool not in ('mount', 'chroot', 'unshare'):
            frozen[tool]['version'] = checked_output([path, '--version']).splitlines()[0]
    for module in ('Qt6Widgets', 'sqlite3'):
        frozen[module] = checked_output(['pkg-config', '--modversion', module])
    frozen['clangd'] = executable(clangd)
    frozen['clangd']['version'] = checked_output([clangd, '--version']).splitlines()[0]
    frozen['python'] = {'version': sys.version.split()[0], **executable(Path(sys.executable))}
    probe = subprocess.run(['strace', '-qq', '-e', 'trace=none', 'unshare', '-Urmn', 'true'],
                           capture_output=True, text=True, timeout=15)
    if probe.returncode:
        raise ValueError(f'offline tracing/namespaces unavailable: {probe.stderr.strip()}')
    if not template or not template.is_absolute():
        raise ValueError('--offline-tools must describe the pre-provided offline tools directory')
    frozen['standalone'] = {}
    for date, version in SERVERS.items():
        path = template / 'ra' / date
        entry = executable(path)
        entry['version'] = checked_output([path, '--version'])
        if version not in entry['version']:
            raise ValueError(f'expected {version} from {path}, observed {entry["version"]}')
        frozen['standalone'][date] = entry
    frozen['offline_rust'] = {}
    for version in RUST:
        toolchain = template / 'tools' / version
        rustc = toolchain / 'bin/rustc'
        entry = executable(rustc)
        entry['identity'] = checked_output([rustc, '-vV'])
        if f'release: {version}' not in entry['identity'].splitlines():
            raise ValueError(f'incorrect offline compiler for Rust {version}')
        library = toolchain / 'lib/rustlib/src/rust/library'
        if not all((library / name / 'src/lib.rs').is_file() for name in ('core', 'alloc', 'std')):
            raise FileNotFoundError(f'matching Rust source tree required: {library}')
        digest = hashlib.sha256()
        for path in sorted(library.rglob('*')):
            if path.is_file():
                digest.update(os.fsencode(path.relative_to(library)) + b'\0' + checksum(path).encode() + b'\n')
        entry['stdlib_sources_sha256'] = digest.hexdigest()
        frozen['offline_rust'][version] = entry
    return frozen


def run_gates(evidence, paths, template, clangd, jobs, env):
    cm_min, cm_cur = paths['minimum_cmake'], paths['current_cmake']
    r_min, r_mid, r_cur = (paths[f'{role}_rustc'] for role in ('minimum', 'previous', 'current'))
    matrix = ['--cmake', cm_min, '--cmake', cm_cur, '--rustc', r_min, '--rustc', r_cur]
    full = [*matrix, '--rustc', r_mid]
    audits = ['--cmake', cm_min, '--cmake', cm_cur, '--rustc', r_cur]
    driver = evidence / 'audit-rpp'
    subprocess.run([r_cur, '--edition=2024', '-Dwarnings', ROOT/'src/main.rs', '-o', driver],
                   check=True, env=env)
    tasks = [
        ('m1', 'project_export', [*matrix, '--jobs', jobs], 4),
        ('e1', 'rustc_environment', [*full, '--jobs', jobs], 6),
        ('m2', 'project_semantics', [*matrix, '--jobs', jobs], 4),
        ('m3', 'project_lifecycle', [*full, '--jobs', jobs], 6),
        ('preprocess', 'preprocess_graph', [*matrix, '--release-v03'], 4),
        ('archive', 'release_audit', [*audits, '--driver', driver], None),
        ('paths', 'path_audit', [*audits, '--driver', driver], None),
        ('production-boundaries', 'project_release_boundaries',
         ['--cmake', cm_cur, '--rustc', r_cur], None),
    ]
    for name, cmake, version in [('minimum', cm_min, RUST[0]), ('current', cm_cur, RUST[-1])]:
        tasks.extend([
            (f'consumer-{name}', 'project_release_consumer',
             ['--cmake', cmake, '--rustc', template / 'tools' / version / 'bin/rustc',
              '--clangd', clangd, '--offline-tools', template], None),
            (f'lsp-{name}', 'project_lifecycle_lsp',
             ['--cmake', cmake, '--offline-tools', template, '--release'], 16),
        ])

    def run_task(task):
        name, script, args, count = task
        if script == 'project_lifecycle_lsp':
            output = evidence / name / 'results.json'
            args = [*args, '--output-directory', output.parent]
        else:
            output = evidence / f'{name}.json'
            args = [*args, '--output', output]
        start = time.monotonic()
        with (evidence / f'{name}.log').open('w') as log:
            status = subprocess.call([sys.executable, ROOT/f'tests/{script}.py', *map(str, args)],
                                     env=env, stdout=log, stderr=subprocess.STDOUT)
        if not output.is_file():
            return name, dict(status='failed', error='test did not produce a result', exit_code=status)
        data = json.loads(output.read_text())
        rows = data if isinstance(data, list) else data.get('results', [])
        states = [row['status'] for row in rows] if count is not None else [data['status']]
        passed = status == 0 and (count is None or len(rows) == count) and all(s == 'passed' for s in states)
        result = 'passed' if passed else (
            'blocked' if 'failed' not in states and ('blocked' in states or
                         isinstance(data, dict) and data.get('status') == 'blocked') else 'failed')
        print(name, result, flush=True)
        return name, dict(status=result, report=str(output), sha256=checksum(output),
                          records=len(rows) if count is not None else None,
                          elapsed_seconds=round(time.monotonic() - start, 3))

    with ThreadPoolExecutor(max_workers=2 if int(jobs) > 1 else 1) as pool:
        return dict(pool.map(run_task, tasks))
