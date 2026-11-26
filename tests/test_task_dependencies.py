import sqlite3
import unittest
from unittest.mock import patch

import test_harness as support
from agent_platform.contracts import PlatformError
from agent_platform.models import ScriptedAdapter
from agent_platform.workspace import git


class TaskDependencyTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task
    cli = support.HarnessTest.cli

    def planning(self):
        from agent_platform.planning import TaskPlanning
        return TaskPlanning(self.store)

    def test_graph_rejects_self_cycles_cross_project_and_stale_versions(self):
        first, second, third = [self.task(name) for name in ('first', 'second', 'third')]
        plan = self.planning()
        result = plan.add_dependency(self.project, first, second, 1, 'first-second')
        self.assertEqual(result['version'], 2)
        self.assertEqual(plan.add_dependency(self.project, first, second, 1, 'first-second'), result)
        with self.assertRaises(PlatformError):
            plan.add_dependency(self.project, first, third, 1, 'stale')
        plan.add_dependency(self.project, second, third, 1, 'second-third')
        for dependent, prerequisite, version in ((third, first, 1), (third, third, 1)):
            with self.assertRaises(PlatformError) as error:
                plan.add_dependency(self.project, dependent, prerequisite, version, dependent + prerequisite)
            self.assertEqual(error.exception.code, 'DEPENDENCY_CYCLE')
        other_project = self.store.project(self.root / 'other-repo')
        with self.assertRaises(PlatformError):
            plan.add_dependency(other_project, first, third, 2, 'cross-project')
        self.assertEqual(len(plan.dependencies(self.project, first)), 1)

    def test_direct_harness_start_cannot_bypass_unmet_dependency(self):
        parent, child = self.task('parent'), self.task('child')
        self.planning().add_dependency(self.project, child, parent, 1, 'requires-parent')
        with self.assertRaises(PlatformError) as error:
            self.harness.start(child, 'fake')
        self.assertEqual(error.exception.code, 'DEPENDENCY_BLOCKED')
        self.assertFalse(self.store.db.execute('SELECT 1 FROM runs WHERE task_id=?', (child,)).fetchone())

    def test_workspace_uses_reserved_base_even_if_repository_head_moves_during_creation(self):
        import agent_platform.runtime as runtime
        task = self.task('pinned-base')
        original = runtime.create_worktree

        def drift(repo, target, key, *remaining):
            git(repo, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost',
                'commit', '--allow-empty', '-m', 'external head movement fixture')
            return original(repo, target, key, *remaining)

        with patch.object(runtime, 'create_worktree', side_effect=drift):
            run = self.harness.start(task, 'fake')
        record = self.store.get('runs', run)
        self.assertEqual(git(record['workspace'], 'rev-parse', 'HEAD'), record['base_head'])
        self.assertNotEqual(git(self.repo, 'rev-parse', 'HEAD'), record['base_head'])

    def test_cli_and_snapshot_preserve_dependency_version_and_guard(self):
        from agent_platform.snapshots import SnapshotService
        from agent_platform.storage import Store
        from agent_platform.runtime import Harness
        import json
        parent, child = self.task('snapshot-parent'), self.task('snapshot-child')
        result = self.cli('task-depend', '--project', self.project, '--task', child, '--depends-on', parent,
                          '--version', '1', '--request-id', 'cli-edge')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['version'], 2)
        snapshot = self.root / 'dependency-snapshot'
        SnapshotService(self.store).create(snapshot)
        SnapshotService.restore(snapshot, self.root / 'dependency-restored')
        restored = Store(self.root / 'dependency-restored')
        try:
            from agent_platform.planning import TaskPlanning
            self.assertEqual(TaskPlanning(restored).dependencies(self.project, child)[0]['depends_on_task_id'], parent)
            self.assertEqual(restored.get('tasks', child)['version'], 2)
            with self.assertRaises(PlatformError) as error:
                Harness(restored).start(child, 'fake')
            self.assertEqual(error.exception.code, 'DEPENDENCY_BLOCKED')
        finally:
            restored.close()

    def test_candidate_completion_is_not_dependency_acceptance_but_integrated_evidence_is(self):
        from agent_platform.integration import DeliveryService
        parent, child = self.task('accepted-parent'), self.task('dependent-child')
        self.planning().add_dependency(self.project, child, parent, 1, 'requires-accepted-parent')
        run = self.harness.start(parent, 'fake')
        self.harness.execute(run, ScriptedAdapter())
        with self.assertRaises(PlatformError):
            self.harness.start(child, 'fake')
        service = DeliveryService(self.store)
        review = service.review_commit(run)
        service.commit(run, review['hash'], 'commit-parent')
        branch = git(self.repo, 'symbolic-ref', '--short', 'HEAD')
        review = service.review_integration(run, branch)
        accepted = service.integrate(run, review['hash'], 'integrate-parent')
        child_run = self.harness.start(child, 'fake')
        self.assertEqual(self.store.get('runs', child_run)['state'], 'created')
        from agent_platform.run_identity import identity
        bound = identity(self.store, self.store.get('runs', child_run))
        self.assertEqual(len(bound['dependencies']), 1)
        self.assertEqual(bound['dependencies'][0]['task_id'], parent)
        self.assertEqual(bound['dependencies'][0]['commit'], accepted['commit'])
        self.assertEqual(bound['dependencies'][0]['run_id'], run)
        with self.assertRaises(PlatformError):
            self.planning().add_dependency(self.project, child, self.task('late-parent'),
                self.store.get('tasks', child)['version'], 'late-edge')
        # The accepted commit remains in Git, but its target no longer contains
        # it. Neither direct tools nor resume may consume the stale acceptance.
        git(self.repo, 'update-ref', 'refs/heads/' + branch, self.store.get('runs', run)['base_head'], accepted['commit'])
        with self.assertRaises(PlatformError) as error:
            self.harness._tool(self.store.get('runs', child_run), {'id': 'bypass',
                'function': {'name': 'git_status', 'arguments': '{}'}}, None)
        self.assertEqual(error.exception.code, 'DEPENDENCY_EVIDENCE_INVALID')

        class NoModel:
            def complete(self, messages, tools):
                raise AssertionError('invalid dependency must not reach a model')

        with self.assertRaises(PlatformError) as error:
            self.harness.execute(child_run, NoModel())
        self.assertEqual(error.exception.code, 'DEPENDENCY_EVIDENCE_INVALID')
        self.assertEqual(self.store.get('runs', child_run)['state'], 'paused')
        self.assertFalse(self.store.db.execute('SELECT 1 FROM operations WHERE run_id=?', (child_run,)).fetchone())

    def test_task_state_alone_cannot_forge_accepted_dependency(self):
        parent, child = self.task('forged-parent'), self.task('blocked-child')
        self.planning().add_dependency(self.project, child, parent, 1, 'requires-proof')
        self.store.db.execute("UPDATE tasks SET state='completed' WHERE id=?", (parent,))
        with self.assertRaises(PlatformError) as error:
            self.harness.start(child, 'fake')
        self.assertEqual(error.exception.code, 'DEPENDENCY_EVIDENCE_INVALID')

    def test_accepted_dependency_on_other_branch_cannot_start_from_unrelated_head(self):
        from agent_platform.integration import DeliveryService
        parent, child = self.task('branch-parent'), self.task('branch-child')
        self.planning().add_dependency(self.project, child, parent, 1, 'branch-edge')
        git(self.repo, 'branch', 'accepted-target')
        run = self.harness.start(parent, 'fake')
        self.harness.execute(run, ScriptedAdapter())
        service = DeliveryService(self.store)
        review = service.review_commit(run)
        service.commit(run, review['hash'], 'branch-commit')
        review = service.review_integration(run, 'accepted-target')
        service.integrate(run, review['hash'], 'branch-integrate')
        self.assertTrue((self.repo / 'calculator.py').read_text().endswith('return a - b\n'))
        with self.assertRaises(PlatformError) as error:
            self.harness.start(child, 'fake')
        self.assertEqual(error.exception.code, 'DEPENDENCY_BASE_MISMATCH')
        self.assertFalse(self.store.db.execute('SELECT 1 FROM runs WHERE task_id=?', (child,)).fetchone())

    def test_database_enforces_same_project_and_non_self_edges(self):
        task = self.task('sql-edge')
        self.planning()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute('INSERT INTO task_dependencies VALUES(?,?,?,?)', (self.project, task, task, 'time'))
        other_project = self.store.project(self.root / 'sql-other')
        other_agent = self.store.create_agent(other_project, support.BACKEND_EXAMPLE, 'sql-other-agent')
        import sys
        other_task = self.harness.create_task(other_project, other_agent, 'other task', [sys.executable, '-B', '-c', 'pass'],
                                             'other-task', ['calculator.py'])
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute('INSERT INTO task_dependencies VALUES(?,?,?,?)', (self.project, task, other_task, 'time'))
