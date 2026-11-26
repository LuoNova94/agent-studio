"""Disposable candidate test worktrees; durable input and result bindings."""

import json
import os
import re
import sqlite3
import hashlib
from pathlib import Path

from .contracts import PlatformError, digest
from .workspace import file_inventory, git, manifest, permitted
from .native import is_link


ARGUMENTS = {"verification": "isolated-v1"}


def isolated(operation):
    return operation['name'] == 'test_run' and json.loads(operation['args']) == ARGUMENTS


def workspace(store, operation):
    if not isolated(operation) or re.fullmatch('[0-9a-f]{32}', operation['id']) is None:
        raise PlatformError('OPERATION_CONFLICT', '候选复验操作标识无效')
    return permitted(store.root, 'verification-checks/' + operation['id'])


def current(store, operation):
    root = workspace(store, operation)
    if not root.exists():
        return {'missing': True, 'files': {}}
    files = file_inventory(root)
    try:
        head = git(root, 'rev-parse', 'HEAD')
    except PlatformError as error:
        if error.code != 'GIT_ERROR':
            raise
        head = None  # construction may have been interrupted before Git completed
    return {'head': head, 'files': files}


def prepare(store, run, operation, *, fault=None):
    source = Path(run['workspace'])
    before = json.loads(operation['pre_manifest'])
    if manifest(source) != before:
        raise PlatformError('WORKSPACE_DRIFT', '候选与复验输入指纹不同，保留原代码')
    if any('symlink' in entry for entry in before['files'].values()):
        raise PlatformError('FORBIDDEN', '首版候选复验不接受符号链接')
    target = workspace(store, operation)
    if target.exists():
        raise PlatformError('WORKSPACE_DRIFT', '复验副本已存在，不覆盖原现场')
    target.parent.mkdir(exist_ok=True)
    git(source, 'worktree', 'add', '--detach', str(target), before['head'])
    if fault == 'during_verification_prepare':
        os._exit(86)
    checkout = file_inventory(target)
    if any('symlink' in entry for entry in checkout.values()):
        raise PlatformError('FORBIDDEN', '首版候选复验不接受基线中的符号链接')
    # Remove files deleted in the candidate, then copy its tracked and untracked
    # files. Only this newly reserved worktree is changed, never the candidate.
    for relative in set(checkout) - set(before['files']):
        (target / relative).unlink()
    # A removed directory can become a candidate file at the same path. Clear
    # its empty ancestors so copy2 cannot interpret that file as a directory.
    for folder, directories, _ in os.walk(target, topdown=False):
        for name in directories:
            directory = Path(folder) / name
            if not any(directory.iterdir()):
                directory.rmdir()
    from .snapshots import copy_workspace
    copy_workspace(source, target)
    if manifest(source) != before or manifest(target) != before:
        raise PlatformError('WORKSPACE_DRIFT', '构建复验副本时内容发生变化，保留现场')
    return target, before


def inputs_unchanged(before, after):
    return (isinstance(before, dict) and isinstance(before.get('files'), dict)
        and isinstance(after, dict) and isinstance(after.get('files'), dict)
        and after.get('head') == before.get('head') and all(
        after['files'].get(name) == value for name, value in before['files'].items()))


def archive_reports(store, operation, before, observed):
    root = workspace(store, operation)
    run = store.get('runs', operation['run_id'])
    project = store.get('tasks', run['task_id'])['project_id']
    reports = []
    for relative in sorted(set(observed['files']) - set(before['files'])):
        path = root / relative
        entry = observed['files'][relative]
        if (not path.resolve().is_relative_to(root) or 'symlink' in entry or
                any(is_link(parent) for parent in (path, *path.parents) if parent.is_relative_to(root))):
            raise PlatformError('FORBIDDEN', '复验报告不能通过链接读取候选外内容')
        with path.open('rb') as stream:
            content = stream.read(2_000_001)
        if len(content) > 2_000_000 or hashlib.sha256(content).hexdigest() != entry['sha256']:
            raise PlatformError('WORKSPACE_DRIFT', '归档时复验报告已发生变化')
        reports.append({'path': relative, 'artifact': store.artifacts.put(project, 'verification-report', content)})
    return reports


def evidence(store, operation):
    try:
        return _evidence(store, operation)
    except (ValueError, TypeError, KeyError, sqlite3.DatabaseError):
        raise PlatformError('OPERATION_CONFLICT', '独立复验证据格式损坏') from None


def _evidence(store, operation):
    workspace(store, operation)
    if operation['status'] != 'succeeded':
        raise PlatformError('OPERATION_CONFLICT', '独立复验尚未成功')
    rows = store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='verification.tested' "
                            "AND json_extract(payload,'$.operation_id')=?", (operation['run_id'], operation['id'])).fetchall()
    if len(rows) != 1:
        raise PlatformError('OPERATION_CONFLICT', '独立复验结果缺少唯一的输入证据')
    value = store.load_json(operation['run_id'], rows[0][0])
    before = json.loads(operation['pre_manifest'])
    if (value.get('input_hash') != digest(before) or value.get('result_hash') != digest(store.load_json(operation['run_id'], operation['result']))
            or not inputs_unchanged(before, value.get('observed', {}))):
        raise PlatformError('OPERATION_CONFLICT', '独立复验输入或结果与持久证据不一致')
    run = store.get('runs', operation['run_id'])
    project = store.get('tasks', run['task_id'])['project_id']
    for report in value.get('reports', []):
        content = store.artifacts.read(project, report['artifact'])
        entry = value['observed']['files'].get(report['path'], {})
        if report['path'] in before['files'] or hashlib.sha256(content).hexdigest() != entry.get('sha256'):
            raise PlatformError('OPERATION_CONFLICT', '复验报告与测试后指纹不一致')
    return {'operation_id': operation['id'], 'input_hash': value['input_hash'],
            'result_hash': value['result_hash'], 'workspace': 'verification-checks/' + operation['id']}
