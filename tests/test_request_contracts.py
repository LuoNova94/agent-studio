import json
import unittest
from pathlib import Path

from agent_platform.contracts import PlatformError
from agent_platform.request_validation import validate_request


CASES = Path(__file__).parent / 'fixtures/request-cases.json'


class RequestContractTest(unittest.TestCase):
    def test_explicit_request_boundaries(self):
        for case in json.loads(CASES.read_text(encoding='utf-8')):
            with self.subTest(surface=case['surface'], method=case['method'], value=case['value']):
                if case['valid']:
                    validate_request(case['surface'], case['method'], case['value'])
                else:
                    with self.assertRaises(PlatformError):
                        validate_request(case['surface'], case['method'], case['value'])

    def test_unicode_counts_codepoints_and_rejects_surrogates(self):
        validate_request('ipc', 'projects:open', {'id': '😀' * 200})
        for value in ['😀' * 201, '\ud800', '\udfff']:
            with self.assertRaises(PlatformError):
                validate_request('ipc', 'projects:open', {'id': value})

    def test_nonfinite_and_enormous_numbers_fail_without_crashing(self):
        for value in [float('nan'), float('inf'), -float('inf'), 10 ** 1000, True, 0.5]:
            with self.subTest(value=str(value)), self.assertRaises(PlatformError):
                validate_request('ipc', 'runtime:events', {'id': 'run', 'after': value})

    def test_json_integral_numbers_normalize_before_entering_domain_services(self):
        result = validate_request('gateway', 'runtime.start', {'project_id': 'project', 'task_id': 'task',
            'model_version': 1.0, 'request_id': 'start', 'budget': {'max_steps': 12.0}})
        self.assertIs(type(result['model_version']), int)
        self.assertIs(type(result['budget']['max_steps']), int)
