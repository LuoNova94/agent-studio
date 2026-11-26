import json
import os
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import test_harness as support
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError, Turn, canonical
from agent_platform.discussions import DiscussionService
from agent_platform.models import ScriptedAdapter
from agent_platform.policies import ToolPolicies, default_policy
from agent_platform.runtime import Harness
from agent_platform.storage import Store


def call(name, arguments, identifier):
    return {'id': identifier, 'type': 'function', 'function': {'name': name, 'arguments': canonical(arguments)}}


class SharedAdapter:
    """Offline discussion followed by real controlled fixture tools."""
    opinion = '离线成员原始回复：我已读取共同意见，将在原文件授权内修复并接受独立复验。'

    def __init__(self, thread):
        self.thread = thread
        self.read = None

    def complete(self, messages, tools):
        completed = {item['tool_call_id']: item for item in messages if item['role'] == 'tool'}
        if 'shared-list' not in completed:
            return Turn({'role':'assistant','content':None,'tool_calls':[call('discussion_threads', {'after':0,'limit':20}, 'shared-list')]})
        if 'shared-read' not in completed:
            assert self.thread in [item['id'] for item in json.loads(completed['shared-list']['content'])['threads']]
            return Turn({'role':'assistant','content':None,'tool_calls':[call('discussion_read', {'thread_id':self.thread,'after':0,'limit':20}, 'shared-read')]})
        if 'shared-post' not in completed:
            self.read = json.loads(completed['shared-read']['content'])
            return Turn({'role':'assistant','content':self.opinion,'tool_calls':[call('discussion_post', {'thread_id':self.thread}, 'shared-post')]})
        retained = [item for item in messages if not (item['role'] == 'tool' and item['tool_call_id'].startswith('shared-'))
                    and not (item.get('tool_calls') and item['tool_calls'][0]['id'].startswith('shared-'))]
        return ScriptedAdapter().complete(retained, tools)


class DiscussionToolsTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def thread(self, name='共同讨论', participants=None):
        return DiscussionService(self.store).create(self.project, name, participants or [self.agent], name)['thread_id']

    def invoke(self, run, name, arguments, identifier):
        return self.harness._tool(self.store.get('runs', run), call(name, arguments, identifier), None)

    def original_post(self, run, thread, identifier='post', content='保留专业回复原文'):
        request = call('discussion_post', {'thread_id':thread}, identifier)
        with self.store.transaction():
            self.store.event(run, 'model.turn.completed', {'message':{'role':'assistant','content':content,'tool_calls':[request]}, 'usage':{}})
        return request

    def test_participant_reads_and_replies_without_promoting_opinions_to_facts(self):
        from agent_platform.snapshots import SnapshotService
        thread = self.thread()
        service = DiscussionService(self.store)
        service.send(self.project, thread, '未批准的意见，仅作共同核对。', 'opinion')
        run = self.harness.start(self.task(), 'fake')
        base = self.harness._messages(self.store.get('runs', run))
        self.assertNotIn('未批准的意见', canonical(base))
        adapter = SharedAdapter(thread)
        self.assertEqual(self.harness.execute(run, adapter)['run_state'], 'completed')
        self.assertEqual(adapter.read['messages'][0]['content'], '未批准的意见，仅作共同核对。')
        self.assertFalse(adapter.read['opinions_are_approved_facts'])
        message = service.history(self.project, thread)['messages'][-1]
        self.assertEqual(message['content'], adapter.opinion)
        self.assertEqual(message['sender_agent_id'], self.agent)
        self.assertEqual(message['profile_version'], 1)
        self.assertIsNotNone(message['source_message_id'])
        raw = self.store.db.execute('SELECT content FROM discussion_messages WHERE id=?', (message['id'],)).fetchone()[0]
        self.assertIsNone(raw)
        self.assertEqual(service.decisions(self.project, effective_only=True), [])
        operation = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND name='discussion_post'", (run,)).fetchone()
        self.assertEqual(self.store.load_json(run, operation['result'])['message_id'], message['id'])
        self.assertEqual(service.share(self.project, thread, message['source_message_id'], 'user-shares-same')['message_id'], message['id'])
        snapshot = self.root / 'shared-snapshot'
        SnapshotService(self.store).create(snapshot)
        SnapshotService.restore(snapshot, self.root / 'shared-restored')
        with closing(Store(self.root / 'shared-restored')) as restored:
            self.assertEqual(DiscussionService(restored).history(self.project, thread)['messages'][-1], message)

    def test_tools_reject_foreign_nonparticipant_and_spoofed_arguments(self):
        from agent_platform.tools import definitions
        schemas = {entry['function']['name']:entry['function']['parameters'] for entry in definitions()}
        self.assertEqual(schemas['file_patch']['properties']['after']['type'], 'string')
        self.assertEqual(schemas['discussion_read']['properties']['after']['type'], 'integer')
        outsider = self.store.create_agent(self.project, {**BACKEND_EXAMPLE,'name':'outsider'}, 'outsider')
        hidden = self.thread('非参与讨论', [outsider])
        other = self.store.project(self.root / 'other')
        foreign_member = self.store.create_agent(other, BACKEND_EXAMPLE, 'foreign')
        foreign = DiscussionService(self.store).create(other, 'foreign', [foreign_member], 'foreign-thread')['thread_id']
        run = self.harness.start(self.task(), 'fake')
        visible = self.invoke(run, 'discussion_threads', {'after':0,'limit':20}, 'list')
        self.assertEqual(visible['threads'], [])
        for thread in (hidden, foreign):
            for name, arguments in (('discussion_read', {'thread_id':thread,'after':0,'limit':20}),
                                    ('discussion_post', {'thread_id':thread})):
                with self.assertRaises(PlatformError) as failure:
                    self.invoke(run, name, arguments, name + thread)
                self.assertEqual(failure.exception.code, 'FORBIDDEN')
        thread = self.thread()
        for name, arguments in (('discussion_post', {'thread_id':thread,'sender_agent_id':self.agent}),
                                ('discussion_post', {'thread_id':thread,'content':'不能由工具参数冒充原文'}),
                                ('discussion_read', {'thread_id':thread,'after':True,'limit':20}),
                                ('discussion_threads', {'after':0,'limit':21})):
            with self.assertRaises(PlatformError):
                self.invoke(run, name, arguments, 'invalid-' + name)
        self.assertEqual(DiscussionService(self.store).history(self.project, thread)['messages'], [])

    def test_thread_and_message_cursors_preserve_all_records(self):
        first, second = self.thread('first'), self.thread('second')
        service = DiscussionService(self.store)
        for index in range(21):
            service.send(self.project, first, '意见 ' + str(index), 'opinion-' + str(index))
        run = self.harness.start(self.task(), 'fake')
        page = self.invoke(run, 'discussion_threads', {'after':0,'limit':1}, 'threads-1')
        last = self.invoke(run, 'discussion_threads', {'after':page['next_after'],'limit':1}, 'threads-2')
        self.assertTrue(page['has_more']); self.assertFalse(last['has_more'])
        self.assertEqual({item['id'] for item in page['threads'] + last['threads']}, {first,second})
        page = self.invoke(run, 'discussion_read', {'thread_id':first,'after':0,'limit':20}, 'read-1')
        last = self.invoke(run, 'discussion_read', {'thread_id':first,'after':page['next_after'],'limit':20}, 'read-2')
        self.assertTrue(page['has_more']); self.assertFalse(last['has_more'])
        self.assertEqual([item['sequence'] for item in page['messages'] + last['messages']], list(range(1,22)))

    def test_post_needs_its_own_audited_original_turn_and_closed_retries_do_not_duplicate(self):
        thread = self.thread()
        run = self.harness.start(self.task(), 'fake')
        for identifier, content in (('missing-content', None), ('empty-content', ''), ('too-long', '界' * 100001)):
            request = self.original_post(run, thread, identifier, content)
            result = self.harness._tool(self.store.get('runs',run), request, None)
            self.assertFalse(result['ok'])
            self.assertEqual(result['code'], 'VALIDATION_ERROR')
        result = self.invoke(run, 'discussion_post', {'thread_id':thread}, 'no-original')
        self.assertFalse(result['ok'])
        request = self.original_post(run, thread)
        result = self.harness._tool(self.store.get('runs', run), request, None)
        DiscussionService(self.store).close(self.project, thread, 1, 'close')
        self.assertEqual(self.harness._tool(self.store.get('runs', run), request, None), result)
        request = self.original_post(run, thread, 'after-close')
        rejected = self.harness._tool(self.store.get('runs', run), request, None)
        self.assertFalse(rejected['ok']); self.assertEqual(rejected['code'], 'INVALID_TRANSITION')
        self.assertEqual(len(DiscussionService(self.store).history(self.project, thread)['messages']), 1)
        self.assertFalse(self.store.db.execute("SELECT 1 FROM operations WHERE run_id=? AND status IN ('prepared','executing','unknown')", (run,)).fetchone())

    def test_project_or_member_policy_can_disable_discussion_tools(self):
        self.thread()
        policy = default_policy()
        policy['tools'] = [name for name in policy['tools'] if not name.startswith('discussion_')]
        ToolPolicies(self.store).configure(self.project, policy, 0, 'restrict', agent_id=self.agent)
        run = self.harness.start(self.task(), 'fake')
        with self.assertRaises(PlatformError) as failure:
            self.invoke(run, 'discussion_threads', {'after':0,'limit':20}, 'denied')
        self.assertEqual(failure.exception.code, 'POLICY_DENIED')
        self.assertNotIn('shared_discussion_access', json.loads(self.harness._messages(self.store.get('runs',run))[1]['content']))

    def test_archived_member_cannot_make_new_discussion_operations(self):
        thread = self.thread()
        run = self.harness.start(self.task(), 'fake')
        self.store.db.execute("UPDATE agents SET status='archived' WHERE id=?", (self.agent,))
        with self.assertRaises(PlatformError) as failure:
            DiscussionService(self.store).participant(self.store.get('runs',run),thread)
        self.assertEqual(failure.exception.code, 'FORBIDDEN')
        for name, arguments in (('discussion_threads', {'after':0,'limit':20}),
                                ('discussion_read', {'thread_id':thread,'after':0,'limit':20}),
                                ('discussion_post', {'thread_id':thread})):
            with self.assertRaises(PlatformError) as failure:
                self.invoke(run, name, arguments, name)
            self.assertEqual(failure.exception.code, 'RUN_BINDING_CHANGED')

    def test_old_default_run_keeps_original_permissions_and_can_still_execute(self):
        self.thread()
        legacy = default_policy()
        legacy['tools'] = [name for name in legacy['tools'] if not name.startswith('discussion_')]
        with patch('agent_platform.policies.default_policy', return_value=legacy):
            run = self.harness.start(self.task(), 'fake')
        self.assertEqual(ToolPolicies(self.store).run_policy(self.store.get('runs',run)), legacy)
        with self.assertRaises(PlatformError) as failure:
            self.invoke(run, 'discussion_threads', {'after':0,'limit':20}, 'no-expansion')
        self.assertEqual(failure.exception.code, 'POLICY_DENIED')
        self.assertEqual(self.harness.execute(run, ScriptedAdapter())['run_state'], 'completed')

    def crash(self, run, thread, fault):
        program = '''import sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/'tests'))
from test_discussion_tools import SharedAdapter
from agent_platform.storage import Store
from agent_platform.runtime import Harness
store=Store(Path(sys.argv[1]));Harness(store).execute(sys.argv[2],SharedAdapter(sys.argv[3]),fault=sys.argv[4])
'''
        environment = {key:value for key,value in os.environ.items() if key.upper() in {'PATH','PATHEXT','SYSTEMROOT','WINDIR','TEMP','TMP'}}
        environment.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        child = subprocess.run([sys.executable,'-B','-c',program,str(self.store.root),run,thread,fault],cwd=support.ROOT,
                               env=environment,capture_output=True,text=True,encoding='utf-8',timeout=30)
        self.assertEqual(child.returncode, 86, child.stderr)

    def test_crash_after_post_resumes_closed_thread_without_duplicate_message(self):
        thread = self.thread()
        run = self.harness.start(self.task(), 'fake')
        self.crash(run, thread, 'after_discussion_post')
        service = DiscussionService(self.store)
        self.assertEqual(len(service.history(self.project,thread)['messages']), 1)
        service.close(self.project, thread, 1, 'close')
        self.assertEqual(Harness(self.store).execute(run,SharedAdapter(thread))['run_state'], 'completed')
        self.assertEqual(len(service.history(self.project,thread)['messages']), 1)

    def test_cancel_reconciles_committed_post_without_replay(self):
        thread = self.thread()
        run = self.harness.start(self.task(), 'fake')
        self.crash(run, thread, 'after_discussion_post')
        service = DiscussionService(self.store)
        service.close(self.project, thread, 1, 'close')
        Harness(self.store).cancel(run)
        self.assertEqual(self.store.get('runs',run)['state'], 'cancelled')
        self.assertEqual(len(service.history(self.project,thread)['messages']), 1)
        self.assertEqual(self.store.db.execute("SELECT status FROM operations WHERE run_id=? AND name='discussion_post'", (run,)).fetchone()[0], 'succeeded')

    def test_cancel_never_starts_prepared_post(self):
        thread = self.thread()
        run = self.harness.start(self.task(), 'fake')
        self.crash(run, thread, 'before_discussion_post')
        Harness(self.store).cancel(run)
        self.assertEqual(DiscussionService(self.store).history(self.project,thread)['messages'], [])
        self.assertEqual(self.store.db.execute("SELECT status FROM operations WHERE run_id=? AND name='discussion_post'", (run,)).fetchone()[0], 'failed')

    def test_corrupt_post_receipt_cannot_be_accepted_as_recovered_evidence(self):
        thread = self.thread()
        run = self.harness.start(self.task(), 'fake')
        self.crash(run,thread,'after_discussion_post')
        operation = self.store.db.execute("SELECT id FROM operations WHERE run_id=? AND name='discussion_post'", (run,)).fetchone()[0]
        self.store.db.execute('UPDATE receipts SET result=? WHERE request_id=?',
                             (canonical({'message_id':'forged','thread_id':thread,'sequence':1}),'discussion-post-' + operation))
        with self.assertRaises(PlatformError) as failure:
            Harness(self.store).cancel(run)
        self.assertEqual(failure.exception.code, 'OPERATION_CONFLICT')
        self.assertEqual(len(DiscussionService(self.store).history(self.project,thread)['messages']), 1)
