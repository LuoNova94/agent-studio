"""Versioned tool ceilings, intersected with immutable task and review approvals."""
import json
import os
from pathlib import Path

from .contracts import PlatformError, canonical, digest, text
from .paths import permitted
from .request_schema import DEFINITIONS
from .request_validation import matches
from .storage import now
from .tools import FIELDS, WRITE_TOOLS, DISCUSSION_TOOLS


def default_policy():
    # These ceilings grant nothing by themselves: writes require the task's exact
    # file list, tests its exact argv, and publication a separately reviewed hash.
    return {'tools': sorted(FIELDS), 'read_paths': ['.'], 'write_paths': ['.'], 'test_commands': None,
            'candidate_commit': True, 'workspace_integrate': True}


def covers(prefixes, path):
    path = os.path.normcase(path).replace(os.sep, '/')
    return any(prefix == '.' or path == os.path.normcase(prefix).replace(os.sep, '/') or
               path.startswith(os.path.normcase(prefix).replace(os.sep, '/') + '/') for prefix in prefixes)


def intersect_paths(first, second):
    return sorted({path for path in first if covers(second, path)} | {path for path in second if covers(first, path)})


def intersect(first, second):
    commands = first['test_commands']
    if commands is None:
        commands = second['test_commands']
    elif second['test_commands'] is not None:
        commands = [command for command in commands if command in second['test_commands']]
    result = {'tools': sorted(set(first['tools']) & set(second['tools'])),
        'read_paths': intersect_paths(first['read_paths'], second['read_paths']),
        'write_paths': intersect_paths(first['write_paths'], second['write_paths']), 'test_commands': commands,
        'candidate_commit': first['candidate_commit'] and second['candidate_commit'],
        'workspace_integrate': first['workspace_integrate'] and second['workspace_integrate']}
    # Global Git output cannot be returned under a narrower read ceiling.
    if '.' not in result['read_paths']:
        result['tools'] = [name for name in result['tools'] if name not in {'git_diff', 'git_status'}]
    return result


