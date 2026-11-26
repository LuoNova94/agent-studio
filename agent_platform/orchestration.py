"""Match declared capabilities and reserve authorized work through Harness only."""
import json

from .contracts import PlatformError, canonical, digest, text, MATCH_SKILL_LIMIT, MATCH_DIRECTION_LIMIT
from .planning import TaskPlanning
from .policies import ToolPolicies
from .storage import now


def validate_requirements(value):
    if not isinstance(value, dict) or set(value) != {'direction', 'skills'}:
        raise PlatformError('VALIDATION_ERROR', '能力要求需要 direction 和 skills')
    direction = None if value['direction'] is None else text(value['direction'], 'direction', MATCH_DIRECTION_LIMIT).casefold()
    if direction is not None and len(direction) > MATCH_DIRECTION_LIMIT:
        raise PlatformError('VALIDATION_ERROR', '归一后的方向文本超出上限')
    if not isinstance(value['skills'], list) or len(value['skills']) > 100:
        raise PlatformError('VALIDATION_ERROR', '技能要求需要最多 100 个技能 ID')
    skills = sorted({text(skill, 'skill.id', MATCH_SKILL_LIMIT).casefold() for skill in value['skills']})
    if any(len(skill) > MATCH_SKILL_LIMIT for skill in skills):
        raise PlatformError('VALIDATION_ERROR', '归一后的技能 ID 超出上限')
    return {'direction': direction, 'skills': skills}


def requirements_for(store, task_id):
    row = store.db.execute('SELECT data FROM task_requirements WHERE task_id=?', (task_id,)).fetchone()
    return validate_requirements(json.loads(row[0])) if row else {'direction': None, 'skills': []}


def member_match(store, task, agent, *, profile_version=None):
    requirements = requirements_for(store, task['id'])
    version = agent['version'] if profile_version is None else profile_version
    profile = json.loads(store.db.execute('SELECT data FROM profiles WHERE agent_id=? AND version=?', (agent['id'], version)).fetchone()[0])
    gaps = []
    if agent['status'] != 'active':
        gaps.append('AGENT_INACTIVE')
    if requirements['direction'] is not None and requirements['direction'] != profile['direction'].casefold():
        gaps.append('DIRECTION_MISMATCH')
    missing = sorted(set(requirements['skills']) - {node['id'].casefold() for node in profile['skills']})
    if missing:
        gaps.append('SKILLS_MISSING')
    try:
        ToolPolicies(store).approve_task(task['project_id'], agent['id'], json.loads(task['write_paths']), json.loads(task['test_argv']))
    except PlatformError as error:
        if error.code != 'POLICY_DENIED':
            raise
        gaps.append(error.code)
    return {'agent_id': agent['id'], 'profile_version': version, 'profile_hash': digest(profile),
            'eligible': not gaps, 'gaps': gaps, 'missing_skills': missing}


def require_member(store, task, *, profile_version=None):
    agent = store.get('agents', task['agent_id'])
    if agent['project_id'] != task['project_id']:
        raise PlatformError('FORBIDDEN', '负责人不属于任务项目')
    match = member_match(store, task, agent, profile_version=profile_version)
    if not match['eligible']:
        code = 'POLICY_DENIED' if 'POLICY_DENIED' in match['gaps'] else 'CAPABILITY_GAP'
        raise PlatformError(code, '当前负责人不满足活动状态、方向、技能或实际权限要求')
    return match


def capacity_for(store, project_id):
    store.get('projects', project_id)
    row = store.db.execute('SELECT version,max_active FROM dispatch_limits WHERE project_id=? ORDER BY version DESC LIMIT 1', (project_id,)).fetchone()
    active = store.db.execute("SELECT count(*) FROM runs r JOIN tasks t ON t.id=r.task_id WHERE t.project_id=? AND r.state IN ('created','running','recovering','paused')", (project_id,)).fetchone()[0]
    return {'project_id': project_id, 'version': row['version'] if row else 0,
            'max_active': row['max_active'] if row else 1, 'active': active}


