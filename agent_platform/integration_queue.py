"""Durable FIFO coordination; Git effects and their approvals stay in DeliveryService."""
import contextlib
import json

from .contracts import PlatformError, canonical, digest, text
from .integration import DeliveryService
from .native import lock_file, unlock_file
from .runtime import project_lock, task_lock
from .storage import now, uid


ACTIVE = ('queued', 'reviewed', 'executing')
INPUT = ('id', 'project_id', 'task_id', 'run_id', 'sequence', 'target_branch', 'candidate_commit', 'manifest_hash', 'task_version')
STATE = ('status', 'review_hash', 'delivery_id', 'delivery_request_id')


@contextlib.contextmanager
def queue_lock(store, project_id):
    store.get('projects', project_id)
    directory = store.root / 'locks'
    directory.mkdir(exist_ok=True)
    with (directory / ('integration-queue-' + project_id + '.lock')).open('a+b') as stream:
        try:
            lock_file(stream)
        except BlockingIOError:
            raise PlatformError('PROJECT_BUSY', '集成队列正在处理，请稍后重试') from None
        try:
            yield
        finally:
            unlock_file(stream)


def require_turn(store, run_id, target_branch):
    task = store.get('tasks', store.get('runs', run_id)['task_id'])
    head = store.db.execute("SELECT id FROM integration_requests WHERE project_id=? AND status IN ('queued','reviewed','executing') ORDER BY sequence LIMIT 1", (task['project_id'],)).fetchone()
    if head is None:
        return
    row = IntegrationCoordinator(store)._load(task['project_id'], head['id'])
    if row['run_id'] != run_id or row['target_branch'] != target_branch:
        raise PlatformError('INTEGRATION_TURN', '先核对并处理当前队首，不能越过其他成员的候选')
    run = store.get('runs', run_id)
    expected_version = row['task_version'] + int(task['state'] == 'integration')
    if (row['manifest_hash'] != digest(json.loads(run['expected_manifest'])) or
            task['state'] not in ('verifying','integration') or task['version'] != expected_version):
        raise PlatformError('APPROVAL_STALE', '排队的候选已经改变，保留原请求并重新返工')


