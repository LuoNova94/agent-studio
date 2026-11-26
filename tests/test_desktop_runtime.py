import unittest

import test_harness as support
from agent_platform.contracts import PlatformError
from agent_platform.gateway import CommandGateway
from agent_platform.models import ScriptedAdapter
from agent_platform.settings import ModelSettings


class DesktopRuntimeTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def test_start_pins_selected_version_and_duplicate_start_never_replays_execution(self):
        from agent_platform.desktop_runtime import DesktopRuntime
        service = DesktopRuntime(self.store)
        ModelSettings(self.store).configure(self.project, 'saved-model', 'a' * 32, 0, 'model')
        run = service.start(self.project, self.task(), 1, 'start')
        self.assertTrue(run['execution']['pending'])
        class Fail:
            model = 'ignored'
            def complete(adapter, messages, tools):
                raise PlatformError('PROVIDER_ERROR', 'controlled failure')
        with self.assertRaises(PlatformError):
            self.harness.execute(run['run_id'], Fail(), execution_id=run['execution']['request_id'])
        again = service.start(self.project, self.task(), 1, 'start')
        self.assertEqual(again['run_id'], run['run_id'])
        self.assertFalse(again['execution']['pending'])
        self.assertEqual(again['run_state'], 'paused')
        resumed = service.resume(self.project, run['run_id'], 'resume')
        self.assertTrue(resumed['execution']['pending'])
        with self.assertRaises(PlatformError):
            self.harness.execute(run['run_id'], Fail(), execution_id=run['execution']['request_id'])
        self.assertTrue(service.status(self.project, run['run_id'])['execution']['pending'])

    def test_scoped_task_creation_and_runtime_commands_reject_cross_project_and_raw_credentials(self):
        gateway = CommandGateway(self.store, allowed_projects={self.project})
        import sys
        task = gateway.dispatch('tasks.create', {'project_id': self.project, 'agent_id': self.agent,
            'goal': 'Fix add', 'write_paths': ['calculator.py'], 'test_argv': [sys.executable, '-B', '-m', 'unittest'], 'request_id': 'desktop-task'})
        self.assertIn('task_id', task)
        run = self.harness.start(task['task_id'], 'fake')
        for method, values in (
            ('runtime.control', {'project_id': 'other', 'run_id': run, 'action': 'cancel', 'request_id': 'cross'}),
            ('runtime.start', {'project_id': self.project, 'task_id': task['task_id'], 'model_version': 1, 'request_id': 'bad', 'api_key': 'secret'})):
            with self.assertRaises(PlatformError):
                gateway.dispatch(method, values)

    def test_event_pagination_excludes_internal_checkpoints_and_reports_verified_test_result(self):
        from agent_platform.desktop_runtime import DesktopRuntime
        run = self.harness.start(self.task(), 'fake')
        self.harness.execute(run, ScriptedAdapter())
        service = DesktopRuntime(self.store)
        after, events = 0, []
        while True:
            page = service.events(self.project, run, after, 2)
            events.extend(page['events']); after = page['next_after']
            if not page['has_more']:
                break
        self.assertFalse(any(event['type'] in {'run.state.saved', 'checkpoint.created'} for event in events))
        self.assertTrue(any(event['type'] == 'verification.completed' and event['data']['test']['exit_code'] == 0 for event in events))
        with self.assertRaises(PlatformError):
            service.events('other', run)
