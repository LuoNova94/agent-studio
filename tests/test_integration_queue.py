import json
import unittest
from pathlib import Path

import test_harness as support
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError, canonical
from agent_platform.integration import DeliveryService
from agent_platform.models import ScriptedAdapter
from agent_platform.workspace import git, manifest


class IntegrationQueueTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task
    cli = support.HarnessTest.cli

    def service(self):
        from agent_platform.integration_queue import IntegrationCoordinator
        return IntegrationCoordinator(self.store)

    def candidate(self, name, *, alternative=False):
        agent = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': name}, name + '-agent')
        import sys
        task = self.harness.create_task(self.project, agent, 'Fix add', [sys.executable, '-B', '-m', 'unittest'], name, ['calculator.py'])
        run = self.harness.start(task, 'fake')
        self.harness.execute(run, self.adapter(alternative))
        delivery = DeliveryService(self.store)
        review = delivery.review_commit(run)
        delivery.commit(run, review['hash'], name + '-commit')
        return run, task

    def adapter(self, alternative=False):
        class Adapter(ScriptedAdapter):
            def complete(self, messages, tools):
                turn = super().complete(messages, tools)
                for call in turn.message.get('tool_calls', []):
                    if alternative and call['function']['name'] == 'file_patch':
                        args = json.loads(call['function']['arguments'])
                        args['after'] = args['after'].replace('return a + b', 'return sum((a, b))')
                        call['function']['arguments'] = canonical(args)
                return turn
        return Adapter()

    def enqueue(self, run, task, request):
        return self.service().request(self.project, run, 'fixture-base', self.store.get('tasks', task)['version'], request)

    def test_fifo_rejects_direct_delivery_bypass_and_uses_fresh_combined_review(self):
        first, first_task = self.candidate('first')
        second, second_task = self.candidate('second')
        service = self.service()
        prequeue_review = DeliveryService(self.store).review_integration(second, 'fixture-base')
        before = manifest(self.repo)
        a, b = self.enqueue(first, first_task, 'enqueue-first'), self.enqueue(second, second_task, 'enqueue-second')
        self.assertEqual(self.enqueue(first, first_task, 'enqueue-first'), a)
        self.assertEqual(manifest(self.repo), before)
        with self.assertRaises(PlatformError) as error:
            DeliveryService(self.store).integrate(second, prequeue_review['hash'], 'must-not-prepare-second')
        self.assertEqual(error.exception.code, 'INTEGRATION_TURN')
        self.assertFalse(self.store.db.execute("SELECT 1 FROM deliveries WHERE kind='integrate'").fetchone())
        with self.assertRaises(PlatformError) as error:
            DeliveryService(self.store).review_integration(second, 'fixture-base')
        self.assertEqual(error.exception.code, 'INTEGRATION_TURN')
        with self.assertRaises(PlatformError):
            service.review(self.project, b['id'])
        reviewed = service.review(self.project, a['id'])
        self.assertEqual(manifest(self.repo), before)
        with self.assertRaises(PlatformError):
            service.apply(self.project, a['id'], '0' * 64, 'wrong-review')
        result = service.apply(self.project, a['id'], reviewed['hash'], 'approve-first')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(service.apply(self.project, a['id'], reviewed['hash'], 'approve-first'), result)
        merged_head = git(self.repo, 'rev-parse', 'HEAD')
        reviewed = service.review(self.project, b['id'])
        self.assertEqual(reviewed['target']['head'], merged_head)
        self.assertEqual(service.apply(self.project, b['id'], reviewed['hash'], 'approve-second')['status'], 'completed')
        self.assertEqual([item['status'] for item in service.overview(self.project)['items']], ['completed', 'completed'])

    def test_same_file_conflict_blocks_rework_and_preserves_both_candidates(self):
        first, first_task = self.candidate('first')
        second, second_task = self.candidate('second', alternative=True)
        before = {key: manifest(self.store.get('runs', key)['workspace']) for key in (first, second)}
        service = self.service()
        a, b = self.enqueue(first, first_task, 'enqueue-first'), self.enqueue(second, second_task, 'enqueue-second')
        review = service.review(self.project, a['id'])
        service.apply(self.project, a['id'], review['hash'], 'approve')
        accepted = git(self.repo, 'rev-parse', 'HEAD')
        with self.assertRaises(PlatformError) as error:
            service.review(self.project, b['id'])
        self.assertEqual(error.exception.code, 'INTEGRATION_CONFLICT')
        self.assertEqual(service.overview(self.project)['items'][1]['status'], 'blocked')
        self.assertEqual(self.store.get('tasks', second_task)['state'], 'ready')
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), accepted)
        for key in (first, second):
            self.assertEqual(manifest(self.store.get('runs', key)['workspace']), before[key])
        # Explicit new attempt starts from the accepted target; old candidate is
        # preserved and never silently rebased or edited by the coordinator.
        rework = self.harness.start(second_task, 'fake', request_id='explicit-rework')
        self.assertEqual(self.store.get('runs', rework)['base_head'], accepted)
        self.harness.execute(rework, self.adapter(True))
        delivery = DeliveryService(self.store)
        reviewed = delivery.review_commit(rework)
        delivery.commit(rework, reviewed['hash'], 'rework-commit')
        item = self.enqueue(rework, second_task, 'rework-enqueue')
        reviewed = service.review(self.project, item['id'])
        self.assertEqual(service.apply(self.project, item['id'], reviewed['hash'], 'rework-approve')['status'], 'completed')
        self.assertEqual(manifest(self.store.get('runs', second)['workspace']), before[second])
        self.assertIn('return sum((a, b))', (self.repo / 'calculator.py').read_text())

    def test_cross_project_stale_version_and_uncommitted_candidate_are_rejected(self):
        task = self.task()
        run = self.harness.start(task, 'fake')
        self.harness.execute(run, ScriptedAdapter())
        service = self.service()
        with self.assertRaises(PlatformError):
            service.request(self.project, run, 'fixture-base', self.store.get('tasks', task)['version'], 'uncommitted')
        delivery = DeliveryService(self.store)
        review = delivery.review_commit(run)
        delivery.commit(run, review['hash'], 'commit')
        for project, version in (('wrong-project', self.store.get('tasks', task)['version']), (self.project, 1)):
            with self.assertRaises(PlatformError):
                service.request(project, run, 'fixture-base', version, project)
        self.assertEqual(service.overview(self.project)['items'], [])

    def test_cancel_preserves_candidate_and_allows_next_without_changing_git(self):
        run, task = self.candidate('cancel')
        item = self.enqueue(run, task, 'enqueue')
        before = manifest(self.repo), manifest(self.store.get('runs', run)['workspace'])
        result = self.service().cancel(self.project, item['id'], 'explicitly withdraw', 'cancel-queue')
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(self.service().cancel(self.project, item['id'], 'explicitly withdraw', 'cancel-queue'), result)
        self.assertEqual((manifest(self.repo), manifest(self.store.get('runs', run)['workspace'])), before)
        new_item = self.enqueue(run, task, 'queue-again')
        self.assertNotEqual(new_item['id'], item['id'])

    def test_target_drift_before_delivery_intent_returns_to_fresh_review(self):
        run, task = self.candidate('drift')
        service = self.service()
        item = self.enqueue(run, task, 'enqueue')
        review = service.review(self.project, item['id'])
        git(self.repo, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost', 'commit', '--allow-empty', '-m', 'external target change')
        with self.assertRaises(PlatformError) as error:
            service.apply(self.project, item['id'], review['hash'], 'approve-old')
        self.assertEqual(error.exception.code, 'APPROVAL_STALE')
        self.assertFalse(self.store.db.execute("SELECT 1 FROM deliveries WHERE kind='integrate'").fetchone())
        self.assertEqual(service.reconcile(self.project)['items'][0]['status'], 'queued')
        fresh = service.review(self.project, item['id'])
        self.assertNotEqual(fresh['hash'], review['hash'])
        self.assertEqual(service.apply(self.project, item['id'], fresh['hash'], 'approve-fresh')['status'], 'completed')

    def crash(self, fault):
        import os
        import subprocess
        import sys
        run, task = self.candidate('crash')
        item = self.enqueue(run, task, 'enqueue')
        review = self.service().review(self.project, item['id'])
        program = '''
import sys
from pathlib import Path
from agent_platform.storage import Store
from agent_platform.integration_queue import IntegrationCoordinator
store=Store(Path(sys.argv[1]))
IntegrationCoordinator(store).apply(sys.argv[2],sys.argv[3],sys.argv[4],'crash-approve',fault=sys.argv[5])
'''
        env = {key: value for key, value in os.environ.items() if key.upper() in {'PATH','SYSTEMROOT','WINDIR','TEMP','TMP'}}
        env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        result = subprocess.run([sys.executable, '-B', '-c', program, str(self.store.root), self.project, item['id'], review['hash'], fault],
                                cwd=support.ROOT, env=env, capture_output=True, timeout=35)
        self.assertEqual(result.returncode, 86, result.stderr.decode('utf-8'))
        return run, item, review

    def test_ref_update_crash_reconcile_is_read_only_then_explicit_resume_and_snapshot(self):
        from agent_platform.snapshots import SnapshotService
        from agent_platform.storage import Store
        from agent_platform.integration_queue import IntegrationCoordinator
        run, item, review = self.crash('after_target_ref')
        service = self.service()
        self.assertIn('return a - b', (self.repo / 'calculator.py').read_text())
        head = git(self.repo, 'rev-parse', 'HEAD')
        retried = service.apply(self.project, item['id'], review['hash'], 'crash-approve')
        self.assertEqual(retried['status'], 'executing')
        self.assertEqual(service.reconcile(self.project)['items'][0]['status'], 'executing')
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), head)
        self.assertIn('return a - b', (self.repo / 'calculator.py').read_text())
        with self.assertRaises(PlatformError):
            service.cancel(self.project, item['id'], 'cannot abandon unknown', 'cancel-pending')
        with self.assertRaises(PlatformError):
            SnapshotService(self.store).create(self.root / 'unknown-snapshot')
        result = service.resume(self.project, item['id'], 'explicit-resume')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['result']['commit'], head)
        self.assertIn('return a + b', (self.repo / 'calculator.py').read_text())
        snapshot = self.root / 'queue-snapshot'
        SnapshotService(self.store).create(snapshot)
        SnapshotService.restore(snapshot, self.root / 'queue-restored')
        restored = Store(self.root / 'queue-restored')
        try:
            self.assertEqual(IntegrationCoordinator(restored).overview(self.project)['items'][0]['status'], 'completed')
        finally:
            restored.close()

    def test_unknown_postcheck_stays_blocking_without_automatic_replay(self):
        run, item, review = self.crash('after_integration_test')
        service = self.service()
        count = self.store.db.execute('SELECT count(*) FROM operations').fetchone()[0]
        service.reconcile(self.project)
        self.assertEqual(service.apply(self.project, item['id'], review['hash'], 'crash-approve')['status'], 'executing')
        with self.assertRaises(PlatformError) as error:
            service.resume(self.project, item['id'], 'blocked-resume')
        self.assertEqual(error.exception.code, 'UNKNOWN_TOOL_OUTCOME')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM operations').fetchone()[0], count)
        with self.assertRaises(PlatformError):
            service.cancel(self.project, item['id'], 'still unknown', 'cancel-unknown')
        pending = self.harness.inspect_recovery(run)['operations'][0]
        self.harness.resolve_test(run, pending['operation_id'], pending['workspace_hash'], processes_stopped=True,
                                  reason='fault occurred after owned test exited', request_id='resolve-known-stopped')
        result = service.resume(self.project, item['id'], 'resume-after-explicit-resolution')
        self.assertEqual(result['status'], 'completed')
        self.assertNotEqual(result['result']['evidence']['operation_id'], pending['operation_id'])

    def test_direct_completed_head_cannot_be_disguised_as_cancelled(self):
        run, task = self.candidate('direct')
        item = self.enqueue(run, task, 'enqueue')
        review = self.service().review(self.project, item['id'])
        DeliveryService(self.store).integrate(run, review['hash'], 'direct-user-approval')
        with self.assertRaises(PlatformError):
            self.service().cancel(self.project, item['id'], 'cannot erase completion', 'cancel-completed')
        self.assertEqual(self.service().reconcile(self.project)['items'][0]['status'], 'completed')

    def test_cli_request_review_apply_and_orchestrator_reconcile(self):
        run, task = self.candidate('cli')
        queued = self.cli('integration-request', '--project', self.project, '--run', run, '--target-branch', 'fixture-base',
                          '--version', str(self.store.get('tasks', task)['version']), '--request-id', 'cli-enqueue')
        self.assertEqual(queued.returncode, 0, queued.stderr)
        item = json.loads(queued.stdout)
        reviewed = self.cli('integration-queue-review', '--project', self.project, '--id', item['id'])
        self.assertEqual(reviewed.returncode, 0, reviewed.stderr)
        review = json.loads(reviewed.stdout)
        applied = self.cli('integration-queue-apply', '--project', self.project, '--id', item['id'], '--review-hash', review['hash'], '--request-id', 'cli-apply')
        self.assertEqual(applied.returncode, 0, applied.stderr)
        from agent_platform.orchestration import Orchestrator
        state = Orchestrator(self.store).reconcile(self.project)
        self.assertEqual(state['integrations']['items'][0]['status'], 'completed')

    def test_queued_task_version_change_is_rejected_before_combined_test(self):
        run, task = self.candidate('version')
        item = self.enqueue(run, task, 'enqueue')
        count = self.store.db.execute('SELECT count(*) FROM operations').fetchone()[0]
        self.store.db.execute('UPDATE tasks SET version=version+1 WHERE id=?', (task,))
        with self.assertRaises(PlatformError) as error:
            self.service().review(self.project, item['id'])
        self.assertEqual(error.exception.code, 'APPROVAL_STALE')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM operations').fetchone()[0], count)

    def test_queue_journal_corruption_prevents_full_snapshot(self):
        from agent_platform.snapshots import SnapshotService
        run, task = self.candidate('audit')
        item = self.enqueue(run, task, 'enqueue')
        self.store.db.execute("UPDATE integration_requests SET status='completed' WHERE id=?", (item['id'],))
        with self.assertRaises(PlatformError) as error:
            SnapshotService(self.store).create(self.root / 'corrupt-queue-snapshot')
        self.assertEqual(error.exception.code, 'INTEGRATION_QUEUE_CORRUPT')