class IntegrationCoordinator:
    def __init__(self, store, *, stop_check=None):
        self.store = store
        self.delivery = DeliveryService(store, stop_check=stop_check)

    def _load(self, project_id, key):
        row = self.store.db.execute('SELECT * FROM integration_requests WHERE id=?', (key,)).fetchone()
        if row is None:
            raise PlatformError('NOT_FOUND', '集成排队记录不存在')
        if row['project_id'] != project_id:
            raise PlatformError('FORBIDDEN', '集成请求不属于当前项目')
        try:
            events = self.store.db.execute('SELECT * FROM integration_queue_events WHERE request_id=? ORDER BY sequence', (key,)).fetchall()
            body = {field: row[field] for field in INPUT}
            if (not events or [event['sequence'] for event in events] != list(range(1, len(events) + 1)) or
                    digest(body) != row['request_hash'] or
                    self.store.artifacts.unpack(project_id, events[0]['payload'])['request'] != body or
                    self.store.artifacts.unpack(project_id, events[-1]['payload'])['state'] != {field: row[field] for field in STATE}):
                raise ValueError('queue binding')
        except (KeyError, TypeError, ValueError):
            raise PlatformError('INTEGRATION_QUEUE_CORRUPT', '集成请求与队列审计不一致') from None
        return row

    def _write(self, row, status, *, review_hash=None, delivery_id=None, delivery_request_id=None, detail=None, initial=False):
        # Caller holds queue lock and one SQLite transaction.
        self.store.db.execute('UPDATE integration_requests SET status=?,review_hash=?,delivery_id=?,delivery_request_id=? WHERE id=?',
                              (status, review_hash, delivery_id, delivery_request_id, row['id']))
        payload = {'state': {'status': status, 'review_hash': review_hash, 'delivery_id': delivery_id, 'delivery_request_id': delivery_request_id}, 'detail': detail}
        if initial:
            payload['request'] = {field: row[field] for field in INPUT}
        sequence = self.store.db.execute('SELECT coalesce(max(sequence),0)+1 FROM integration_queue_events WHERE request_id=?', (row['id'],)).fetchone()[0]
        self.store.db.execute('INSERT INTO integration_queue_events VALUES(?,?,?,?,?,?)',
            (uid(), row['project_id'], row['id'], sequence, self.store.artifacts.pack(row['project_id'], 'integration-queue-event', payload), now()))

    def _head(self, row):
        head = self.store.db.execute("SELECT id FROM integration_requests WHERE project_id=? AND status IN ('queued','reviewed','executing') ORDER BY sequence LIMIT 1", (row['project_id'],)).fetchone()
        if head is None or head['id'] != row['id']:
            raise PlatformError('INTEGRATION_TURN', '只能处理当前队首候选')

    def _find_delivery(self, row):
        matches = []
        for candidate in self.store.db.execute("SELECT id FROM deliveries WHERE run_id=? AND kind='integrate' ORDER BY rowid", (row['run_id'],)).fetchall():
            delivery, args = self.delivery._load(candidate['id'])
            review = args['review']
            if (review['candidate_commit'] == row['candidate_commit'] and review['target']['branch'] == row['target_branch'] and
                    review['scope']['task_version'] == row['task_version']):
                matches.append((delivery, args))
        if row['delivery_id']:
            matches = [item for item in matches if item[0]['id'] == row['delivery_id']]
            if len(matches) != 1:
                raise PlatformError('INTEGRATION_QUEUE_CORRUPT', '队列交付引用与候选或目标不一致')
        return matches[-1] if matches else None

    def _view(self, row):
        result = {key: row[key] for key in (*INPUT, *STATE)}
        if row['status'] == 'completed':
            matched = self._find_delivery(row)
            if matched is None or matched[0]['status'] != 'completed':
                raise PlatformError('INTEGRATION_QUEUE_CORRUPT', '队列完成状态缺少已核对交付')
            result['result'] = self.store.load_json(row['run_id'], matched[0]['result'])
        return result

    def overview(self, project_id):
        self.store.get('projects', project_id)
        items = [self._view(self._load(project_id, row['id'])) for row in self.store.db.execute('SELECT id FROM integration_requests WHERE project_id=? ORDER BY sequence', (project_id,)).fetchall()]
        return {'project_id': project_id, 'items': items, 'head_id': next((item['id'] for item in items if item['status'] in ACTIVE), None)}

    def request(self, project_id, run_id, target_branch, expected_version, request_id):
        target_branch = text(target_branch, 'target_branch', 200)
        request_id = text(request_id, 'request_id', 200)
        if type(expected_version) is not int or expected_version < 1:
            raise PlatformError('VALIDATION_ERROR', '排队需要准确任务版本')
        run = self.store.get('runs', run_id)
        task = self.store.get('tasks', run['task_id'])
        if task['project_id'] != project_id:
            raise PlatformError('FORBIDDEN', '候选不属于当前项目')
        value = {'command': 'integration.request', 'project_id': project_id, 'run_id': run_id, 'target_branch': target_branch, 'expected_version': expected_version}
        with queue_lock(self.store, project_id), project_lock(self.store, project_id), task_lock(self.store, task['id']), self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            run, task, current = self.delivery._candidate(run_id)
            if task['version'] != expected_version:
                raise PlatformError('VERSION_CONFLICT', '任务版本已改变，先重新审阅候选')
            if self.store.db.execute("SELECT 1 FROM integration_requests WHERE run_id=? AND status IN ('queued','reviewed','executing')", (run_id,)).fetchone():
                raise PlatformError('DELIVERY_PENDING', '候选已经排队，请补读原请求')
            if self.store.db.execute("SELECT 1 FROM deliveries WHERE project_id=? AND kind='integrate' AND status IN ('prepared','executing')", (project_id,)).fetchone():
                raise PlatformError('PROJECT_BUSY', '先核对尚未结束的集成，再新增队列请求')
            committed = [self.delivery._load(item['id'])[1] for item in self.store.db.execute("SELECT id FROM deliveries WHERE run_id=? AND kind='commit' AND status='completed'", (run_id,)).fetchall()]
            if len(committed) != 1 or committed[0]['commit'] != current['head']:
                raise PlatformError('COMMIT_REQUIRED', '先明确审阅并提交候选，再请求集成排队')
            self.delivery.harness.policies.delivery(run, 'workspace_integrate')
            self.delivery._target(self.store.get('projects', project_id)['repo_path'], target_branch)
            key = uid()
            sequence = self.store.db.execute('SELECT coalesce(max(sequence),0)+1 FROM integration_requests WHERE project_id=?', (project_id,)).fetchone()[0]
            body = {'id': key, 'project_id': project_id, 'task_id': task['id'], 'run_id': run_id, 'sequence': sequence,
                    'target_branch': target_branch, 'candidate_commit': current['head'], 'manifest_hash': digest(current), 'task_version': expected_version}
            self.store.db.execute("INSERT INTO integration_requests VALUES(?,?,?,?,?,?,?,?,?,?,'queued',NULL,NULL,NULL,?)", (*body.values(), digest(body), now()))
            row = self.store.db.execute('SELECT * FROM integration_requests WHERE id=?', (key,)).fetchone()
            self._write(row, 'queued', initial=True)
            response = {'id': key, 'sequence': sequence, 'status': 'queued'}
            self.store.remember(request_id, value, canonical(response))
            return response

    def _unknown(self, row):
        return self.store.db.execute("SELECT 1 FROM operations WHERE run_id=? AND status IN ('prepared','executing','unknown') AND name IN ('integration_test','test_run')", (row['run_id'],)).fetchone()

    def _reconcile_item(self, row):
        matched = self._find_delivery(row)
        if matched:
            delivery, args = matched
            status = 'executing'
            if delivery['status'] == 'completed':
                self.delivery.harness._verify_checkpoint(row['run_id'])
                status = 'completed'
            elif delivery['status'] == 'blocked' and not self._unknown(row):
                status = 'blocked'
            state = (status, args['review']['hash'], delivery['id'], row['delivery_request_id'])
            if tuple(row[key] for key in STATE) != state:
                with self.store.transaction():
                    self._write(row, status, review_hash=state[1], delivery_id=state[2], delivery_request_id=state[3], detail='reconciled existing delivery; no effects replayed')
        elif row['status'] in ('queued', 'reviewed') and self.store.get('tasks', row['task_id'])['state'] in ('ready','failed','cancelled') and not self._unknown(row):
            with self.store.transaction():
                self._write(row, 'blocked', detail='task requires explicit rework; original candidate retained')
        elif row['status'] == 'executing' and not self._unknown(row):
            if self.store.db.execute("SELECT 1 FROM deliveries WHERE run_id=? AND kind='integrate' AND status IN ('prepared','executing')", (row['run_id'],)).fetchone():
                raise PlatformError('INTEGRATION_QUEUE_CORRUPT', '仍有不属于原排队候选的集成意图，停止核对')
            with self.store.transaction():
                self._write(row, 'queued', detail='no delivery intent or unknown operation exists; require a fresh review and explicit approval')
        return self._load(row['project_id'], row['id'])

    def reconcile(self, project_id):
        with queue_lock(self.store, project_id):
            for row in self.store.db.execute("SELECT id FROM integration_requests WHERE project_id=? AND status IN ('queued','reviewed','executing') ORDER BY sequence", (project_id,)).fetchall():
                self._reconcile_item(self._load(project_id, row['id']))
            return self.overview(project_id)

    def review(self, project_id, key):
        with queue_lock(self.store, project_id):
            row = self._load(project_id, key)
            self._head(row)
            if row['status'] == 'executing':
                raise PlatformError('DELIVERY_PENDING', '先明确恢复或核对原集成请求')
            try:
                review = self.delivery.review_integration(row['run_id'], row['target_branch'])
            except PlatformError as error:
                if error.code in ('INTEGRATION_CONFLICT','VERIFICATION_FAILED','APPROVAL_STALE') and not self._unknown(row):
                    with self.store.transaction():
                        self._write(row, 'blocked', detail={'code': error.code, 'message': str(error)[:2000]})
                raise
            if review['candidate_commit'] != row['candidate_commit']:
                raise PlatformError('APPROVAL_STALE', '审阅候选不属于原排队请求')
            with self.store.transaction():
                self._write(row, 'reviewed', review_hash=review['hash'])
            return review

    def apply(self, project_id, key, review_hash, request_id, *, fault=None):
        request_id = text(request_id, 'request_id', 200)
        value = {'command': 'integration.queue.apply', 'project_id': project_id, 'id': key, 'review_hash': review_hash}
        with queue_lock(self.store, project_id):
            row = self._load(project_id, key)
            with self.store.transaction():
                previous = self.store.receipt(request_id, value)
                if previous:
                    return self._view(row)  # Retrying a queue command never replays an effect.
                self._head(row)
                if row['status'] != 'reviewed' or row['review_hash'] != review_hash:
                    raise PlatformError('APPROVAL_STALE', '先查看当前队首的准确组合审阅，再批准集成')
                self._write(row, 'executing', review_hash=review_hash, delivery_request_id='queue-delivery-' + digest({'request_id': request_id}))
                self.store.remember(request_id, value, key)
            return self._continue(self._load(project_id, key), fault)

    def _continue(self, row, fault=None):
        try:
            matched = self._find_delivery(row)
            if matched:
                self.delivery.resume(matched[0]['id'])
            else:
                self.delivery.integrate(row['run_id'], row['review_hash'], row['delivery_request_id'], fault=fault)
        except PlatformError:
            self._reconcile_item(row)
            raise
        return self._view(self._reconcile_item(row))

    def resume(self, project_id, key, request_id):
        request_id = text(request_id, 'request_id', 200)
        value = {'command': 'integration.queue.resume', 'project_id': project_id, 'id': key}
        with queue_lock(self.store, project_id):
            row = self._load(project_id, key)
            with self.store.transaction():
                if self.store.receipt(request_id, value):
                    return self._view(row)
                self._head(row)
                if row['status'] != 'executing':
                    raise PlatformError('INVALID_TRANSITION', '只有原集成执行请求可以明确恢复')
                self.store.remember(request_id, value, key)
            return self._continue(row)

    def cancel(self, project_id, key, reason, request_id):
        reason = text(reason, 'reason', 2000)
        request_id = text(request_id, 'request_id', 200)
        value = {'command': 'integration.queue.cancel', 'project_id': project_id, 'id': key, 'reason': reason}
        with queue_lock(self.store, project_id), project_lock(self.store, project_id), self.store.transaction():
            row = self._load(project_id, key)
            if self.store.receipt(request_id, value):
                return self._view(row)
            matched = self._find_delivery(row)
            if matched and matched[0]['status'] == 'completed':
                raise PlatformError('INVALID_TRANSITION', '候选已经交付，先核对队列完成记录，不能标记为取消')
            if row['status'] in ('completed','executing') or matched and matched[0]['status'] in ('prepared','executing') or self._unknown(row):
                raise PlatformError('UNKNOWN_TOOL_OUTCOME', '原集成已执行或仍需核对，不能用取消队列绕过恢复')
            self._write(row, 'cancelled', detail=reason)
            self.store.remember(request_id, value, key)
            return self._view(self._load(project_id, key))
