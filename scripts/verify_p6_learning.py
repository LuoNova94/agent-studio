"""Persist the offline experience lifecycle, real use and snapshot acceptance."""
import argparse
from contextlib import closing
import json
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agent_platform.cli import fixture
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError, Turn, canonical
from agent_platform.evaluation import EvaluationService
from agent_platform.evaluation_model import review
from agent_platform.integration import DeliveryService
from agent_platform.learning import LearningService
from agent_platform.models import ScriptedAdapter
from agent_platform.runtime import Harness
from agent_platform.snapshots import SnapshotService
from agent_platform.storage import Store
from verify_p5_evaluation import OfflineReview


class OfflineAdvice:
    def __init__(self, experience):
        self.experience = experience

    def complete(self,messages,tools):
        advice = json.loads(messages[1]['content'])['experience_advice']
        assert any(item['id'] == self.experience for item in advice)
        completed = [item for item in messages if item['role'] == 'tool']
        if not completed:
            name,args = 'file_read',{'path':'test_calculator.py'}
        elif len(completed) == 1:
            before = json.loads(completed[0]['content'])['content']
            addition = '\nclass LearnedBoundaryTest(unittest.TestCase):\n    def test_large_negative_add(self):\n        self.assertEqual(add(-10**12, 2), -10**12 + 2)\n'
            name,args = 'file_patch',{'path':'test_calculator.py','before':before,'after':before+addition}
        else:
            return Turn({'role':'assistant','content':'离线经验迁移样例：新增边界回归，保留原断言，等待独立复验。'})
        return Turn({'role':'assistant','content':None,'tool_calls':[{'id':'learning-'+str(len(completed)),
            'type':'function','function':{'name':name,'arguments':canonical(args)}}]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    root = parser.parse_args().output.resolve()
    root.mkdir(parents=True,exist_ok=False)
    checks = []
    report = {'provider_calls':0,'real_provider_quality_verified':False,'macos_verified':False,'checks':checks}
    def check(name,**data):
        checks.append({'check':name,**data})
        (root/'evidence.json').write_text(canonical(report),encoding='utf-8')
        print(name,flush=True)
    fixture(root/'repo')
    store = Store(root/'state')
    try:
        project = store.project(root/'repo','P6 经验学习离线验收')
        agent = store.create_agent(project,BACKEND_EXAMPLE,'member')
        harness,evaluations,learning = Harness(store),EvaluationService(store),LearningService(store)
        def task(goal,request,paths):
            return harness.create_task(project,agent,goal,[sys.executable,'-B','-m','unittest'],request,paths)
        def integrate(run,prefix):
            delivery = DeliveryService(store)
            delivery.commit(run,delivery.review_commit(run)['hash'],prefix+'-commit')
            preview = delivery.review_integration(run,'fixture-base')
            delivery.integrate(run,preview['hash'],prefix+'-integrate')
        def assess(run,prefix,**extra):
            request = evaluations.prepare(project,run,prefix,**extra)
            result = evaluations.execute(project,request['id'],lambda bundle:review(bundle,OfflineReview()))
            assert result['verdict'] == 'pass'
            return request['id']
        run = harness.start(task('repair add with independent tests','source-task',['calculator.py']),'fake')
        harness.execute(run,ScriptedAdapter());integrate(run,'source')
        source = assess(run,'source-evaluation')
        assert 'return a - b' in evaluations.bundle(project,source)['evidence']['diff']
        data = {'title':'加法边界回归经验','kind':'defect','pattern':'已核验的修复纠正了把加法写成减法的缺陷；负数与大整数边界也需回归。',
            'advice':'补充负数和大整数回归；保留已有断言，再运行独立测试。',
            'scope':{'direction':BACKEND_EXAMPLE['direction'].casefold(),'extensions':['.py'],
                'paths':['calculator.py','test_calculator.py'],'include_terms':['add'],
                'exclude_terms':['binary'],'version_markers':[]}}
        candidate = learning.propose(project,source,data,'candidate')
        assert learning.propose(project,source,data,'candidate') == candidate
        positive = task('add regression cases','positive',['test_calculator.py'])
        negative = task('add binary serialization','negative',['test_calculator.py'])
        assert learning.recommendations(project,positive) == []
        try:
            learning.activate(project,candidate['id'],'0'*64,1,'未经验证','premature')
            raise AssertionError('unvalidated advice activated')
        except PlatformError as error:
            assert error.code == 'APPROVAL_STALE'
        checked = learning.validate(project,candidate['id'],[positive],[negative],1,'validate')
        active = learning.activate(project,candidate['id'],checked['validation']['hash'],2,'核对来源、正例与反例后明确激活。','activate')
        check('trusted_source_candidate_examples_and_explicit_activation',experience_id=active['id'],evaluation_id=source)
        assert learning.recommendations(project,negative) == []
        assert 'excluded_term' in learning.match(project,active['id'],negative)['gaps']
        policy = harness.policies.current(project,agent)
        usage = harness.start(positive,'fake')
        messages = harness._messages(store.get('runs',usage))
        bound = json.loads(messages[1]['content'])['experience_advice']
        assert bound[0]['hash'] == active['hash']
        assert harness.policies.current(project,agent) == policy
        harness.execute(usage,OfflineAdvice(active['id']));integrate(usage,'usage')
        content = (root/'repo'/'test_calculator.py').read_text(encoding='utf-8')
        assert 'test_large_negative_add' in content and 'assertEqual(add(2, 3), 5)' in content
        use_evaluation = assess(usage,'usage-evaluation')
        feedback = learning.feedback(project,active['id'],usage,use_evaluation,'helpful','离线迁移任务真实新增边界测试，并通过独立评价。',3,'feedback')
        assert feedback['confidence'] == 'supported_by_feedback' and feedback['source_error'] is None
        assert learning.usage(project,active['id'])[0]['run_id'] == usage
        check('real_use_test_integration_and_bound_feedback',run_id=usage,evaluation_id=use_evaluation,policy_unchanged=True)
        SnapshotService(store).create(root/'active-snapshot')
        SnapshotService.verify(root/'active-snapshot')
        SnapshotService.restore(root/'active-snapshot',root/'active-restored')
        restored = Store(root/'active-restored')
        try:
            assert LearningService(restored).get(project,active['id']) == feedback
            assert Harness(restored)._messages(restored.get('runs',usage)) == harness._messages(store.get('runs',usage))
        finally:
            restored.close()
        check('snapshot_restores_exact_versions_feedback_and_run_advice')
        next_task = task('add more negative boundary regressions','next-positive',['test_calculator.py'])
        newer = {**data,'title':'补充测试的迁移经验'}
        next_candidate = learning.propose(project,use_evaluation,newer,'next-candidate')
        proof = learning.validate(project,next_candidate['id'],[next_task],[negative],1,'next-validate')
        next_active = learning.activate(project,next_candidate['id'],proof['validation']['hash'],2,'独立核对新任务与反例。','next-active')
        check('new_verified_evidence_can_supply_independently_validated_advice',active_id=next_active['id'])
        bound_run = harness.start(next_task,'fake')
        class NoChange:
            def complete(self,messages,tools):
                return Turn({'role':'assistant','content':'离线样例：已有边界用例通过，不增加改动。'})
        harness.execute(bound_run,NoChange())
        appeal = evaluations.prepare(project,usage,'source-appeal',parent_id=use_evaluation,appeal_reason='离线来源争议样例，要求复核。',required_checks=['tests','build'])
        assert learning.get(project,next_active['id'])['effective_status'] == 'degraded'
        assert next_active['id'] not in [item['id'] for item in learning.recommendations(project,next_task)]
        assert learning.get(project,active['id'])['confidence'] == 'applicability_validated'
        learning.reconcile(project,'degrade-source')
        try:
            harness._messages(store.get('runs',bound_run))
            raise AssertionError('withdrawn advice remained in execution input')
        except PlatformError as error:
            assert error.code == 'RUN_BINDING_CHANGED'
        result = evaluations.execute(project,appeal['id'],lambda bundle:review(bundle,OfflineReview()))
        assert result['verdict'] == 'inconclusive'  # required build was never run
        check('pending_appeal_degrades_source_and_stops_bound_advice',appeal_id=appeal['id'])
        pending = learning.propose(project,source,{**data,'title':'待审阅的边界建议'},'pending-candidate')
        ids = {'project_id':project,'agent_id':agent,'source_run':run,'usage_run':usage,'source_evaluation':source,
            'usage_evaluation':use_evaluation,'degraded_id':next_active['id'],'active_id':active['id'],
            'candidate_id':pending['id'],'positive_task':next_task,'negative_task':negative}
        (root/'ids.json').write_text(canonical(ids),encoding='utf-8')
        SnapshotService(store).create(root/'desktop-snapshot')
        SnapshotService.verify(root/'desktop-snapshot')
        check('desktop_fixture_preserves_candidate_active_and_degraded_history',**ids)
    finally:
        store.close()
    with closing(Store(root/'state')) as reopened:
        assert LearningService(reopened).get(project,active['id'])['effective_status'] == 'active'
        assert LearningService(reopened).get(project,next_active['id'])['effective_status'] == 'degraded'
    check('reopen_preserves_lifecycle_and_feedback')
    report['ok'] = True
    (root/'evidence.json').write_text(canonical(report),encoding='utf-8')
    print(canonical({'ok':True,'checks':len(checks),'evidence':str(root/'evidence.json')}))


if __name__ == '__main__':
    main()
