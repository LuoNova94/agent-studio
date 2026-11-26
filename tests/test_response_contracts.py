import json
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_platform.contracts import PlatformError
from agent_platform.gateway import CommandGateway
from agent_platform.request_schema import DOCUMENT
from agent_platform.request_validation import matches, validate_message, validate_response


class ResponseContractTest(unittest.TestCase):
    def test_shared_response_event_and_worker_cases(self):
        cases = json.loads((Path(__file__).parent / 'fixtures/response-cases.json').read_text(encoding='utf-8'))
        for index, case in enumerate(cases):
            with self.subTest(index=index, kind=case['kind'], method=case['method']):
                try:
                    if case['kind'] == 'response':
                        validate_response(case['surface'], case['method'], case['value'], case.get('request'))
                    elif case['kind'] == 'message':
                        validate_message(case['method'], case['value'])
                    elif not matches(DOCUMENT['x-envelopes'][case['surface']][case['method']], case['value']):
                        raise PlatformError('PROTOCOL_ERROR', 'Invalid envelope')
                except PlatformError as error:
                    self.assertFalse(case['valid'])
                    self.assertEqual(error.code, 'PROTOCOL_ERROR')
                    self.assertNotIn('controlled-test-key', str(error))
                else:
                    self.assertTrue(case['valid'])

    def test_gateway_does_not_return_malformed_service_output(self):
        with patch.object(CommandGateway, '_dispatch', return_value=[{'key': 'controlled-test-key'}]):
            with self.assertRaises(PlatformError) as error:
                CommandGateway.__new__(CommandGateway).dispatch('projects.list', {})
        self.assertEqual(error.exception.code, 'PROTOCOL_ERROR')
        self.assertNotIn('controlled-test-key', str(error.exception))

    def test_nested_usage_and_unicode_are_bounded(self):
        def event(usage):
            return {'type': 'chat.completed', 'payload': {'reply_message_id': 'reply', 'usage': usage}}
        for usage in ({'tokens': float('nan')}, {'tokens': float('inf')}, {'tokens': True},
                      {'\ud800': 1}, {'x' * 1001: 1}, {str(i): 1 for i in range(1001)}):
            with self.assertRaises(PlatformError):
                validate_message('chat.event', event(usage))
        usage = {'tokens': 1}
        for _ in range(40):
            usage = {'details': usage}
        with self.assertRaises(PlatformError):
            validate_message('chat.event', event(usage))
