import unittest
import json
import os
import sqlite3
import subprocess
import sys
import time

import test_harness as support
from agent_platform.application import ApplicationService
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError, Turn
from agent_platform.settings import ModelSettings


class ChatTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown

    def chat(self):
        from agent_platform.chat import ChatService
        return ChatService(self.store)

    def prepare(self, content='请讨论这个需求，不要修改代码'):
        app = ApplicationService(self.store)
        conversation = app.agent(self.project, self.agent)['conversation_id']
        ModelSettings(self.store).configure(self.project, 'saved-model', 'a' * 32, 0, 'model')
        message = app.send(self.project, conversation, content, 'user')
        return self.chat().prepare(self.project, message['id'], 'prepare')

    def test_reply_is_atomic_idempotent_and_uses_pinned_identity_and_model(self):
        turn = self.prepare()
        app = ApplicationService(self.store)
        app.revise_agent(self.project, self.agent, {**BACKEND_EXAMPLE, 'name': 'new identity'}, 1, 'revise')
        ModelSettings(self.store).configure(self.project, 'new-model', 'b' * 32, 1, 'new-model')
        class Reply:
            model = 'wrong-model'
            calls = 0
            def complete(adapter, messages, tools):
                adapter.calls += 1
                self.assertEqual(adapter.model, 'saved-model')
                self.assertIn(BACKEND_EXAMPLE['name'], messages[0]['content'])
                self.assertNotIn('new identity', messages[0]['content'])
                self.assertEqual(tools, [])
                return Turn({'role': 'assistant', 'content': '这是需求讨论的回复。'}, {'completion_tokens': 8})
        adapter = Reply()
        result = self.chat().execute(turn['id'], adapter)
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(self.chat().execute(turn['id'], adapter), result)
        self.assertEqual(adapter.calls, 1)
        self.assertEqual(app.history(self.project, turn['conversation_id'])['messages'][-1]['id'], result['reply_message_id'])
        self.assertEqual(self.chat().prepare(self.project, turn['user_message_id'], 'prepare')['id'], turn['id'])

    def test_partial_failure_does_not_save_reply_and_retry_keeps_original_input(self):
        turn = self.prepare()
        class Disconnect:
            model = 'ignored'
            def complete(adapter, messages, tools):
                raise PlatformError('INCOMPLETE_MODEL_TURN', 'partial stream')
        with self.assertRaises(PlatformError):
            self.chat().execute(turn['id'], Disconnect())
        failed = self.chat().status(self.project, turn['id'])
        self.assertEqual(failed['state'], 'paused')
        self.assertIsNone(failed['reply_message_id'])
        self.assertEqual(failed['attempts'], 1)
        original = self.store.db.execute('SELECT input FROM chat_turns WHERE id=?', (turn['id'],)).fetchone()[0]
        self.chat().queue(self.project, turn['id'], 'retry')
        self.assertEqual(self.store.db.execute('SELECT input FROM chat_turns WHERE id=?', (turn['id'],)).fetchone()[0], original)
        self.assertEqual(self.chat().status(self.project, turn['id'])['attempts'], 1)

    def test_unknown_tool_reply_is_rejected_and_cancellation_is_terminal(self):
        turn = self.prepare()
        class ToolsReply:
            model = 'ignored'
            def complete(adapter, messages, tools):
                return Turn({'role': 'assistant', 'content': 'pretend execution', 'tool_calls': [{'id': 'forged'}]})
        with self.assertRaises(PlatformError):
            self.chat().execute(turn['id'], ToolsReply())
        self.chat().stop(self.project, turn['id'], 'cancel', 'cancel')
        self.assertEqual(self.chat().status(self.project, turn['id'])['state'], 'cancelled')
        with self.assertRaises(PlatformError):
            self.chat().queue(self.project, turn['id'], 'retry-cancelled')

    def test_active_chat_blocks_archive_and_second_user_message(self):
        turn = self.prepare()
        app = ApplicationService(self.store)
        for action in (lambda: app.archive_agent(self.project, self.agent, 1, 'archive'),
                       lambda: app.send(self.project, turn['conversation_id'], 'second', 'second')):
            with self.assertRaises(PlatformError):
                action()
        with self.assertRaises(PlatformError):
            self.chat().status('other-project', turn['id'])

    def test_input_tampering_is_detected_before_provider_call(self):
        turn = self.prepare()
        self.store.db.execute('DROP TRIGGER immutable_chat_input')
        self.store.db.execute("UPDATE chat_turns SET input='[]' WHERE id=?", (turn['id'],))
        class Never:
            model = 'unused'
            def complete(adapter, messages, tools):
                self.fail('tampered input reached provider')
        with self.assertRaises(PlatformError):
            self.chat().execute(turn['id'], Never())

    def test_cancel_during_response_discards_it_and_cannot_be_downgraded_to_pause(self):
        turn = self.prepare()
        class Cancel:
            model = 'ignored'
            def complete(adapter, messages, tools):
                self.chat().stop(self.project, turn['id'], 'cancel', 'cancel-live')
                self.chat().stop(self.project, turn['id'], 'pause', 'pause-after-cancel')
                return Turn({'role': 'assistant', 'content': 'do not publish'})
        with self.assertRaises(PlatformError):
            self.chat().execute(turn['id'], Cancel())
        self.assertEqual(self.chat().status(self.project, turn['id'])['state'], 'cancelled')
        self.assertEqual(len(ApplicationService(self.store).history(self.project, turn['conversation_id'])['messages']), 1)

    def test_reply_insert_failure_rolls_back_message_and_completion_together(self):
        turn = self.prepare()
        self.store.db.execute("CREATE TRIGGER fail_reply BEFORE UPDATE OF reply_message_id ON chat_turns BEGIN SELECT RAISE(ABORT, 'injected'); END")
        class Reply:
            model = 'ignored'
            def complete(adapter, messages, tools):
                return Turn({'role': 'assistant', 'content': 'must roll back'})
        with self.assertRaises(sqlite3.Error):
            self.chat().execute(turn['id'], Reply())
        status = self.chat().status(self.project, turn['id'])
        self.assertEqual(status['state'], 'paused')
        self.assertIsNone(status['reply_message_id'])
        self.assertEqual(len(ApplicationService(self.store).history(self.project, turn['conversation_id'])['messages']), 1)

    def test_retry_limit_cannot_be_reset_by_requeueing(self):
        turn = self.prepare()
        class Failure:
            model = 'ignored'
            def complete(adapter, messages, tools):
                raise PlatformError('PROVIDER_ERROR', 'controlled failure')
        for attempt in range(3):
            if attempt:
                self.chat().queue(self.project, turn['id'], 'retry-' + str(attempt))
            with self.assertRaises(PlatformError):
                self.chat().execute(turn['id'], Failure())
        with self.assertRaises(PlatformError) as error:
            self.chat().queue(self.project, turn['id'], 'retry-past-limit')
        self.assertEqual(error.exception.code, 'BUDGET_EXCEEDED')
        self.assertEqual(self.chat().status(self.project, turn['id'])['attempts'], 3)

    def test_history_is_bounded_without_deleting_persistent_messages(self):
        app = ApplicationService(self.store)
        conversation = app.agent(self.project, self.agent)['conversation_id']
        for index in range(40):
            app.send(self.project, conversation, 'history-' + str(index) + 'x' * 1000, 'old-' + str(index))
            with self.store.transaction():
                self.store.message(self.project, conversation, 'assistant', 'old-reply-' + str(index))
        turn = self.prepare()
        stored = json.loads(self.store.db.execute('SELECT input FROM chat_turns WHERE id=?', (turn['id'],)).fetchone()[0])
        self.assertLess(len(json.dumps(stored['messages'], ensure_ascii=False)), 24500)
        self.assertEqual(stored['messages'][1]['role'], 'user')
        self.assertEqual(stored['messages'][-1]['content'], '请讨论这个需求，不要修改代码')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM messages WHERE conversation_id=?', (conversation,)).fetchone()[0], 81)

    def worker_parent_loss(self, blocking):
        turn = self.prepare()
        program = '''import time
from agent_platform import chat_worker
class Adapter:
    def __init__(self, model, **kwargs): self.model=model; self.cancel_check=lambda:None
    def complete(self, messages, tools):
'''
        program += '        time.sleep(120)\n' if blocking else '        while True:\n            self.cancel_check()\n            time.sleep(.02)\n'
        program += 'chat_worker.DeepSeekAdapter=Adapter\nraise SystemExit(chat_worker.main())\n'
        env = {key: value for key, value in os.environ.items() if key.upper() in {'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','LANG','LC_ALL'}}
        child = subprocess.Popen([sys.executable, '-B', '-c', program, '--state', str(self.store.root), '--turn', turn['id']], cwd=support.ROOT,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        try:
            child.stdin.write(b'{"api_key":"controlled-worker-key"}\n'); child.stdin.flush()
            deadline = time.monotonic() + 10
            while self.chat().status(self.project, turn['id'])['state'] != 'running':
                self.assertIsNone(child.poll(), 'worker exited before claiming request')
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.02)
            child.stdin.close()
            child.wait(timeout=10)
            self.assertEqual(child.returncode, 87 if blocking else 2)
            if blocking:
                self.assertEqual(self.chat().status(self.project, turn['id'])['elapsed'], 30)
                self.chat().settle(self.project, turn['id'])
            result = self.chat().status(self.project, turn['id'])
            self.assertEqual(result['state'], 'paused')
            self.assertEqual(result['attempts'], 1)
            self.assertIsNone(result['reply_message_id'])
            self.assertNotIn('controlled-worker-key', '\n'.join(self.store.db.iterdump()))
        finally:
            if child.poll() is None:
                child.kill(); child.wait(timeout=10)
            child.stdout.close(); child.stderr.close()
            if not child.stdin.closed:
                child.stdin.close()

    def test_parent_loss_stops_stream_worker_and_preserves_original_request(self):
        self.worker_parent_loss(False)

    def test_parent_loss_terminates_blocked_provider_and_retains_budget_reservation(self):
        self.worker_parent_loss(True)
