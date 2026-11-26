import json
import sqlite3
import sys
import unittest
from pathlib import Path

import test_delivery as delivery
from agent_platform.contracts import PlatformError, Turn, canonical


class ReviewAdapter:
    """Explicit offline judgement, exercising the production report parser."""
    def __init__(self, verdict='pass', score=4):
        self.verdict, self.score = verdict, score
        self.calls = 0

    def complete(self, messages, tools):
        self.calls += 1
        assert tools == []
        evidence = json.loads(messages[-1]['content'])
        assert 'credential_ref' not in canonical(evidence)
        from agent_platform.evaluation_model import DIMENSIONS
        return Turn({'role': 'assistant', 'content': canonical({
            'subject_hash': evidence['subject_hash'], 'rubric_version': 'p5-v1',
            'dimensions': [{'name': name, 'verdict': self.verdict, 'score': self.score,
                'reason': '离线样例意见，依据可核对的工程证据。',
                'evidence': ['tests'], 'uncertainty': '离线适配器，不证明真实模型质量。'}
                for name in DIMENSIONS]})})


class EvaluationTest(unittest.TestCase):
    setUp = delivery.DeliveryTest.setUp
    tearDown = delivery.DeliveryTest.tearDown
    task = delivery.DeliveryTest.task
    candidate = delivery.DeliveryTest.candidate

    def integrated(self):
        run, service = self.candidate()
        review = service.review_commit(run)
        service.commit(run, review['hash'], 'candidate')
        review = service.review_integration(run, 'fixture-base')
        service.integrate(run, review['hash'], 'integration')
        return run, service

    def service(self):
        from agent_platform.evaluation import EvaluationService
        return EvaluationService(self.store)

    def prepare(self, run, request='evaluation', **extra):
        return self.service().prepare(self.project, run, request, **extra)

    def evaluate(self, key, adapter=None):
        from agent_platform.evaluation_model import review
        return self.service().execute(self.project, key,
            lambda bundle: review(bundle, adapter or ReviewAdapter()))

    def test_frozen_subject_and_model_report_are_bound_and_append_only(self):
        run, _ = self.integrated()
        request = self.prepare(run)
        self.assertEqual(request, self.prepare(run))
        result = self.evaluate(request['id'])
        bundle = self.service().bundle(self.project, request['id'])
        self.assertIn('return a + b', bundle['evidence']['code']['calculator.py']['content'])
        self.assertIn('assertEqual(add(2, 3), 5)', bundle['evidence']['code']['test_calculator.py']['content'])
        self.assertEqual(result['verdict'], 'pass')
        self.assertEqual(result['subject_hash'], request['subject_hash'])
        self.assertEqual(len(result['model']['dimensions']), 5)
        self.assertTrue(self.service().status(self.project, request['id'])['valid'])
        self.assertEqual(result, self.evaluate(request['id']))
        for table in ('evaluation_requests', 'evaluation_records'):
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.db.execute(f'DELETE FROM {table}')
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.db.execute(f'INSERT OR REPLACE INTO {table} SELECT * FROM {table}')
        workspace = Path(self.store.get('runs', run)['workspace'])
        (workspace / 'calculator.py').write_text('def add(a, b): return 0\n')
        current = self.service().status(self.project, request['id'])
        self.assertFalse(current['valid'])
        self.assertEqual(current['result']['verdict'], 'pass')
        self.assertEqual(current['effective_verdict'], 'inconclusive')

    def test_unexecuted_check_and_model_disagreement_cannot_pass(self):
        run, _ = self.integrated()
        request = self.prepare(run, required_checks=['tests', 'build'])
        adapter = ReviewAdapter()
        result = self.evaluate(request['id'], adapter)
        self.assertEqual(adapter.calls, 0)
        self.assertEqual(result['verdict'], 'inconclusive')
        self.assertIn('build', [x['id'] for x in result['hard_checks'] if x['verdict'] == 'inconclusive'])
        second = self.prepare(run, 'model-fails')
        self.assertEqual(self.evaluate(second['id'], ReviewAdapter('fail', 0))['verdict'], 'fail')

    def test_approved_checks_bind_real_output_without_changing_old_evaluations(self):
        run, _ = self.integrated()
        original = self.prepare(run)
        self.evaluate(original['id'])
        command = [sys.executable, '-c', 'from pathlib import Path; '
                   'assert "return a + b" in Path("calculator.py").read_text(); '
                   'Path("build-result.txt").write_text("temporary"); print("compiled")']
        commands = {'build': command, 'types': [sys.executable, '-c', 'from pathlib import Path; '
                                               'assert not Path("build-result.txt").exists(); print("types checked")'],
                    'static': [sys.executable, '-c', 'print("lint checked")']}
        service = self.service()
        with self.assertRaises(PlatformError) as reused:
            service.run_checks(self.project, run, 'evaluation', commands)
        self.assertEqual(reused.exception.code, 'REQUEST_CONFLICT')
        service.run_checks(self.project, run, 'checks-pass', commands)
        self.assertFalse((self.repo / 'build-result.txt').exists())
        self.assertFalse((Path(self.store.get('runs', run)['workspace']) / 'build-result.txt').exists())
        retry = service.run_checks(self.project, run, 'checks-pass', commands)
        self.assertEqual(retry, {'run_id': run, 'request_id': 'checks-pass'})
        with self.assertRaises(PlatformError) as mismatched:
            self.prepare(run, 'mismatched', check_request_id='checks-pass')
        self.assertEqual(mismatched.exception.code, 'VALIDATION_ERROR')
        request = self.prepare(run, 'checked', required_checks=['tests', 'build', 'types', 'static'],
                               check_request_id='checks-pass')
        result = self.evaluate(request['id'])
        checks = {item['id']: item['verdict'] for item in result['hard_checks']}
        self.assertEqual([checks[kind] for kind in commands], ['pass'] * 3)
        self.assertEqual(result['verdict'], 'pass')
        page = service.evidence_page(self.project, request['id'], 'checks')
        self.assertIn('compiled', page['content'])
        self.assertTrue(service.status(self.project, original['id'])['valid'])
        self.assertTrue(all(item['valid'] for item in service.history(self.project, run)))

    def test_approved_check_failure_prevents_model_and_cannot_replay_changed_commands(self):
        run, _ = self.integrated()
        service = self.service()
        commands = {'build': [sys.executable, '-c', 'from pathlib import Path; '
                              'Path("calculator.py").write_text("changed source")'],
                    'static': [sys.executable, '-c', 'print("lint issue"); raise SystemExit(3)']}
        service.run_checks(self.project, run, 'checks-fail', commands)
        request = self.prepare(run, required_checks=['tests', 'build', 'static'], check_request_id='checks-fail')
        adapter = ReviewAdapter()
        result = self.evaluate(request['id'], adapter)
        self.assertEqual(result['verdict'], 'fail')
        self.assertEqual(adapter.calls, 0)
        self.assertEqual(service.bundle(self.project, request['id'])['evidence']['checks']['reports']['build']['code'],
                         'CHECK_INPUT_CHANGED')
        with self.assertRaises(PlatformError) as conflict:
            service.run_checks(self.project, run, 'checks-fail', {'static': [sys.executable, '-c', 'pass']})
        self.assertEqual(conflict.exception.code, 'REQUEST_CONFLICT')

        with self.assertRaises(PlatformError) as stopped:
            service.run_checks(self.project, run, 'checks-stopped', commands, stop_check=lambda: True)
        self.assertEqual(stopped.exception.code, 'RUN_CANCELLED')
        with self.assertRaises(PlatformError) as retry:
            service.run_checks(self.project, run, 'checks-stopped', commands)
        self.assertEqual(retry.exception.code, 'EVALUATION_CHECK_UNSETTLED')

    def test_cross_project_and_stale_subject_are_rejected(self):
        run, _ = self.candidate()
        request = self.prepare(run)
        with self.assertRaises(PlatformError) as denied:
            self.service().status('another-project', request['id'])
        self.assertEqual(denied.exception.code, 'FORBIDDEN')
        Path(self.store.get('runs', run)['workspace'], 'calculator.py').write_text('changed\n')
        with self.assertRaises(PlatformError) as stale:
            self.evaluate(request['id'])
        self.assertEqual(stale.exception.code, 'EVALUATION_STALE')

    def test_appeal_preserves_original_and_uses_new_context(self):
        run, _ = self.integrated()
        first = self.prepare(run)
        original = self.evaluate(first['id'], ReviewAdapter('fail', 0))
        appeal = self.prepare(run, 'appeal', parent_id=first['id'],
            appeal_reason='补充解释：加法需要同时支持负数。')
        new = self.evaluate(appeal['id'])
        self.assertEqual(new['verdict'], 'pass')
        self.assertEqual(new['parent_id'], first['id'])
        self.assertEqual(self.service().status(self.project, first['id'])['result'], original)
        self.assertEqual([x['id'] for x in self.service().history(self.project, run)], [first['id'], appeal['id']])

    def test_target_code_change_invalidates_an_integrated_evaluation(self):
        run, _ = self.integrated()
        request = self.prepare(run)
        result = self.evaluate(request['id'])
        self.assertEqual(result['verdict'], 'pass')
        (self.repo / 'calculator.py').write_text('def add(a, b): return a - b\n')
        self.assertFalse(self.service().status(self.project, request['id'])['valid'])

    def test_failed_real_test_cannot_be_overridden_by_model(self):
        class NoFix:
            def complete(self, messages, tools):
                return Turn({'role': 'assistant', 'content': '离线样例：故意不修复缺陷。'})
        run = self.harness.start(self.task(), 'fake', max_steps=2)
        with self.assertRaises(PlatformError) as failure:
            self.harness.execute(run, NoFix())
        self.assertEqual(failure.exception.code, 'VERIFICATION_FAILED')
        request = self.prepare(run)
        adapter = ReviewAdapter()
        result = self.evaluate(request['id'], adapter)
        self.assertEqual(result['verdict'], 'fail')
        self.assertEqual(adapter.calls, 0)
        self.assertEqual(next(x['verdict'] for x in result['hard_checks'] if x['id'] == 'tests'), 'fail')

    def test_evaluation_and_appeal_survive_complete_snapshot(self):
        from agent_platform.snapshots import SnapshotService
        from agent_platform.storage import Store
        from agent_platform.evaluation import EvaluationService
        run, _ = self.integrated()
        request = self.prepare(run)
        result = self.evaluate(request['id'])
        snapshot = self.root / 'snapshot'
        SnapshotService(self.store).create(snapshot)
        target = self.root / 'restored'
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            view = EvaluationService(restored).status(self.project, request['id'])
            self.assertEqual(view['result'], result)
            self.assertTrue(view['valid'])
        finally:
            restored.close()

    def test_interrupted_model_is_not_automatically_replayed(self):
        run, _ = self.integrated()
        request = self.prepare(run)
        def interrupted(bundle):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.service().execute(self.project, request['id'], interrupted)
        with self.assertRaises(PlatformError) as busy:
            self.evaluate(request['id'])
        self.assertEqual(busy.exception.code, 'EVALUATION_UNSETTLED')
        result = self.service().settle(self.project, request['id'],
            processes_stopped=True, reason='独立进程已经停止，结果未知。', request_id='settle')
        self.assertEqual(result['verdict'], 'inconclusive')
        self.assertEqual(self.evaluate(request['id']), result)

    def test_private_completion_requires_the_claim_token(self):
        from agent_platform.evaluation_model import review
        run, _ = self.integrated()
        request = self.prepare(run)
        claim = self.service().claim(self.project, request['id'])
        report = review(claim['bundle'], ReviewAdapter())
        with self.assertRaises(PlatformError) as denied:
            self.service().complete(self.project, request['id'], 'forged-token', report)
        self.assertEqual(denied.exception.code, 'FORBIDDEN')
        result = self.service().complete(self.project, request['id'], claim['token'], report)
        self.assertEqual(result['verdict'], 'pass')
        self.assertEqual(result, self.service().complete(self.project, request['id'], claim['token'], report))

    def test_frozen_evidence_is_read_in_bounded_project_scoped_pages(self):
        run, _ = self.candidate()
        request = self.prepare(run)
        page = self.service().evidence_page(self.project, request['id'], 'code', 0)
        self.assertLessEqual(len(page['content']), 2000)
        self.assertEqual(page['subject_hash'], request['subject_hash'])
        self.assertIn('calculator.py', page['content'])
        with self.assertRaises(PlatformError):
            self.service().evidence_page('foreign', request['id'], 'code', 0)
        with self.assertRaises(PlatformError):
            self.service().evidence_page(self.project, request['id'], '../state.sqlite', 0)

    def test_corrupt_original_invalidates_appeal_and_snapshot_verification(self):
        from agent_platform.snapshots import SnapshotService, inventory
        from agent_platform.contracts import digest
        import hashlib
        run, _ = self.integrated()
        first = self.prepare(run)
        self.evaluate(first['id'])
        appeal = self.prepare(run, 'appeal-corruption', parent_id=first['id'], appeal_reason='补充代码证据')
        self.evaluate(appeal['id'])
        snapshot = self.root / 'tampered-snapshot'
        SnapshotService(self.store).create(snapshot)
        database = sqlite3.connect(snapshot / 'state.sqlite')
        database.execute('DROP TRIGGER immutable_evaluation_records_update')
        database.execute("UPDATE evaluation_records SET result_hash='tampered' WHERE id=?", (first['id'],))
        database.commit(); database.close()
        # An attacker can recompute outer checksums; internal audit must still reject.
        metadata = json.loads((snapshot / 'manifest.json').read_text(encoding='utf-8'))
        metadata['inventory'] = inventory(snapshot)
        raw = canonical(metadata).encode('utf-8')
        (snapshot / 'manifest.json').write_bytes(raw)
        (snapshot / 'manifest.sha256').write_text(hashlib.sha256(raw).hexdigest())
        with self.assertRaises(PlatformError):
            SnapshotService.verify(snapshot)
        self.store.db.execute('DROP TRIGGER immutable_evaluation_records_update')
        self.store.db.execute("UPDATE evaluation_records SET result_hash='tampered' WHERE id=?", (first['id'],))
        with self.assertRaises(PlatformError):
            self.service().status(self.project, appeal['id'])


if __name__ == '__main__':
    unittest.main()
