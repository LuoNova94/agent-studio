"""Versioned candidate experiences, explicit activation and bounded advice."""
import hashlib
import json
from pathlib import Path

from .contracts import PlatformError, canonical, digest, text
from .evaluation import EvaluationService
from .learning_rules import match, validate_data
from .runtime import project_lock
from .storage import now, uid


class LearningService:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _cursor(after):
        if type(after) is not int or not 0 <= after <= 9007199254740991:
            raise PlatformError('VALIDATION_ERROR', '分页位置无效')

    def _source(self, project, key, expected=None):
        try:
            return self._checked_source(project, key, expected)
        except (KeyError, TypeError, ValueError, IndexError) as error:
            raise PlatformError('LEARNING_SOURCE_INVALID', '来源证据结构损坏，不能继续使用经验') from error

    def _checked_source(self, project, key, expected):
        evaluations = EvaluationService(self.store)
        request, result = evaluations._load(project, key)
        if result is None or result['verdict'] == 'inconclusive' or not result['valid_at_completion']:
            raise PlatformError('LEARNING_SOURCE_UNVERIFIED', '来源评价缺少最终可靠结论')
        if self.store.db.execute('SELECT 1 FROM evaluation_requests WHERE project_id=? AND parent_id=?', (project,key)).fetchone():
            raise PlatformError('LEARNING_SOURCE_SUPERSEDED', '来源已有明确复核，请采用最新核对结果')
        ancestors, parent = set(), request['parent_id']
        while parent:
            ancestors.add(parent)
            parent = self.store.db.execute('SELECT parent_id FROM evaluation_requests WHERE id=?',(parent,)).fetchone()[0]
        # New code may move on; historical evidence stays inspectable. A later
        # review of the same evidence/scope, however, can dispute this conclusion.
        for other in self.store.db.execute('SELECT id,parent_id FROM evaluation_requests WHERE project_id=? AND run_id=? AND subject_hash=?',
                                           (project, request['run_id'], request['subject_hash'])):
            if other['id'] == key or other['id'] in ancestors:
                continue
            candidate, record = evaluations._load(project, other['id'])
            if sorted(candidate['input']['required_checks']) != sorted(request['input']['required_checks']):
                continue
            if record is None or record['verdict'] != result['verdict']:
                raise PlatformError('LEARNING_SOURCE_DISPUTED', '来源范围存在未决、证据不足或冲突评价')
        source_hash = digest({'request_hash': request['request_hash'], 'result_hash': digest(result)})
        if expected is not None and expected != source_hash:
            raise PlatformError('LEARNING_SOURCE_INVALID', '经验来源已改变')
        return {'hash': source_hash, 'evaluation_id': key, 'run_id': request['run_id'],
                'task_id': request['input']['subject']['task']['id'], 'subject_hash': request['subject_hash'],
                'verdict': result['verdict'], 'offline': request['input']['model_config'] is None}

    def _mutate(self, project, request_id, value, work):
        request_id = text(request_id, 'request_id', 200)
        with project_lock(self.store, project), self.store.transaction():
            self.store.get('projects', project)
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            result = work()
            self.store.remember(request_id, value, canonical(result))
            return result

    def _append(self, row, kind, payload):
        last = self.store.db.execute('SELECT sequence,hash FROM experience_events WHERE experience_id=? ORDER BY sequence DESC LIMIT 1', (row['id'],)).fetchone()
        data = {'id': uid(), 'project_id': row['project_id'], 'experience_id': row['id'],
                'sequence': last['sequence'] + 1 if last else 1, 'kind': kind, 'payload': payload,
                'previous_hash': last['hash'] if last else None, 'created_at': now()}
        checksum = digest(data)
        self.store.db.execute('INSERT INTO experience_events VALUES(?,?,?,?,?,?,?,?,?)',
            (data['id'], data['project_id'], data['experience_id'], data['sequence'], kind,
             self.store.artifacts.pack(row['project_id'], 'learning-event', payload), data['previous_hash'], checksum, data['created_at']))
        source_run = self.store.db.execute('SELECT run_id FROM evaluation_requests WHERE id=?', (row['source_evaluation_id'],)).fetchone()[0]
        self.store.event(source_run, 'experience.lifecycle', {'experience_id':row['id'], 'sequence':data['sequence'], 'hash':checksum})

    def _load(self, project, key, parents=()):
        if key in parents or len(parents) >= 100:
            raise PlatformError('LEARNING_CORRUPT', '经验替代关系存在环或过深')
        row = self.store.db.execute('SELECT * FROM experiences WHERE id=?', (key,)).fetchone()
        if row is None:
            raise PlatformError('NOT_FOUND', '经验不存在')
        if row['project_id'] != project:
            raise PlatformError('FORBIDDEN', '经验不属于当前项目')
        data = self.store.artifacts.unpack(project, row['data'])
        if digest(data) != row['data_hash']:
            raise PlatformError('LEARNING_CORRUPT', '经验正文校验失败')
        if row['supersedes_id']:
            parent = self._load(project, row['supersedes_id'], (*parents, key))
            if row['revision'] != parent['revision'] + 1:
                raise PlatformError('LEARNING_CORRUPT', '经验版本链不一致')
        elif row['revision'] != 1:
            raise PlatformError('LEARNING_CORRUPT', '经验初始版本无效')
        events = self.store.db.execute('SELECT * FROM experience_events WHERE experience_id=? ORDER BY sequence', (key,)).fetchall()
        state, validation, feedback, previous, superseded_by = 'candidate', None, [], None, None
        for index, event in enumerate(events, 1):
            payload = self.store.artifacts.unpack(project, event['payload'])
            envelope = {name: event[name] for name in ('id','project_id','experience_id','sequence','kind','previous_hash','created_at')}
            envelope['payload'] = payload
            if event['sequence'] != index or event['project_id'] != project or event['previous_hash'] != previous or digest(envelope) != event['hash']:
                raise PlatformError('LEARNING_CORRUPT', '经验事件链校验失败')
            kind = event['kind']
            if index == 1:
                if kind != 'created' or payload != {'data_hash': row['data_hash'], 'source_hash': row['source_hash'],
                        'source_evaluation_id': row['source_evaluation_id'], 'supersedes_id': row['supersedes_id'], 'revision': row['revision']}:
                    raise PlatformError('LEARNING_CORRUPT', '经验缺少准确创建依据')
            elif kind == 'validated':
                if payload['hash'] != digest({k: v for k, v in payload.items() if k != 'hash'}) or payload['experience_hash'] != row['data_hash']:
                    raise PlatformError('LEARNING_CORRUPT', '经验验证依据损坏')
                validation, state = payload, 'validated'
            elif kind == 'activated':
                if validation is None or payload['validation_hash'] != validation['hash']:
                    raise PlatformError('LEARNING_CORRUPT', '激活缺少准确验证依据')
                state = 'active'
            elif kind in {'degraded','retired','superseded'}:
                state = kind
                if kind == 'superseded':
                    superseded_by = payload['by']
            elif kind == 'feedback':
                feedback.append(payload)
                if payload['outcome'] == 'harmful' and state not in {'retired','superseded'}:
                    state = 'degraded'
            else:
                raise PlatformError('LEARNING_CORRUPT', '经验事件类型无效')
            previous = event['hash']
        if not events:
            raise PlatformError('LEARNING_CORRUPT', '经验缺少事件依据')
        source_run = self.store.db.execute('SELECT run_id FROM evaluation_requests WHERE id=?', (row['source_evaluation_id'],)).fetchone()[0]
        anchors = [self.store.load_json(source_run, item[0]) for item in self.store.db.execute(
            "SELECT payload FROM events WHERE run_id=? AND type='experience.lifecycle' AND json_extract(payload,'$.experience_id')=? ORDER BY sequence", (source_run,key))]
        expected = [{'experience_id':key,'sequence':item['sequence'],'hash':item['hash']} for item in events]
        if anchors != expected:
            raise PlatformError('LEARNING_CORRUPT', '经验事件与独立来源审计不一致，可能删除了末尾记录')
        return {**dict(row), 'data': data, 'hash': row['data_hash'], 'status': state,
                'version': len(events), 'validation': validation, 'feedback': feedback, 'superseded_by':superseded_by}

    def get(self, project_id, experience_id):
        row = self._load(project_id, experience_id)
        try:
            source = self._source(project_id, row['source_evaluation_id'], row['source_hash'])
            source_error = None
        except PlatformError as error:
            source, source_error = None, error.code
        effective = 'degraded' if source_error and row['status'] in {'active','validated'} else row['status']
        feedback = []
        for item in row['feedback'][-20:]:
            try:
                self._source(project_id,item['evaluation_id'],item['result_hash'])
                feedback_error = None
            except PlatformError as error:
                feedback_error = error.code
            feedback.append({**item,'source_error':feedback_error})
        confidence = 'disputed' if effective == 'degraded' else 'supported_by_feedback' if any(item['outcome'] == 'helpful' and not item['source_error'] for item in feedback) else 'applicability_validated' if row['validation'] else 'candidate'
        return {'id': row['id'], 'project_id': project_id, 'source_evaluation_id': row['source_evaluation_id'],
                'source': source, 'source_error': source_error, 'supersedes_id': row['supersedes_id'],
                'revision': row['revision'], 'version': row['version'], 'hash': row['hash'], 'data': row['data'],
                'status': row['status'], 'effective_status': effective, 'confidence': confidence,
                'validation': row['validation'], 'feedback': feedback, 'feedback_total': len(row['feedback']), 'created_at': row['created_at']}

    def list(self, project_id, after=0):
        self._cursor(after)
        self.store.get('projects',project_id)
        return [{**self.get(project_id,row['id']),'cursor':row['cursor']} for row in self.store.db.execute(
            'SELECT id,rowid AS cursor FROM experiences WHERE project_id=? AND rowid>? ORDER BY rowid LIMIT 20', (project_id,after))]

    def sources(self, project_id, after=0):
        self._cursor(after)
        self.store.get('projects',project_id)
        result = []
        for row in self.store.db.execute('SELECT id,run_id,rowid AS cursor FROM evaluation_requests WHERE project_id=? AND rowid>? ORDER BY rowid LIMIT 20',(project_id,after)):
            task = self.store.get('tasks',self.store.get('runs',row['run_id'])['task_id'])
            try:
                source, error = self._source(project_id,row['id']), None
            except PlatformError as failure:
                source, error = None, failure.code
            result.append({'id':row['id'],'run_id':row['run_id'],'task_id':task['id'],'goal':task['goal'],
                'source':source,'error':error,'cursor':row['cursor']})
        return result

    def usage(self, project_id, experience_id, after=0):
        self._cursor(after)
        self._load(project_id,experience_id)
        rows = self.store.db.execute("""SELECT e.rowid AS cursor,e.run_id,e.payload,t.id AS task_id,t.goal
            FROM events e JOIN runs r ON r.id=e.run_id JOIN tasks t ON t.id=r.task_id
            WHERE e.type='experience.bound' AND t.project_id=? AND e.rowid>?
            ORDER BY e.rowid""",(project_id,after))
        result = []
        for row in rows:
            bound = self.store.load_json(row['run_id'],row['payload'])
            if any(item['id'] == experience_id for item in bound['selected']):
                result.append({key:row[key] for key in ('cursor','run_id','task_id','goal')})
                if len(result) == 20:
                    break
        return result

    def propose(self, project_id, evaluation_id, data, request_id, supersedes_id=None):
        evaluation_id = text(evaluation_id,'evaluation_id',200)
        supersedes_id = text(supersedes_id,'supersedes_id',200) if supersedes_id is not None else None
        root = Path(self.store.get('projects', project_id)['repo_path'])
        data = validate_data(root, data)
        value = {'command': 'learning.propose', 'project_id': project_id, 'evaluation_id': evaluation_id,
                 'data': data, 'supersedes_id': supersedes_id}
        def work():
            source = self._source(project_id, evaluation_id)
            parent = self._load(project_id, supersedes_id) if supersedes_id else None
            key, revision = uid(), parent['revision'] + 1 if parent else 1
            self.store.db.execute('INSERT INTO experiences VALUES(?,?,?,?,?,?,?,?,?)',
                (key, project_id, evaluation_id, supersedes_id, revision,
                 self.store.artifacts.pack(project_id, 'experience', data), digest(data), source['hash'], now()))
            row = self.store.db.execute('SELECT * FROM experiences WHERE id=?', (key,)).fetchone()
            self._append(row, 'created', {'data_hash': digest(data), 'source_hash': source['hash'],
                'source_evaluation_id': evaluation_id, 'supersedes_id': supersedes_id, 'revision': revision})
            return self.get(project_id, key)
        return self._mutate(project_id, request_id, value, work)

    def _context(self, project, task_id, scope):
        from .integration import git_data
        from .workspace import git
        task = self.store.get('tasks', task_id)
        if task['project_id'] != project:
            raise PlatformError('FORBIDDEN', '匹配任务不属于当前项目')
        agent = self.store.get('agents', task['agent_id'])
        profile = json.loads(self.store.db.execute('SELECT data FROM profiles WHERE agent_id=? AND version=?', (agent['id'], agent['version'])).fetchone()[0])
        paths = json.loads(task['write_paths'])
        repo = self.store.get('projects', project)['repo_path']
        markers, base = {}, git(repo, 'rev-parse', 'HEAD')
        for marker in scope['version_markers']:
            try:
                raw = git_data(repo, 'show', base + ':' + marker['path'])
                markers[marker['path']] = hashlib.sha256(raw).hexdigest()
            except PlatformError as error:
                if error.code != 'GIT_ERROR':
                    raise
                markers[marker['path']] = None
        return {'task_id': task_id, 'project_id': project, 'revision_id': task['revision_id'], 'agent_id': task['agent_id'],
                'direction': profile['direction'].casefold(), 'goal': task['goal'], 'write_paths': paths,
                'extensions': sorted({Path(path).suffix.casefold() for path in paths}), 'markers': markers}

    def match(self, project_id, experience_id, task_id):
        row = self._load(project_id, experience_id)
        context = self._context(project_id, task_id, row['data']['scope'])
        return {**match(row['data']['scope'], context), 'context': context, 'context_hash': digest(context)}

    def _version(self, project, key, expected):
        if type(expected) is not int or expected < 1:
            raise PlatformError('VALIDATION_ERROR', '需要准确经验状态版本')
        row = self._load(project, key)
        if row['version'] != expected:
            raise PlatformError('VERSION_CONFLICT', '经验记录已改变，请刷新后核对')
        return row

    def _lineage(self, project, row):
        ancestors, path = [], {row['id']}
        parent_id = row['supersedes_id']
        while parent_id:
            parent = self._load(project, parent_id)
            if parent['status'] == 'superseded' and parent['superseded_by'] not in path:
                raise PlatformError('APPROVAL_STALE', '替代来源已被其他版本接替，请从当前版本提出修订')
            ancestors.append({'id':parent_id,'version':parent['version']})
            path.add(parent_id)
            parent_id = parent['supersedes_id']
        return ancestors

    def validate(self, project_id, experience_id, positive_tasks, negative_tasks, expected_version, request_id):
        for samples in (positive_tasks, negative_tasks):
            if (not isinstance(samples, list) or not 1 <= len(samples) <= 10 or
                    any(not isinstance(item,str) or not item.strip() for item in samples) or len(set(samples)) != len(samples)):
                raise PlatformError('VALIDATION_ERROR', '需要 1–10 个不同的真实正例和反例任务')
        if set(positive_tasks) & set(negative_tasks):
            raise PlatformError('VALIDATION_ERROR', '同一任务不能同时作为正例与反例')
        value = {'command': 'learning.validate', 'project_id': project_id, 'id': experience_id,
                 'positive': positive_tasks, 'negative': negative_tasks, 'expected_version': expected_version}
        def work():
            row = self._version(project_id, experience_id, expected_version)
            if row['status'] not in {'candidate','validated','degraded'}:
                raise PlatformError('INVALID_TRANSITION', '当前版本不能直接重写验证，先提出新候选')
            if any(item['outcome'] == 'harmful' for item in row['feedback']):
                raise PlatformError('INVALID_TRANSITION', '不良反馈需要先修订为新候选版本，再重新验证')
            source = self._source(project_id, row['source_evaluation_id'], row['source_hash'])
            if source['task_id'] in positive_tasks:
                raise PlatformError('VALIDATION_ERROR', '正例需要不同于来源任务，验证迁移适用性')
            positive = [self.match(project_id, experience_id, key) for key in positive_tasks]
            negative = [self.match(project_id, experience_id, key) for key in negative_tasks]
            if any(not item['applies'] for item in positive) or any(item['applies'] for item in negative):
                raise PlatformError('LEARNING_EXAMPLES_FAILED', '正例未命中或反例被误用；候选未激活')
            checked = {'experience_hash': row['hash'], 'source_hash': source['hash'], 'lineage':self._lineage(project_id,row),
                       'positive': positive, 'negative': negative}
            if len(canonical(checked).encode()) > 200000:
                raise PlatformError('LEARNING_LIMIT', '完整验证依据超过上限，请减少样例')
            checked['hash'] = digest(checked)
            self._append(row, 'validated', checked)
            return self.get(project_id, experience_id)
        return self._mutate(project_id, request_id, value, work)

    def activate(self, project_id, experience_id, validation_hash, expected_version, reason, request_id):
        reason = text(reason, 'reason', 2000)
        value = {'command': 'learning.activate', 'project_id': project_id, 'id': experience_id,
                 'validation_hash': validation_hash, 'expected_version': expected_version, 'reason': reason}
        def work():
            row = self._version(project_id, experience_id, expected_version)
            if row['status'] != 'validated' or not row['validation'] or row['validation']['hash'] != validation_hash:
                raise PlatformError('APPROVAL_STALE', '先核对准确的正反例验证，再明确激活')
            self._source(project_id, row['source_evaluation_id'], row['source_hash'])
            if self._lineage(project_id,row) != row['validation']['lineage']:
                raise PlatformError('APPROVAL_STALE', '待替代版本已改变，请重新核对修订链')
            for category in ('positive','negative'):
                for sample in row['validation'][category]:
                    if self.match(project_id, experience_id, sample['context']['task_id']) != sample:
                        raise PlatformError('APPROVAL_STALE', '验证样例或版本标记已改变，请重新验证')
            self._append(row, 'activated', {'validation_hash': validation_hash, 'reason': reason})
            for ancestor in row['validation']['lineage']:
                parent = self._load(project_id, ancestor['id'])
                if parent['status'] not in {'retired','superseded'}:
                    self._append(parent, 'superseded', {'by': experience_id, 'reason': reason})
            return self.get(project_id, experience_id)
        return self._mutate(project_id, request_id, value, work)

    def recommendations(self, project_id, task_id):
        self.store.get('projects', project_id)
        task = self.store.get('tasks', task_id)
        if task['project_id'] != project_id:
            raise PlatformError('FORBIDDEN', '任务不属于当前项目')
        selected = []
        for item in self.store.db.execute('SELECT id FROM experiences WHERE project_id=? ORDER BY rowid DESC', (project_id,)):
            row = self.get(project_id, item['id'])
            if row['effective_status'] != 'active' or not self.match(project_id, row['id'], task_id)['applies']:
                continue
            selected.append({'id': row['id'], 'revision': row['revision'], 'hash': row['hash'],
                'source_evaluation_id': row['source_evaluation_id'], 'source_hash': row['source']['hash'],
                'title': row['data']['title'], 'advice': row['data']['advice'], 'offline_source': row['source']['offline']})
            if len(selected) == 5:
                break
        return selected

    def reconcile(self, project_id, request_id):
        def work():
            changed = []
            for item in self.store.db.execute('SELECT id FROM experiences WHERE project_id=?', (project_id,)).fetchall():
                row = self.get(project_id, item['id'])
                if row['status'] in {'active','validated'} and row['source_error']:
                    self._append(self._load(project_id, row['id']), 'degraded', {'reason': row['source_error']})
                    changed.append(row['id'])
            return {'project_id': project_id, 'degraded': changed}
        return self._mutate(project_id, request_id, {'command': 'learning.reconcile', 'project_id': project_id}, work)

    def deactivate(self, project_id, experience_id, expected_version, reason, request_id):
        reason = text(reason, 'reason', 2000)
        value = {'command':'learning.retire','project_id':project_id,'id':experience_id,
                 'expected_version':expected_version,'reason':reason}
        def work():
            row = self._version(project_id, experience_id, expected_version)
            if row['status'] in {'retired','superseded'}:
                raise PlatformError('INVALID_TRANSITION', '此经验版本已经撤下或替代')
            self._append(row, 'retired', {'reason':reason})
            return self.get(project_id, experience_id)
        return self._mutate(project_id, request_id, value, work)

    def feedback(self, project_id, experience_id, run_id, evaluation_id, outcome, reason, expected_version, request_id):
        if not isinstance(outcome,str) or outcome not in {'helpful','not_helpful','harmful'}:
            raise PlatformError('VALIDATION_ERROR', '反馈结果必须为有帮助、无帮助或有害')
        reason = text(reason,'reason',2000)
        value = {'command':'learning.feedback','project_id':project_id,'id':experience_id,'run_id':run_id,
                 'evaluation_id':evaluation_id,'outcome':outcome,'reason':reason,'expected_version':expected_version}
        def work():
            row = self._version(project_id, experience_id, expected_version)
            run, _ = EvaluationService(self.store)._run(project_id,run_id)
            if not any(item['id'] == experience_id for item in self.run_context(run,require_active=False)):
                raise PlatformError('FORBIDDEN', '此运行没有实际绑定该经验，不能记录使用反馈')
            source = self._source(project_id,evaluation_id)
            if source['run_id'] != run_id:
                raise PlatformError('FORBIDDEN', '反馈评价不属于使用运行')
            if any(item['run_id'] == run_id for item in row['feedback']):
                raise PlatformError('FEEDBACK_EXISTS', '此运行已经记录反馈，原记录继续保留')
            if outcome == 'helpful' and source['verdict'] != 'pass':
                raise PlatformError('LEARNING_SOURCE_UNVERIFIED', '正向反馈需要通过独立评价')
            self._append(row,'feedback',{'run_id':run_id,'evaluation_id':evaluation_id,
                'result_hash':source['hash'],'outcome':outcome,'reason':reason})
            return self.get(project_id,experience_id)
        return self._mutate(project_id,request_id,value,work)

    def bind(self, run, max_context_chars):
        task = self.store.get('tasks', run['task_id'])
        recommendations = self.recommendations(task['project_id'], task['id'])
        selected, size = [], 0
        budget = min(6000, max_context_chars // 5)
        for item in recommendations:
            length = len(canonical(item))
            if size + length <= budget:
                selected.append(item); size += length
        data = {'schema_version':1,'run_id':run['id'],'selected':selected,
                'omitted_for_budget':len(recommendations)-len(selected),'hash':digest(selected)}
        self.store.event(run['id'], 'experience.bound', data)

    def run_context(self, run, *, require_active=True):
        rows = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='experience.bound'", (run['id'],)).fetchall()
        if not rows:
            return []  # Old Runs never acquire new advice silently.
        if len(rows) != 1:
            raise PlatformError('LEARNING_CORRUPT', '运行经验绑定重复')
        data = self.store.load_json(run['id'], rows[0][0])
        if data.get('schema_version') != 1 or data.get('run_id') != run['id'] or digest(data['selected']) != data['hash']:
            raise PlatformError('LEARNING_CORRUPT', '运行经验绑定损坏')
        project = self.store.get('tasks', run['task_id'])['project_id']
        for item in data['selected']:
            row = self.get(project, item['id'])
            if (row['hash'] != item['hash'] or row['revision'] != item['revision'] or
                    row['source_evaluation_id'] != item['source_evaluation_id'] or row['data']['advice'] != item['advice'] or
                    row['data']['title'] != item['title']):
                raise PlatformError('LEARNING_CORRUPT', '运行引用与原经验版本不一致')
            if require_active and (row['effective_status'] != 'active' or row['source_error'] or row['source']['hash'] != item['source_hash']):
                raise PlatformError('RUN_BINDING_CHANGED', '已绑定经验失效或被撤下，请核对后新建尝试；不静默替换建议')
        return data['selected']

