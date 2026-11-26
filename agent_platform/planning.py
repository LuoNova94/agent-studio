"""Versioned task dependencies; execution requires accepted engineering evidence."""
import json

from .contracts import PlatformError, canonical, digest, text
from .storage import now
from .workspace import git


class TaskPlanning:
    def __init__(self, store):
        self.store = store

    def _task(self, project_id, task_id):
        task = self.store.get('tasks', task_id)
        if task['project_id'] != project_id:
            raise PlatformError('FORBIDDEN', '任务不属于当前项目')
        return task

    def dependencies(self, project_id, task_id):
        self._task(project_id, task_id)
        return [dict(row) for row in self.store.db.execute(
            'SELECT depends_on_task_id,created_at FROM task_dependencies WHERE project_id=? AND task_id=? ORDER BY depends_on_task_id',
            (project_id, task_id))]

    def assign(self, project_id, task_id, agent_id, expected_version, request_id):
        from .runtime import project_lock, task_lock
        from .policies import ToolPolicies
        from .run_identity import freeze_legacy
        request_id = text(request_id, 'request_id', 200)
        if type(expected_version) is not int or expected_version < 1:
            raise PlatformError('VALIDATION_ERROR', '需要任务的准确版本')
        self._task(project_id, task_id)
        value = {'command': 'task.assign', 'project_id': project_id, 'task_id': task_id,
                 'agent_id': agent_id, 'expected_version': expected_version}
        with project_lock(self.store, project_id), task_lock(self.store, task_id), self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            task = self._task(project_id, task_id)
            agent = self.store.get('agents', agent_id)
            if agent['project_id'] != project_id or agent['status'] != 'active':
                raise PlatformError('FORBIDDEN', '负责人必须是同项目的活动成员')
            if task['version'] != expected_version:
                raise PlatformError('VERSION_CONFLICT', '任务版本已改变，请重新核对改派')
            if task['state'] != 'ready' or self.store.db.execute(
                    "SELECT 1 FROM runs WHERE task_id=? AND state IN ('created','running','recovering','paused')", (task_id,)).fetchone():
                raise PlatformError('RUN_BUSY', '只能改派没有活动运行的 ready 任务')
            if self.store.db.execute("SELECT 1 FROM deliveries d JOIN runs r ON r.id=d.run_id WHERE r.task_id=? AND d.status IN ('prepared','executing')", (task_id,)).fetchone() or self.store.db.execute(
                    "SELECT 1 FROM operations o JOIN runs r ON r.id=o.run_id WHERE r.task_id=? AND o.status IN ('prepared','executing','unknown')", (task_id,)).fetchone():
                raise PlatformError('UNKNOWN_TOOL_OUTCOME', '先核对尚未结束的工具和交付')
            ToolPolicies(self.store).approve_task(project_id, agent_id, json.loads(task['write_paths']), json.loads(task['test_argv']))
            from .orchestration import require_member
            require_member(self.store, {**dict(task), 'agent_id': agent_id})
            freeze_legacy(self.store, task_id)
            changed = task['agent_id'] != agent_id
            if changed:
                self.store.db.execute('UPDATE tasks SET agent_id=?,version=version+1 WHERE id=?', (agent_id, task_id))
                self.store.db.execute('INSERT INTO task_events VALUES(?,?,?,?,?)',
                    (task_id, expected_version + 1, task['state'], task['state'], 'assigned from ' + task['agent_id'] + ' to ' + agent_id))
            result = {'task_id': task_id, 'agent_id': agent_id, 'version': expected_version + int(changed)}
            self.store.remember(request_id, value, canonical(result))
            return result

    def add_dependency(self, project_id, task_id, depends_on_task_id, expected_version, request_id):
        from .runtime import project_lock, task_lock
        request_id = text(request_id, 'request_id', 200)
        if type(expected_version) is not int or expected_version < 1:
            raise PlatformError('VALIDATION_ERROR', '需要任务的准确版本')
        self._task(project_id, task_id)
        self._task(project_id, depends_on_task_id)
        value = {'command': 'task.dependency.add', 'project_id': project_id, 'task_id': task_id,
                 'depends_on_task_id': depends_on_task_id, 'expected_version': expected_version}
        with project_lock(self.store, project_id), task_lock(self.store, task_id), self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            task = self._task(project_id, task_id)
            if task['version'] != expected_version:
                raise PlatformError('VERSION_CONFLICT', '任务版本已改变，请重新核对依赖')
            if task['state'] != 'ready' or self.store.db.execute(
                    "SELECT 1 FROM runs WHERE task_id=? AND state IN ('created','running','recovering','paused')", (task_id,)).fetchone():
                raise PlatformError('RUN_BUSY', '只能修改没有活动运行的 ready 任务依赖')
            cycle = task_id == depends_on_task_id or self.store.db.execute(
                'WITH RECURSIVE reachable(id) AS (SELECT ? UNION SELECT d.depends_on_task_id '
                'FROM task_dependencies d JOIN reachable r ON d.task_id=r.id WHERE d.project_id=?) '
                'SELECT 1 FROM reachable WHERE id=?', (depends_on_task_id, project_id, task_id)).fetchone()
            if cycle:
                raise PlatformError('DEPENDENCY_CYCLE', '任务不能依赖自身或形成依赖环')
            exists = self.store.db.execute('SELECT 1 FROM task_dependencies WHERE task_id=? AND depends_on_task_id=?',
                                           (task_id, depends_on_task_id)).fetchone()
            if not exists:
                self.store.db.execute('INSERT INTO task_dependencies VALUES(?,?,?,?)',
                                      (project_id, task_id, depends_on_task_id, now()))
                self.store.db.execute('UPDATE tasks SET version=version+1 WHERE id=?', (task_id,))
                self.store.db.execute('INSERT INTO task_events VALUES(?,?,?,?,?)',
                    (task_id, expected_version + 1, task['state'], task['state'], 'added dependency ' + depends_on_task_id))
            response = {'task_id': task_id, 'depends_on_task_id': depends_on_task_id,
                        'version': expected_version + (0 if exists else 1), 'created': not bool(exists)}
            self.store.remember(request_id, value, canonical(response))
            return response


