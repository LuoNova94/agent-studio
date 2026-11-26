import json
import unittest

import test_harness as support
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError, canonical
from agent_platform.desktop_runtime import DesktopRuntime
from agent_platform.planning import TaskPlanning


class RunIdentityTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task
    cli = support.HarnessTest.cli

    def test_start_records_identity_and_rejects_changed_scope_before_model(self):
        run = self.harness.start(self.task(), 'fake')
        row = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='run.identity.bound'", (run,)).fetchone()
        self.assertIsNotNone(row)
        binding = self.store.load_json(run, row[0])['data']
        self.assertEqual(binding['agent_id'], self.agent)
        self.assertEqual(binding['dependencies'], [])
        self.store.db.execute("UPDATE tasks SET goal='unapproved' WHERE id=?", (binding['task']['id'],))
        class NoModel:
            def complete(self, messages, tools):
                raise AssertionError('scope drift reached model')
        with self.assertRaises(PlatformError) as error:
            self.harness.execute(run, NoModel())
        self.assertEqual(error.exception.code, 'RUN_BINDING_CHANGED')

    def test_reassignment_preserves_original_profile_policy_and_message_owner(self):
        task = self.task()
        run = self.harness.start(task, 'fake')
        self.harness.request_control(run, 'cancel', 'stop')
        DesktopRuntime(self.store).task_decision(self.project, task, 'retry', self.store.get('tasks', task)['version'], 'retry')
        other = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': 'new owner'}, 'new-owner')
        plan = TaskPlanning(self.store)
        version = self.store.get('tasks', task)['version']
        result = plan.assign(self.project, task, other, version, 'assign')
        self.assertEqual(plan.assign(self.project, task, other, version, 'assign'), result)
        messages = self.harness._messages(self.store.get('runs', run))
        self.assertIn(BACKEND_EXAMPLE['name'], messages[0]['content'])
        self.assertNotIn('new owner', messages[0]['content'])
        self.harness.policies.run_policy(self.store.get('runs', run))
        with self.store.transaction():
            self.store.event(run, 'model.turn.completed', {'message': {'content': 'original owner reply'}})
        message = self.store.db.execute('SELECT c.agent_id FROM messages m JOIN conversations c ON c.id=m.conversation_id WHERE m.run_id=?', (run,)).fetchone()
        self.assertEqual(message[0], self.agent)
        new_run = self.harness.start(task, 'fake')
        self.assertIn('new owner', self.harness._messages(self.store.get('runs', new_run))[0]['content'])

    def test_assignment_checks_active_run_version_project_and_permissions(self):
        task = self.task()
        other = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': 'other'}, 'other')
        plan = TaskPlanning(self.store)
        run = self.harness.start(task, 'fake')
        with self.assertRaises(PlatformError):
            plan.assign(self.project, task, other, 1, 'busy')
        self.harness.request_control(run, 'cancel', 'cancel')
        DesktopRuntime(self.store).task_decision(self.project, task, 'retry', self.store.get('tasks', task)['version'], 'retry')
        with self.assertRaises(PlatformError):
            plan.assign(self.project, task, other, 1, 'stale')
        with self.assertRaises(PlatformError):
            plan.assign('wrong-project', task, other, self.store.get('tasks', task)['version'], 'cross')
        self.store.db.execute("UPDATE agents SET status='archived' WHERE id=?", (other,))
        with self.assertRaises(PlatformError):
            plan.assign(self.project, task, other, self.store.get('tasks', task)['version'], 'archived')

    def test_cli_assignment_rechecks_actual_tool_permission(self):
        from agent_platform.policies import ToolPolicies, default_policy
        task = self.task()
        other = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': 'restricted'}, 'restricted')
        policy = default_policy()
        policy['write_paths'] = []
        ToolPolicies(self.store).configure(self.project, policy, 0, 'restrict', other)
        denied = self.cli('task-assign', '--project', self.project, '--task', task, '--agent', other,
                          '--version', '1', '--request-id', 'cli-denied')
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn('POLICY_DENIED', denied.stderr + denied.stdout)
        self.assertEqual(self.store.get('tasks', task)['agent_id'], self.agent)
        ToolPolicies(self.store).configure(self.project, None, 1, 'inherit', other)
        accepted = self.cli('task-assign', '--project', self.project, '--task', task, '--agent', other,
                            '--version', '1', '--request-id', 'cli-accepted')
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual(json.loads(accepted.stdout)['agent_id'], other)

    def test_superseded_candidate_cannot_be_reviewed_after_new_attempt(self):
        from agent_platform.models import ScriptedAdapter
        from agent_platform.integration import DeliveryService
        task = self.task()
        old = self.harness.start(task, 'fake')
        self.harness.execute(old, ScriptedAdapter())
        # Existing abandon/rework transitions a verifying Task back to ready.
        with self.store.transaction():
            self.store.transition(task, 'ready', 'fixture: explicitly approved rework')
        newer = self.harness.start(task, 'fake')
        self.harness.execute(newer, ScriptedAdapter())
        with self.assertRaises(PlatformError) as error:
            DeliveryService(self.store).review_commit(old)
        self.assertEqual(error.exception.code, 'RUN_SUPERSEDED')
        self.assertIn('hash', DeliveryService(self.store).review_commit(newer))

    def test_duplicate_or_corrupt_binding_is_controlled_error(self):
        run = self.harness.start(self.task(), 'fake')
        row = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='run.identity.bound'", (run,)).fetchone()
        self.assertIsNotNone(row)
        payload = self.store.load_json(run, row[0])
        payload['data']['agent_id'] = 'forged'
        self.store.db.execute('DROP TRIGGER immutable_events_update')
        self.store.db.execute("UPDATE events SET payload=? WHERE run_id=? AND type='run.identity.bound'", (canonical(payload), run))
        with self.assertRaises(PlatformError) as error:
            self.harness._messages(self.store.get('runs', run))
        self.assertEqual(error.exception.code, 'RUN_BINDING_INVALID')

    def test_legacy_binding_is_frozen_before_assignment_and_survives_snapshot(self):
        from agent_platform.run_identity import identity
        from agent_platform.snapshots import SnapshotService
        from agent_platform.storage import Store
        from agent_platform.recovery import verify_checkpoint
        task = self.task()
        run = self.harness.start(task, 'fake')
        self.harness.request_control(run, 'cancel', 'legacy-stop')
        DesktopRuntime(self.store).task_decision(self.project, task, 'retry', self.store.get('tasks', task)['version'], 'legacy-retry')
        # Simulate pre-P4 storage without manufacturing historical dependency facts.
        self.store.db.execute('DROP TRIGGER immutable_events_update')
        self.store.db.execute("UPDATE events SET type='legacy.fixture' WHERE run_id=? AND type='run.identity.bound'", (run,))
        other = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': 'new'}, 'legacy-new')
        TaskPlanning(self.store).assign(self.project, task, other, self.store.get('tasks', task)['version'], 'legacy-assign')
        bound = identity(self.store, self.store.get('runs', run))
        self.assertEqual(bound['agent_id'], self.agent)
        self.assertTrue(bound['legacy'])
        self.assertIsNone(bound['dependencies'])
        verify_checkpoint(self.store, run)
        new_run = self.harness.start(task, 'fake')
        before = identity(self.store, self.store.get('runs', new_run))
        snapshot = self.root / 'identity-snapshot'
        SnapshotService(self.store).create(snapshot)
        SnapshotService.restore(snapshot, self.root / 'identity-restored')
        restored = Store(self.root / 'identity-restored')
        try:
            self.assertEqual(identity(restored, restored.get('runs', new_run)), before)
            verify_checkpoint(restored, new_run)
        finally:
            restored.close()
