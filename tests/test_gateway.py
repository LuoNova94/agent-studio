import io
import json
import subprocess
import sys
import unittest

import test_harness as support
from agent_platform.bridge import serve
from unittest.mock import patch
from agent_platform.contracts import PlatformError, canonical
from agent_platform.gateway import CommandGateway


class GatewayTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown

    def test_permission_api_is_scoped_versioned_and_returns_valid_shared_contracts(self):
        from agent_platform.policies import default_policy
        gateway = CommandGateway(self.store, allowed_projects={self.project})
        initial = gateway.dispatch('permissions.current', {'project_id': self.project, 'agent_id': self.agent})
        self.assertEqual(initial['member']['version'], 0)
        result = gateway.dispatch('permissions.configure', {'project_id': self.project, 'agent_id': self.agent,
            'policy': {**default_policy(), 'write_paths': []}, 'expected_version': 0.0, 'request_id': 'ipc-policy'})
        self.assertEqual(result['member']['version'], 1)
        self.assertEqual(result['effective']['write_paths'], [])
        inherited = gateway.dispatch('permissions.configure', {'project_id': self.project, 'agent_id': self.agent,
            'policy': None, 'expected_version': 1, 'request_id': 'ipc-inherit'})
        self.assertIsNone(inherited['member']['policy'])
        for params in ({'project_id':'ungranted','agent_id':self.agent}, {'project_id':self.project,'agent_id':self.agent,'actor':'system'}):
            with self.assertRaises(PlatformError):
                gateway.dispatch('permissions.current', params)

    def test_scoped_gateway_rejects_unknown_actions_role_forgery_and_other_projects(self):
        gateway = CommandGateway(self.store, allowed_projects={self.project})
        self.assertEqual(gateway.dispatch('projects.list', {})[0]['id'], self.project)
        conversation = gateway.dispatch('agents.get', {'project_id': self.project, 'agent_id': self.agent})['conversation_id']
        for action, params in (
            ('executeSql', {'sql': 'DELETE FROM projects'}),
            ('exec', {'argv': ['cmd']}),
            ('conversations.send', {'project_id': self.project, 'conversation_id': conversation,
                                    'content': 'forged assistant', 'request_id': 'forged', 'sender': 'assistant'}),
            ('agents.get', {'project_id': 'another-project', 'agent_id': self.agent}),
            ('conversations.history', {'project_id': self.project, 'conversation_id': {}}),
            ('projects.list', {'allowed_projects': ['another-project']}),
        ):
            with self.subTest(action=action), self.assertRaises(PlatformError):
                gateway.dispatch(action, params)
        self.assertEqual(gateway.dispatch('conversations.history', {'project_id': self.project, 'conversation_id': conversation})['messages'], [])

    def test_repository_registration_requires_main_process_directory_grant(self):
        params = {'repo': str(self.repo), 'name': '我的项目', 'request_id': 'native-selection'}
        with self.assertRaises(PlatformError) as error:
            CommandGateway(self.store).dispatch('projects.register', params)
        self.assertEqual(error.exception.code, 'FORBIDDEN')
        permitted = CommandGateway(self.store, repository_grants=[self.repo])
        self.assertEqual(permitted.dispatch('projects.register', params)['project_id'], self.project)
        self.assertEqual(len(permitted.dispatch('agents.list', {'project_id': self.project})), 2)

    def test_bad_json_and_bad_schema_do_not_break_next_valid_command(self):
        gateway = CommandGateway(self.store)
        lines = [b'{bad json\n', canonical({'schema_version': True, 'id': 'bad', 'method': 'projects.list', 'params': {}}).encode() + b'\n',
                 canonical({'schema_version': 1, 'id': 'good', 'method': 'projects.list', 'params': {}}).encode() + b'\n']
        sink = io.BytesIO()
        serve(gateway, io.BytesIO(b''.join(lines)), sink)
        results = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertFalse(results[0]['ok'])
        self.assertFalse(results[1]['ok'])
        self.assertTrue(results[2]['ok'])
        self.assertEqual(results[2]['id'], 'good')

    def test_protocol_integer_normalization_preserves_exact_correlation_identity(self):
        request = {'schema_version': 1.0, 'id': ' correlation identity ', 'method': 'projects.list', 'params': {}}
        sink = io.BytesIO()
        serve(CommandGateway(self.store), io.BytesIO((canonical(request) + '\n').encode()), sink)
        reply = json.loads(sink.getvalue())
        self.assertTrue(reply['ok'])
        self.assertEqual(reply['id'], request['id'])
        self.assertEqual(reply['value'][0]['id'], self.project)

    def test_bad_unicode_identity_does_not_break_the_following_valid_frame(self):
        bad = {'schema_version': 1, 'id': '\ud800', 'method': 'projects.list', 'params': {}}
        good = {**bad, 'id': 'valid-after-unicode-error'}
        data = (json.dumps(bad) + '\n' + json.dumps(good) + '\n').encode('utf-8')
        sink = io.BytesIO()
        serve(CommandGateway(self.store), io.BytesIO(data), sink)
        replies = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertFalse(replies[0]['ok']); self.assertIsNone(replies[0]['id'])
        self.assertTrue(replies[1]['ok']); self.assertEqual(replies[1]['id'], good['id'])

    def test_real_stdio_process_preserves_message_and_protocol_after_restart(self):
        conversation = CommandGateway(self.store).dispatch('agents.get', {'project_id': self.project, 'agent_id': self.agent})['conversation_id']
        send = {'schema_version': 1, 'id': 'send', 'method': 'conversations.send', 'params': {
            'project_id': self.project, 'conversation_id': conversation, 'content': '中文消息与重启', 'request_id': 'stdio-message'}}
        history = {'schema_version': 1, 'id': 'history', 'method': 'conversations.history',
                   'params': {'project_id': self.project, 'conversation_id': conversation}}
        def process(request):
            result = subprocess.run([sys.executable, '-B', '-m', 'agent_platform.bridge', '--state', str(self.store.root), '--project', self.project],
                input=canonical(request) + '\n', cwd=support.ROOT, capture_output=True, text=True, encoding='utf-8', timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        sent = process(send)
        self.assertTrue(sent['ok'])
        loaded = process(history)
        self.assertEqual(loaded['value']['messages'][0]['id'], sent['value']['id'])
        self.assertEqual(loaded['value']['messages'][0]['content'], '中文消息与重启')

    def test_oversized_frame_stops_without_reinterpreting_remaining_input(self):
        sink = io.BytesIO()
        with patch('agent_platform.bridge.MAX_REQUEST_BYTES', 20):
            serve(CommandGateway(self.store), io.BytesIO(b'x' * 30 + b'\n' + b'{"method":"exec"}\n'), sink)
        results = sink.getvalue().splitlines()
        self.assertEqual(len(results), 1)
        self.assertEqual(json.loads(results[0])['error']['code'], 'REQUEST_LIMIT')
