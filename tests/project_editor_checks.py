# SPDX-License-Identifier: GPL-3.0-or-later
"""Additional release-only LSP assertions against original editable files."""
import json
from urllib.parse import unquote

from project_export import run
from project_lsp import locations, position, wait_for
from project_semantics import APP


def release_fixture(source):
    app_text = APP.replace('let tag =', '''let alias_value = renamed::answer();
    let first = first_import::side();
    let second = second_import::side();
    let tag =''')
    (source / 'app/main.rs').write_text(app_text)
    (source / 'shared.rs').write_text('''
#[cfg(first_view)] pub fn side() -> &'static str { env!("SIDE") }
#[cfg(second_view)] pub fn side() -> &'static str { env!("SIDE") }
''')
    (source / 'added.rs').write_text('pub fn new_dependency() -> u8 { 42 }\n')
    with (source / 'CMakeLists.txt').open('a') as cmake:
        cmake.write('''
target_compile_options(app PRIVATE
    "--extern=renamed=$<TARGET_FILE:dependency>"
    "--extern=first_import=$<TARGET_FILE:first_lib>"
    "--extern=second_import=$<TARGET_FILE:second_lib>")
add_dependencies(app first_lib second_lib)
if(M4_CHANGED)
  add_library(addition STATIC added.rs)
  set_target_properties(addition PROPERTIES RPP_CRATE_TYPE rlib)
  target_link_libraries(app PRIVATE addition)
endif()
''')
    return app_text


def expand_tag(session, source, app_text, value):
    where = position(source / 'app/main.rs', app_text, 'let tag = env!', 'env')
    result = session.request('rust-analyzer/expandMacro', where)
    return result and f'"{value}"' in result['expansion']


def release_checks(session, source, app_text):
    app, dep, shared = (source / path for path in ('app/main.rs', 'dep.rs', 'shared.rs'))

    def definition(line, name):
        return locations(session.request('textDocument/definition',
                                         position(app, app_text, line, name)))

    assert any(uri == unquote(dep.as_uri()) for uri, _ in definition('let alias_value', 'answer'))
    for branch, line in [('first', 1), ('second', 2)]:
        assert (unquote(shared.as_uri()), line) in definition(f'let {branch} =', 'side')

    where = position(app, app_text, 'Vec::new', 'new', 2)
    completed = session.request('textDocument/completion', where)
    assert any(item['label'].startswith('new')
               for item in (completed['items'] if isinstance(completed, dict) else completed))

    where = position(app, app_text, 'let alias_value', 'answer')
    assert session.request('textDocument/prepareRename', where)
    edit = session.request('textDocument/rename', {**where, 'newName': 'calibrated_answer'})
    touched = {unquote(uri) for uri in edit.get('changes', {})}
    touched.update(unquote(change['textDocument']['uri']) for change in edit.get('documentChanges', [])
                   if 'textDocument' in change)
    assert touched == {unquote(app.as_uri()), unquote(dep.as_uri())}, edit
    assert 'calibrated_answer' in json.dumps(edit)
    assert app.read_text() == app_text and 'calibrated_answer' not in dep.read_text()
    return dict(std_completion=True, renamed_extern=True, shared_crate_views=True,
                original_source_rename_preview=True, unsaved_buffer=True)


def reload_checks(session, source, config, manifest, wrapper, env, app_text):
    assert 'addition' not in manifest.read_text()
    run([*wrapper, '-DM3_RELOADED=ON', '-DM4_CHANGED=ON'], env)
    assert 'addition' in manifest.read_text()
    session.notify('workspace/didChangeWatchedFiles',
                   {'changes': [{'uri': manifest.as_uri(), 'type': 2}]})
    try:
        wait_for(lambda: expand_tag(session, source, app_text, f'reloaded-{config}'), timeout=4)
        watched = 'refreshed'
    except AssertionError:
        watched = 'explicit-reload-required'
        session.request('rust-analyzer/reloadWorkspace', None)
        wait_for(lambda: expand_tag(session, source, app_text, f'reloaded-{config}'))

    app = source / 'app/main.rs'
    changed = app_text + '\nfn inspect_new_edge() { addition::new_dependency(); }\n'
    session.notify('textDocument/didChange', {'textDocument': {'uri': app.as_uri(), 'version': 3},
                                             'contentChanges': [{'text': changed}]})
    where = position(app, changed, 'addition::new_dependency', 'new_dependency')
    wait_for(lambda: any(uri == unquote((source / 'added.rs').as_uri()) for uri, _
                         in locations(session.request('textDocument/definition', where))))
    assert app.read_text() == app_text

    run([*wrapper, '-DM3_RELOADED=OFF', '-DM4_CHANGED=OFF'], env)
    assert 'addition' not in manifest.read_text()
    session.request('rust-analyzer/reloadWorkspace', None)
    wait_for(lambda: expand_tag(session, source, app_text, config))
    wait_for(lambda: not locations(session.request('textDocument/definition', where)))
    return dict(watched_file=watched, graph_change=True, explicit_reload=True)
