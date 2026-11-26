"""Immutable Run ownership and approved inputs, separate from mutable Task state."""
import json

from .contracts import PlatformError, digest


def task_inputs(task):
    return {key: task[key] for key in ('id', 'project_id', 'revision_id', 'goal', 'test_argv', 'write_paths')}


def _legacy(store, run):
    task = store.get('tasks', run['task_id'])
    rows = store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='tool.policy.bound'", (run['id'],)).fetchall()
    if len(rows) > 1:
        raise ValueError('duplicate policy binding')
    agent = store.load_json(run['id'], rows[0][0])['agent_id'] if rows else task['agent_id']
    profile = store.db.execute('SELECT data FROM profiles WHERE agent_id=? AND version=?', (agent, run['profile_version'])).fetchone()
    return {'run_id': run['id'], 'agent_id': agent, 'profile_version': run['profile_version'],
            'profile_hash': digest(json.loads(profile[0])), 'task': task_inputs(task),
            'task_version': None, 'dependencies': None, 'legacy': True}


def identity(store, run):
    try:
        rows = store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='run.identity.bound'", (run['id'],)).fetchall()
        if not rows:
            return _legacy(store, run)
        if len(rows) != 1:
            raise ValueError('duplicate identity')
        payload = store.load_json(run['id'], rows[0][0])
        data = payload['data']
        if (payload['schema_version'] != 1 or digest(data) != payload['hash'] or
                set(data) != {'run_id', 'agent_id', 'profile_version', 'profile_hash', 'task', 'task_version', 'dependencies', 'legacy'} or
                data['run_id'] != run['id'] or data['task']['id'] != run['task_id'] or
                data['profile_version'] != run['profile_version']):
            raise ValueError('identity hash/schema')
        task = store.get('tasks', run['task_id'])
        agent = store.get('agents', data['agent_id'])
        profile = store.db.execute('SELECT data FROM profiles WHERE agent_id=? AND version=?', (data['agent_id'], run['profile_version'])).fetchone()
        if (data['task']['project_id'] != task['project_id'] or agent['project_id'] != task['project_id'] or
                digest(json.loads(profile[0])) != data['profile_hash']):
            raise ValueError('identity profile/project')
        return data
    except (KeyError, TypeError, ValueError, IndexError) as error:
        raise PlatformError('RUN_BINDING_INVALID', '运行身份绑定缺失、重复或与原始配置不一致') from error


def bind(store, run, dependencies):
    task = store.get('tasks', run['task_id'])
    data = _legacy(store, run)
    data.update(task_version=task['version'], dependencies=dependencies, legacy=False)
    store.event(run['id'], 'run.identity.bound', {'schema_version': 1, 'data': data, 'hash': digest(data)})


def freeze_legacy(store, task_id):
    # Called before supported Task mutation, while its original scope is known.
    for run in store.db.execute('SELECT * FROM runs WHERE task_id=?', (task_id,)).fetchall():
        data = identity(store, run)
        if not store.db.execute("SELECT 1 FROM events WHERE run_id=? AND type='run.identity.bound'", (run['id'],)).fetchone():
            store.event(run['id'], 'run.identity.bound', {'schema_version': 1, 'data': data, 'hash': digest(data)})


def require_run_binding(store, run):
    from .planning import require_dependencies
    data = identity(store, run)
    if store.db.execute('SELECT 1 FROM runs WHERE task_id=? AND rowid>(SELECT rowid FROM runs WHERE id=?)',
                        (run['task_id'], run['id'])).fetchone():
        raise PlatformError('RUN_SUPERSEDED', '任务已有更新尝试，旧候选只能查看历史，不能执行或交付')
    task = store.get('tasks', run['task_id'])
    if task['agent_id'] != data['agent_id'] or task_inputs(task) != data['task']:
        raise PlatformError('RUN_BINDING_CHANGED', '任务负责人或批准范围已改变，旧运行不能继续执行或交付')
    facts = require_dependencies(store, run['task_id'], base_head=run['base_head'])
    if data['dependencies'] is not None and data['dependencies'] != facts:
        raise PlatformError('RUN_BINDING_CHANGED', '依赖验收事实已改变，需要重新批准新尝试')
    from .discussions import DiscussionService
    decisions = DiscussionService(store)
    if decisions.bound_references(run) != decisions.run_references(task['project_id'], task['id']):
        raise PlatformError('RUN_BINDING_CHANGED', '正式决策已经改变，旧运行保留原上下文，需要明确批准新尝试')
    from .orchestration import member_match, requirements_for
    rows = store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='dispatch.authorized'", (run['id'],)).fetchall()
    if rows:
        if len(rows) != 1:
            raise PlatformError('RUN_BINDING_INVALID', '运行分派授权重复')
        authorization = store.load_json(run['id'], rows[0][0])
        matched = member_match(store, task, store.get('agents', data['agent_id']), profile_version=run['profile_version'])
        if (authorization.get('task_version') != data['task_version'] or
                authorization.get('requirements') != requirements_for(store, task['id']) or
                authorization.get('member') != matched or not matched['eligible']):
            raise PlatformError('RUN_BINDING_CHANGED', '分派要求或原负责人资格已改变，停止执行')
    from .learning import LearningService
    LearningService(store).run_context(run)
    return data
