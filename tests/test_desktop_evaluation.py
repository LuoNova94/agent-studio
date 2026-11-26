import json
import unittest

from agent_platform.contracts import PlatformError, canonical
from agent_platform.gateway import CommandGateway
from agent_platform.settings import ModelSettings
from agent_platform.request_validation import validate_request
import test_evaluation as support


class DesktopEvaluationTest(unittest.TestCase):
    setUp = support.EvaluationTest.setUp
    tearDown = support.EvaluationTest.tearDown
    task = support.EvaluationTest.task
    candidate = support.EvaluationTest.candidate
    integrated = support.EvaluationTest.integrated

    def test_fixed_gateway_paths_bind_project_and_validate_the_report(self):
        from agent_platform.evaluation_model import review
        run, _ = self.integrated()
        ModelSettings(self.store).configure(self.project, 'offline-model-config', 'a' * 32, 0, 'config')
        gateway = CommandGateway(self.store, allowed_projects=[self.project])
        def call(method, **params):
            return gateway.dispatch('evaluation.' + method, {'project_id': self.project, **params})
        prepared = call('prepare', run_id=run, model_version=1, required_checks=['tests'],
            parent_id=None, appeal_reason=None, request_id='desktop-evaluation')
        claim = call('claim', key=prepared['id'])
        bundle = json.loads(claim['bundle_json'])
        self.assertNotIn('credential_ref', canonical(bundle))
        report = review(bundle, support.ReviewAdapter())
        result = call('complete', key=prepared['id'], token=claim['token'], report_json=canonical(report), error=None)
        self.assertEqual(result['verdict'], 'pass')
        self.assertEqual(call('status', key=prepared['id'])['effective_verdict'], 'pass')
        self.assertEqual(len(call('history', run_id=run, after=0)), 1)
        with self.assertRaises(PlatformError):
            CommandGateway(self.store, allowed_projects=[]).dispatch('evaluation.status',
                {'project_id': self.project, 'key': prepared['id']})
        with self.assertRaises(PlatformError):
            validate_request('ipc', 'evaluation:complete', {'token': claim['token']})
        with self.assertRaises(PlatformError):
            validate_request('ipc', 'evaluation:start', {'runId': run, 'modelVersion': 1,
                'checks': ['tests'], 'parentId': None, 'reason': None, 'requestId': 'x', 'report': report})


if __name__ == '__main__':
    unittest.main()
