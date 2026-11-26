"""One shared discussion source; only explicit versioned approval creates a fact."""
import json
from contextlib import ExitStack

from .application import page, version
from .contracts import PlatformError, canonical, digest, text
from .runtime import project_lock, task_lock
from .run_identity import identity
from .storage import now, uid


class DiscussionService:
    def __init__(self, store):
        self.store = store

    def _mutate(self, project_id, request_id, value, action, *, lock_decision_id=None):
        request_id = text(request_id, 'request_id', 200)
        with project_lock(self.store, project_id), ExitStack() as locks, self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            if lock_decision_id is not None:
                row = self.store.db.execute('SELECT task_id FROM decision_records WHERE project_id=? AND id=?', (project_id, lock_decision_id)).fetchone()
                if row is None:
                    raise PlatformError('FORBIDDEN', '待批准决策不属于当前项目')
                tasks = self.store.db.execute('SELECT id FROM tasks WHERE project_id=? AND (? IS NULL OR id=?) ORDER BY id',
                                              (project_id, row['task_id'], row['task_id'])).fetchall()
                for task in tasks:
                    locks.enter_context(task_lock(self.store, task['id']))
            result = action()
            self.store.remember(request_id, value, canonical(result))
            return result

    def _thread(self, project_id, thread_id):
        row = self.store.db.execute('SELECT * FROM discussion_threads WHERE id=?', (thread_id,)).fetchone()
        if row is None:
            raise PlatformError('NOT_FOUND', '讨论不存在')
        if row['project_id'] != project_id:
            raise PlatformError('FORBIDDEN', '讨论不属于当前项目')
        return row

    def create(self, project_id, title, participants, request_id, *, task_id=None):
        title = text(title, 'title', 200)
        if not isinstance(participants, list) or not 1 <= len(participants) <= 30:
            raise PlatformError('VALIDATION_ERROR', '讨论需要 1—30 位同项目参与者')
        participants = sorted({text(item, 'agent_id', 100) for item in participants})
        value = {'command': 'discussion.create', 'project_id': project_id, 'title': title,
                 'participants': participants, 'task_id': task_id}
        def create():
            if task_id is not None and self.store.get('tasks', task_id)['project_id'] != project_id:
                raise PlatformError('FORBIDDEN', '讨论任务不属于当前项目')
            agents = [self.store.get('agents', item) for item in participants]
            if any(agent['project_id'] != project_id or agent['status'] != 'active' for agent in agents):
                raise PlatformError('FORBIDDEN', '参与者必须是同项目活动成员')
            key = uid()
            self.store.db.execute("INSERT INTO discussion_threads VALUES(?,?,?,?,'open',1,?)", (key, project_id, task_id, title, now()))
            for agent in agents:
                self.store.db.execute('INSERT INTO discussion_participants VALUES(?,?,?,?)', (project_id, key, agent['id'], agent['version']))
            return {'thread_id': key, 'version': 1}
        return self._mutate(project_id, request_id, value, create)

    def _versioned_thread(self, project_id, thread_id, expected_version):
        thread = self._thread(project_id, thread_id)
        if thread['version'] != expected_version:
            raise PlatformError('VERSION_CONFLICT', '讨论版本已改变，请重新读取后操作')
        return thread

    def join(self, project_id, thread_id, agent_id, expected_version, request_id):
        version(expected_version)
        agent_id = text(agent_id, 'agent_id', 100)
        value = {'command': 'discussion.join', 'project_id': project_id, 'thread_id': thread_id,
                 'agent_id': agent_id, 'expected_version': expected_version}
        def join():
            thread = self._versioned_thread(project_id, thread_id, expected_version)
            if thread['status'] != 'open':
                raise PlatformError('INVALID_TRANSITION', '已关闭的讨论不能追加成员')
            agent = self.store.get('agents', agent_id)
            if agent['project_id'] != project_id or agent['status'] != 'active':
                raise PlatformError('FORBIDDEN', '参与者必须是同项目活动成员')
            if self.store.db.execute('SELECT 1 FROM discussion_participants WHERE thread_id=? AND agent_id=?', (thread_id, agent_id)).fetchone():
                return {'thread_id': thread_id, 'version': thread['version'], 'status': 'open'}
            if self.store.db.execute('SELECT count(*) FROM discussion_participants WHERE thread_id=?', (thread_id,)).fetchone()[0] >= 30:
                raise PlatformError('VALIDATION_ERROR', '同一讨论最多 30 位参与者')
            self.store.db.execute('INSERT INTO discussion_participants VALUES(?,?,?,?)', (project_id, thread_id, agent_id, agent['version']))
            self.store.db.execute('UPDATE discussion_threads SET version=version+1 WHERE id=?', (thread_id,))
            return {'thread_id': thread_id, 'version': thread['version'] + 1, 'status': 'open'}
        return self._mutate(project_id, request_id, value, join)

    def close(self, project_id, thread_id, expected_version, request_id):
        version(expected_version)
        value = {'command': 'discussion.close', 'project_id': project_id, 'thread_id': thread_id,
                 'expected_version': expected_version}
        def close():
            thread = self._versioned_thread(project_id, thread_id, expected_version)
            changed = thread['status'] == 'open'
            if changed:
                self.store.db.execute("UPDATE discussion_threads SET status='closed',version=version+1 WHERE id=?", (thread_id,))
            return {'thread_id': thread_id, 'version': thread['version'] + int(changed), 'status': 'closed'}
        return self._mutate(project_id, request_id, value, close)

    def threads(self, project_id, agent_id=None):
        self.store.get('projects', project_id)
        if agent_id is not None and self.store.get('agents', agent_id)['project_id'] != project_id:
            raise PlatformError('FORBIDDEN', '参与者不属于当前项目')
        return [dict(row) for row in self.store.db.execute('SELECT t.* FROM discussion_threads t WHERE project_id=? AND '
            '(? IS NULL OR EXISTS(SELECT 1 FROM discussion_participants p WHERE p.thread_id=t.id AND p.agent_id=?)) '
            'ORDER BY t.created_at,t.id', (project_id, agent_id, agent_id))]

    def participant(self, run, thread_id=None):
        bound = identity(self.store, run)
        project_id, agent_id = bound['task']['project_id'], bound['agent_id']
        if self.store.get('agents', agent_id)['status'] != 'active':
            raise PlatformError('FORBIDDEN', '已归档成员不能参与新的讨论操作')
        if thread_id is not None:
            self._thread(project_id, thread_id)
            if not self.store.db.execute('SELECT 1 FROM discussion_participants WHERE project_id=? AND thread_id=? AND agent_id=?',
                                         (project_id, thread_id, agent_id)).fetchone():
                raise PlatformError('FORBIDDEN', '当前运行的 Agent 不是讨论参与者')
        return bound

    def participant_threads(self, run, after, limit):
        from .tools import validate
        validate('discussion_threads', {'after': after, 'limit': limit})
        bound = self.participant(run)
        rows = self.store.db.execute('SELECT t.rowid AS cursor,t.* FROM discussion_threads t JOIN discussion_participants p '
            'ON p.thread_id=t.id AND p.project_id=t.project_id WHERE t.project_id=? AND p.agent_id=? AND t.rowid>? ORDER BY t.rowid LIMIT ?',
            (bound['task']['project_id'], bound['agent_id'], after, limit + 1)).fetchall()
        return {'threads': [{key:row[key] for key in ('id','task_id','title','status','version')} for row in rows[:limit]],
                'has_more': len(rows) > limit, 'next_after': rows[min(len(rows),limit)-1]['cursor'] if rows else after}

    def participant_history(self, run, thread_id, after, limit):
        from .tools import validate
        validate('discussion_read', {'thread_id':thread_id, 'after':after, 'limit':limit})
        bound = self.participant(run, thread_id)
        return {**self.history(bound['task']['project_id'], thread_id, after, limit), 'opinions_are_approved_facts': False}

    def _post_request(self, operation):
        args = json.loads(operation['args'])
        if operation['name'] != 'discussion_post' or operation['args_hash'] != digest({'name':'discussion_post','args':args}):
            raise PlatformError('OPERATION_CONFLICT', '共享发言操作的名称或参数与审计记录不一致')
        run = self.store.get('runs', operation['run_id'])
        project_id = identity(self.store, run)['task']['project_id']
        value = {'command':'discussion.post', 'project_id':project_id, 'operation_id':operation['id'], 'args_hash':operation['args_hash']}
        return run, args, value

    def posted(self, operation):
        _, _, value = self._post_request(operation)
        receipt = self.store.receipt('discussion-post-' + operation['id'], value)
        events = [self.store.load_json(operation['run_id'], row['payload']) for row in self.store.db.execute(
            "SELECT payload FROM events WHERE run_id=? AND type='discussion.posted'", (operation['run_id'],))]
        events = [item for item in events if item.get('operation_id') == operation['id']]
        if not receipt and not events:
            return None
        try:
            result = json.loads(receipt)
            if len(events) != 1 or set(result) != {'message_id','thread_id','sequence'} or any(events[0].get(key) != item for key,item in result.items()):
                raise ValueError('post receipt/event mismatch')
            message = self.store.db.execute('SELECT * FROM discussion_messages WHERE project_id=? AND id=?',
                                            (value['project_id'], result['message_id'])).fetchone()
            if (message is None or message['thread_id'] != result['thread_id'] or message['sequence'] != result['sequence'] or
                    message['source_message_id'] != events[0].get('source_message_id')):
                raise ValueError('post message reference')
            source = self.store.db.execute('SELECT run_id FROM messages WHERE id=?', (message['source_message_id'],)).fetchone()
            if source is None or source[0] != operation['run_id']:
                raise ValueError('post original Run')
            self._message(value['project_id'], message)
            return result
        except (TypeError, ValueError):
            raise PlatformError('OPERATION_CONFLICT', '共享发言回执、审计事件与原始消息不一致，停止自动恢复') from None

    def post(self, operation):
        from .run_identity import require_run_binding
        recorded = self.posted(operation)
        if recorded is not None:
            return recorded
        run, args, value = self._post_request(operation)
        project_id = value['project_id']
        def post():
            bound = require_run_binding(self.store, run)
            self.participant(run, args['thread_id'])
            if run['state'] not in {'created','running','recovering','paused'}:
                raise PlatformError('INVALID_TRANSITION', '已结束运行不能追加讨论意见')
            if self._thread(project_id, args['thread_id'])['status'] != 'open':
                raise PlatformError('INVALID_TRANSITION', '讨论已关闭，原始回复仍保存在成员会话中')
            original = None
            for event in self.store.db.execute("SELECT id,payload FROM events WHERE run_id=? AND type='model.turn.completed' ORDER BY sequence", (run['id'],)):
                message = self.store.load_json(run['id'], event['payload'])['message']
                for call in message.get('tool_calls', []):
                    if call.get('id') != operation['call_id']:
                        continue
                    function = call.get('function', {})
                    if function.get('name') != operation['name'] or json.loads(function.get('arguments', 'null')) != args:
                        raise PlatformError('OPERATION_CONFLICT', '共享发言与原始模型工具调用不一致')
                    original = self.store.db.execute('SELECT * FROM messages WHERE project_id=? AND run_id=? AND source_event_id=?',
                        (project_id, run['id'], event['id'])).fetchone()
                    break
                else:
                    continue
                break
            if original is None or not isinstance(original['content'], str) or not original['content'].strip():
                raise PlatformError('VALIDATION_ERROR', '共享发言需要在同一轮 assistant.content 写出非空原始意见')
            text(original['content'], 'content', 100000)  # Validate without normalizing the original reply.
            owner = self._source_owner(original)
            if (owner['agent_id'], owner['profile_version']) != (bound['agent_id'], bound['profile_version']):
                raise PlatformError('FORBIDDEN', '不能以其他身份发表共享意见')
            previous = self.store.db.execute('SELECT id,sequence FROM discussion_messages WHERE thread_id=? AND source_message_id=?',
                                            (args['thread_id'], original['id'])).fetchone()
            result = ({'message_id':previous['id'], 'thread_id':args['thread_id'], 'sequence':previous['sequence']} if previous else
                      self._append(project_id, args['thread_id'], original['content'], source=original['id'],
                                   agent_id=bound['agent_id'], profile_version=bound['profile_version']))
            self.store.event(run['id'], 'discussion.posted', {**result, 'operation_id':operation['id'], 'source_message_id':original['id']})
            return result
        return self._mutate(project_id, 'discussion-post-' + operation['id'], value, post)

    def _message(self, project_id, row):
        result = dict(row)
        if row['source_message_id']:
            original = self.store.db.execute('SELECT * FROM messages WHERE project_id=? AND id=?', (project_id, row['source_message_id'])).fetchone()
            owner = self._source_owner(original)
            if (owner['agent_id'] != row['sender_agent_id'] or owner['profile_version'] != row['profile_version']):
                raise PlatformError('DISCUSSION_CORRUPT', '共享消息的原始身份不一致')
            content = original['content']
        else:
            content = self.store.artifacts.unpack(project_id, row['content'])
        if not isinstance(content, str) or digest(content) != row['content_hash']:
            raise PlatformError('DISCUSSION_CORRUPT', '共享消息正文校验失败')
        result['content'] = content
        return result

    def _source_owner(self, original):
        if original is None or original['sender'] != 'assistant':
            raise PlatformError('FORBIDDEN', '只能引用已持久化的 Agent 原始回复')
        if original['run_id'] and original['source_event_id']:
            event = self.store.db.execute("SELECT payload FROM events WHERE id=? AND run_id=? AND type='model.turn.completed'", (original['source_event_id'], original['run_id'])).fetchone()
            if event is not None and self.store.load_json(original['run_id'], event[0]).get('message', {}).get('content') == original['content']:
                return identity(self.store, self.store.get('runs', original['run_id']))
        turn = self.store.db.execute("SELECT * FROM chat_turns WHERE reply_message_id=? AND project_id=? AND conversation_id=? AND state='completed'",
                                     (original['id'], original['project_id'], original['conversation_id'])).fetchone()
        if turn is not None:
            completed = self.store.db.execute("SELECT payload FROM chat_events WHERE turn_id=? AND type='chat.completed'", (turn['id'],)).fetchall()
            if (len(completed) == 1 and json.loads(completed[0][0]).get('reply_message_id') == original['id'] and
                    digest(json.loads(turn['input'])) == turn['input_hash']):
                return {'agent_id': turn['agent_id'], 'profile_version': turn['profile_version']}
        raise PlatformError('FORBIDDEN', '原始回复缺少可核对的完成记录或身份来源')

    def history(self, project_id, thread_id, after=0, limit=50):
        thread = self._thread(project_id, thread_id)
        page(after, limit)
        rows = self.store.db.execute('SELECT * FROM discussion_messages WHERE thread_id=? AND sequence>? ORDER BY sequence LIMIT ?', (thread_id, after, limit + 1)).fetchall()
        messages = [self._message(project_id, row) for row in rows[:limit]]
        return {'thread_id': thread_id, 'task_id': thread['task_id'], 'version': thread['version'],
                'messages': messages, 'has_more': len(rows) > limit, 'next_after': messages[-1]['sequence'] if messages else after}

    def _append(self, project_id, thread_id, content, *, source=None, agent_id=None, profile_version=None):
        if self._thread(project_id, thread_id)['status'] != 'open':
            raise PlatformError('INVALID_TRANSITION', '讨论已关闭，只能读取原记录')
        key = uid()
        sequence = self.store.db.execute('SELECT coalesce(max(sequence),0)+1 FROM discussion_messages WHERE thread_id=?', (thread_id,)).fetchone()[0]
        encoded = self.store.artifacts.pack(project_id, 'discussion-message', content) if source is None else None
        self.store.db.execute('INSERT INTO discussion_messages VALUES(?,?,?,?,?,?,?,?,?,?)',
            (key, project_id, thread_id, sequence, agent_id, profile_version, encoded, source, digest(content), now()))
        return {'message_id': key, 'thread_id': thread_id, 'sequence': sequence}

    def send(self, project_id, thread_id, content, request_id):
        text(content, 'content', 10000)  # Preserve the original whitespace and code.
        self._thread(project_id, thread_id)
        value = {'command': 'discussion.send', 'project_id': project_id, 'thread_id': thread_id, 'content': content}
        return self._mutate(project_id, request_id, value, lambda: self._append(project_id, thread_id, content))

    def share(self, project_id, thread_id, message_id, request_id):
        self._thread(project_id, thread_id)
        value = {'command': 'discussion.share', 'project_id': project_id, 'thread_id': thread_id, 'message_id': message_id}
        def share():
            original = self.store.db.execute('SELECT * FROM messages WHERE id=? AND project_id=?', (message_id, project_id)).fetchone()
            owner = self._source_owner(original)
            if not self.store.db.execute('SELECT 1 FROM discussion_participants WHERE thread_id=? AND agent_id=?', (thread_id, owner['agent_id'])).fetchone():
                raise PlatformError('FORBIDDEN', '原始回复的 Agent 不是讨论参与者')
            previous = self.store.db.execute('SELECT id,sequence FROM discussion_messages WHERE thread_id=? AND source_message_id=?', (thread_id, message_id)).fetchone()
            if previous:
                return {'message_id': previous['id'], 'thread_id': thread_id, 'sequence': previous['sequence']}
            return self._append(project_id, thread_id, original['content'], source=message_id,
                                agent_id=owner['agent_id'], profile_version=owner['profile_version'])
        return self._mutate(project_id, request_id, value, share)

    def _scope(self, project_id, thread_id):
        thread = self._thread(project_id, thread_id)
        task = self.store.get('tasks', thread['task_id']) if thread['task_id'] else None
        return {'project_version': self.store.get('projects', project_id)['version'], 'thread_version': thread['version'],
                'message_sequence': self.store.db.execute('SELECT coalesce(max(sequence),0) FROM discussion_messages WHERE thread_id=?', (thread_id,)).fetchone()[0],
                'task_version': task['version'] if task else None, 'revision_id': task['revision_id'] if task else None}

    def _decision(self, project_id, decision_id):
        row = self.store.db.execute('SELECT * FROM decision_records WHERE id=?', (decision_id,)).fetchone()
        if row is None:
            raise PlatformError('NOT_FOUND', '决策不存在')
        if row['project_id'] != project_id:
            raise PlatformError('FORBIDDEN', '决策不属于当前项目')
        data = self.store.artifacts.unpack(project_id, row['data'])
        fields = {'project_id', 'thread_id', 'task_id', 'revision_id', 'scope', 'content', 'messages', 'artifacts', 'supersedes_id'}
        if (not isinstance(data, dict) or set(data) != fields or not isinstance(data['scope'], dict) or
                not isinstance(data['content'], str) or not isinstance(data['messages'], list) or not data['messages'] or
                not isinstance(data['artifacts'], list) or digest(data) != row['target_hash'] or
                any(data.get(field) != row[field] for field in ('project_id','thread_id','task_id','revision_id','supersedes_id'))):
            raise PlatformError('DECISION_CORRUPT', '决策内容与目标哈希或作用域不一致')
        for evidence in data['messages']:
            if not isinstance(evidence, dict) or set(evidence) != {'message_id','hash'} or not all(isinstance(item, str) for item in evidence.values()):
                raise PlatformError('DECISION_CORRUPT', '决策消息证据格式无效')
            message = self.store.db.execute('SELECT * FROM discussion_messages WHERE id=? AND thread_id=?', (evidence['message_id'], row['thread_id'])).fetchone()
            if message is None or digest(self._message(project_id, message)) != evidence['hash']:
                raise PlatformError('DECISION_CORRUPT', '决策引用的讨论证据不一致')
        for reference in data['artifacts']:
            self.store.artifacts.read(project_id, reference)
        return row, data

    def _effective(self, project_id, decision_id):
        return bool(self.store.db.execute("SELECT 1 FROM decision_resolutions r WHERE r.project_id=? AND r.decision_id=? AND r.action='approve' "
            "AND NOT EXISTS(SELECT 1 FROM decision_records d JOIN decision_resolutions x ON x.decision_id=d.id WHERE d.supersedes_id=r.decision_id AND x.action='approve')",
            (project_id, decision_id)).fetchone())

    def propose(self, project_id, thread_id, content, message_ids, artifact_ids, expected_project_version,
                expected_thread_version, expected_task_version, request_id, *, supersedes_id=None):
        text(content, 'content', 10000)
        version(expected_project_version)
        version(expected_thread_version)
        if expected_task_version is not None:
            version(expected_task_version)
        if not isinstance(message_ids, list) or not 1 <= len(message_ids) <= 100 or not isinstance(artifact_ids, list) or len(artifact_ids) > 30:
            raise PlatformError('VALIDATION_ERROR', '决策需要 1—100 条消息证据，最多 30 项受控证据对象')
        message_ids = sorted({text(item, 'message_id', 100) for item in message_ids})
        artifact_ids = sorted({text(item, 'artifact_id', 100) for item in artifact_ids})
        self._thread(project_id, thread_id)
        value = {'command': 'decision.propose', 'project_id': project_id, 'thread_id': thread_id, 'content': content,
                 'message_ids': message_ids, 'artifact_ids': artifact_ids, 'expected_project_version': expected_project_version,
                 'expected_thread_version': expected_thread_version, 'expected_task_version': expected_task_version, 'supersedes_id': supersedes_id}
        def propose():
            thread = self._thread(project_id, thread_id)
            if thread['status'] != 'open':
                raise PlatformError('INVALID_TRANSITION', '已关闭的讨论不能新增提案')
            scope = self._scope(project_id, thread_id)
            if (scope['project_version'], scope['thread_version'], scope['task_version']) != (expected_project_version, expected_thread_version, expected_task_version):
                raise PlatformError('VERSION_CONFLICT', '项目、讨论或任务版本已改变，请重新核对结论')
            if supersedes_id is not None:
                parent, _ = self._decision(project_id, supersedes_id)
                if parent['task_id'] != thread['task_id'] or not self._effective(project_id, supersedes_id):
                    raise PlatformError('APPROVAL_STALE', '只能替代当前有效的同作用域决策')
            messages = []
            for key in message_ids:
                row = self.store.db.execute('SELECT * FROM discussion_messages WHERE id=? AND thread_id=?', (key, thread_id)).fetchone()
                if row is None:
                    raise PlatformError('FORBIDDEN', '消息证据不属于当前讨论')
                messages.append({'message_id': key, 'hash': digest(self._message(project_id, row))})
            references = []
            for key in artifact_ids:
                reference = next((item for item in self.store.artifacts.references() if item['id'] == key and item['project_id'] == project_id), None)
                if reference is None:
                    raise PlatformError('FORBIDDEN', '证据对象不属于当前项目')
                self.store.artifacts.read(project_id, reference)
                references.append(reference)
            key = uid()
            body = {'project_id': project_id, 'thread_id': thread_id, 'task_id': thread['task_id'], 'revision_id': scope['revision_id'],
                    'scope': scope, 'content': content, 'messages': messages, 'artifacts': references, 'supersedes_id': supersedes_id}
            checksum = digest(body)
            encoded = self.store.artifacts.pack(project_id, 'decision', body)
            self.store.db.execute('INSERT INTO decision_records VALUES(?,?,?,?,?,?,?,?,?)',
                (key, project_id, thread_id, thread['task_id'], scope['revision_id'], supersedes_id, encoded, checksum, now()))
            return {'decision_id': key, 'hash': checksum, 'status': 'proposed'}
        return self._mutate(project_id, request_id, value, propose)

    def resolve(self, project_id, decision_id, action, target_hash, reason, request_id):
        if action not in {'approve', 'reject'}:
            raise PlatformError('VALIDATION_ERROR', '只能明确批准或驳回决策提案')
        reason = text(reason, 'reason', 2000)
        value = {'command': 'decision.resolve', 'project_id': project_id, 'decision_id': decision_id,
                 'action': action, 'target_hash': target_hash, 'reason': reason}
        def resolve():
            row, data = self._decision(project_id, decision_id)
            if row['target_hash'] != target_hash:
                raise PlatformError('APPROVAL_STALE', '批准目标哈希与提案不一致')
            if self.store.db.execute('SELECT 1 FROM decision_resolutions WHERE decision_id=?', (decision_id,)).fetchone():
                raise PlatformError('INVALID_TRANSITION', '该提案已经明确处理，原决定不可覆盖')
            current = self.store.get('projects', project_id)['version']
            if action == 'approve':
                if self._scope(project_id, row['thread_id']) != data['scope'] or row['supersedes_id'] and not self._effective(project_id, row['supersedes_id']):
                    raise PlatformError('APPROVAL_STALE', '项目、讨论、任务或被替代结论已改变，先重新核对提案')
                self.store.db.execute('UPDATE projects SET version=version+1 WHERE id=?', (project_id,))
            self.store.db.execute("INSERT INTO decision_resolutions VALUES(?,?,?,'user',?,?,?,?)",
                (project_id, decision_id, action, current, current + int(action == 'approve'), reason, now()))
            return {'decision_id': decision_id, 'status': 'approved' if action == 'approve' else 'rejected',
                    'project_version': current + int(action == 'approve')}
        return self._mutate(project_id, request_id, value, resolve, lock_decision_id=decision_id if action == 'approve' else None)

    def decisions(self, project_id, effective_only=False):
        self.store.get('projects', project_id)
        if type(effective_only) is not bool:
            raise PlatformError('VALIDATION_ERROR', '有效决策筛选需要布尔值')
        result = []
        for row in self.store.db.execute('SELECT id FROM decision_records WHERE project_id=? ORDER BY created_at,id', (project_id,)):
            record, body = self._decision(project_id, row['id'])
            effective = self._effective(project_id, row['id'])
            if effective_only and not effective:
                continue
            resolution = self.store.db.execute('SELECT * FROM decision_resolutions WHERE decision_id=?', (row['id'],)).fetchone()
            result.append({'id': row['id'], 'hash': record['target_hash'], 'data': body, 'effective': effective,
                           'resolution': dict(resolution) if resolution else None})
        return result

    def run_references(self, project_id, task_id):
        result = []
        for row in self.store.db.execute('SELECT id FROM decision_records WHERE project_id=? AND (task_id IS NULL OR task_id=?) ORDER BY id', (project_id, task_id)):
            if self._effective(project_id, row['id']):
                record, _ = self._decision(project_id, row['id'])
                result.append({'decision_id': row['id'], 'hash': record['target_hash']})
        return result

    def bound_references(self, run):
        rows = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='project.decisions.bound'", (run['id'],)).fetchall()
        if not rows:
            return []
        if len(rows) != 1:
            raise PlatformError('DECISION_BINDING_INVALID', '运行的正式决策绑定重复')
        references = self.store.load_json(run['id'], rows[0][0])
        if not isinstance(references, list) or any(not isinstance(item, dict) or set(item) != {'decision_id','hash'} for item in references):
            raise PlatformError('DECISION_BINDING_INVALID', '运行的正式决策绑定格式无效')
        return references

    def run_context(self, run):
        task = self.store.get('tasks', run['task_id'])
        result = []
        for reference in self.bound_references(run):
            row, body = self._decision(task['project_id'], reference['decision_id'])
            if row['target_hash'] != reference['hash'] or row['task_id'] not in {None, task['id']}:
                raise PlatformError('DECISION_BINDING_INVALID', '运行的正式决策哈希或作用域不一致')
            resolution = self.store.db.execute("SELECT 1 FROM decision_resolutions WHERE decision_id=? AND action='approve'", (row['id'],)).fetchone()
            if resolution is None:
                raise PlatformError('DECISION_BINDING_INVALID', '未批准的提案不能进入运行正式上下文')
            result.append({'decision_id': row['id'], 'hash': row['target_hash'], 'content': body['content']})
        return result
