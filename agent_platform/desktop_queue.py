"""Bounded desktop views over the existing serial integration protocol."""
from .contracts import PlatformError, digest
from .integration_queue import IntegrationCoordinator


ITEM_FIELDS = ('id','task_id','run_id','task_version','sequence','target_branch','candidate_commit',
               'manifest_hash','status','review_hash','delivery_id')


class DesktopQueue:
    def __init__(self, store, *, stop_check=None):
        self.store = store
        self.queue = IntegrationCoordinator(store, stop_check=stop_check)

    def _review(self, run_id, queue_id, review_hash):
        for row in self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='desktop.queue.reviewed' ORDER BY sequence DESC", (run_id,)):
            body = self.store.load_json(run_id, row[0])
            if body['queue_id'] == queue_id and body['review']['hash'] == review_hash:
                review = body['review']
                if digest({key: value for key,value in review.items() if key != 'hash'}) != review_hash:
                    raise PlatformError('DELIVERY_CORRUPT', '队列审阅记录校验失败')
                return review
        return None

    def overview(self, project_id, run_id):
        from .desktop_delivery import visible_review
        overview = self.queue.overview(project_id)
        current = next((item for item in overview['items'] if item['run_id'] == run_id and item['status'] == 'reviewed'), None)
        review = self._review(run_id, current['id'], current['review_hash']) if current else None
        task = self.store.get('tasks', self.store.get('runs', run_id)['task_id'])
        return {'project_id': project_id, 'run_id': run_id, 'task_version': task['version'], 'head_id': overview['head_id'],
                'items': [{key:item[key] for key in ITEM_FIELDS} for item in overview['items']],
                'review': visible_review(review) if review else None}

    def execute(self, project_id, run_id, action, params):
        from .desktop_delivery import visible_review
        if action == 'queue.overview':
            return self.overview(project_id, run_id)
        if action == 'queue.reconcile':
            self.queue.reconcile(project_id)
            return self.overview(project_id, run_id)
        if action == 'queue.request':
            return {'run_id':run_id, **self.queue.request(project_id, run_id, **params)}
        key = params['queue_id']
        row = self.queue._load(project_id, key)
        if row['run_id'] != run_id:
            raise PlatformError('FORBIDDEN', '排队记录不属于当前运行，请选择原候选')
        if action == 'queue.review':
            review = self.queue.review(project_id, key)
            visible = visible_review(review)
            with self.store.transaction():
                self.store.event(run_id, 'desktop.queue.reviewed', {'queue_id':key, 'review':review})
            return {'queue_id':key, 'review':visible}
        if action == 'queue.apply':
            if self._review(run_id, key, params['review_hash']) is None:
                raise PlatformError('APPROVAL_STALE', '先在桌面查看队首的完整组合改动和测试，再批准集成')
            value = self.queue.apply(project_id, key, params['review_hash'], params['request_id'])
        elif action == 'queue.resume':
            value = self.queue.resume(project_id, key, params['request_id'])
        else:
            value = self.queue.cancel(project_id, key, params['reason'], params['request_id'])
        return {field:value[field] for field in ITEM_FIELDS}
