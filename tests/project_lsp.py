#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Load actual semantic export in standalone rust-analyzer in an offline Linux root."""
import argparse
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import traceback
from urllib.parse import unquote

from project_export import CONFIGS, prepare, run
from project_semantics import APP, DEP, configure, export, fixture

SERVERS = {'2025-06-23': '0.3.2509-standalone', '2026-11-23': '0.3.3130-standalone'}
RUST = ('1.85.0', '1.100.0')
PROFILE = {'cargo': {'cfgs': []}, 'cfg': {'setTest': False},
           'checkOnSave': False, 'procMacro': {'enable': False}}


class Session:
    def __init__(self, command, workspace, manifest, env, log):
        self.seq = 0
        self.rx = queue.Queue()
        self.notifications = []
        self.options = {**PROFILE, 'linkedProjects': [str(manifest)]}
        self.folders = [{'uri': workspace.as_uri(), 'name': 'rpp-m2'}]
        self.log = log.open('w')
        self.process = subprocess.Popen(command, env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=self.log, start_new_session=True)
        threading.Thread(target=self.read, daemon=True).start()

    def initialize(self):
        response = self.request('initialize', {'processId': None, 'rootUri': self.folders[0]['uri'],
                 'workspaceFolders': self.folders, 'capabilities': {
                     'workspace': {'configuration': True},
                     'textDocument': {'publishDiagnostics': {'relatedInformation': True}}},
                 'initializationOptions': self.options})
        self.notify('initialized', {})
        return response['serverInfo']['version']

    def read(self):
        try:
            while True:
                line = self.process.stdout.readline()
                if not line:
                    break
                headers = {}
                while line.strip():
                    key, value = line.decode().split(':', 1)
                    headers[key.lower()] = value.strip()
                    line = self.process.stdout.readline()
                self.rx.put(json.loads(self.process.stdout.read(int(headers['content-length']))))
        finally:
            self.rx.put(None)

    def send(self, body):
        payload = json.dumps({'jsonrpc': '2.0', **body}).encode()
        self.process.stdin.write(f'Content-Length: {len(payload)}\r\n\r\n'.encode() + payload)
        self.process.stdin.flush()

    def notify(self, method, params):
        self.send({'method': method, 'params': params})

    def receive(self, timeout):
        message = self.rx.get(timeout=timeout)
        if message is None:
            raise RuntimeError(f'rust-analyzer exited; see {self.log.name}')
        if 'method' in message:
            if 'id' in message:
                result = None
                if message['method'] == 'workspace/configuration':
                    result = [self.options for _ in message['params']['items']]
                if message['method'] == 'workspace/workspaceFolders':
                    result = self.folders
                self.send({'id': message['id'], 'result': result})
            else:
                self.notifications.append(message)
        return message

    def request(self, method, params):
        for _ in range(25):
            self.seq += 1
            self.send({'id': self.seq, 'method': method, 'params': params})
            until = time.monotonic() + 60
            while True:
                message = self.receive(max(0.01, until - time.monotonic()))
                if message.get('id') != self.seq or 'method' in message:
                    continue
                if message.get('error', {}).get('code') in (-32800, -32801):
                    time.sleep(0.1)
                    break
                if 'error' in message:
                    raise RuntimeError(f'{method}: {message["error"]}')
                return message.get('result')
        raise RuntimeError(f'{method} was repeatedly cancelled')

    def open(self, path, text):
        self.notify('textDocument/didOpen', {'textDocument': {
            'uri': path.as_uri(), 'languageId': 'rust', 'version': 1, 'text': text}})

    def close(self, success):
        try:
            if success:
                self.request('shutdown', None)
                self.notify('exit', None)
                self.process.wait(timeout=5)
        finally:
            if self.process.poll() is None:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.process.wait()
            self.log.close()