def require_dependencies(store, task_id, *, base_head=None):
    dependencies = store.db.execute('SELECT depends_on_task_id FROM task_dependencies WHERE task_id=? ORDER BY depends_on_task_id', (task_id,)).fetchall()
    if not dependencies:
        return []
    from .integration import DeliveryService
    from .recovery import verify_checkpoint
    task = store.get('tasks', task_id)
    facts = []
    for dependency in dependencies:
        prerequisite = store.get('tasks', dependency[0])
        if prerequisite['project_id'] != task['project_id']:
            raise PlatformError('DEPENDENCY_EVIDENCE_INVALID', '依赖任务的项目归属不一致')
        if prerequisite['state'] != 'completed':
            raise PlatformError('DEPENDENCY_BLOCKED', '依赖任务尚未完成受控集成与验收')
        rows = store.db.execute("SELECT d.id,d.run_id FROM deliveries d JOIN runs r ON r.id=d.run_id "
            "WHERE r.task_id=? AND d.kind='integrate' AND d.status='completed' ORDER BY d.created_at DESC", (prerequisite['id'],)).fetchall()
        if not rows:
            raise PlatformError('DEPENDENCY_EVIDENCE_INVALID', '依赖任务缺少已完成集成的工程证据')
        try:
            row, args = DeliveryService(store)._load(rows[0]['id'])
            verify_checkpoint(store, row['run_id'])
            result = store.load_json(row['run_id'], row['result'])
            tested = result['test']
            if (tested['exit_code'] != 0 or tested['timed_out'] or tested.get('interrupted') or tested.get('code') or
                    result['commit'] != args['commit'] or result['run_id'] != row['run_id']):
                raise ValueError('dependency acceptance')
            repo = store.get('projects', task['project_id'])['repo_path']
            if git(repo, 'cat-file', '-t', result['commit']) != 'commit':
                raise ValueError('dependency commit')
            git(repo, 'merge-base', '--is-ancestor', result['commit'], 'refs/heads/' + result['target_branch'])
        except (PlatformError, ValueError, KeyError, TypeError) as error:
            raise PlatformError('DEPENDENCY_EVIDENCE_INVALID', '依赖的集成、测试、检查点或目标分支证据失效') from error
        try:
            git(repo, 'merge-base', '--is-ancestor', result['commit'], base_head or 'HEAD')
        except PlatformError as error:
            raise PlatformError('DEPENDENCY_BASE_MISMATCH', '本任务采用的基线不包含已验收依赖，请核对项目分支') from error
        facts.append({'task_id': prerequisite['id'], 'revision_id': prerequisite['revision_id'],
                      'task_version': prerequisite['version'], 'delivery_id': row['id'], 'run_id': row['run_id'],
                      'commit': result['commit'], 'result_hash': digest(result)})
    return facts
