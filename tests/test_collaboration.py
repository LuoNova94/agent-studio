import json
import sqlite3
import unittest

import test_harness as support
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError


class CollaborationTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task
    cli = support.HarnessTest.cli

    def service(self):
        from agent_platform.discussions import DiscussionService
        return DiscussionService(self.store)

    def thread(self, task_id=None):
        return self.service().create(self.project, '接口讨论', [self.agent], 'thread', task_id=task_id)['thread_id']

    def proposal(self, thread, content='采用明确接口', supersedes=None, request='proposal'):
        service = self.service()
        history = service.history(self.project, thread)
        return service.propose(self.project, thread, content, [history['messages'][0]['id']], [],
            self.store.get('projects', self.project)['version'], history['version'],
            self.store.get('tasks', history['task_id'])['version'] if history['task_id'] else None,
            request, supersedes_id=supersedes)

    def test_shared_thread_keeps_one_message_and_stable_pagination_for_all_participants(self):
        other = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': 'another'}, 'other')
        service = self.service()
        thread = service.create(self.project, '共享', [self.agent, other], 'shared')['thread_id']
        sent = service.send(self.project, thread, '  原始内容\n', 'message')
        self.assertEqual(service.send(self.project, thread, '  原始内容\n', 'message'), sent)
        second = service.send(self.project, thread, 'second', 'message2')
        first_page = service.history(self.project, thread, limit=1)
        self.assertEqual(first_page['messages'][0]['content'], '  原始内容\n')
        self.assertTrue(first_page['has_more'])
        self.assertEqual(service.history(self.project, thread, after=first_page['next_after'])['messages'][0]['id'], second['message_id'])
        for member in (self.agent, other):
            self.assertEqual(service.threads(self.project, member)[0]['id'], thread)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM discussion_messages').fetchone()[0], 2)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM messages').fetchone()[0], 0)

    def test_cross_project_members_tasks_and_queries_are_rejected(self):
        other_project = self.store.project(self.root / 'other')
        other = self.store.create_agent(other_project, BACKEND_EXAMPLE, 'other')
        service = self.service()
        with self.assertRaises(PlatformError):
            service.create(self.project, 'bad member', [other], 'bad')
        with self.assertRaises(PlatformError):
            service.create(other_project, 'bad task', [other], 'bad-task', task_id=self.task())
        thread = self.thread()
        with self.assertRaises(PlatformError):
            service.history(other_project, thread)
        self.assertFalse(self.store.db.execute("SELECT 1 FROM receipts WHERE request_id='bad'").fetchone())

    def test_join_and_close_are_versioned_idempotent_and_preserve_history(self):
        from agent_platform.storage import Store
        service = self.service()
        thread = self.thread()
        service.send(self.project, thread, '保留的原始意见', 'source')
        proposal = self.proposal(thread)
        other = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': 'new participant'}, 'new-participant')
        joined = service.join(self.project, thread, other, 1, 'join')
        self.assertEqual(joined, {'thread_id': thread, 'version': 2, 'status': 'open'})
        self.assertEqual(service.join(self.project, thread, other, 1, 'join'), joined)
        self.assertEqual(service.join(self.project, thread, other, 2, 'already-joined'), joined)
        self.assertEqual(service.threads(self.project, other)[0]['id'], thread)
        with self.assertRaises(PlatformError) as failure:
            service.resolve(self.project, proposal['decision_id'], 'approve', proposal['hash'], '成员已改变', 'stale-join')
        self.assertEqual(failure.exception.code, 'APPROVAL_STALE')
        proposal = self.proposal(thread, request='after-join')
        accepted = proposal['decision_id']
        service.resolve(self.project, accepted, 'approve', proposal['hash'], '按新成员范围批准', 'approve-after-join')
        proposal = self.proposal(thread, request='before-close')
        with self.assertRaises(PlatformError) as failure:
            service.close(self.project, thread, 1, 'stale-close')
        self.assertEqual(failure.exception.code, 'VERSION_CONFLICT')
        closed = service.close(self.project, thread, 2, 'close')
        self.assertEqual(closed, {'thread_id': thread, 'version': 3, 'status': 'closed'})
        self.assertEqual(service.close(self.project, thread, 2, 'close'), closed)
        self.assertEqual(service.join(self.project, thread, other, 1, 'join'), joined)
        self.assertEqual(service.close(self.project, thread, 3, 'already-closed'), closed)
        with self.assertRaises(PlatformError) as failure:
            service.resolve(self.project, proposal['decision_id'], 'approve', proposal['hash'], '讨论已关闭', 'stale-close-approval')
        self.assertEqual(failure.exception.code, 'APPROVAL_STALE')
        for action in (lambda: service.send(self.project, thread, '禁止追加', 'closed-send'),
                       lambda: service.join(self.project, thread, self.agent, 3, 'closed-join'),
                       lambda: self.proposal(thread, request='closed-proposal')):
            with self.assertRaises(PlatformError) as failure:
                action()
            self.assertEqual(failure.exception.code, 'INVALID_TRANSITION')
        reopened = Store(self.store.root)
        try:
            from agent_platform.discussions import DiscussionService
            history = DiscussionService(reopened).history(self.project, thread)
            self.assertEqual(history['version'], 3)
            self.assertEqual([item['content'] for item in history['messages']], ['保留的原始意见'])
            self.assertEqual(DiscussionService(reopened).threads(self.project, other)[0]['status'], 'closed')
            self.assertEqual([item['id'] for item in DiscussionService(reopened).decisions(self.project, effective_only=True)], [accepted])
            self.assertEqual(reopened.db.execute('SELECT profile_version FROM discussion_participants WHERE thread_id=? AND agent_id=?',
                                                (thread, other)).fetchone()[0], 1)
        finally:
            reopened.close()

    def test_join_rejects_stale_foreign_archived_members_and_receipt_conflicts(self):
        service = self.service()
        thread = self.thread()
        other_project = self.store.project(self.root / 'other')
        foreign = self.store.create_agent(other_project, BACKEND_EXAMPLE, 'foreign-member')
        archived = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': 'archived'}, 'archived-member')
        self.store.db.execute("UPDATE agents SET status='archived' WHERE id=?", (archived,))
        for project, member, expected, code in (
                (other_project, foreign, 1, 'FORBIDDEN'), (self.project, foreign, 1, 'FORBIDDEN'),
                (self.project, archived, 1, 'FORBIDDEN'), (self.project, self.agent, 2, 'VERSION_CONFLICT')):
            with self.assertRaises(PlatformError) as failure:
                service.join(project, thread, member, expected, 'denied-' + member + str(expected) + project)
            self.assertEqual(failure.exception.code, code)
        service.join(self.project, thread, self.agent, 1, 'same-request')
        with self.assertRaises(PlatformError) as failure:
            service.close(self.project, thread, 1, 'same-request')
        self.assertEqual(failure.exception.code, 'REQUEST_CONFLICT')
        with self.assertRaises(PlatformError):
            service.close(other_project, thread, 1, 'foreign-close')
        self.assertEqual(service.history(self.project, thread)['version'], 1)

    def test_join_preserves_the_thirty_participant_limit(self):
        members = [self.agent] + [self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': 'member-' + str(index)},
                                                        'member-' + str(index)) for index in range(30)]
        thread = self.service().create(self.project, '容量边界', members[:30], 'full-thread')['thread_id']
        with self.assertRaises(PlatformError) as failure:
            self.service().join(self.project, thread, members[-1], 1, 'over-limit')
        self.assertEqual(failure.exception.code, 'VALIDATION_ERROR')
        self.assertEqual(self.service().history(self.project, thread)['version'], 1)

    def test_agent_message_shares_original_body_without_copying_or_accepting_forged_identity(self):
        from agent_platform.models import ScriptedAdapter
        from agent_platform.planning import TaskPlanning
        thread = self.thread()
        task = self.task()
        run = self.harness.start(task, 'fake')
        self.harness.execute(run, ScriptedAdapter())
        original = self.store.db.execute("SELECT * FROM messages WHERE run_id=? AND sender='assistant' ORDER BY sequence DESC LIMIT 1", (run,)).fetchone()
        shared = self.service().share(self.project, thread, original['id'], 'share')
        duplicate = self.service().share(self.project, thread, original['id'], 'share-again')
        self.assertEqual(shared['message_id'], duplicate['message_id'])
        entry = self.service().history(self.project, thread)['messages'][0]
        self.assertEqual(entry['sender_agent_id'], self.agent)
        self.assertEqual(entry['content'], original['content'])
        self.assertIsNone(self.store.db.execute('SELECT content FROM discussion_messages').fetchone()[0])
        nonmember = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': 'outsider'}, 'outsider')
        other_thread = self.service().create(self.project, 'other', [nonmember], 'other-thread')['thread_id']
        with self.assertRaises(PlatformError):
            self.service().share(self.project, other_thread, original['id'], 'not-participant')
        with self.store.transaction():
            self.store.transition(task, 'ready', 'fixture: explicit rework')
        TaskPlanning(self.store).assign(self.project, task, nonmember, self.store.get('tasks', task)['version'], 'new-owner')
        self.assertEqual(self.service().history(self.project, thread)['messages'][0]['sender_agent_id'], self.agent)

    def test_proposals_are_not_facts_and_approval_is_hashed_versioned_idempotent(self):
        service = self.service()
        task = self.task()
        thread = self.thread(task)
        service.send(self.project, thread, '可以考虑该接口，但未批准', 'opinion')
        before = dict(self.store.get('tasks', task))
        proposal = self.proposal(thread)
        self.assertEqual(service.decisions(self.project, effective_only=True), [])
        with self.assertRaises(PlatformError):
            service.resolve(self.project, proposal['decision_id'], 'approve', '0' * 64, 'wrong hash', 'wrong')
        approved = service.resolve(self.project, proposal['decision_id'], 'approve', proposal['hash'], '用户批准', 'approve')
        self.assertEqual(service.resolve(self.project, proposal['decision_id'], 'approve', proposal['hash'], '用户批准', 'approve'), approved)
        self.assertEqual(service.decisions(self.project, effective_only=True)[0]['id'], proposal['decision_id'])
        self.assertEqual(dict(self.store.get('tasks', task)), before)
        with self.assertRaises(PlatformError):
            service.resolve(self.project, proposal['decision_id'], 'reject', proposal['hash'], 'cannot change', 'second-resolution')
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute("UPDATE decision_records SET target_hash='forged'")

    def test_new_discussion_or_task_version_or_project_version_makes_approval_stale(self):
        from agent_platform.application import ApplicationService
        service = self.service()
        task = self.task()
        thread = self.thread(task)
        service.send(self.project, thread, 'source', 'source')
        first = self.proposal(thread, request='first')
        service.send(self.project, thread, 'new information', 'new-info')
        with self.assertRaises(PlatformError) as error:
            service.resolve(self.project, first['decision_id'], 'approve', first['hash'], 'stale discussion', 'stale-discussion')
        self.assertEqual(error.exception.code, 'APPROVAL_STALE')
        second = self.proposal(thread, request='second')
        ApplicationService(self.store).rename_project(self.project, 'renamed', self.store.get('projects', self.project)['version'], 'rename')
        with self.assertRaises(PlatformError):
            service.resolve(self.project, second['decision_id'], 'approve', second['hash'], 'stale project', 'stale-project')
        third = self.proposal(thread, request='third')
        self.store.db.execute('UPDATE tasks SET version=version+1 WHERE id=?', (task,))
        with self.assertRaises(PlatformError):
            service.resolve(self.project, third['decision_id'], 'approve', third['hash'], 'stale task', 'stale-task')

    def test_superseding_decision_keeps_old_approval_and_only_one_effective_head(self):
        service = self.service()
        thread = self.thread()
        service.send(self.project, thread, 'source', 'source')
        first = self.proposal(thread)
        service.resolve(self.project, first['decision_id'], 'approve', first['hash'], 'approve first', 'approve-first')
        second = self.proposal(thread, '替代接口', first['decision_id'], 'replacement')
        service.resolve(self.project, second['decision_id'], 'approve', second['hash'], 'approve replacement', 'approve-second')
        self.assertEqual([item['id'] for item in service.decisions(self.project, effective_only=True)], [second['decision_id']])
        self.assertEqual(len(service.decisions(self.project)), 2)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM decision_resolutions').fetchone()[0], 2)

    def test_run_consumes_only_bound_approved_facts_and_new_decision_stops_old_scope(self):
        service = self.service()
        task = self.task()
        thread = self.thread(task)
        service.send(self.project, thread, 'opinion', 'opinion')
        proposal = self.proposal(thread, '正式接口约束')
        service.resolve(self.project, proposal['decision_id'], 'approve', proposal['hash'], '批准', 'approve')
        run = self.harness.start(task, 'fake')
        prompt = self.harness._messages(self.store.get('runs', run))
        self.assertIn('正式接口约束', prompt[-1]['content'])
        replacement = self.proposal(thread, '替代后的接口约束', proposal['decision_id'], 'replace')
        service.resolve(self.project, replacement['decision_id'], 'approve', replacement['hash'], '批准替代', 'approve-replace')
        class NoModel:
            def complete(self, messages, tools):
                raise AssertionError('new formal decision reached old Run without new authorization')
        with self.assertRaises(PlatformError) as error:
            self.harness.execute(run, NoModel())
        self.assertEqual(error.exception.code, 'RUN_BINDING_CHANGED')
        self.assertIn('正式接口约束', self.harness._messages(self.store.get('runs', run))[-1]['content'])

    def test_large_message_and_decision_artifacts_survive_snapshot_and_validate_references(self):
        from agent_platform.snapshots import SnapshotService
        from agent_platform.storage import Store
        service = self.service()
        thread = self.thread()
        content = '共享证据' * 2400
        message = service.send(self.project, thread, content, 'large-message')
        proposal = self.proposal(thread, '决策正文' * 2400)
        service.resolve(self.project, proposal['decision_id'], 'approve', proposal['hash'], '批准', 'approve')
        self.assertIn('_artifact_v1', self.store.db.execute('SELECT content FROM discussion_messages').fetchone()[0])
        snapshot = self.root / 'discussion-snapshot'
        SnapshotService(self.store).create(snapshot)
        SnapshotService.restore(snapshot, self.root / 'discussion-restored')
        restored = Store(self.root / 'discussion-restored')
        try:
            from agent_platform.discussions import DiscussionService
            self.assertEqual(DiscussionService(restored).history(self.project, thread)['messages'][0]['content'], content)
            self.assertEqual(DiscussionService(restored).decisions(self.project, effective_only=True)[0]['id'], proposal['decision_id'])
        finally:
            restored.close()
        self.store.db.execute('DROP TRIGGER immutable_artifacts_delete')
        self.store.db.execute('DELETE FROM artifacts')
        with self.assertRaises(PlatformError):
            self.store.artifacts.audit(cleanup=True)

    def test_changed_decision_on_completed_candidate_can_explicitly_retry(self):
        from agent_platform.models import ScriptedAdapter
        from agent_platform.integration import DeliveryService
        from agent_platform.desktop_runtime import DesktopRuntime
        task = self.task()
        run = self.harness.start(task, 'fake')
        self.harness.execute(run, ScriptedAdapter())
        thread = self.thread(task)
        service = self.service()
        service.send(self.project, thread, '新约束', 'constraint')
        proposal = self.proposal(thread)
        service.resolve(self.project, proposal['decision_id'], 'approve', proposal['hash'], '批准约束', 'approve')
        with self.assertRaises(PlatformError) as error:
            DeliveryService(self.store).review_commit(run)
        self.assertEqual(error.exception.code, 'APPROVAL_STALE')
        DesktopRuntime(self.store).task_decision(self.project, task, 'retry', self.store.get('tasks', task)['version'], 'explicit-rework')
        new_run = self.harness.start(task, 'fake')
        self.assertIn('采用明确接口', self.harness._messages(self.store.get('runs', new_run))[-1]['content'])

    def test_cli_shared_message_and_formal_decision(self):
        created = self.cli('discussion-create', '--project', self.project, '--title', 'shared', '--participants', json.dumps([self.agent]), '--request-id', 'cli-thread')
        self.assertEqual(created.returncode, 0, created.stderr)
        thread = json.loads(created.stdout)['thread_id']
        sent = self.cli('discussion-send', '--project', self.project, '--thread', thread, '--content', 'source', '--request-id', 'cli-send')
        self.assertEqual(sent.returncode, 0, sent.stderr)
        message = json.loads(sent.stdout)['message_id']
        proposed = self.cli('decision-propose', '--project', self.project, '--thread', thread, '--content', 'formal',
            '--messages', json.dumps([message]), '--project-version', str(self.store.get('projects', self.project)['version']), '--thread-version', '1', '--request-id', 'cli-propose')
        self.assertEqual(proposed.returncode, 0, proposed.stderr)
        value = json.loads(proposed.stdout)
        resolved = self.cli('decision-resolve', '--project', self.project, '--decision', value['decision_id'], '--action', 'approve',
            '--hash', value['hash'], '--reason', 'user approved', '--request-id', 'cli-approve')
        self.assertEqual(resolved.returncode, 0, resolved.stderr)
        facts = self.cli('decisions', '--project', self.project, '--effective-only')
        self.assertEqual(facts.returncode, 0, facts.stderr)
        self.assertEqual(json.loads(facts.stdout)[0]['id'], value['decision_id'])

    def test_cli_join_and_close_preserve_shared_history(self):
        thread = self.thread()
        self.service().send(self.project, thread, '原始历史', 'source')
        other = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name':'cli-member'}, 'cli-member')
        joined = self.cli('discussion-join', '--project', self.project, '--thread', thread, '--agent', other,
                          '--version', '1', '--request-id', 'cli-join')
        self.assertEqual(joined.returncode, 0, joined.stderr)
        self.assertEqual(json.loads(joined.stdout)['version'], 2)
        closed = self.cli('discussion-close', '--project', self.project, '--thread', thread, '--version', '2', '--request-id', 'cli-close')
        self.assertEqual(closed.returncode, 0, closed.stderr)
        self.assertEqual(json.loads(closed.stdout)['status'], 'closed')
        self.assertEqual(self.service().history(self.project, thread)['messages'][0]['content'], '原始历史')

    def test_two_processes_retry_same_approval_without_duplicate_fact_or_version(self):
        import os
        import subprocess
        import sys
        service = self.service()
        thread = self.thread()
        service.send(self.project, thread, 'source', 'source')
        proposal = self.proposal(thread)
        before = self.store.get('projects', self.project)['version']
        program = '''
import json,sys,time
from contextlib import closing
from pathlib import Path
from agent_platform.storage import Store
from agent_platform.discussions import DiscussionService
from agent_platform.contracts import PlatformError
with closing(Store(Path(sys.argv[1]))) as store:
 for attempt in range(100):
  try:
   result=DiscussionService(store).resolve(sys.argv[2],sys.argv[3],'approve',sys.argv[4],'same explicit approval','concurrent-approval')
   print(json.dumps(result));break
  except PlatformError as error:
   if error.code!='PROJECT_BUSY':raise
   time.sleep(0.01)
 else:raise AssertionError('approval contention did not settle')
'''
        env = {key: value for key, value in os.environ.items() if key.upper() in {'PATH','SYSTEMROOT','WINDIR','TEMP','TMP'}}
        env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        children = [subprocess.Popen([sys.executable, '-B', '-c', program, str(self.store.root), self.project,
                    proposal['decision_id'], proposal['hash']], cwd=support.ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
        try:
            results = []
            for child in children:
                output, errors = child.communicate(timeout=20)
                self.assertEqual(child.returncode, 0, errors)
                results.append(json.loads(output))
            self.assertEqual(results[0], results[1])
            self.assertEqual(self.store.get('projects', self.project)['version'], before + 1)
            self.assertEqual(self.store.db.execute('SELECT count(*) FROM decision_resolutions').fetchone()[0], 1)
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill(); child.wait(timeout=10)
                child.stdout.close(); child.stderr.close()

    def test_shared_primary_chat_reply_uses_original_chat_identity_after_revision(self):
        from agent_platform.application import ApplicationService
        from agent_platform.settings import ModelSettings
        from agent_platform.chat import ChatService
        from agent_platform.contracts import Turn
        service = self.service()
        thread = self.thread()
        app = ApplicationService(self.store)
        conversation = app.agent(self.project, self.agent)['conversation_id']
        ModelSettings(self.store).configure(self.project, 'offline-model', 'a' * 32, 0, 'model')
        message = app.send(self.project, conversation, '讨论意见', 'user')
        prepared = ChatService(self.store).prepare(self.project, message['id'], 'chat-prepare')
        class Reply:
            model = 'offline-model'
            def complete(self, messages, tools):
                return Turn({'role': 'assistant', 'content': '原始专业意见'})
        finished = ChatService(self.store).execute(prepared['id'], Reply())
        app.revise_agent(self.project, self.agent, {**BACKEND_EXAMPLE, 'name': 'updated'}, 1, 'revise')
        service.share(self.project, thread, finished['reply_message_id'], 'share-chat')
        shared = service.history(self.project, thread)['messages'][0]
        self.assertEqual(shared['profile_version'], 1)
        self.assertEqual(shared['sender_agent_id'], self.agent)
        self.assertEqual(shared['content'], '原始专业意见')

    def test_malformed_resigned_decision_is_controlled_error_and_unattributed_reply_is_refused(self):
        from agent_platform.application import ApplicationService
        from agent_platform.contracts import canonical, digest
        service = self.service()
        thread = self.thread()
        conversation = ApplicationService(self.store).agent(self.project, self.agent)['conversation_id']
        with self.store.transaction():
            forged = self.store.message(self.project, conversation, 'assistant', 'not a completed model reply')
        with self.assertRaises(PlatformError):
            service.share(self.project, thread, forged, 'forged')
        service.send(self.project, thread, 'source', 'source')
        proposal = self.proposal(thread)
        self.store.db.execute('DROP TRIGGER immutable_decision_records_update')
        self.store.db.execute('UPDATE decision_records SET data=?,target_hash=? WHERE id=?',
                              (canonical([]), digest([]), proposal['decision_id']))
        with self.assertRaises(PlatformError) as error:
            service.decisions(self.project)
        self.assertEqual(error.exception.code, 'DECISION_CORRUPT')

    def test_approved_task_decision_survives_execution_verification_and_controlled_integration(self):
        from agent_platform.models import ScriptedAdapter
        from agent_platform.integration import DeliveryService
        from agent_platform.workspace import git
        task = self.task()
        thread = self.thread(task)
        service = self.service()
        service.send(self.project, thread, '只修复实现，保持原测试断言', 'constraint')
        proposal = self.proposal(thread, '保持用户批准的文件范围和测试命令')
        service.resolve(self.project, proposal['decision_id'], 'approve', proposal['hash'], '批准', 'approve')
        run = self.harness.start(task, 'fake')
        self.assertEqual(self.harness.execute(run, ScriptedAdapter())['run_state'], 'completed')
        delivery = DeliveryService(self.store)
        reviewed = delivery.review_commit(run)
        delivery.commit(run, reviewed['hash'], 'commit')
        branch = git(self.repo, 'symbolic-ref', '--short', 'HEAD')
        reviewed = delivery.review_integration(run, branch)
        delivery.integrate(run, reviewed['hash'], 'integrate')
        self.assertEqual(self.store.get('tasks', task)['state'], 'completed')
        self.assertEqual(service.decisions(self.project, effective_only=True)[0]['id'], proposal['decision_id'])

    def test_approval_cannot_change_formal_scope_during_owned_execution(self):
        from agent_platform.runtime import task_lock
        service = self.service()
        task = self.task()
        before = self.store.get('projects', self.project)['version']
        for label, task_id in (('project', None), ('task', task)):
            with self.subTest(scope=label):
                thread = service.create(self.project, label, [self.agent], label + '-thread', task_id=task_id)['thread_id']
                service.send(self.project, thread, 'source', label + '-source')
                proposal = self.proposal(thread, request=label + '-proposal')
                with task_lock(self.store, task):
                    with self.assertRaises(PlatformError) as error:
                        service.resolve(self.project, proposal['decision_id'], 'approve', proposal['hash'], 'cannot race an owned tool', label + '-approve')
                    self.assertEqual(error.exception.code, 'RUN_BUSY')
        self.assertEqual(self.store.get('projects', self.project)['version'], before)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM decision_resolutions').fetchone()[0], 0)

    def test_approval_holds_task_reservation_until_receipt_and_transaction_commit(self):
        from agent_platform.runtime import task_lock
        from unittest.mock import patch
        task = self.task()
        thread = self.thread(task)
        service = self.service()
        service.send(self.project, thread, 'source', 'source')
        proposal = self.proposal(thread)
        remember = self.store.remember
        def before_commit(*args):
            with self.assertRaises(PlatformError) as error:
                with task_lock(self.store, task):
                    pass
            self.assertEqual(error.exception.code, 'RUN_BUSY')
            return remember(*args)
        with patch.object(self.store, 'remember', side_effect=before_commit):
            service.resolve(self.project, proposal['decision_id'], 'approve', proposal['hash'], 'explicit approval', 'approve')
