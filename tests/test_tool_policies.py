import json
import sqlite3
import sys
import unittest

import test_harness as support
from agent_platform.contracts import PlatformError
from agent_platform.models import ScriptedAdapter
from agent_platform.policies import ToolPolicies, default_policy
from agent_platform.integration import DeliveryService


class ToolPolicyTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def configure(self, policy, agent=None, version=0, request='policy'):
        return ToolPolicies(self.store).configure(self.project, policy, version, request, agent_id=agent)

    def test_defaults_keep_task_approval_and_member_inheritance(self):
        view = ToolPolicies(self.store).current(self.project, self.agent)
        self.assertEqual(view['project']['version'], 0)
        self.assertIsNone(view['member']['policy'])
        self.assertEqual(view['effective'], default_policy())
        self.assertFalse(view['environment']['network_isolated'])
        self.assertFalse(view['environment']['arbitrary_shell'])
        task = self.task()
        run = self.harness.start(task, 'fake')
        self.assertEqual(self.harness.execute(run, ScriptedAdapter())['run_state'], 'completed')

    def test_project_and_member_are_intersected_and_saves_are_versioned_idempotent(self):
        project = {**default_policy(), 'write_paths': ['calculator.py'], 'test_commands': [[sys.executable, '-B', '-m', 'unittest']]}
        first = self.configure(project)
        member = {**default_policy(), 'tools': ['file_read'], 'write_paths': [], 'candidate_commit': False}
        current = self.configure(member, self.agent, request='member')
        self.assertEqual(current['effective']['tools'], ['file_read'])
        self.assertEqual(current['effective']['write_paths'], [])
        self.assertFalse(current['effective']['candidate_commit'])
        self.assertEqual(self.configure(project), first)
        with self.assertRaises(PlatformError) as error:
            self.configure(project, version=0, request='stale')
        self.assertEqual(error.exception.code, 'VERSION_CONFLICT')
        inherited = self.configure(None, self.agent, version=1, request='inherit')
        self.assertIsNone(inherited['member']['policy'])
        self.assertEqual(inherited['effective']['test_commands'], project['test_commands'])
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute("UPDATE project_tool_policies SET data='{}'")

    def test_disallowed_task_creates_no_revision_message_or_receipt(self):
        policy = {**default_policy(), 'write_paths': [], 'test_commands': []}
        self.configure(policy)
        before = [self.store.db.execute('SELECT count(*) FROM ' + table).fetchone()[0] for table in ('tasks','revisions','messages','receipts')]
        with self.assertRaises(PlatformError) as error:
            self.task()
        self.assertEqual(error.exception.code, 'POLICY_DENIED')
        self.assertEqual(before, [self.store.db.execute('SELECT count(*) FROM ' + table).fetchone()[0] for table in ('tasks','revisions','messages','receipts')])

    def test_policy_cannot_change_unfinished_run_or_silently_expand_it(self):
        run = self.harness.start(self.task(), 'fake')
        with self.assertRaises(PlatformError) as error:
            self.configure(default_policy())
        self.assertEqual(error.exception.code, 'POLICY_BUSY')
        self.harness.request_control(run, 'cancel', 'cancel-before-policy')
        self.configure(default_policy())

    def test_task_approved_before_policy_change_is_checked_again_at_start(self):
        task = self.task()
        self.configure({**default_policy(), 'test_commands': [['unapproved-program']]})
        with self.assertRaises(PlatformError) as error:
            self.harness.start(task, 'fake')
        self.assertEqual(error.exception.code, 'POLICY_DENIED')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM runs').fetchone()[0], 0)

    def test_model_tool_and_search_cannot_read_outside_policy(self):
        self.configure({**default_policy(), 'read_paths': ['calculator.py'], 'write_paths': ['calculator.py']})
        run = self.harness.start(self.task(), 'fake')
        row = self.store.get('runs', run)
        with self.assertRaises(PlatformError) as error:
            self.harness._tool(row, {'id':'read-test', 'function':{'name':'file_read', 'arguments':'{"path":"test_calculator.py"}'}}, None)
        self.assertEqual(error.exception.code, 'POLICY_DENIED')
        result = self.harness._tool(row, {'id':'search', 'function':{'name':'file_search', 'arguments':'{"query":"unittest"}'}}, None)
        self.assertEqual(result['matches'], [])
        with self.assertRaises(PlatformError):
            self.harness._tool(row, {'id':'git', 'function':{'name':'git_diff', 'arguments':'{}'}}, None)
        files = json.loads(self.harness._messages(row)[1]['content'])['files']
        self.assertEqual(files, ['calculator.py'])

    def test_changed_policy_invalidates_candidate_approval_and_can_deny_delivery(self):
        run = self.harness.start(self.task(), 'fake')
        self.harness.execute(run, ScriptedAdapter())
        delivery = DeliveryService(self.store)
        review = delivery.review_commit(run)
        self.configure(default_policy())
        with self.assertRaises(PlatformError):
            delivery.commit(run, review['hash'], 'old-policy-approval')
        fresh = delivery.review_commit(run)
        self.assertNotEqual(fresh['hash'], review['hash'])
        self.assertIn('policy_hash', fresh['scope'])
        self.configure({**default_policy(), 'candidate_commit': False}, version=1, request='disable-publish')
        with self.assertRaises(PlatformError) as error:
            delivery.review_commit(run)
        self.assertEqual(error.exception.code, 'POLICY_DENIED')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 0)

    def test_invalid_paths_extra_tools_and_cross_project_subjects_are_rejected(self):
        for field, value in (('write_paths', ['../escape']), ('read_paths', ['.git']), ('tools', ['shell.execute']),
                             ('tools', ['file_read','file_read']), ('test_commands', [['bad\0command']])):
            with self.subTest(field=field, value=value), self.assertRaises(PlatformError):
                self.configure({**default_policy(), field:value})
        from agent_platform.cli import fixture
        other_repo = self.repo.parent / 'other-repo'
        fixture(other_repo)
        other = self.store.project(other_repo)
        with self.assertRaises(PlatformError):
            ToolPolicies(self.store).current(other, self.agent)
        with self.assertRaises(PlatformError):
            self.configure(None)

    def test_model_cannot_invoke_a_disabled_write_tool_even_with_task_approval(self):
        policy = default_policy()
        policy['tools'].remove('file_edit')
        self.configure(policy)
        run = self.harness.start(self.task(), 'fake')
        before = (self.repo / 'calculator.py').read_bytes()
        with self.assertRaises(PlatformError) as error:
            self.harness._tool(self.store.get('runs', run), {'id':'ignored-policy', 'function': {'name':'file_edit',
                'arguments':json.dumps({'path':'calculator.py','before':'return a - b','after':'return a + b'})}}, None)
        self.assertEqual(error.exception.code, 'POLICY_DENIED')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM operations WHERE run_id=?', (run,)).fetchone()[0], 0)
        from pathlib import Path
        self.assertEqual((Path(self.store.get('runs', run)['workspace']) / 'calculator.py').read_bytes(), before)

    def test_other_member_setting_is_not_blocked_by_an_unrelated_run(self):
        from agent_platform.contracts import BACKEND_EXAMPLE
        other = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name':'Other'}, 'other-policy-member')
        self.harness.start(self.task(), 'fake')
        self.configure({**default_policy(), 'write_paths': []}, other, request='other-member-policy')
        self.assertEqual(ToolPolicies(self.store).current(self.project, self.agent)['member']['version'], 0)

    def test_bound_policy_and_restrictions_survive_snapshot_restore(self):
        from agent_platform.snapshots import SnapshotService
        from agent_platform.storage import Store
        policy = {**default_policy(), 'write_paths':['calculator.py'], 'test_commands':[[sys.executable,'-B','-m','unittest']]}
        self.configure(policy)
        run = self.harness.start(self.task(), 'fake')
        self.harness.execute(run, ScriptedAdapter())
        snapshot = self.root / 'policy-snapshot'
        SnapshotService(self.store).create(snapshot)
        target = self.root / 'policy-restored'
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            loaded = ToolPolicies(restored).run_policy(restored.get('runs', run))
            self.assertEqual(loaded['write_paths'], ['calculator.py'])
            self.assertEqual(loaded['test_commands'], policy['test_commands'])
            self.assertEqual(restored.db.execute('PRAGMA foreign_key_check').fetchall(), [])
        finally:
            restored.close()

    def test_posix_backslash_filename_is_not_treated_as_an_allowed_subdirectory(self):
        from unittest.mock import patch
        from agent_platform.policies import covers
        with patch('agent_platform.policies.os.path.normcase', side_effect=lambda value: value), patch('agent_platform.policies.os.sep', '/'):
            self.assertFalse(covers(['src'], 'src\\private.py'))
            self.assertTrue(covers(['src'], 'src/allowed.py'))
            self.assertFalse(covers(['src'], 'src-other/denied.py'))

    def test_unknown_integration_preview_blocks_policy_changes_before_delivery_exists(self):
        from unittest.mock import patch
        run = self.harness.start(self.task(), 'fake')
        self.harness.execute(run, ScriptedAdapter())
        delivery = DeliveryService(self.store)
        review = delivery.review_commit(run)
        delivery.commit(run, review['hash'], 'commit-before-preview')
        with patch('agent_platform.integration.run_tests', side_effect=PlatformError('ACCEPTANCE_INTERRUPTED', 'controlled preview loss')):
            with self.assertRaises(PlatformError):
                delivery.review_integration(run, 'fixture-base')
        unknown = self.store.db.execute("SELECT status FROM operations WHERE run_id=? AND name='integration_test'", (run,)).fetchone()
        self.assertEqual(unknown[0], 'executing')
        with self.assertRaises(PlatformError) as error:
            self.configure(default_policy())
        self.assertEqual(error.exception.code, 'POLICY_BUSY')
        self.assertEqual(ToolPolicies(self.store).current(self.project)['project']['version'], 0)
