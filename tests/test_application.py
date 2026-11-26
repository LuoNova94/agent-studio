import sqlite3
import unittest

import test_harness as support
from agent_platform.contracts import ARCHITECT, BACKEND_EXAMPLE, PlatformError, validate_profile
from agent_platform.models import ScriptedAdapter
from agent_platform.storage import Store
from agent_platform.snapshots import SnapshotService


class ApplicationTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def application(self):
        from agent_platform.application import ApplicationService
        return ApplicationService(self.store)

    def test_agent_conversations_are_unique_persistent_and_isolated(self):
        app = self.application()
        agents = app.agents(self.project)
        self.assertEqual(len(agents), 2)
        self.assertEqual(len({agent['conversation_id'] for agent in agents}), 2)
        conversation = app.agent(self.project, self.agent)['conversation_id']
        content = '    preserve code indentation\n\n'
        message = app.send(self.project, conversation, content, 'message-once')
        self.assertEqual(app.send(self.project, conversation, content, 'message-once'), message)
        self.assertEqual(app.history(self.project, conversation)['messages'][0]['content'], content)
        with self.assertRaises(PlatformError):
            app.send(self.project, conversation, 'different', 'message-once')
        architect = next(agent for agent in agents if agent['kind'] == 'architect')
        self.assertEqual(app.history(self.project, architect['conversation_id'])['messages'], [])
        self.store.close()
        self.store = Store(self.root / 'state')
        app = self.application()
        self.assertEqual(app.agent(self.project, self.agent)['conversation_id'], conversation)
        self.assertEqual(app.history(self.project, conversation)['messages'][0]['id'], message['id'])

    def test_profile_revision_preserves_active_run_snapshot_and_checks_version(self):
        app = self.application()
        run = self.harness.start(self.task(), 'fake')
        revised = {**BACKEND_EXAMPLE, 'name': '新的后端名称'}
        result = app.revise_agent(self.project, self.agent, revised, 1, 'revise-once')
        self.assertEqual(result['version'], 2)
        self.assertEqual(app.revise_agent(self.project, self.agent, revised, 1, 'revise-once'), result)
        with self.assertRaises(PlatformError) as error:
            app.revise_agent(self.project, self.agent, revised, 1, 'stale-version')
        self.assertEqual(error.exception.code, 'VERSION_CONFLICT')
        self.assertEqual(self.store.get('runs', run)['profile_version'], 1)
        messages = self.harness._messages(self.store.get('runs', run))
        self.assertIn(BACKEND_EXAMPLE['name'], messages[0]['content'])
        self.assertNotIn(revised['name'], messages[0]['content'])

    def test_archive_keeps_history_and_rejects_unfinished_tasks_or_architect(self):
        app = self.application()
        conversation = app.agent(self.project, self.agent)['conversation_id']
        app.send(self.project, conversation, '历史记录', 'before-archive')
        architect = next(agent for agent in app.agents(self.project) if agent['kind'] == 'architect')
        with self.assertRaises(PlatformError):
            app.archive_agent(self.project, architect['id'], 1, 'archive-architect')
        run = self.harness.start(self.task(), 'fake')
        with self.assertRaises(PlatformError):
            app.archive_agent(self.project, self.agent, 1, 'archive-active')
        self.harness.cancel(run)
        result = app.archive_agent(self.project, self.agent, 1, 'archive-idle')
        self.assertEqual(result['status'], 'archived')
        self.assertEqual(app.history(self.project, conversation)['messages'][0]['content'], '历史记录')
        with self.assertRaises(PlatformError):
            app.send(self.project, conversation, 'should fail', 'after-archive')
        with self.assertRaises(PlatformError):
            self.task('archived-task')

    def test_architect_handover_is_atomic_preserves_identity_and_role_boundary(self):
        app = self.application()
        architect = next(agent for agent in app.agents(self.project) if agent['kind'] == 'architect')
        result = app.replace_architect(self.project, architect['id'], self.agent, 1, 1, 'handover')
        self.assertEqual(app.replace_architect(self.project, architect['id'], self.agent, 1, 1, 'handover'), result)
        self.assertEqual(app.agent(self.project, self.agent)['kind'], 'architect')
        self.assertEqual(app.agent(self.project, architect['id'])['kind'], 'specialist')
        self.assertEqual(sum(agent['kind'] == 'architect' for agent in app.agents(self.project)), 1)
        self.assertIn(ARCHITECT['responsibilities'][0], app.agent(self.project, self.agent)['profile']['responsibilities'])
        self.assertEqual(app.agent(self.project, self.agent)['conversation_id'], result['successor']['conversation_id'])
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute('DELETE FROM agent_events')

    def test_task_and_visible_model_messages_share_stable_agent_conversation(self):
        app = self.application()
        conversation = app.agent(self.project, self.agent)['conversation_id']
        task = self.task()
        self.assertEqual(self.task(), task)
        run = self.harness.start(task, 'fake')
        self.harness.execute(run, ScriptedAdapter())
        history = app.history(self.project, conversation)['messages']
        self.assertEqual([message['sender'] for message in history], ['user', 'assistant'])
        self.assertEqual(history[0]['task_id'], task)
        self.assertEqual(history[1]['run_id'], run)
        self.assertIsNotNone(history[1]['source_event_id'])
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute("UPDATE messages SET content='changed'")

    def test_cross_project_conversation_and_agent_access_rejected(self):
        from agent_platform.cli import fixture
        other = self.root / 'other'
        fixture(other)
        project = self.store.project(other)
        app = self.application()
        conversation = app.agent(self.project, self.agent)['conversation_id']
        for action in (lambda: app.history(project, conversation),
                       lambda: app.send(project, conversation, 'cross project', 'cross-project'),
                       lambda: app.agent(project, self.agent),
                       lambda: app.revise_agent(project, self.agent, BACKEND_EXAMPLE, 1, 'cross-profile')):
            with self.assertRaises(PlatformError) as error:
                action()
            self.assertEqual(error.exception.code, 'FORBIDDEN')

    def test_history_pagination_has_stable_cursors_and_rejects_bad_limits(self):
        app = self.application()
        conversation = app.agent(self.project, self.agent)['conversation_id']
        for index in range(5):
            app.send(self.project, conversation, 'message ' + str(index), 'page-' + str(index))
        cursor, observed = 0, []
        while True:
            result = app.history(self.project, conversation, cursor, 2)
            observed += [message['sequence'] for message in result['messages']]
            cursor = result['next_after']
            if not result['has_more']:
                break
        self.assertEqual(observed, [1, 2, 3, 4, 5])
        self.assertEqual(app.history(self.project, conversation, cursor)['messages'], [])
        for after, limit in ((True, 1), (-1, 1), (0, 0), (0, 101), (0, False)):
            with self.assertRaises(PlatformError):
                app.history(self.project, conversation, after, limit)

    def test_failed_architect_handover_rolls_back_both_role_and_profile_writes(self):
        app = self.application()
        architect = next(agent for agent in app.agents(self.project) if agent['kind'] == 'architect')
        crowded = {**BACKEND_EXAMPLE, 'responsibilities': ['rule-' + str(index) for index in range(30)]}
        app.revise_agent(self.project, self.agent, crowded, 1, 'crowded-profile')
        with self.assertRaises(PlatformError):
            app.replace_architect(self.project, architect['id'], self.agent, 1, 2, 'failed-handover')
        self.assertEqual(app.agent(self.project, architect['id'])['version'], 1)
        self.assertEqual(app.agent(self.project, architect['id'])['kind'], 'architect')
        self.assertEqual(app.agent(self.project, self.agent)['version'], 2)
        self.assertEqual(app.agent(self.project, self.agent)['kind'], 'specialist')
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM agent_events WHERE type='agent.role_changed'").fetchone()[0], 0)

    def test_project_rename_is_versioned_and_idempotent(self):
        app = self.application()
        result = app.rename_project(self.project, '新的项目名', 1, 'rename-once')
        self.assertEqual(result['version'], 2)
        self.assertEqual(app.rename_project(self.project, '新的项目名', 1, 'rename-once'), result)
        with self.assertRaises(PlatformError):
            app.rename_project(self.project, 'stale', 1, 'stale-rename')
        self.assertEqual(app.project(self.project)['name'], '新的项目名')

    def test_snapshot_restore_preserves_conversations_and_archived_identity(self):
        app = self.application()
        conversation = app.agent(self.project, self.agent)['conversation_id']
        sent = app.send(self.project, conversation, '可恢复的独立会话', 'snapshot-message')
        app.archive_agent(self.project, self.agent, 1, 'snapshot-archive')
        snapshot = self.root / 'application-snapshot'
        SnapshotService(self.store).create(snapshot)
        target = self.root / 'application-restored'
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            from agent_platform.application import ApplicationService
            restored_app = ApplicationService(restored)
            self.assertEqual(restored_app.agent(self.project, self.agent)['status'], 'archived')
            self.assertEqual(restored_app.agent(self.project, self.agent)['conversation_id'], conversation)
            self.assertEqual(restored_app.history(self.project, conversation)['messages'][0]['id'], sent['id'])
        finally:
            restored.close()

    def test_skill_normalization_preserves_valid_parent_links_in_saved_profile(self):
        profile = {**BACKEND_EXAMPLE, 'skills': [
            {'id': ' python ', 'name': ' Python ', 'parent_id': None},
            {'id': 'tests', 'name': '测试', 'parent_id': ' python ', 'expected_level': 'proficient'}]}
        normalized = validate_profile(profile)
        self.assertEqual(normalized['skills'], [
            {'id': 'python', 'name': 'Python'},
            {'id': 'tests', 'name': '测试', 'parent_id': 'python', 'expected_level': 'proficient'}])
        with self.assertRaises(PlatformError):
            validate_profile({**BACKEND_EXAMPLE, 'skills': [{'id': 'all', 'name': '全能'}]})
