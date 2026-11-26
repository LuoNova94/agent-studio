"""Desktop read context; mutations retain the shared discussion service rules."""
from .discussions import DiscussionService
from .contracts import PlatformError, canonical


def bounded_messages(messages):
    """Leave room for decision metadata and the two-megabyte bridge envelope."""
    result, size = [], 0
    for message in messages:
        encoded = len(canonical(message).encode('utf-8'))
        if result and size + encoded > 1_000_000:
            break
        result.append(message)
        size += encoded
    return result


class DesktopDiscussions:
    def __init__(self, store):
        self.store = store
        self.service = DiscussionService(store)

    def threads(self, project_id):
        result = self.service.threads(project_id)
        for thread in result:
            thread['participants'] = [dict(row) for row in self.store.db.execute(
                'SELECT agent_id,profile_version FROM discussion_participants WHERE project_id=? AND thread_id=? ORDER BY agent_id',
                (project_id, thread['id']))]
        return result

    def history(self, project_id, thread_id, after=0):
        history = self.service.history(project_id, thread_id, after, limit=20)
        messages = bounded_messages(history['messages'])
        if len(messages) < len(history['messages']):
            history.update(messages=messages, has_more=True, next_after=messages[-1]['sequence'])
        scope = self.service._scope(project_id, thread_id)
        return {**history, 'project_id': project_id, 'project_version': scope['project_version'],
                'task_version': scope['task_version'], 'revision_id': scope['revision_id']}

    def review(self, project_id, decision_id, after=0):
        record, body = self.service._decision(project_id, decision_id)
        if type(after) is not int or not 0 <= after <= len(body['messages']):
            raise PlatformError('VALIDATION_ERROR', '审阅依据游标无效')
        resolution = self.store.db.execute('SELECT * FROM decision_resolutions WHERE decision_id=?', (decision_id,)).fetchone()
        messages = [self.service._message(project_id, self.store.db.execute(
            'SELECT * FROM discussion_messages WHERE id=? AND thread_id=?', (item['message_id'], record['thread_id'])).fetchone())
            for item in body['messages'][after:after + 20]]
        messages = bounded_messages(messages)
        next_after = after + len(messages)
        return {'id': decision_id, 'hash': record['target_hash'], 'data': body,
                'effective': self.service._effective(project_id, decision_id),
                'resolution': dict(resolution) if resolution else None, 'evidence_messages': messages,
                'evidence_next_after': next_after, 'evidence_has_more': next_after < len(body['messages']),
                'stale': self.service._scope(project_id, record['thread_id']) != body['scope'] or
                    bool(record['supersedes_id'] and not self.service._effective(project_id, record['supersedes_id']))}

    def decision_page(self, project_id, after=0):
        self.store.get('projects', project_id)
        rows = self.store.db.execute('SELECT rowid AS cursor,id FROM decision_records WHERE project_id=? AND rowid>? ORDER BY rowid LIMIT 21',
                                     (project_id, after)).fetchall()
        items = []
        for row in rows[:20]:
            record, body = self.service._decision(project_id, row['id'])
            resolution = self.store.db.execute('SELECT * FROM decision_resolutions WHERE decision_id=?', (row['id'],)).fetchone()
            truncated = len(body['content']) > 1000
            items.append({'id':row['id'], 'hash':record['target_hash'], 'effective':self.service._effective(project_id,row['id']),
                'resolution':dict(resolution) if resolution else None,
                'data':{'project_id':project_id,'thread_id':body['thread_id'],'task_id':body['task_id'],
                        'content':body['content'][:1000] + ('…' if truncated else ''),'content_truncated':truncated}})
        return {'project_id':project_id,'items':items,'has_more':len(rows)>20,'next_after':rows[min(len(rows),20)-1]['cursor'] if rows else after}
