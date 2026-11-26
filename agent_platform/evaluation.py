"""Independent, append-only evaluations bound to exact engineering evidence."""
import json
import hashlib
from pathlib import Path

from .contracts import PlatformError, canonical, digest, text
from .evaluation_checks import CHECK_KINDS, execute_checks, validate_commands
from .evaluation_model import BUNDLE_LIMIT, RUBRIC, validate_report, verdict
from .runtime import Harness, project_lock, task_lock
from .storage import now, uid
from .workspace import git, manifest


def _check_reservation(request_id):
    return 'evaluation.checks:' + digest(request_id)


class EvaluationService:
    def __init__(self, store):
        self.store = store

    def _run(self, project_id, run_id):
        run = self.store.get('runs', run_id)
        task = self.store.get('tasks', run['task_id'])
        if task['project_id'] != project_id:
            raise PlatformError('FORBIDDEN', '评价不属于当前项目')
        return run, task

    def _capture(self, project_id, run_id):
        from .integration import DeliveryService, git_data
        from .run_identity import identity
        from .verification import evidence
        run, task = self._run(project_id, run_id)
        if run['state'] not in {'completed', 'failed', 'cancelled', 'paused'}:
            raise PlatformError('RUN_BUSY', '先结束执行并核对工具结果，再请求独立评价')
        harness = Harness(self.store)
        harness._verify_checkpoint(run_id)
        harness._assert_workspace(run)
        DeliveryService(self.store)._binding(run)
        if self.store.db.execute("SELECT 1 FROM operations WHERE run_id=? AND status IN ('prepared','executing','unknown')",
                                 (run_id,)).fetchone():
            raise PlatformError('UNKNOWN_TOOL_OUTCOME', '先核对结果未知的工具')
        snapshot = manifest(Path(run['workspace']))
        audit, tests = [], None
        for event in self.store.db.execute('SELECT * FROM events WHERE run_id=? ORDER BY sequence', (run_id,)):
            if event['type'].startswith('evaluation.') or event['type'] in {
                    'workspace.relocated', 'checkpoint.created', 'run.state.saved', 'experience.lifecycle'}:
                continue
            payload = self.store.load_json(run_id, event['payload'])
            def public(value):
                if isinstance(value, dict):
                    return {key: public(item) for key, item in value.items() if key != 'credential_ref'}
                if isinstance(value, list):
                    return [public(item) for item in value]
                return value
            audit.append({'id': event['id'], 'type': event['type'], 'hash': digest(payload), 'data': public(payload)})
            if event['type'] == 'verification.tested':
                operation = self.store.get('operations', payload['operation_id'])
                if (operation['run_id'] == run_id and operation['status'] == 'succeeded' and
                        json.loads(operation['pre_manifest'])['files'] == snapshot['files']):
                    evidence(self.store, operation)
                    tests = {'result': self.store.load_json(run_id, operation['result']),
                             'source_event': event['id'], 'snapshot': json.loads(operation['pre_manifest'])}
            if event['type'] == 'verification.completed':
                operation = self.store.get('operations', payload['verification']['operation_id'])
                if (operation['run_id'] != run_id or evidence(self.store, operation) != payload['verification'] or
                        payload['test'] != self.store.load_json(run_id, operation['result'])):
                    raise PlatformError('EVALUATION_CORRUPT', '独立测试来源不一致')
                if payload['snapshot']['files'] == snapshot['files']:
                    tests = {'result': payload['test'], 'source_event': event['id'], 'snapshot': payload['snapshot']}
        integration = None
        for row in self.store.db.execute("SELECT id FROM deliveries WHERE run_id=? AND kind='integrate' AND status='completed' ORDER BY created_at,id", (run_id,)):
            delivery, args = DeliveryService(self.store)._load(row['id'])
            result = self.store.load_json(run_id, delivery['result'])
            if result['commit'] != args['commit'] or result['run_id'] != run_id:
                raise PlatformError('EVALUATION_CORRUPT', '集成证据来源不一致')
            integration = {'delivery_id': delivery['id'], 'commit': result['commit'],
                'target_branch': result['target_branch'], 'result_hash': digest(result)}
            repo = self.store.get('projects', project_id)['repo_path']
            target = DeliveryService(self.store)._target(repo, result['target_branch'])
            if target['head'] != result['commit']:
                raise PlatformError('EVALUATION_STALE', '目标分支已改变，请针对新快照请求评价')
            snapshot = result['evidence']['snapshot']
            if target['manifest'] is not None and target['manifest'] != snapshot:
                raise PlatformError('EVALUATION_STALE', '集成后代码与被测快照不一致')
            tests = {'result': result['test'], 'delivery_id': delivery['id'], 'snapshot': snapshot}
        revision = self.store.get('revisions', task['revision_id'])
        diff_args = [run['base_head'], integration['commit']] if integration else [run['base_head']]
        diff = git(Path(run['workspace']), 'diff', '--no-ext-diff', '--no-textconv', *diff_args)
        code, unavailable = {}, []
        for name, entry in sorted(snapshot['files'].items()):
            parts = Path(name).parts
            # Keep the evidence keys of historical integrated evaluations stable.
            if not integration:
                parts = tuple(part.casefold() for part in parts)
            if any(part.startswith('.env') or part == '.git' for part in parts):
                unavailable.append(name)
                continue
            if integration:
                raw = git_data(repo, 'show', integration['commit'] + ':' + name)
            else:
                from .workspace import permitted
                raw = permitted(Path(run['workspace']), name, allow_hidden=True).read_bytes()
            if hashlib.sha256(raw).hexdigest() != entry.get('sha256'):
                raise PlatformError('EVALUATION_STALE', '读取时源文件与快照指纹不一致')
            try:
                content = raw.decode('utf-8')
                if '\x00' in content:
                    raise UnicodeError()
                code[name] = {'sha256': entry['sha256'], 'content': content}
            except UnicodeError:
                unavailable.append(name)
            if len(canonical(code).encode()) > BUNDLE_LIMIT - 20000:
                raise PlatformError('EVALUATION_LIMIT', '完整源码超过单次评价上限，请拆分任务')
        result = {'task': {'id': task['id'], 'version': task['version'], 'goal': task['goal'],
                    'revision_id': task['revision_id'], 'approved_spec': revision['spec'],
                    'test_argv': json.loads(task['test_argv']), 'write_paths': json.loads(task['write_paths'])},
                  'identity': identity(self.store, run), 'snapshot': snapshot,
                  'tests': tests, 'diff': diff, 'code': code, 'unavailable_code': unavailable,
                  'audit': audit, 'integration': integration}
        if len(canonical(result).encode()) > BUNDLE_LIMIT - 20000:
            raise PlatformError('EVALUATION_LIMIT', '完整评价证据超过上限，请拆分任务')
        return result

    def run_checks(self, project_id, run_id, request_id, commands, *, stop_check=None):
        from .policies import ToolPolicies

        request_id = text(request_id, 'request_id', 200)
        validate_commands(commands)
        run, task = self._run(project_id, run_id)
        owner = {'project_id': project_id, 'run_id': run_id}
        intent = {'command': 'evaluation.checks', **owner, 'commands': commands}
        reservation = _check_reservation(request_id)
        with project_lock(self.store, project_id), task_lock(self.store, task['id']):
            subject = self._capture(project_id, run_id)
            with self.store.transaction():
                previous = self.store.receipt(reservation, intent)
                if not previous:
                    if self.store.db.execute('SELECT 1 FROM receipts WHERE request_id=?', (request_id,)).fetchone():
                        raise PlatformError('REQUEST_CONFLICT', '该请求编号已用于其他操作')
                    policy = ToolPolicies(self.store).current(project_id, subject['identity']['agent_id'])['effective']
                    if ('test_run' not in policy['tools'] or policy['test_commands'] is not None and
                            any(argv not in policy['test_commands'] for argv in commands.values())):
                        raise PlatformError('POLICY_DENIED', '独立检查命令超出项目与成员的有效权限')
                    approval = {'id': request_id, 'subject_hash': digest(subject), 'commands': commands, 'policy_hash': digest(policy)}
                    self.store.remember(reservation, intent, canonical(owner))
                    self.store.event(run_id, 'evaluation.checks.requested', approval)
            if previous:
                self._with_checks(subject, run_id, request_id)
                return {'run_id': run_id, 'request_id': request_id}
            repo = Path(self.store.get('projects', project_id)['repo_path'])
            reports = execute_checks(Path(run['workspace']), repo, subject, commands, stop_check)
            if digest(self._capture(project_id, run_id)) != approval['subject_hash']:
                raise PlatformError('EVALUATION_STALE', '独立检查期间评价输入已变化，请重新批准')
            with self.store.transaction():
                self.store.event(run_id, 'evaluation.checks.completed',
                    {'id': request_id, 'approval_hash': digest(approval), 'result_hash': digest(reports), 'reports': reports})
        return {'run_id': run_id, 'request_id': request_id}

    def _with_checks(self, subject, run_id, request_id):
        if request_id is None:
            return subject
        approval = self._event(run_id, 'evaluation.checks.requested', request_id)
        completed = self._event(run_id, 'evaluation.checks.completed', request_id)
        if approval is None or completed is None:
            raise PlatformError('EVALUATION_CHECK_UNSETTLED', '独立检查缺少完成记录，请核对后重新批准')
        if (completed['approval_hash'] != digest(approval) or completed['result_hash'] != digest(completed['reports']) or
                completed['reports'].keys() != approval['commands'].keys()):
            raise PlatformError('EVALUATION_CORRUPT', '独立检查结果与批准命令不一致')
        if approval['subject_hash'] != digest(subject):
            raise PlatformError('EVALUATION_STALE', '独立检查的代码或批准范围已改变')
        return {**subject, 'checks': {'request_id': request_id, 'commands': approval['commands'],
                                    'reports': completed['reports']}}

    def prepare(self, project_id, run_id, request_id, *, required_checks=None, model_version=None,
                parent_id=None, appeal_reason=None, check_request_id=None):
        from .settings import ModelSettings
        required_checks = ['tests'] if required_checks is None else required_checks
        if (not isinstance(required_checks, list) or not required_checks or 'tests' not in required_checks or
                any(not isinstance(item, str) or item not in ('tests', *CHECK_KINDS) for item in required_checks) or
                len(set(required_checks)) != len(required_checks)):
            raise PlatformError('VALIDATION_ERROR', '评价检查必须包含测试，另可要求构建、类型和静态检查')
        if (parent_id is None) != (appeal_reason is None):
            raise PlatformError('VALIDATION_ERROR', '复核需要原评价和补充证据或理由')
        if appeal_reason is not None:
            appeal_reason = text(appeal_reason, 'appeal_reason', 10000)
        value = {'command': 'evaluation.prepare', 'project_id': project_id, 'run_id': run_id,
                 'required_checks': required_checks, 'model_version': model_version,
                 'parent_id': parent_id, 'appeal_reason': appeal_reason}
        if check_request_id is not None:
            check_request_id = text(check_request_id, 'check_request_id', 200)
            value['check_request_id'] = check_request_id
        request_id = text(request_id, 'request_id', 200)
        run, _ = self._run(project_id, run_id)
        with project_lock(self.store, project_id), task_lock(self.store, run['task_id']), self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            reservation = self.store.db.execute('SELECT result FROM receipts WHERE request_id=?',
                                                (_check_reservation(request_id),)).fetchone()
            if reservation and (check_request_id != request_id or
                                json.loads(reservation['result']) != {'project_id': project_id, 'run_id': run_id}):
                raise PlatformError('REQUEST_CONFLICT', '该请求编号已经绑定到另一项独立检查')
            subject = self._with_checks(self._capture(project_id, run_id), run_id, check_request_id)
            if check_request_id is not None and set(required_checks) - {'tests'} != subject['checks']['commands'].keys():
                raise PlatformError('VALIDATION_ERROR', '命令必须与所有选中的额外检查匹配')
            prior = None
            if parent_id:
                parent, prior = self._load(project_id, parent_id)
                if parent['run_id'] != run_id or prior is None:
                    raise PlatformError('FORBIDDEN', '复核只能引用同一运行的已完成评价')
            config = ModelSettings(self.store).snapshot(project_id, model_version) if model_version is not None else None
            data = {'subject': subject, 'rubric': RUBRIC, 'required_checks': required_checks,
                    'model_config': config, 'parent_id': parent_id, 'appeal_reason': appeal_reason,
                    'prior_result': prior}
            if len(canonical({'subject_hash': digest(subject), 'rubric': RUBRIC, 'evidence': subject,
                    'appeal': {'reason': appeal_reason, 'prior_result': prior}}).encode()) > BUNDLE_LIMIT:
                raise PlatformError('EVALUATION_LIMIT', '完整评价与申诉证据超过上限，请拆分任务')
            key = uid()
            self.store.db.execute('INSERT INTO evaluation_requests VALUES(?,?,?,?,?,?,?,?)',
                (key, project_id, run_id, parent_id, digest(subject), digest(data),
                 self.store.save_json(run_id, data, 'evaluation-request'), now()))
            self.store.event(run_id, 'evaluation.requested', {'id': key, 'request_hash': digest(data)})
            result = {'id': key, 'run_id': run_id, 'subject_hash': digest(subject), 'parent_id': parent_id}
            self.store.remember(request_id, value, canonical(result))
            return result

    def _event(self, run_id, kind, key):
        matches = []
        for row in self.store.db.execute('SELECT payload FROM events WHERE run_id=? AND type=?', (run_id, kind)):
            value = self.store.load_json(run_id, row[0])
            if value.get('id') == key:
                matches.append(value)
        if len(matches) > 1:
            raise PlatformError('EVALUATION_CORRUPT', '评价审计记录重复')
        return matches[0] if matches else None

    def _load(self, project_id, key, _ancestors=()):
        if key in _ancestors or len(_ancestors) >= 100:
            raise PlatformError('EVALUATION_CORRUPT', '评价复核链存在环或超过读取上限')
        row = self.store.db.execute('SELECT * FROM evaluation_requests WHERE id=?', (key,)).fetchone()
        if row is None:
            raise PlatformError('NOT_FOUND', '评价记录不存在')
        if row['project_id'] != project_id:
            raise PlatformError('FORBIDDEN', '评价不属于当前项目')
        self._run(project_id, row['run_id'])
        data = self.store.load_json(row['run_id'], row['data'])
        if (digest(data) != row['request_hash'] or digest(data['subject']) != row['subject_hash'] or
                row['parent_id'] != data['parent_id'] or
                self._event(row['run_id'], 'evaluation.requested', key) != {'id': key, 'request_hash': row['request_hash']}):
            raise PlatformError('EVALUATION_CORRUPT', '评价请求与不可变审计不一致')
        if row['parent_id']:
            parent, original = self._load(project_id, row['parent_id'], (*_ancestors, key))
            if parent['run_id'] != row['run_id'] or original is None or data['prior_result'] != original:
                raise PlatformError('EVALUATION_CORRUPT', '复核来源与原始评价不一致')
        record = self.store.db.execute('SELECT * FROM evaluation_records WHERE id=?', (key,)).fetchone()
        result = None
        if record:
            result = self.store.load_json(row['run_id'], record['data'])
            if (record['project_id'] != project_id or result['id'] != key or result['subject_hash'] != row['subject_hash'] or
                    digest(result) != record['result_hash'] or
                    self._event(row['run_id'], 'evaluation.completed', key) != {'id': key, 'result_hash': record['result_hash']}):
                raise PlatformError('EVALUATION_CORRUPT', '评价结果与不可变审计不一致')
        return {**dict(row), 'input': data}, result

    def _valid(self, row):
        try:
            return self._matches(row, self._capture(row['project_id'], row['run_id']))
        except (PlatformError, OSError):
            return False

    def _matches(self, row, current):
        if current is None:
            return False
        request_id = row['input']['subject'].get('checks', {}).get('request_id')
        try:
            return digest(self._with_checks(current, row['run_id'], request_id)) == row['subject_hash']
        except PlatformError:
            return False

    def _checks(self, subject, required):
        result = [{'id': 'snapshot', 'verdict': 'pass', 'reason': '输入与当前批准任务、工作区和持久审计一致'}]
        result.append({'id': 'integration', 'verdict': 'pass' if subject['integration'] else 'inconclusive',
                       'reason': '受控集成证据已绑定' if subject['integration'] else '尚无受控集成证据'})
        result.append({'id': 'code_coverage', 'verdict': 'inconclusive' if subject.get('unavailable_code') else 'pass',
                       'reason': '部分文件未提供文本内容' if subject.get('unavailable_code') else '文本源码与测试内容已完整绑定'})
        reports = subject.get('checks', {}).get('reports', {})
        for name in ('tests', *CHECK_KINDS):
            if name == 'types' and name not in required and name not in reports:
                continue
            test = (subject['tests']['result'] if subject['tests'] else None) if name == 'tests' else reports.get(name)
            status = ('inconclusive' if test is None else 'fail' if test.get('exit_code') != 0 or
                      test.get('timed_out') or test.get('interrupted') or test.get('code') else 'pass')
            if test is None:
                reason = '没有单独执行并绑定该项检查的证据' if name in required else '本次未要求此项，且没有独立检查报告'
            elif name != 'tests' and test.get('code') == 'CHECK_INPUT_CHANGED':
                reason = '检查修改了副本中的输入文件，结果不能视为通过'
            else:
                reason = '绑定准确代码快照的独立测试' if name == 'tests' else '已执行批准命令，原始输出见本机检查报告'
            result.append({'id': name, 'verdict': status, 'required': name in required, 'reason': reason})
        return result

    def bundle(self, project_id, key):
        row, _ = self._load(project_id, key)
        data = row['input']
        return {'subject_hash': row['subject_hash'], 'rubric': data['rubric'],
                'evidence': data['subject'], 'appeal': {'reason': data['appeal_reason'], 'prior_result': data['prior_result']}}

    def _complete(self, row, report, *, error=None):
        if report is not None:
            validate_report(report, self.bundle(row['project_id'], row['id']))
        checks = self._checks(row['input']['subject'], row['input']['required_checks'])
        valid = self._valid(row)
        result = {'id': row['id'], 'run_id': row['run_id'], 'subject_hash': row['subject_hash'],
                  'parent_id': row['parent_id'], 'rubric_version': RUBRIC['version'],
                  'hard_checks': checks, 'model': report, 'error': error,
                  'verdict': verdict(checks, report) if valid else 'inconclusive',
                  'evaluator': {'context_id': row['id'], 'model_config': {
                      name: value for name, value in (row['input']['model_config'] or {}).items() if name != 'credential_ref'}},
                  'created_at': now(), 'valid_at_completion': valid}
        self.store.db.execute('INSERT INTO evaluation_records VALUES(?,?,?,?,?)',
            (row['id'], row['project_id'], self.store.save_json(row['run_id'], result, 'evaluation-result'), digest(result), now()))
        self.store.event(row['run_id'], 'evaluation.completed', {'id': row['id'], 'result_hash': digest(result)})
        return result

    def execute(self, project_id, key, runner):
        _, result = self._load(project_id, key)
        if result:
            return result
        claim = self.claim(project_id, key)
        if not claim['eligible']:
            return self.complete(project_id, key, claim['token'], None, error='HARD_GATE_NOT_PASSED')
        error = None
        try:
            report = runner(claim['bundle'])
            validate_report(report, claim['bundle'])
        except (PlatformError, OSError, ValueError, TypeError, KeyError):
            report, error = None, 'MODEL_REVIEW_INCOMPLETE'
        return self.complete(project_id, key, claim['token'], report, error=error)

    def claim(self, project_id, key):
        row, _ = self._load(project_id, key)
        with task_lock(self.store, self.store.get('runs', row['run_id'])['task_id']), self.store.transaction():
            row, result = self._load(project_id, key)
            if result or self._event(row['run_id'], 'evaluation.started', key):
                raise PlatformError('EVALUATION_UNSETTLED', '原评价已开始或结束，不自动重发')
            if not self._valid(row):
                raise PlatformError('EVALUATION_STALE', '任务、代码或工程证据已改变，请创建新的评价')
            token = uid()
            self.store.event(row['run_id'], 'evaluation.started', {'id': key, 'token': token})
            checks = self._checks(row['input']['subject'], row['input']['required_checks'])
            return {'id': key, 'token': token, 'bundle': self.bundle(project_id, key),
                    'eligible': all(item['verdict'] == 'pass' for item in checks if item.get('required', True))}

    def complete(self, project_id, key, token, report, *, error=None):
        row, _ = self._load(project_id, key)
        with task_lock(self.store, self.store.get('runs', row['run_id'])['task_id']), self.store.transaction():
            row, result = self._load(project_id, key)
            started = self._event(row['run_id'], 'evaluation.started', key)
            if not started or token != started.get('token'):
                raise PlatformError('FORBIDDEN', '评价进程凭证与请求不匹配')
            if result:
                return result
            return self._complete(row, report, error=error)

    def settle(self, project_id, key, *, processes_stopped, reason, request_id):
        if processes_stopped is not True:
            raise PlatformError('VALIDATION_ERROR', '需要确认原评价进程已经停止')
        reason = text(reason, 'reason', 2000)
        row, _ = self._load(project_id, key)
        value = {'command': 'evaluation.settle', 'project_id': project_id, 'id': key, 'reason': reason}
        with task_lock(self.store, self.store.get('runs', row['run_id'])['task_id']), self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            row, result = self._load(project_id, key)
            if not self._event(row['run_id'], 'evaluation.started', key):
                raise PlatformError('INVALID_TRANSITION', '评价尚未执行，无需核对')
            if result is None:
                result = self._complete(row, None, error='INTERRUPTED_REVIEW')
            self.store.event(row['run_id'], 'evaluation.settled', {'id': key, 'reason': reason, 'processes_stopped': True})
            self.store.remember(request_id, value, canonical(result))
            return result

    def status(self, project_id, key):
        row, result = self._load(project_id, key)
        valid = self._valid(row)
        return self._status(row, result, valid)

    def _status(self, row, result, valid):
        return {'id': row['id'], 'run_id': row['run_id'], 'parent_id': row['parent_id'], 'subject_hash': row['subject_hash'],
                'valid': valid, 'result': result, 'effective_verdict': result['verdict'] if result and valid else 'inconclusive',
                'state': 'completed' if result else 'unsettled' if self._event(row['run_id'], 'evaluation.started', row['id']) else 'pending'}

    def history(self, project_id, run_id, after=0, limit=20):
        self._run(project_id, run_id)
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 20:
            raise PlatformError('VALIDATION_ERROR', '评价分页无效')
        rows = self.store.db.execute('SELECT rowid,id FROM evaluation_requests WHERE project_id=? AND run_id=? AND rowid>? ORDER BY rowid LIMIT ?',
                                    (project_id, run_id, after, limit)).fetchall()
        try:
            current = self._capture(project_id, run_id) if rows else None
        except (PlatformError, OSError):
            current = None
        entries = []
        for item in rows:
            row, result = self._load(project_id, item['id'])
            entries.append({**self._status(row, result, self._matches(row, current)), 'cursor': item['rowid']})
        return entries

    def evidence_page(self, project_id, key, section, after=0):
        row, _ = self._load(project_id, key)
        source = row['input']['subject']
        if (not isinstance(section, str) or section not in source or
                type(after) is not int or after < 0):
            raise PlatformError('VALIDATION_ERROR', '评价证据名称或游标无效')
        content = canonical(source[section])
        end = min(after + 2000, len(content))
        if after > len(content):
            raise PlatformError('VALIDATION_ERROR', '评价证据游标超过原文范围')
        return {'id': key, 'section': section, 'subject_hash': row['subject_hash'],
                'content': content[after:end], 'next_after': end, 'has_more': end < len(content), 'total_chars': len(content)}