class ToolPolicies:
    def __init__(self, store):
        self.store = store

    def _subject(self, project_id, agent_id):
        project = self.store.get('projects', project_id)
        if agent_id is not None and self.store.get('agents', agent_id)['project_id'] != project_id:
            raise PlatformError('FORBIDDEN', '权限设置的成员不属于当前项目')
        return project

    def _validate(self, project_id, policy):
        if not matches(DEFINITIONS['ToolPolicy'], policy) or len(policy['tools']) != len(set(policy['tools'])):
            raise PlatformError('VALIDATION_ERROR', '工具权限字段或范围无效')
        result = json.loads(canonical(policy))
        root = Path(self.store.get('projects', project_id)['repo_path'])
        for key in ('read_paths', 'write_paths'):
            result[key] = sorted({permitted(root, path).relative_to(root.resolve()).as_posix() for path in result[key]})
        result['tools'] = sorted(result['tools'])
        if result['test_commands'] is not None:
            result['test_commands'] = [[text(value, 'test_argv', 1000) for value in command] for command in result['test_commands']]
        return result

    def _record(self, project_id, agent_id=None):
        table, column, key = ('project_tool_policies', 'project_id', project_id) if agent_id is None else ('agent_tool_policies', 'agent_id', agent_id)
        row = self.store.db.execute(f'SELECT * FROM {table} WHERE {column}=? ORDER BY version DESC LIMIT 1', (key,)).fetchone()
        if row is None:
            return {'version': 0, 'policy': default_policy() if agent_id is None else None}
        try:
            policy = json.loads(row['data'])
            if policy is not None:
                policy = self._validate(project_id, policy)
            elif agent_id is None:
                raise ValueError('project policy cannot inherit')
        except (ValueError, TypeError, PlatformError):
            raise PlatformError('POLICY_CORRUPT', '已保存的权限记录无效，停止执行') from None
        return {'version': row['version'], 'policy': policy}

    def current(self, project_id, agent_id=None):
        self._subject(project_id, agent_id)
        project = self._record(project_id)
        member = self._record(project_id, agent_id) if agent_id is not None else {'version': 0, 'policy': None}
        return {'project_id': project_id, 'agent_id': agent_id, 'project': project, 'member': member,
            'effective': intersect(project['policy'], member['policy'] or default_policy()),
            'environment': {'execution': 'trusted_host', 'arbitrary_shell': False, 'network_isolated': False,
                            'task_approval_required': True, 'delivery_review_required': True}}

    def configure(self, project_id, policy, expected_version, request_id, agent_id=None):
        from .runtime import project_lock
        self._subject(project_id, agent_id)
        if type(expected_version) is not int or expected_version < 0 or policy is None and agent_id is None:
            raise PlatformError('VALIDATION_ERROR', '项目必须有明确权限上限，并提供当前版本')
        policy = self._validate(project_id, policy) if policy is not None else None
        request_id = text(request_id, 'request_id', 200)
        value = {'command': 'tool_policy.configure', 'project_id': project_id, 'agent_id': agent_id,
                 'policy': policy, 'expected_version': expected_version}
        with project_lock(self.store, project_id), self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            if self._record(project_id, agent_id)['version'] != expected_version:
                raise PlatformError('VERSION_CONFLICT', '权限设置已经改变，请刷新后再保存')
            active = self.store.db.execute("SELECT 1 FROM runs r JOIN tasks t ON t.id=r.task_id WHERE t.project_id=? "
                "AND (? IS NULL OR t.agent_id=?) AND r.state IN ('created','running','recovering','paused')",
                (project_id, agent_id, agent_id)).fetchone()
            pending = self.store.db.execute("SELECT 1 FROM deliveries WHERE project_id=? AND status IN ('prepared','executing')", (project_id,)).fetchone()
            unknown_test = self.store.db.execute("SELECT 1 FROM operations o JOIN runs r ON r.id=o.run_id JOIN tasks t ON t.id=r.task_id "
                "WHERE t.project_id=? AND o.name='integration_test' AND o.status IN ('prepared','executing','unknown')", (project_id,)).fetchone()
            if active or pending or unknown_test:
                raise PlatformError('POLICY_BUSY', '先取消受影响的未结束运行，并核对尚未结束的交付，再修改权限；原记录和代码会保留')
            if agent_id is None:
                self.store.db.execute('INSERT INTO project_tool_policies VALUES(?,?,?,?)', (project_id, expected_version + 1, canonical(policy), now()))
            else:
                self.store.db.execute('INSERT INTO agent_tool_policies VALUES(?,?,?,?,?)', (project_id, agent_id, expected_version + 1, canonical(policy), now()))
            result = self.current(project_id, agent_id)
            self.store.remember(request_id, value, canonical(result))
            return result

    def binding(self, project_id, agent_id):
        view = self.current(project_id, agent_id)
        return {'project_id': project_id, 'agent_id': agent_id, 'project_version': view['project']['version'],
                'agent_version': view['member']['version'], 'policy_hash': digest(view['effective'])}

    def run_policy(self, run):
        from .run_identity import identity
        task = self.store.get('tasks', run['task_id'])
        agent_id = identity(self.store, run)['agent_id']
        view = self.current(task['project_id'], agent_id)
        rows = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='tool.policy.bound'", (run['id'],)).fetchall()
        expected = self.binding(task['project_id'], agent_id)
        if len(rows) > 1:
            raise PlatformError('POLICY_CHANGED', '运行绑定的权限版本不一致，停止自动执行')
        # Version-zero runs made before discussion tools existed keep their exact
        # original ceiling. Recognize only that known hash, never a general subset.
        legacy = {**default_policy(), 'tools': sorted(set(FIELDS) - DISCUSSION_TOOLS)}
        if rows and json.loads(rows[0][0]) != expected:
            original = {**expected, 'policy_hash': digest(legacy)}
            if expected['project_version'] == expected['agent_version'] == 0 and json.loads(rows[0][0]) == original:
                return legacy
            raise PlatformError('POLICY_CHANGED', '运行绑定的权限版本不一致，停止自动执行')
        if not rows and (expected['project_version'] or expected['agent_version']):
            raise PlatformError('POLICY_CHANGED', '旧运行没有当前权限版本的授权，先结束旧运行再创建新尝试')
        if not rows:
            return legacy
        return view['effective']

    def approve_task(self, project_id, agent_id, paths, argv):
        policy = self.current(project_id, agent_id)['effective']
        if (not set(policy['tools']) & WRITE_TOOLS or 'test_run' not in policy['tools'] or
                policy['test_commands'] is not None and argv not in policy['test_commands'] or
                any(not covers(policy['read_paths'], path) or not covers(policy['write_paths'], path) for path in paths)):
            raise PlatformError('POLICY_DENIED', '任务的文件或测试命令超出项目与成员权限的交集')
        return policy

    def authorize(self, run, name, args):
        policy = self.run_policy(run)
        if name not in policy['tools'] or 'path' in args and (
                not covers(policy['read_paths'], args['path']) or name in WRITE_TOOLS and not covers(policy['write_paths'], args['path'])):
            raise PlatformError('POLICY_DENIED', '工具或目录超出当前运行的有效权限')
        if name in DISCUSSION_TOOLS:
            from .discussions import DiscussionService
            DiscussionService(self.store).participant(run, args.get('thread_id'))
        if name == 'test_run':
            argv = json.loads(self.store.get('tasks', run['task_id'])['test_argv'])
            if policy['test_commands'] is not None and argv not in policy['test_commands']:
                raise PlatformError('POLICY_DENIED', '测试命令不在有效权限清单中')
        return policy

    def delivery(self, run, action):
        task = self.store.get('tasks', run['task_id'])
        policy = self.approve_task(task['project_id'], task['agent_id'], json.loads(task['write_paths']), json.loads(task['test_argv']))
        if not policy[action] or '.' not in policy['read_paths']:
            raise PlatformError('POLICY_DENIED', '当前有效权限不允许此交付动作或完整候选审阅')
        return self.binding(task['project_id'], task['agent_id'])
