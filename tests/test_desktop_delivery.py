import unittest
from pathlib import Path
from unittest.mock import patch

import test_harness as support
from agent_platform.contracts import PlatformError
from agent_platform.desktop_delivery import DesktopDelivery
from agent_platform.integration import DeliveryService
from agent_platform.models import ScriptedAdapter
from agent_platform.workspace import git


class DesktopDeliveryTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def candidate(self):
        run = self.harness.start(self.task(), 'fake')
        self.harness.execute(run, ScriptedAdapter())
        return run, DesktopDelivery(self.store)

    def test_desktop_approval_requires_displayed_review_and_integrates_exact_candidate(self):
        run, service = self.candidate()
        direct = DeliveryService(self.store).review_commit(run)
        with self.assertRaises(PlatformError) as error:
            service.execute(self.project, run, 'candidate.commit', {'review_hash': direct['hash'], 'request_id': 'not-displayed'})
        self.assertEqual(error.exception.code, 'APPROVAL_STALE')
        review = service.execute(self.project, run, 'candidate.review', {})
        self.assertEqual(review['changed_files'], ['calculator.py'])
        self.assertIn('return a + b', review['diff'])
        params = {'review_hash': review['hash'], 'request_id': 'desktop-commit'}
        committed = service.execute(self.project, run, 'candidate.commit', params)
        self.assertEqual(service.execute(self.project, run, 'candidate.commit', params), committed)
        self.assertIn('return a - b', (self.repo / 'calculator.py').read_text())
        combined = service.execute(self.project, run, 'integration.review', {'target_branch': 'fixture-base'})
        self.assertEqual(combined['candidate_commit'], committed['commit'])
        self.assertEqual(combined['test']['exit_code'], 0)
        applied = service.execute(self.project, run, 'integration.apply', {'review_hash': combined['hash'], 'request_id': 'desktop-integrate'})
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), applied['commit'])
        self.assertEqual(self.harness.status(run)['task_state'], 'completed')
        overview = service.execute(self.project, run, 'overview', {})
        self.assertEqual(len(overview['deliveries']), 2)
        self.assertTrue(all(item['status'] == 'completed' for item in overview['deliveries']))
        self.assertEqual(overview['reviews']['integration']['hash'], combined['hash'])

    def test_scope_extra_fields_and_unapproved_hash_cannot_mutate_candidate(self):
        run, service = self.candidate()
        head = git(Path(self.store.get('runs', run)['workspace']), 'rev-parse', 'HEAD')
        for project, action, params in [('other-project', 'candidate.review', {}),
            (self.project, 'candidate.review', {'approved': True}),
            (self.project, 'exec', {'argv': ['git']}),
            (self.project, 'candidate.commit', {'review_hash': 'forged', 'request_id': 'forged'})]:
            with self.subTest(action=action), self.assertRaises(PlatformError):
                service.execute(project, run, action, params)
        self.assertEqual(git(Path(self.store.get('runs', run)['workspace']), 'rev-parse', 'HEAD'), head)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 0)

    def test_stop_prevents_new_git_effects_and_preserves_review(self):
        run, service = self.candidate()
        review = service.execute(self.project, run, 'candidate.review', {})
        stopped = DesktopDelivery(self.store, stop_check=lambda: True)
        with self.assertRaises(PlatformError) as error:
            stopped.execute(self.project, run, 'candidate.commit', {'review_hash': review['hash'], 'request_id': 'stopped'})
        self.assertEqual(error.exception.code, 'RUN_PAUSED')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 0)
        self.assertEqual(service.overview(self.project, run)['reviews']['candidate']['hash'], review['hash'])

    def test_failed_postcheck_is_visible_and_keeps_published_commit_for_rework(self):
        run, service = self.candidate()
        review = service.execute(self.project, run, 'candidate.review', {})
        service.execute(self.project, run, 'candidate.commit', {'review_hash': review['hash'], 'request_id': 'commit'})
        combined = service.execute(self.project, run, 'integration.review', {'target_branch': 'fixture-base'})
        before = git(self.repo, 'rev-parse', 'HEAD')
        with patch('agent_platform.integration.run_tests', return_value={'exit_code': 1, 'timed_out': False, 'output': 'controlled postcheck failure'}):
            with self.assertRaises(PlatformError) as error:
                service.execute(self.project, run, 'integration.apply', {'review_hash': combined['hash'], 'request_id': 'failed-postcheck'})
        self.assertEqual(error.exception.code, 'VERIFICATION_FAILED')
        overview = service.overview(self.project, run)
        self.assertEqual(overview['task_state'], 'ready')
        failed = overview['deliveries'][-1]
        self.assertEqual(failed['status'], 'blocked')
        self.assertEqual(failed['test']['exit_code'], 1)
        self.assertIn('controlled postcheck failure', failed['test']['output'])
        self.assertNotEqual(git(self.repo, 'rev-parse', 'HEAD'), before)
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), failed['commit'])
