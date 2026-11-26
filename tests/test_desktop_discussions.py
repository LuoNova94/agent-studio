import unittest
import test_harness as support
from agent_platform.contracts import PlatformError
from agent_platform.gateway import CommandGateway


class DesktopDiscussionsTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def test_large_decision_history_has_bounded_summaries_and_complete_review(self):
        from agent_platform.contracts import canonical
        thread = self.thread()
        self.call('send', thread_id=thread, content='共同依据', request_id='source')
        history = self.call('history', thread_id=thread, after=0)
        for index in range(70):
            self.call('propose', thread_id=thread, content='界' * 10000,
                message_ids=[history['messages'][0]['id']], artifact_ids=[],
                expected_project_version=history['project_version'], expected_thread_version=history['version'],
                expected_task_version=None, supersedes_id=None, request_id='large-' + str(index))
        self.assertGreater(len(canonical(self.call('decisions')).encode('utf-8')), 2_000_000)
        items, after = [], 0
        while True:
            page = self.call('decision_page', after=after)
            self.assertLess(len(canonical(page).encode('utf-8')), 200000)
            items.extend(page['items'])
            if not page['has_more']:
                break
            self.assertGreater(page['next_after'], after)
            after = page['next_after']
        self.assertEqual(len({item['id'] for item in items}),70)
        self.assertTrue(items[0]['data']['content_truncated'])
        self.assertEqual(self.call('review', decision_id=items[0]['id'])['data']['content'], '界' * 10000)

    def call(self, method, **params):
        return CommandGateway(self.store, allowed_projects=[self.project]).dispatch(
            'discussions.' + method, {'project_id': self.project, **params})

    def thread(self):
        return self.call('create', title='共同接口', participants=[self.agent], task_id=None,
                         request_id='thread')['thread_id']

    def propose(self, thread, request='proposal'):
        history = self.call('history', thread_id=thread, after=0)
        return self.call('propose', thread_id=thread, content='采用有版本的接口',
            message_ids=[history['messages'][0]['id']], artifact_ids=[],
            expected_project_version=history['project_version'], expected_thread_version=history['version'],
            expected_task_version=history['task_version'], supersedes_id=None, request_id=request)

    def test_shared_history_and_explicit_hashed_approval_are_typed_and_idempotent(self):
        thread = self.thread()
        threads = self.call('threads')
        self.assertEqual(threads[0]['participants'][0]['agent_id'], self.agent)
        sent = self.call('send', thread_id=thread, content='  保留原文\n', request_id='message')
        self.assertEqual(sent, self.call('send', thread_id=thread, content='  保留原文\n', request_id='message'))
        self.assertEqual(self.call('history', thread_id=thread, after=0)['messages'][0]['content'], '  保留原文\n')
        proposal = self.propose(thread)
        review = self.call('review', decision_id=proposal['decision_id'])
        self.assertEqual(review['evidence_messages'][0]['content'], '  保留原文\n')
        self.assertFalse(review['stale'])
        before = self.store.get('projects', self.project)['version']
        self.assertFalse(self.call('decisions')[0]['effective'])
        arguments = dict(decision_id=proposal['decision_id'], action='approve', target_hash=proposal['hash'],
                         reason='核对原始依据后批准', request_id='approve')
        approved = self.call('resolve', **arguments)
        self.assertEqual(approved, self.call('resolve', **arguments))
        self.assertEqual(approved['project_version'], before + 1)
        decision = self.call('decisions')[0]
        self.assertTrue(decision['effective'])
        self.assertEqual(decision['data']['content'], '采用有版本的接口')

    def test_new_message_invalidates_visible_proposal_and_rejection_stays_available(self):
        thread = self.thread()
        self.call('send', thread_id=thread, content='旧依据', request_id='first')
        proposal = self.propose(thread)
        self.call('send', thread_id=thread, content='新证据', request_id='second')
        self.assertTrue(self.call('review', decision_id=proposal['decision_id'])['stale'])
        before = self.store.get('projects', self.project)['version']
        with self.assertRaises(PlatformError) as failure:
            self.call('resolve', decision_id=proposal['decision_id'], action='approve', target_hash=proposal['hash'], reason='旧审阅', request_id='stale')
        self.assertEqual(failure.exception.code, 'APPROVAL_STALE')
        self.assertEqual(self.store.get('projects', self.project)['version'], before)
        rejected = self.call('resolve', decision_id=proposal['decision_id'], action='reject', target_hash=proposal['hash'], reason='依据已改变', request_id='reject')
        self.assertEqual(rejected['status'], 'rejected')

    def test_join_and_close_use_fixed_scoped_versioned_contracts(self):
        from agent_platform.contracts import BACKEND_EXAMPLE
        from agent_platform.request_validation import validate_response
        thread = self.thread()
        self.call('send', thread_id=thread, content='已有依据', request_id='source')
        proposal = self.propose(thread)
        other = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name':'joined'}, 'new-member')
        params = dict(thread_id=thread, agent_id=other, expected_version=1, request_id='join')
        joined = self.call('join', **params)
        self.assertEqual(joined['version'], 2)
        self.assertEqual(joined, self.call('join', **params))
        self.assertTrue(self.call('review', decision_id=proposal['decision_id'])['stale'])
        with self.assertRaises(PlatformError):
            validate_response('gateway', 'discussions.join', {**joined,'thread_id':'another'}, {'thread_id':thread})
        with self.assertRaises(PlatformError):
            self.call('close', thread_id=thread, expected_version=1, request_id='stale-close')
        closed = self.call('close', thread_id=thread, expected_version=2, request_id='close')
        self.assertEqual(closed['status'], 'closed')
        self.assertEqual(self.call('threads')[0]['status'], 'closed')
        self.assertEqual(self.call('history', thread_id=thread, after=0)['messages'][0]['content'], '已有依据')
        with self.assertRaises(PlatformError):
            self.call('send', thread_id=thread, content='关闭后追加', request_id='closed-send')

    def test_project_boundary_actor_spoof_and_response_scope_are_rejected(self):
        from agent_platform.request_validation import validate_response
        thread = self.thread()
        other = self.store.project(self.root / 'other')
        for method, params in [('history', {'project_id': other, 'thread_id': thread, 'after': 0}),
                               ('send', {'project_id': self.project, 'thread_id': thread, 'content': '伪造', 'request_id': 'forged', 'sender_agent_id': self.agent})]:
            with self.assertRaises(PlatformError):
                CommandGateway(self.store).dispatch('discussions.' + method, params)
        history = self.call('history', thread_id=thread, after=0)
        with self.assertRaises(PlatformError):
            validate_response('gateway', 'discussions.history', history,
                              {'project_id': other, 'thread_id': thread})
        self.assertEqual(self.call('history', thread_id=thread, after=0)['messages'], [])

    def test_original_reply_reference_derives_identity_and_rejects_user_messages(self):
        from agent_platform.models import ScriptedAdapter
        thread = self.thread()
        run = self.harness.start(self.task(), 'fake')
        self.harness.execute(run, ScriptedAdapter())
        original = self.store.db.execute("SELECT id FROM messages WHERE run_id=? AND sender='assistant' ORDER BY sequence DESC LIMIT 1", (run,)).fetchone()[0]
        self.call('share', thread_id=thread, message_id=original, request_id='share')
        message = self.call('history', thread_id=thread, after=0)['messages'][0]
        self.assertEqual(message['source_message_id'], original)
        self.assertEqual(message['sender_agent_id'], self.agent)
        self.assertEqual(self.call('share', thread_id=thread, message_id=original, request_id='share-again')['message_id'], message['id'])
        from agent_platform.application import ApplicationService
        application = ApplicationService(self.store)
        conversation = application.agent(self.project, self.agent)['conversation_id']
        user = application.send(self.project, conversation, '用户消息不能冒充 Agent 回复', 'user-source')['id']
        with self.assertRaises(PlatformError):
            self.call('share', thread_id=thread, message_id=user, request_id='share-user')

    def test_long_unicode_evidence_pages_fit_the_bridge_and_preserve_every_message(self):
        from agent_platform.contracts import canonical
        from agent_platform.discussions import DiscussionService
        thread = self.thread()
        # Persist valid long messages through the same immutable append path;
        # each individual source is within the existing 100,000-character DTO.
        with self.store.transaction():
            for index in range(4):
                DiscussionService(self.store)._append(self.project, thread, str(index) + '界' * 99999)
        first = self.call('history', thread_id=thread, after=0)
        self.assertTrue(first['has_more'])
        second = self.call('history', thread_id=thread, after=first['next_after'])
        all_messages = first['messages'] + second['messages']
        self.assertEqual([item['sequence'] for item in all_messages], [1,2,3,4])
        self.assertFalse(second['has_more'])
        proposal = self.call('propose', thread_id=thread, content='核对长依据',
            message_ids=[item['id'] for item in all_messages], artifact_ids=[],
            expected_project_version=first['project_version'], expected_thread_version=first['version'],
            expected_task_version=None, supersedes_id=None, request_id='long-proposal')
        page = self.call('review', decision_id=proposal['decision_id'])
        self.assertTrue(page['evidence_has_more'])
        remaining = self.call('review', decision_id=proposal['decision_id'], after=page['evidence_next_after'])
        self.assertFalse(remaining['evidence_has_more'])
        self.assertEqual({item['id'] for item in page['evidence_messages'] + remaining['evidence_messages']},
                         {item['id'] for item in all_messages})
        for value in (first, second, page, remaining):
            self.assertLess(len(canonical(value).encode('utf-8')), 1_100_000)
