import unittest

import test_harness as support
from agent_platform.contracts import PlatformError
from agent_platform.desktop_runtime import DesktopRuntime


class TaskDecisionTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def test_cancel_attempt_preserves_goal_and_new_attempt_requires_explicit_decision(self):
        task = self.task()
        run = self.harness.start(task, 'fake')
        stopped = self.harness.request_control(run, 'cancel', 'stop-attempt')
        self.assertEqual(stopped['run_state'], 'cancelled')
        self.assertEqual(stopped['task_state'], 'paused')
        with self.assertRaises(PlatformError):
            self.harness.start(task, 'fake')
        version = self.store.get('tasks', task)['version']
        service = DesktopRuntime(self.store)
        first = service.task_decision(self.project, task, 'retry', version, 'retry-goal')
        self.assertEqual(service.task_decision(self.project, task, 'retry', version, 'retry-goal'), first)
        next_run = self.harness.start(task, 'fake')
        self.assertNotEqual(next_run, run)
        self.assertEqual(self.store.get('runs', run)['state'], 'cancelled')

    def test_business_cancel_is_explicit_versioned_and_refuses_unfinished_writer(self):
        task = self.task()
        run = self.harness.start(task, 'fake')
        service = DesktopRuntime(self.store)
        with self.assertRaises(PlatformError):
            service.task_decision(self.project, task, 'cancel', 1, 'unsafe-cancel')
        self.harness.request_control(run, 'cancel', 'stop-first')
        row = self.store.get('tasks', task)
        with self.assertRaises(PlatformError):
            service.task_decision(self.project, task, 'cancel', 1, 'stale-cancel')
        service.task_decision(self.project, task, 'cancel', row['version'], 'cancel-goal')
        self.assertEqual(self.store.get('tasks', task)['state'], 'cancelled')
        with self.assertRaises(PlatformError):
            service.task_decision(self.project, task, 'retry', row['version'] + 1, 'revive-goal')

    def test_old_run_model_binding_is_explicit_and_cannot_be_replaced(self):
        from agent_platform.settings import ModelSettings
        run = self.harness.start(self.task(), 'deepseek')
        model = ModelSettings(self.store)
        model.configure(self.project, 'old-model', 'a' * 32, 0, 'model')
        service = DesktopRuntime(self.store)
        with self.assertRaises(PlatformError):
            service.resume(self.project, run, 'no-implicit-binding')
        bound = service.bind_model(self.project, run, 1, 'explicit-binding')
        self.assertEqual(bound['model_version'], 1)
        model.configure(self.project, 'new-model', 'b' * 32, 1, 'new-model')
        with self.assertRaises(PlatformError):
            service.bind_model(self.project, run, 2, 'replace-binding')
        self.assertEqual(self.harness.model_config(run)['model'], 'old-model')