def require_capacity(store, project_id):
    capacity = capacity_for(store, project_id)
    if capacity['active'] >= capacity['max_active']:
        raise PlatformError('DISPATCH_CAPACITY', '项目并发名额已占用；暂停或中断的运行也保留名额')
    if store.db.execute("SELECT 1 FROM operations o JOIN runs r ON r.id=o.run_id JOIN tasks t ON t.id=r.task_id WHERE t.project_id=? AND (o.status='unknown' OR r.state IN ('completed','failed','cancelled') AND o.status IN ('prepared','executing'))", (project_id,)).fetchone():
        raise PlatformError('UNKNOWN_TOOL_OUTCOME', '先核对项目尚未结束的工具，再分派新任务')


class Orchestrator:
    def __init__(self, store):
        self.store = store
        self.planning = TaskPlanning(store)

    def capacity(self, project_id):
        return capacity_for(self.store, project_id)

    def request_integration(self, project_id, run_id, target_branch, expected_version, request_id):
        from .integration_queue import IntegrationCoordinator
        return IntegrationCoordinator(self.store).request(project_id, run_id, target_branch, expected_version, request_id)

    def reconcile(self, project_id):
        from .integration_queue import IntegrationCoordinator
        return {'capacity': self.capacity(project_id), 'integrations': IntegrationCoordinator(self.store).reconcile(project_id)}

    def configure_capacity(self, project_id, max_active, expected_version, request_id):
        from .runtime import project_lock
        request_id = text(request_id, 'request_id', 200)
        if type(max_active) is not int or not 1 <= max_active <= 8 or type(expected_version) is not int or expected_version < 0:
            raise PlatformError('VALIDATION_ERROR', '并发上限需为 1—8，且需要当前配置版本')
        value = {'command': 'dispatch.capacity', 'project_id': project_id, 'max_active': max_active, 'expected_version': expected_version}
        with project_lock(self.store, project_id), self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            current = capacity_for(self.store, project_id)
            if current['version'] != expected_version:
                raise PlatformError('VERSION_CONFLICT', '并发配置已改变，请刷新')
            if current['active'] > max_active:
                raise PlatformError('DISPATCH_CAPACITY', '不能将上限降至现有未结束运行数以下')
            self.store.db.execute('INSERT INTO dispatch_limits VALUES(?,?,?,?)', (project_id, expected_version + 1, max_active, now()))
            result = capacity_for(self.store, project_id)
            self.store.remember(request_id, value, canonical(result))
            return result

    def requirements(self, project_id, task_id, requirements, expected_version, request_id):
        from .runtime import project_lock, task_lock
        request_id = text(request_id, 'request_id', 200)
        requirements = validate_requirements(requirements)
        if type(expected_version) is not int or expected_version < 1:
            raise PlatformError('VALIDATION_ERROR', '需要任务的准确版本')
        self.planning._task(project_id, task_id)
        value = {'command': 'task.requirements', 'project_id': project_id, 'task_id': task_id,
                 'requirements': requirements, 'expected_version': expected_version}
        with project_lock(self.store, project_id), task_lock(self.store, task_id), self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            task = self.planning._task(project_id, task_id)
            if task['version'] != expected_version:
                raise PlatformError('VERSION_CONFLICT', '任务版本已改变，请刷新')
            if task['state'] != 'ready' or self.store.db.execute("SELECT 1 FROM runs WHERE task_id=? AND state IN ('created','running','recovering','paused')", (task_id,)).fetchone():
                raise PlatformError('RUN_BUSY', '只能修改没有活动运行的 ready 任务要求')
            self.store.db.execute('INSERT INTO task_requirements VALUES(?,?) ON CONFLICT(task_id) DO UPDATE SET data=excluded.data', (task_id, canonical(requirements)))
            self.store.db.execute('UPDATE tasks SET version=version+1 WHERE id=?', (task_id,))
            self.store.db.execute('INSERT INTO task_events VALUES(?,?,?,?,?)', (task_id, expected_version + 1, 'ready', 'ready', canonical(value)))
            result = {'task_id': task_id, 'version': expected_version + 1, 'requirements': requirements}
            self.store.remember(request_id, value, canonical(result))
            return result

    def plan(self, project_id, task_id):
        task = self.planning._task(project_id, task_id)
        members = [member_match(self.store, task, row) for row in self.store.db.execute('SELECT * FROM agents WHERE project_id=? ORDER BY id', (project_id,))]
        return {'task_id': task_id, 'task_version': task['version'], 'agent_id': task['agent_id'],
                'requirements': requirements_for(self.store, task_id), 'members': members,
                'capability_available': any(row['eligible'] for row in members), 'capacity': self.capacity(project_id)}

    def abandon_preparation(self, project_id, run_id, *, processes_stopped, reason, request_id):
        from .runtime import project_lock, task_lock
        from .run_identity import identity
        if processes_stopped is not True:
            raise PlatformError('VALIDATION_ERROR', '必须先确认准备进程及其子进程已停止')
        reason = text(reason, 'reason', 2000)
        request_id = text(request_id, 'request_id', 200)
        run = self.store.get('runs', run_id)
        self.planning._task(project_id, run['task_id'])
        value = {'command': 'dispatch.abandon_preparation', 'project_id': project_id, 'run_id': run_id,
                 'processes_stopped': True, 'reason': reason}
        with project_lock(self.store, project_id), task_lock(self.store, run['task_id']), self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            run = self.store.get('runs', run_id)
            task = self.planning._task(project_id, run['task_id'])
            allowed_events = {'tool.policy.bound', 'run.identity.bound', 'dispatch.authorized', 'model.configured', 'project.decisions.bound', 'experience.bound',
                              'run.control.requested', 'run.recovering', 'run.paused'}
            events = {row[0] for row in self.store.db.execute('SELECT type FROM events WHERE run_id=?', (run_id,))}
            if (run['state'] not in {'created', 'paused'} or task['state'] not in {'ready', 'paused', 'blocked'} or
                    run['steps'] != 0 or run['expected_manifest'] != '{}' or self.store.load_json(run_id, run['transcript']) != [] or
                    'run.identity.bound' not in events or not events <= allowed_events or
                    self.store.db.execute('SELECT 1 FROM checkpoints WHERE run_id=?', (run_id,)).fetchone() or
                    self.store.db.execute('SELECT 1 FROM operations WHERE run_id=?', (run_id,)).fetchone() or
                    self.store.db.execute('SELECT 1 FROM deliveries WHERE run_id=?', (run_id,)).fetchone()):
                raise PlatformError('INVALID_TRANSITION', '只允许放弃尚无检查点、模型或工具执行的准备预留；其他运行使用正常恢复核对')
            identity(self.store, run)
            self.store.db.execute("UPDATE runs SET state='cancelled' WHERE id=?", (run_id,))
            if task['state'] == 'ready':
                self.store.transition(task['id'], 'running', 'acquired incomplete preparation for explicit abandonment')
            self.store.transition(task['id'], 'paused', 'preparation explicitly abandoned; original workspace retained')
            self.store.event(run_id, 'run.preparation.abandoned', value)
            self.store.checkpoint(run_id)
            result = {'run_id': run_id, 'task_id': task['id'], 'state': 'cancelled'}
            self.store.remember(request_id, value, canonical(result))
            return result

    def dispatch(self, project_id, task_id, expected_version, profile_version, request_id, *, adapter='deepseek', model_config=None, **budget):
        from .runtime import Harness
        self.planning._task(project_id, task_id)
        request_id = text(request_id, 'request_id', 200)
        if adapter == 'deepseek' and model_config is None:
            raise PlatformError('MODEL_NOT_CONFIGURED', '分派真实模型运行需要明确的项目模型配置快照')
        harness = Harness(self.store)
        run = harness.start(task_id, adapter, request_id=request_id,
                            model_config=model_config, expected_task_version=expected_version,
                            expected_profile_version=profile_version, **budget)
        harness.queue_execution(run, 'dispatch-execute-' + digest({'request_id': request_id}))
        return run
