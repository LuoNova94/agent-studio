import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

from agent_platform.contracts import PlatformError, Turn, canonical, digest


class EvaluationModelTest(unittest.TestCase):
    def bundle(self):
        from agent_platform.evaluation_model import RUBRIC
        evidence = {'tests': {'result': {'exit_code': 1}}, 'diff': 'untrusted code'}
        return {'subject_hash': digest(evidence), 'rubric': RUBRIC, 'evidence': evidence, 'appeal': None}

    def report(self, bundle):
        from agent_platform.evaluation_model import DIMENSIONS
        return {'subject_hash': bundle['subject_hash'], 'rubric_version': 'p5-v1', 'dimensions': [
            {'name': name, 'verdict': 'pass', 'score': 4, 'reason': 'offline fixture',
             'evidence': ['tests'], 'uncertainty': 'fixture only'} for name in DIMENSIONS]}

    def test_hard_failure_wins_over_perfect_model_scores(self):
        from agent_platform.evaluation_model import verdict
        self.assertEqual(verdict([{'verdict': 'fail'}], self.report(self.bundle())), 'fail')
        self.assertEqual(verdict([{'verdict': 'pass'}], None), 'inconclusive')

    def test_invalid_model_output_never_passes(self):
        from agent_platform.evaluation_model import validate_report
        bundle = self.bundle()
        cases = []
        for key, value in [('score', True), ('score', 5), ('evidence', ['not-an-evidence']), ('verdict', 'approved')]:
            item = self.report(bundle)
            item['dimensions'][0][key] = value
            cases.append(item)
        item = self.report(bundle)
        item['subject_hash'] = 'f' * 64
        cases.append(item)
        item = self.report(bundle)
        item['dimensions'][1] = copy.deepcopy(item['dimensions'][0])
        cases.append(item)
        for item in cases:
            with self.subTest(item=item), self.assertRaises(PlatformError):
                validate_report(item, bundle)

    def test_review_explicitly_names_reference_keys_and_rejects_event_ids(self):
        from agent_platform.evaluation_model import review, validate_report
        bundle = self.bundle()
        expected = self.report(bundle)
        owner = self
        class Reader:
            def complete(self, messages, tools):
                owner.assertEqual(tools, [])
                owner.assertIn(canonical(sorted(bundle['evidence'])), messages[0]['content'])
                owner.assertIn('审计事件ID', messages[0]['content'])
                owner.assertIn('evidence(证据键列表)、uncertainty(非空)', messages[0]['content'])
                return Turn({'role':'assistant','content':canonical(expected)})
        self.assertEqual(review(bundle, Reader()), expected)
        invalid = copy.deepcopy(expected)
        invalid['dimensions'][0]['evidence'] = ['a' * 32]
        with self.assertRaises(PlatformError):
            validate_report(invalid, bundle)
        with self.assertRaises(PlatformError):
            validate_report({**expected,'uncertainty':'not a top-level field'}, bundle)

    def test_real_worker_process_handles_model_response_without_state_access(self):
        # Inject HTTP at the transport boundary in an actual Python worker process.
        bundle = self.bundle()
        report = self.report(bundle)
        script = """
import io,json,sys
from agent_platform.evaluation_worker import main
from agent_platform.models import DeepSeekAdapter
class Response:
 def __init__(self, content): self.content=content
 def __enter__(self): return iter(self.content)
 def __exit__(self,*args): pass
def factory(model,key):
 report=json.loads(sys.argv[1])
 lines=[('data: '+json.dumps({'choices':[{'delta':{'content':json.dumps(report)},'finish_reason':'stop'}]})+'\\n').encode(),b'data: [DONE]\\n']
 return DeepSeekAdapter(model=model,api_key=key,transport=lambda request,timeout:Response(lines))
raise SystemExit(main(factory))
"""
        frame = {'model': 'offline-transport-fixture', 'bundle': bundle, 'api_key': 'fixture-not-a-secret'}
        output = subprocess.run([sys.executable, '-B', '-c', script, canonical(report)], input=canonical(frame) + '\n',
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, encoding='utf-8', timeout=15)
        self.assertEqual(output.returncode, 0, output.stderr)
        value = json.loads(output.stdout)
        self.assertEqual(value['report'], report)
        self.assertNotIn('fixture-not-a-secret', output.stdout + output.stderr)
        self.assertNotIn('storage', value)


if __name__ == '__main__':
    unittest.main()
