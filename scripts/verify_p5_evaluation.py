"""Persist the offline P5 rejection, repair, appeal and recovery acceptance."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_platform.cli import fixture
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError, Turn, canonical
from agent_platform.evaluation import EvaluationService
from agent_platform.evaluation_model import DIMENSIONS, review
from agent_platform.integration import DeliveryService
from agent_platform.models import ScriptedAdapter
from agent_platform.runtime import Harness
from agent_platform.snapshots import SnapshotService
from agent_platform.storage import Store


class OfflineReview:
    def __init__(self, verdict='pass'):
        self.verdict = verdict

    def complete(self, messages, tools):
        assert tools == []
        bundle = json.loads(messages[-1]['content'])
        return Turn({'role': 'assistant', 'content': canonical({'subject_hash': bundle['subject_hash'],
            'rubric_version': 'p5-v1', 'dimensions': [{'name': name, 'verdict': self.verdict,
                'score': 4 if self.verdict == 'pass' else 0,
                'reason': '离线验收意见：修复和独立测试证据可核对。', 'evidence': ['tests', 'diff'],
                'uncertainty': '确定性适配器，仅验证协议与门禁，不证明真实模型评价质量。'} for name in DIMENSIONS]})})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    root = parser.parse_args().output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    records = []
    def check(name, **data):
        records.append({'check': name, **data})
        (root / 'evidence.json').write_text(canonical({'provider_calls': 0, 'P5_complete': False,
            'checks': records}), encoding='utf-8')
        print(name, flush=True)
    fixture(root / 'repo')
    store = Store(root / 'state')
    try:
        project = store.project(root / 'repo', 'P5 独立评价离线验收')
        agent = store.create_agent(project, BACKEND_EXAMPLE, 'member')
        harness, service = Harness(store), EvaluationService(store)
        def task(request):
            return harness.create_task(project, agent, '修复加法并通过正负数测试',
                [sys.executable, '-B', '-m', 'unittest'], request, ['calculator.py'])
        def evaluate(request, verdict='pass'):
            return service.execute(project, request['id'], lambda bundle: review(bundle, OfflineReview(verdict)))
        class NoFix:
            def complete(self, messages, tools):
                return Turn({'role': 'assistant', 'content': '离线故意缺陷样例：保留错误加法。'})
        bad = harness.start(task('bad-task'), 'fake')
        try:
            harness.execute(bad, NoFix())
            raise AssertionError('defect was accepted')
        except PlatformError as error:
            assert error.code == 'VERIFICATION_FAILED'
        bad_request = service.prepare(project, bad, 'bad-review')
        adversarial_claim = service.claim(project, bad_request['id'])
        failure = service.complete(project, bad_request['id'], adversarial_claim['token'],
            review(adversarial_claim['bundle'], OfflineReview()))
        assert failure['verdict'] == 'fail' and all(item['score'] == 4 for item in failure['model']['dimensions'])
        check('real_failing_test_rejects_perfect_offline_model_scores', evaluation=failure['id'])
        harness.cancel(bad)
        run = harness.start(task('repair-task'), 'fake')
        harness.execute(run, ScriptedAdapter())
        delivery = DeliveryService(store)
        delivery.commit(run, delivery.review_commit(run)['hash'], 'commit')
        preview = delivery.review_integration(run, 'fixture-base')
        delivery.integrate(run, preview['hash'], 'integrate')
        good = service.prepare(project, run, 'good-review')
        original = evaluate(good, 'fail')
        appeal = service.prepare(project, run, 'appeal', parent_id=good['id'], appeal_reason='补充依据：独立复验覆盖正负数，Diff 保留原断言。')
        result = evaluate(appeal)
        assert original['verdict'] == 'fail' and result['verdict'] == 'pass'
        assert service.status(project, good['id'])['result'] == original
        check('repair_integrated_and_appeal_appended_without_overwriting_original', run=run, original=good['id'], appeal=appeal['id'])
        assert service.prepare(project, run, 'good-review') == good
        check('request_id_retry_returns_original_request_without_model_replay')
        missing = evaluate(service.prepare(project, run, 'missing-build', required_checks=['tests', 'build', 'static']))
        assert missing['verdict'] == 'inconclusive'
        check('unexecuted_build_and_static_checks_remain_inconclusive')
        pending = service.prepare(project, run, 'interrupted')
        def interrupt(bundle):
            raise KeyboardInterrupt()
        try:
            service.execute(project, pending['id'], interrupt)
        except KeyboardInterrupt:
            pass
        try:
            SnapshotService(store).create(root / 'must-not-create')
            raise AssertionError('unsettled model result was snapshotted')
        except PlatformError as error:
            assert error.code == 'SNAPSHOT_INVALID'
        service.settle(project, pending['id'], processes_stopped=True, reason='离线故障注入进程已停止', request_id='settle')
        check('interrupted_evaluation_blocks_snapshot_and_settles_without_replay')
        store.close()
        store = Store(root / 'state')
        service = EvaluationService(store)
        assert service.status(project, appeal['id'])['effective_verdict'] == 'pass'
        check('independent_store_reopen_retains_evaluation_and_appeal')
        snapshot = root / 'snapshot'
        SnapshotService(store).create(snapshot)
        SnapshotService.restore(snapshot, root / 'restored')
        restored = Store(root / 'restored')
        try:
            restored_service = EvaluationService(restored)
            assert restored_service.status(project, appeal['id'])['effective_verdict'] == 'pass'
            check('complete_snapshot_restores_original_evaluation_and_appeal')
            restored.db.execute('DROP TRIGGER immutable_evaluation_records_update')
            restored.db.execute("UPDATE evaluation_records SET result_hash='tampered' WHERE id=?", (appeal['id'],))
            try:
                restored_service.status(project, appeal['id'])
                raise AssertionError('tampered record was accepted')
            except PlatformError as error:
                assert error.code == 'EVALUATION_CORRUPT'
            check('deliberately_corrupted_restored_copy_rejected_by_immutable_audit')
        finally:
            restored.close()
        (root / 'repo' / 'calculator.py').write_text('def add(a,b): return a-b\n', encoding='utf-8')
        assert not service.status(project, appeal['id'])['valid']
        check('target_code_change_invalidates_old_evaluation_without_overwriting_it')
        # Keep the native-view state pristine by restoring from the verified snapshot.
        SnapshotService.restore(snapshot, root / 'desktop-state')
        check('offline_acceptance_complete', project=project, run=run, desktop_state=str(root / 'desktop-state'))
    finally:
        store.close()


if __name__ == '__main__':
    main()
