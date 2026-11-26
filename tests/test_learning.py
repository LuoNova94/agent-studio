import json
import sqlite3
import sys
import unittest

import test_evaluation as support
from agent_platform.contracts import PlatformError, Turn, canonical
from agent_platform.evaluation import EvaluationService
from agent_platform.evaluation_model import review
from agent_platform.runtime import Harness
from agent_platform.storage import Store


class AdviceAdapter:
    """Offline transfer example: advice causes an actual new regression test."""
    def __init__(self, experience_id):
        self.experience_id = experience_id

    def complete(self, messages, tools):
        advice = json.loads(messages[1]['content'])['experience_advice']
        assert any(item['id'] == self.experience_id for item in advice)
        completed = [item for item in messages if item['role'] == 'tool']
        if not completed:
            name, args = 'file_read', {'path':'test_calculator.py'}
        elif len(completed) == 1:
            content = json.loads(completed[0]['content'])['content']
            appended = '\nclass ExperienceBoundaryTest(unittest.TestCase):\n    def test_large_negative_add(self):\n        self.assertEqual(add(-10**12, 2), -10**12 + 2)\n'
            name, args = 'file_patch', {'path':'test_calculator.py','before':content,'after':content+appended}
        else:
            return Turn({'role':'assistant','content':'离线迁移样例：已按绑定经验补边界回归，仍须独立复验。'})
        return Turn({'role':'assistant','content':None,'tool_calls':[{'id':'experience-'+str(len(completed)),
            'type':'function','function':{'name':name,'arguments':canonical(args)}}]})