def position(path, text, line_token, symbol, offset=1):
    line, content = next((i, row) for i, row in enumerate(text.splitlines()) if line_token in row)
    prefix = content[:content.index(symbol) + offset]
    return {'textDocument': {'uri': path.as_uri()},
            'position': {'line': line, 'character': len(prefix.encode('utf-16-le')) // 2}}


def locations(result):
    if isinstance(result, dict):
        result = [result]
    return [(unquote(location.get('targetUri', location.get('uri'))),
             location.get('targetSelectionRange', location.get('range'))['start']['line'])
            for location in result or []]


def wait_for(check, timeout=60):
    end = time.monotonic() + timeout
    while True:
        result = check()
        if result:
            return result
        if time.monotonic() > end:
            raise AssertionError('timed out waiting for language-server result')
        time.sleep(0.16)


def validate(session, source, config, library, app_text=APP):
    app, dep = source / 'app/main.rs', source / 'dep.rs'
    session.open(app, app_text)
    session.open(dep, DEP)

    def definition(line, name, path=app, src=app_text):
        where = position(path, src, line, name)
        return locations(session.request('textDocument/definition', where))

    dependency = wait_for(lambda: definition('let result =', 'answer'))
    assert any(uri.endswith('/dep.rs') for uri, _ in dependency), dependency
    where = position(app, app_text, 'let result =', 'answer', 3)
    def complete():
        result = session.request('textDocument/completion', where)
        items = result['items'] if isinstance(result, dict) else result or []
        return any(item['label'].startswith('answer') for item in items)
    wait_for(complete)

    def hover():
        result = json.dumps(session.request('textDocument/hover', where))
        return 'answer' in result and 'u32' in result
    wait_for(hover)

    def references():
        found = locations(session.request('textDocument/references',
                          {**where, 'context': {'includeDeclaration': True}}))
        return any(uri.endswith('/app/main.rs') for uri, _ in found) and any(
            uri.endswith('/dep.rs') for uri, _ in found)
    wait_for(references)

    std = wait_for(lambda: definition('let _: Vec', 'Vec'))
    assert any(uri.startswith('file://' + str(library) + '/') for uri, _ in std), std
    core = wait_for(lambda: definition('pub fn answer()', 'max', dep, DEP))
    assert any(uri.startswith('file://' + str(library) + '/core/') for uri, _ in core), core
    ready = wait_for(lambda: definition('generated::ready()', 'ready'))
    assert any(uri.endswith('/generated Ω/module.rs') for uri, _ in ready), ready
    outside = wait_for(lambda: definition('child::value()', 'outside'))
    assert any(uri.endswith('/shared/declared.rs') for uri, _ in outside), outside

    branch = definition('selected(),', 'selected')
    debug_cfg = definition('selected(),', 'assertion_mode')
    expected = next(i for i, row in enumerate(app_text.splitlines())
                    if f'"{config.lower()} branch"' in row)
    expected_debug = next(i for i, row in enumerate(app_text.splitlines())
                          if ('not(debug_assertions)' if config == 'Debug'
                              else 'cfg(debug_assertions)') in row)
    assert branch and branch[0][1] == expected, branch
    assert debug_cfg and debug_cfg[0][1] == expected_debug, debug_cfg
    for name in ('common_value', 'empty_value', 'numeric_value'):
        assert definition('selected(),', name), name

    def expand(path, src, line, symbol):
        result = session.request('rust-analyzer/expandMacro', position(path, src, line, symbol))
        assert result and result['expansion'], result
        return result['expansion']

    assert f'"{config}"' in expand(app, app_text, 'let tag = env!', 'env')
    assert '""' in expand(app, app_text, 'let optional =', 'option_env')
    assert '"dependency value"' in expand(dep, DEP, 'pub fn tag()', 'env')
    assert '42_u8' in expand(app, app_text, 'let expanded', 'value_macro')

    changed = app_text + '\nmod m2_missing_module;\n'
    session.notify('textDocument/didChange', {'textDocument': {'uri': app.as_uri(), 'version': 2},
                                             'contentChanges': [{'text': changed}]})
    end = time.monotonic() + 25
    while time.monotonic() < end:
        for msg in session.notifications:
            if msg.get('method') != 'textDocument/publishDiagnostics':
                continue
            for diagnostic in msg['params']['diagnostics']:
                if 'm2_missing_module' in diagnostic.get('message', ''):
                    assert diagnostic.get('source') == 'rust-analyzer', diagnostic
                    return dict(completion=True, definition=True, hover=True, references=True,
                                std=True, no_std=True, generated=True, cross_directory=True,
                                cfg=int(expected), debug_assertions=int(expected_debug),
                                env=True, declarative_macro=True, diagnostics=True)
        try:
            session.receive(0.25)
        except queue.Empty:
            pass
    raise AssertionError('no native semantic diagnostic from rust-analyzer')


def make_root(root, template, paths):
    (root / 'dev').mkdir(parents=True)
    (root / 'dev/null').touch()
    (root / 'home/test').mkdir(parents=True)
    (root / 'tmp').mkdir(exist_ok=True)
    shutil.copytree(template / 'usr', root / 'usr', symlinks=True)
    for lib in ('lib', 'lib64'):
        (root / lib).symlink_to('usr/' + lib)
    (root / 'ra').mkdir()
    for tag in SERVERS:
        shutil.copy2(template / 'ra' / tag, root / 'ra' / tag)
    for path in paths:
        (root / path.relative_to('/')).mkdir(parents=True, exist_ok=True)


def absent_tools(root):
    return all(not {'cargo', 'rustup'}.intersection(files + dirs)
               for _, dirs, files in os.walk(root))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cmake', type=Path, required=True)
    parser.add_argument('--offline-tools', type=Path, required=True,
                        help='pre-provided minimal root with ra/DATE, tools/VERSION and usr/lib')
    parser.add_argument('--output-directory', type=Path, required=True)
    parser.add_argument('--trace', action='store_true')
    args = parser.parse_args()
    output = args.output_directory.absolute()
    output.mkdir(parents=True, exist_ok=True)
    template = args.offline_tools.absolute()
    report = []
    missing = [str(path) for path in [
        args.cmake, *(template / 'ra' / tag for tag in SERVERS),
        *(template / 'tools' / version / 'bin/rustc' for version in RUST),
        *(template / 'tools' / version / 'lib/rustlib/src/rust/library/core/src/lib.rs' for version in RUST),
    ] if not path.is_file()]
    missing.extend(tool for tool in ('unshare', 'mount', 'chroot') if not shutil.which(tool))
    if missing:
        (output / 'results.json').write_text(json.dumps({'status': 'blocked', 'missing': missing}))
        return 1
    if args.trace and not shutil.which('strace'):
        (output / 'results.json').write_text(json.dumps({'status': 'blocked', 'missing': ['strace']}))
        return 1
    for version in RUST:
        tool = template / 'tools' / version
        assert absent_tools(tool)
        rustc = tool / 'bin/rustc'
        with tempfile.TemporaryDirectory(prefix='rpp m2 lsp ') as tmp:
            base = Path(tmp)
            probe, installed, _, forbidden, env = prepare(base, args.cmake, rustc)
            source, build = base / 'source Ω', base / 'build'
            fixture(source)
            configure(args.cmake, rustc, installed, source, build, 'Ninja Multi-Config', 'Debug', env)
            conventional = tool / 'lib/rustlib/src/rust/library'
            separate = base / 'separate sources/library'
            separate.parent.mkdir()
            separate.symlink_to(conventional)
            root = base / 'offline root'
            make_root(root, template, (source, build, tool, separate))
            assert absent_tools(root)
            for config in CONFIGS:
                override = separate if config == 'Release' else None
                _, manifest = export(probe, build, config, env, override)
                assert manifest['graph']['sysroot'] == str(tool)
                assert manifest['graph']['sysroot_src'] == str(override or conventional)
                target = build / config / 'rust-project.json'
                target.parent.mkdir(exist_ok=True)
                content = json.dumps(manifest['graph'], indent=2, ensure_ascii=False) + '\n'
                target.write_text(content)
                (output / f'{version}-{config}-generated.json').write_text(content)
            assert not (build / 'generated Ω/module.rs').exists()
            assert not list(build.rglob('*.rlib'))
            run([args.cmake, '--build', build, '--target', 'make_module'], env)
            assert absent_tools(source) and absent_tools(build)
            for config in CONFIGS:
                for tag, pinned in SERVERS.items():
                    key = f'{tag}-{version}-{config}'
                    command = ['unshare', '-Urmn', 'sh', '-ec', '''
mount --bind /dev/null "$1/dev/null"
for path in "$2" "$3" "$4" "$5"; do mount --bind "$path" "$1$path"; done
cat /proc/net/dev >&2
exec chroot "$1" "$6"
''', 'sh', str(root), str(source), str(build), str(tool), str(separate), f'/ra/{tag}']
                    trace = output / f'{key}.strace'
                    if args.trace:
                        command = ['strace', '-f', '--seccomp-bpf', '-qq', '-e', 'trace=execve,execveat,connect',
                                   '-s', '300', '-o', str(trace), *command]
                    clean = {'PATH': '/usr/bin:/bin', 'HOME': '/home/test', 'CARGO_HOME': '/home/test/.cargo',
                             'RUSTC': str(rustc), 'LANG': 'C.UTF-8',
                             'LD_LIBRARY_PATH': f'{tool}/lib:/usr/lib',
                             'RA_LOG': 'rust_analyzer::reload=debug,project_model=debug'}
                    log = output / f'{key}.log'
                    s = Session(command, source, build / config / 'rust-project.json', clean, log)
                    case = dict(server=pinned, rust=version, config=config)
                    try:
                        assert pinned in s.initialize()
                        library = conventional if config == 'Debug' else separate
                        case.update(validate(s, source, config, library), status='passed')
                    except Exception as error:
                        case.update(status='failed', error=repr(error), traceback=traceback.format_exc())
                    finally:
                        try:
                            s.close(case.get('status') == 'passed')
                        except (RuntimeError, queue.Empty, OSError, subprocess.TimeoutExpired) as error:
                            case.update(status='failed', error=repr(error), traceback=traceback.format_exc())
                    if args.trace and trace.exists():
                        trace_text = trace.read_text()
                        executed = [line for line in trace_text.splitlines() if 'execve' in line and line.endswith('= 0')]
                        assert not any('/cargo"' in line or '/rustup"' in line for line in executed)
                        case['successful_cargo_or_rustup_execs'] = 0
                        case['cargo_probe_enoent'] = any('cargo"' in line and 'ENOENT' in line
                                                        for line in trace_text.splitlines())
                        case['connect_syscalls'] = trace_text.count('connect(')
                    case['cargo_metadata_unavailable'] = 'failed to load sysroot' in log.read_text() or 'cargo metadata' in log.read_text()
                    report.append(case)
                    print(key, case['status'], case.get('error', ''), flush=True)
                    (output / 'results.json').write_text(json.dumps(report, indent=2) + '\n')
            assert not forbidden.exists()
    return int(any(case['status'] != 'passed' for case in report))


if __name__ == '__main__':
    raise SystemExit(main())