class LearningTest(unittest.TestCase):
    setUp = support.EvaluationTest.setUp
    tearDown = support.EvaluationTest.tearDown
    task = support.EvaluationTest.task
    candidate = support.EvaluationTest.candidate
    integrated = support.EvaluationTest.integrated

    def source(self):
        run, _ = self.integrated()
        service = EvaluationService(self.store)
        request = service.prepare(self.project, run, 'source-evaluation')
        result = service.execute(self.project, request['id'], lambda bundle: review(bundle, support.ReviewAdapter()))
        self.assertEqual(result['verdict'], 'pass')
        return request['id']

    def service(self):
        from agent_platform.learning import LearningService
        return LearningService(self.store)

    def data(self):
        profile = json.loads(self.store.db.execute('SELECT data FROM profiles WHERE agent_id=?', (self.agent,)).fetchone()[0])
        return {'title': '加法边界验证', 'kind': 'success', 'pattern': '明确测试边界能避免同类遗漏',
            'advice': '新增负数与大整数回归测试，并保留已有断言。',
            'scope': {'direction': profile['direction'].casefold(), 'extensions': ['.py'],
                'paths': ['calculator.py', 'test_calculator.py'], 'include_terms': ['add'],
                'exclude_terms': ['binary'], 'version_markers': []}}

    def examples(self):
        argv = [sys.executable, '-B', '-m', 'unittest']
        positive = self.harness.create_task(self.project, self.agent, 'add regression cases', argv, 'positive-task', ['test_calculator.py'])
        negative = self.harness.create_task(self.project, self.agent, 'add binary serialization example', argv, 'negative-task', ['test_calculator.py'])
        return positive, negative

    def activated(self):
        candidate = self.service().propose(self.project, self.source(), self.data(), 'experience')
        positive, negative = self.examples()
        validated = self.service().validate(self.project, candidate['id'], [positive], [negative], candidate['version'], 'validate')
        active = self.service().activate(self.project, candidate['id'], validated['validation']['hash'],
            validated['version'], '已核对来源及正反例，明确激活此建议。', 'activate')
        return active, positive, negative

    def used(self):
        from agent_platform.integration import DeliveryService
        active, positive, negative = self.activated()
        run = self.harness.start(positive, 'fake')
        self.harness.execute(run, AdviceAdapter(active['id']))
        delivery = DeliveryService(self.store)
        delivery.commit(run, delivery.review_commit(run)['hash'], 'usage-commit')
        preview = delivery.review_integration(run, 'fixture-base')
        delivery.integrate(run, preview['hash'], 'usage-integrate')
        evaluations = EvaluationService(self.store)
        assessment = evaluations.prepare(self.project, run, 'usage-evaluation')
        evaluations.execute(self.project, assessment['id'], lambda bundle: review(bundle, support.ReviewAdapter()))
        return active, run, assessment['id'], positive, negative

    def test_candidate_requires_positive_and_counterexample_validation_before_activation(self):
        service = self.service()
        source = self.source()
        candidate = service.propose(self.project, source, self.data(), 'experience')
        self.assertEqual(candidate, service.propose(self.project, source, self.data(), 'experience'))
        positive, negative = self.examples()
        self.assertEqual(service.recommendations(self.project, positive), [])
        with self.assertRaises(PlatformError):
            service.activate(self.project, candidate['id'], '0' * 64, candidate['version'], '尚未验证', 'premature')
        checked = service.validate(self.project, candidate['id'], [positive], [negative], candidate['version'], 'validate')
        active = service.activate(self.project, candidate['id'], checked['validation']['hash'], checked['version'], '已审阅正反例', 'activate')
        self.assertEqual(active['effective_status'], 'active')
        self.assertEqual(service.recommendations(self.project, positive)[0]['id'], active['id'])
        self.assertEqual(service.recommendations(self.project, negative), [])
        self.assertIn('excluded_term', service.match(self.project, active['id'], negative)['gaps'])

    def test_validation_rejects_fake_examples_and_foreign_scope(self):
        candidate = self.service().propose(self.project, self.source(), self.data(), 'experience')
        positive, negative = self.examples()
        for yes, no in (([positive], []), ([positive], [positive]), ([negative], [positive])):
            with self.subTest(yes=yes, no=no), self.assertRaises(PlatformError):
                self.service().validate(self.project, candidate['id'], yes, no, candidate['version'], 'bad-' + str(yes) + str(no))
        with self.assertRaises(PlatformError) as foreign:
            self.service().get('another-project', candidate['id'])
        self.assertEqual(foreign.exception.code, 'FORBIDDEN')

    def test_unresolved_source_appeal_degrades_active_advice(self):
        active, positive, _ = self.activated()
        source = active['source_evaluation_id']
        source_request, _ = EvaluationService(self.store)._load(self.project, source)
        EvaluationService(self.store).prepare(self.project, source_request['run_id'], 'source-appeal',
            parent_id=source, appeal_reason='补充反例，需要独立复核。', required_checks=['tests','build'])
        self.assertEqual(self.service().get(self.project, active['id'])['effective_status'], 'degraded')
        self.assertEqual(self.service().recommendations(self.project, positive), [])
        self.service().reconcile(self.project, 'reconcile')
        self.assertEqual(self.service().get(self.project, active['id'])['status'], 'degraded')

    def test_changed_evidence_appeal_still_disputes_its_explicit_parent(self):
        active, positive, _ = self.activated()
        source = active['source_evaluation_id']
        request, _ = EvaluationService(self.store)._load(self.project, source)
        self.store.event(request['run_id'], 'source.new-evidence', {'reason':'新增需要复核的证据'})
        appeal = EvaluationService(self.store).prepare(self.project, request['run_id'], 'changed-appeal',
            parent_id=source, appeal_reason='新增证据需要复核。')
        self.assertNotEqual(appeal['subject_hash'], request['subject_hash'])
        self.assertEqual(self.service().recommendations(self.project, positive), [])

    def test_conflicting_peer_cannot_revive_old_advice_through_an_unresolved_child(self):
        active,positive,_ = self.activated()
        evaluations = EvaluationService(self.store)
        request,_ = evaluations._load(self.project,active['source_evaluation_id'])
        conflict = evaluations.prepare(self.project,request['run_id'],'conflicting-peer')
        evaluations.execute(self.project,conflict['id'],lambda bundle:review(bundle,support.ReviewAdapter('fail',0)))
        self.assertEqual(self.service().recommendations(self.project,positive),[])
        self.store.event(request['run_id'],'source.new-evidence',{'reason':'另一分支补证'})
        evaluations.prepare(self.project,request['run_id'],'conflict-child',parent_id=conflict['id'],appeal_reason='补证后复核冲突。')
        self.assertEqual(self.service().recommendations(self.project,positive),[])

    def test_sibling_activation_is_stale_and_grandchild_retires_active_ancestor(self):
        active, positive, negative = self.activated()
        service = self.service()
        first = service.propose(self.project, active['source_evaluation_id'], self.data(), 'first', active['id'])
        sibling = service.propose(self.project, active['source_evaluation_id'], self.data(), 'sibling', active['id'])
        checked = service.validate(self.project, first['id'], [positive], [negative], 1, 'first-check')
        other = service.validate(self.project, sibling['id'], [positive], [negative], 1, 'sibling-check')
        service.activate(self.project, first['id'], checked['validation']['hash'], 2, '核对第一分支', 'first-active')
        with self.assertRaises(PlatformError) as stale:
            service.activate(self.project, sibling['id'], other['validation']['hash'], 2, '过期分支', 'stale-active')
        self.assertEqual(stale.exception.code, 'APPROVAL_STALE')
        pending = service.propose(self.project, active['source_evaluation_id'], self.data(), 'pending', first['id'])
        child = service.propose(self.project, active['source_evaluation_id'], self.data(), 'child', pending['id'])
        proof = service.validate(self.project, child['id'], [positive], [negative], 1, 'child-check')
        service.activate(self.project, child['id'], proof['validation']['hash'], 2, '核对后续修订', 'child-active')
        self.assertEqual([item['id'] for item in service.recommendations(self.project, positive)], [child['id']])
        branch = service.propose(self.project,active['source_evaluation_id'],self.data(),'branch',child['id'])
        descendant = service.propose(self.project,active['source_evaluation_id'],self.data(),'descendant',branch['id'])
        winner = service.propose(self.project,active['source_evaluation_id'],self.data(),'winner',child['id'])
        proof = service.validate(self.project,winner['id'],[positive],[negative],1,'winner-check')
        service.activate(self.project,winner['id'],proof['validation']['hash'],2,'明确选择另一修订','winner-active')
        with self.assertRaises(PlatformError) as stale_branch:
            service.validate(self.project,descendant['id'],[positive],[negative],1,'stale-descendant')
        self.assertEqual(stale_branch.exception.code,'APPROVAL_STALE')

    def test_learning_records_are_append_only_including_replace(self):
        active, _, _ = self.activated()
        for table in ('experiences', 'experience_events'):
            for statement in (f'DELETE FROM {table}', f'INSERT OR REPLACE INTO {table} SELECT * FROM {table}'):
                with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                    self.store.db.execute(statement)
        self.assertEqual(self.service().get(self.project, active['id'])['data'], self.data())

    def test_bound_advice_survives_reopen_and_never_changes_permission(self):
        active, positive, _ = self.activated()
        policy = self.harness.policies.current(self.project, self.agent)
        run_id = self.harness.start(positive, 'fake')
        run = self.store.get('runs', run_id)
        messages = self.harness._messages(run)
        advice = json.loads(messages[1]['content'])['experience_advice']
        self.assertEqual(advice[0]['id'], active['id'])
        self.assertEqual(advice[0]['advice'], active['data']['advice'])
        self.assertEqual(self.harness.policies.current(self.project, self.agent), policy)
        state = self.store.root
        self.store.close(); self.store = Store(state); self.harness = Harness(self.store)
        self.assertEqual(self.harness._messages(self.store.get('runs', run_id)), messages)
        self.service().deactivate(self.project, active['id'], active['version'], '撤下此建议供重新核对', 'retire')
        with self.assertRaises(PlatformError):
            self.harness._messages(self.store.get('runs', run_id))

    def test_artifact_packed_unicode_advice_still_has_usage_records(self):
        source = self.source()
        positive, negative = self.examples()
        data = self.data(); data['title'] = '😀'*100; data['advice'] = '😀'*2000
        records = []
        for index in range(2):
            candidate = self.service().propose(self.project,source,data,'unicode-'+str(index))
            checked = self.service().validate(self.project,candidate['id'],[positive],[negative],1,'unicode-check-'+str(index))
            records.append(self.service().activate(self.project,candidate['id'],checked['validation']['hash'],2,'核对长文本建议','unicode-active-'+str(index)))
        run = self.harness.start(positive,'fake')
        payload = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='experience.bound'",(run,)).fetchone()[0]
        self.assertNotIn('selected',json.loads(payload))
        self.assertEqual(len(self.service().run_context(self.store.get('runs',run))),2)
        for row in records:
            self.assertEqual(self.service().usage(self.project,row['id'])[0]['run_id'],run)

    def test_superseding_candidate_does_not_silently_replace_active_advice(self):
        active, positive, negative = self.activated()
        updated = self.data(); updated['advice'] += '另外检查零值。'
        candidate = self.service().propose(self.project, active['source_evaluation_id'], updated, 'revise', supersedes_id=active['id'])
        self.assertEqual(candidate['revision'], 2)
        self.assertEqual(self.service().recommendations(self.project, positive)[0]['id'], active['id'])
        checked = self.service().validate(self.project, candidate['id'], [positive], [negative], candidate['version'], 'revalidate')
        self.service().activate(self.project, candidate['id'], checked['validation']['hash'], checked['version'], '审阅新版建议', 'reactivate')
        self.assertEqual(self.service().get(self.project, active['id'])['status'], 'superseded')
        self.assertEqual(self.service().recommendations(self.project, positive)[0]['id'], candidate['id'])

    def test_deleted_tail_event_is_detected_by_independent_source_audit(self):
        active, _, _ = self.activated()
        self.store.db.execute('DROP TRIGGER immutable_experience_events_delete')
        self.store.db.execute('DELETE FROM experience_events WHERE experience_id=? AND sequence=?', (active['id'], active['version']))
        with self.assertRaises(PlatformError) as corrupt:
            self.service().get(self.project, active['id'])
        self.assertEqual(corrupt.exception.code, 'LEARNING_CORRUPT')

    def test_snapshot_rejects_tampered_learning_journal(self):
        import hashlib
        from agent_platform.snapshots import SnapshotService, inventory
        active, _, _ = self.activated()
        snapshot = self.root / 'learning-snapshot'
        SnapshotService(self.store).create(snapshot)
        db = sqlite3.connect(snapshot / 'state.sqlite')
        db.execute('DROP TRIGGER immutable_experience_events_delete')
        db.execute('DELETE FROM experience_events WHERE experience_id=? AND sequence=?', (active['id'],active['version']))
        db.commit();db.close()
        metadata = json.loads((snapshot / 'manifest.json').read_text(encoding='utf-8'))
        metadata['inventory'] = inventory(snapshot)
        raw = canonical(metadata).encode()
        (snapshot / 'manifest.json').write_bytes(raw)
        (snapshot / 'manifest.sha256').write_text(hashlib.sha256(raw).hexdigest())
        with self.assertRaises(PlatformError):
            SnapshotService.verify(snapshot)

    def test_feedback_requires_actual_use_and_can_degrade_the_advice(self):
        active, run, evaluation, positive, _ = self.used()
        source_request, _ = EvaluationService(self.store)._load(self.project, active['source_evaluation_id'])
        with self.assertRaises(PlatformError) as denied:
            self.service().feedback(self.project, active['id'], source_request['run_id'], active['source_evaluation_id'],
                'helpful','来源运行并未使用此建议。',active['version'],'false-feedback')
        self.assertEqual(denied.exception.code,'FORBIDDEN')
        result = self.service().feedback(self.project,active['id'],run,evaluation,'harmful',
            '离线负反馈样例：建议在本次条件下有误导，明确要求降级。',active['version'],'harmful')
        self.assertEqual(result['status'],'degraded')
        self.assertEqual(result['confidence'],'disputed')
        self.assertEqual(self.service().recommendations(self.project,positive),[])
        self.assertEqual(len(result['feedback']),1)

    def test_helpful_feedback_is_idempotent_and_keeps_historical_source(self):
        active, run, evaluation, _, _ = self.used()
        args = (self.project,active['id'],run,evaluation,'helpful','新增边界测试与独立评价已核对。',active['version'],'helpful')
        result = self.service().feedback(*args)
        self.assertEqual(self.service().feedback(*args),result)
        self.assertEqual(result['confidence'],'supported_by_feedback')
        self.assertIsNone(result['source_error'])
        self.assertEqual(self.service().usage(self.project,active['id'])[0]['run_id'],run)
        with self.assertRaises(PlatformError) as duplicate:
            self.service().feedback(self.project,active['id'],run,evaluation,'helpful','重复反馈',result['version'],'duplicate')
        self.assertEqual(duplicate.exception.code,'FEEDBACK_EXISTS')
        EvaluationService(self.store).prepare(self.project,run,'feedback-appeal',parent_id=evaluation,
            appeal_reason='使用结果存在争议，复核反馈依据。',required_checks=['tests','build'])
        disputed = self.service().get(self.project,active['id'])
        self.assertEqual(disputed['confidence'],'applicability_validated')
        self.assertEqual(disputed['feedback'][0]['source_error'],'LEARNING_SOURCE_SUPERSEDED')

    def test_harmful_feedback_cannot_reopen_a_superseded_version(self):
        active,run,evaluation,positive,negative = self.used()
        service = self.service()
        candidate = service.propose(self.project,active['source_evaluation_id'],self.data(),'replacement',active['id'])
        checked = service.validate(self.project,candidate['id'],[positive],[negative],1,'replacement-check')
        service.activate(self.project,candidate['id'],checked['validation']['hash'],2,'核对新版本','replacement-active')
        old = service.get(self.project,active['id'])
        result = service.feedback(self.project,old['id'],run,evaluation,'harmful','保留旧版不良反馈。',old['version'],'old-feedback')
        self.assertEqual(result['status'],'superseded')
        self.assertEqual([item['id'] for item in service.recommendations(self.project,positive)],[candidate['id']])

    def test_fixed_gateway_and_snapshot_restore_preserve_exact_advice(self):
        from agent_platform.gateway import CommandGateway
        from agent_platform.snapshots import SnapshotService
        active, positive, negative = self.activated()
        gateway = CommandGateway(self.store,allowed_projects=[self.project])
        def call(method, **params):
            return gateway.dispatch('learning.'+method,{'project_id':self.project,**params})
        self.assertEqual(call('list',after=0)[0]['id'],active['id'])
        self.assertEqual(call('get',experience_id=active['id'])['validation']['positive'][0]['task_id'],positive)
        self.assertTrue(call('sources',after=0)[0]['source']['offline'])
        self.assertFalse(call('match',experience_id=active['id'],task_id=negative)['applies'])
        self.assertEqual(call('usage',experience_id=active['id'],after=0),[])
        with self.assertRaises(PlatformError):
            gateway.dispatch('learning.list',{'project_id':'foreign','after':0})
        snapshot = self.root / 'learning-good-snapshot'
        SnapshotService(self.store).create(snapshot)
        restored = self.root / 'learning-good-restored'
        SnapshotService.restore(snapshot,restored)
        other = Store(restored)
        try:
            from agent_platform.learning import LearningService
            self.assertEqual(LearningService(other).get(self.project,active['id']),self.service().get(self.project,active['id']))
            harness = Harness(other)
            run = harness.start(positive,'fake')
            messages = harness._messages(other.get('runs',run))
            self.assertEqual(json.loads(messages[1]['content'])['experience_advice'][0]['hash'],active['hash'])
        finally:
            other.close()

    def test_version_marker_change_invalidates_an_activation_preview(self):
        import hashlib
        from agent_platform.workspace import git
        source = self.source()
        data = self.data()
        data['scope']['version_markers'] = [{'path':'calculator.py','sha256':hashlib.sha256((self.repo/'calculator.py').read_bytes()).hexdigest()}]
        candidate = self.service().propose(self.project,source,data,'marked')
        positive, negative = self.examples()
        checked = self.service().validate(self.project,candidate['id'],[positive],[negative],1,'marked-check')
        (self.repo/'calculator.py').write_text('def add(a,b):\n    return a + b  # new version\n')
        git(self.repo,'add','calculator.py')
        git(self.repo,'-c','user.name=Fixture','-c','user.email=fixture@localhost','commit','-m','advance version marker')
        with self.assertRaises(PlatformError) as stale:
            self.service().activate(self.project,candidate['id'],checked['validation']['hash'],2,'过期验证','stale-marker')
        self.assertEqual(stale.exception.code,'APPROVAL_STALE')
        self.assertIn('version_mismatch',self.service().match(self.project,candidate['id'],positive)['gaps'])


if __name__ == '__main__':
    unittest.main()
