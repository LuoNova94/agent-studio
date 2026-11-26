import json
import unittest

import test_harness as support
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError
from agent_platform.models import ScriptedAdapter


class OrchestrationTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task
    cli = support.HarnessTest.cli

    def test_cli_matching_capacity_and_dispatch(self):
        task = self.task()
        result = self.cli('task-requirements', '--project', self.project, '--task', task,
                          '--skills', '["python"]', '--version', '1', '--request-id', 'cli-requirements')
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = self.cli('dispatch-plan', '--project', self.project, '--task', task)
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertTrue(json.loads(plan.stdout)['capability_available'])
        dispatched = self.cli('dispatch', '--project', self.project, '--task', task, '--version', '2',
                              '--profile-version', '1', '--adapter', 'fake', '--request-id', 'cli-dispatch')
        self.assertEqual(dispatched.returncode, 0, dispatched.stderr)
        run = json.loads(dispatched.stdout)['run_id']
        self.assertTrue(self.harness.execution(run)['pending'])
        capacity = self.cli('dispatch-capacity', '--project', self.project)
        self.assertEqual(capacity.returncode, 0, capacity.stderr)
        self.assertEqual(json.loads(capacity.stdout)['active'], 1)

    def service(self):
        from agent_platform.orchestration import Orchestrator
        return Orchestrator(self.store)

    def test_matching_reports_direction_skill_permission_gaps_without_creating_agents(self):
        from agent_platform.policies import ToolPolicies, default_policy
        task = self.task()
        service = self.service()
        before = self.store.db.execute('SELECT count(*) FROM agents').fetchone()[0]
        service.requirements(self.project, task, {'direction': 'Python 后端', 'skills': ['python', 'testing']}, 1, 'requirements')
        plan = service.plan(self.project, task)
        matched = next(row for row in plan['members'] if row['agent_id'] == self.agent)
        self.assertTrue(matched['eligible'])
        self.assertTrue(plan['capability_available'])
        policy = default_policy()
        policy['write_paths'] = []
        ToolPolicies(self.store).configure(self.project, policy, 0, 'restrict', self.agent)
        blocked = service.plan(self.project, task)
        self.assertFalse(blocked['capability_available'])
        self.assertIn('POLICY_DENIED', next(row for row in blocked['members'] if row['agent_id'] == self.agent)['gaps'])
        architect = next(row for row in blocked['members'] if row['agent_id'] != self.agent)
        self.assertIn('DIRECTION_MISMATCH', architect['gaps'])
        self.assertIn('SKILLS_MISSING', architect['gaps'])
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM agents').fetchone()[0], before)

    def test_dispatch_is_versioned_queued_and_idempotent_after_restart(self):
        from agent_platform.storage import Store
        from agent_platform.orchestration import Orchestrator
        task = self.task()
        service = self.service()
        run = service.dispatch(self.project, task, 1, 1, 'dispatch-once', adapter='fake')
        self.assertTrue(self.harness.execution(run)['pending'])
        reopened = Store(self.store.root)
        try:
            self.assertEqual(Orchestrator(reopened).dispatch(self.project, task, 1, 1, 'dispatch-once', adapter='fake'), run)
        finally:
            reopened.close()
        with self.assertRaises(PlatformError):
            service.dispatch(self.project, task, 2, 1, 'dispatch-once', adapter='fake')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM runs').fetchone()[0], 1)

    def test_direct_start_obeys_default_capacity_and_pause_does_not_release_slot(self):
        first, second = self.task('first'), self.task('second')
        run = self.harness.start(first, 'fake')
        with self.assertRaises(PlatformError) as error:
            self.harness.start(second, 'fake')
        self.assertEqual(error.exception.code, 'DISPATCH_CAPACITY')
        self.harness.request_control(run, 'pause', 'pause')
        with self.assertRaises(PlatformError):
            self.harness.start(second, 'fake')
        self.harness.request_control(run, 'cancel', 'cancel')
        self.assertEqual(self.store.get('runs', self.harness.start(second, 'fake'))['state'], 'created')

    def test_stale_task_and_profile_dispatch_create_no_run(self):
        from agent_platform.application import ApplicationService
        task = self.task()
        service = self.service()
        with self.assertRaises(PlatformError) as error:
            service.dispatch(self.project, task, 2, 1, 'stale-task', adapter='fake')
        self.assertEqual(error.exception.code, 'VERSION_CONFLICT')
        ApplicationService(self.store).revise_agent(self.project, self.agent, {**BACKEND_EXAMPLE, 'name': 'revised'}, 1, 'revise')
        with self.assertRaises(PlatformError) as error:
            service.dispatch(self.project, task, 1, 1, 'stale-profile', adapter='fake')
        self.assertEqual(error.exception.code, 'VERSION_CONFLICT')
        self.assertFalse(self.store.db.execute('SELECT 1 FROM runs').fetchone())

    def test_requirements_are_enforced_by_direct_harness_and_assignment(self):
        from agent_platform.planning import TaskPlanning
        task = self.task()
        service = self.service()
        expected = {'direction': 'UI', 'skills': ['vue']}
        saved = service.requirements(self.project, task, expected, 1, 'ui-requirements')
        self.assertEqual(service.requirements(self.project, task, expected, 1, 'ui-requirements'), saved)
        with self.assertRaises(PlatformError) as error:
            self.harness.start(task, 'fake')
        self.assertEqual(error.exception.code, 'CAPABILITY_GAP')
        with self.assertRaises(PlatformError):
            TaskPlanning(self.store).assign(self.project, task, self.agent, 2, 'cannot-force')
        ui = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'direction': 'UI', 'skills': [{'id': 'vue', 'name': 'Vue'}]}, 'ui')
        TaskPlanning(self.store).assign(self.project, task, ui, 2, 'assign-ui')
        run = service.dispatch(self.project, task, 3, 1, 'dispatch-ui', adapter='fake')
        with self.assertRaises(PlatformError):
            service.requirements(self.project, task, expected, 3, 'change-live')
        self.assertEqual(self.store.get('runs', run)['profile_version'], 1)

    def test_limit_is_versioned_and_cannot_shrink_below_reservations(self):
        service = self.service()
        self.assertEqual(service.capacity(self.project)['max_active'], 1)
        result = service.configure_capacity(self.project, 2, 0, 'capacity-two')
        self.assertEqual(service.configure_capacity(self.project, 2, 0, 'capacity-two'), result)
        self.harness.start(self.task('one'), 'fake')
        self.harness.start(self.task('two'), 'fake')
        with self.assertRaises(PlatformError):
            service.configure_capacity(self.project, 1, 1, 'shrink')
        with self.assertRaises(PlatformError):
            service.configure_capacity(self.project, 3, 0, 'stale-limit')

    def test_dispatch_authorization_scope_drift_is_rejected_before_any_model(self):
        from agent_platform.contracts import canonical
        task = self.task()
        run = self.service().dispatch(self.project, task, 1, 1, 'scope', adapter='fake')
        self.store.db.execute('INSERT INTO task_requirements VALUES(?,?)', (task, canonical({'direction': None, 'skills': ['unapproved']})))
        class NoModel:
            def complete(self, messages, tools):
                raise AssertionError('dispatch authorization drift reached model')
        with self.assertRaises(PlatformError) as error:
            self.harness.execute(run, NoModel())
        self.assertEqual(error.exception.code, 'RUN_BINDING_CHANGED')

    def test_request_id_cannot_be_reused_for_a_different_command(self):
        task = self.task()
        service = self.service()
        service.requirements(self.project, task, {'direction': None, 'skills': []}, 1, 'same-request')
        with self.assertRaises(PlatformError) as error:
            service.dispatch(self.project, task, 2, 1, 'same-request', adapter='fake')
        self.assertEqual(error.exception.code, 'REQUEST_CONFLICT')

    def test_snapshot_restores_requirements_limit_and_queued_reservation(self):
        from agent_platform.snapshots import SnapshotService
        from agent_platform.storage import Store
        from agent_platform.orchestration import Orchestrator
        task = self.task()
        service = self.service()
        service.requirements(self.project, task, {'direction': None, 'skills': ['python']}, 1, 'requirements')
        service.configure_capacity(self.project, 2, 0, 'capacity')
        run = service.dispatch(self.project, task, 2, 1, 'restorable', adapter='fake')
        snapshot = self.root / 'orchestration-snapshot'
        SnapshotService(self.store).create(snapshot)
        SnapshotService.restore(snapshot, self.root / 'orchestration-restored')
        restored = Store(self.root / 'orchestration-restored')
        try:
            service = Orchestrator(restored)
            self.assertEqual(service.capacity(self.project)['max_active'], 2)
            self.assertEqual(service.capacity(self.project)['active'], 1)
            self.assertEqual(service.plan(self.project, task)['requirements']['skills'], ['python'])
            self.assertEqual(service.dispatch(self.project, task, 2, 1, 'restorable', adapter='fake'), run)
            from agent_platform.runtime import Harness
            self.assertEqual(Harness(restored).execute(run, ScriptedAdapter())['run_state'], 'completed')
        finally:
            restored.close()

    def test_external_termination_after_reservation_cannot_create_replacement_run(self):
        import os
        import subprocess
        import sys
        import threading
        from queue import Queue
        from agent_platform.storage import Store
        from agent_platform.orchestration import Orchestrator
        task = self.task()
        program = '''
import sys
from pathlib import Path
import agent_platform.runtime as runtime
from agent_platform.storage import Store
from agent_platform.orchestration import Orchestrator
def gated(*args):
 Path(args[1]).mkdir(parents=True)
 (Path(args[1])/'partial.txt').write_text('preserve preparation fixture')
 print('reserved',flush=True)
 sys.stdin.buffer.read(1)
runtime.create_worktree=gated
store=Store(Path(sys.argv[1]))
Orchestrator(store).dispatch(sys.argv[2],sys.argv[3],1,1,'kill-dispatch',adapter='fake')
'''
        env = {key: value for key, value in os.environ.items() if key.upper() in {'PATH','SYSTEMROOT','WINDIR','TEMP','TMP'}}
        env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        child = subprocess.Popen([sys.executable, '-B', '-c', program, str(self.store.root), self.project, task],
                                 cwd=support.ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        ready = Queue()
        reader = threading.Thread(target=lambda: ready.put(child.stdout.readline()), daemon=True)
        reader.start()
        try:
            self.assertEqual(ready.get(timeout=20).strip(), b'reserved')
            self.assertIsNone(child.poll())
            child.kill()
            child.communicate(timeout=15)
            reopened = Store(self.store.root)
            try:
                service = Orchestrator(reopened)
                with self.assertRaises(PlatformError) as error:
                    service.dispatch(self.project, task, 1, 1, 'kill-dispatch', adapter='fake')
                self.assertEqual(error.exception.code, 'CHECKPOINT_CORRUPT')
                self.assertEqual(reopened.db.execute('SELECT count(*) FROM runs').fetchone()[0], 1)
                self.assertEqual(service.capacity(self.project)['active'], 1)
                abandoned_run = reopened.db.execute('SELECT id FROM runs').fetchone()[0]
                with self.assertRaises(PlatformError):
                    service.abandon_preparation(self.project, abandoned_run, processes_stopped=False, reason='fixture stop', request_id='unsafe-abandon')
                response = service.abandon_preparation(self.project, abandoned_run, processes_stopped=True, reason='fixture child terminated', request_id='abandon')
                self.assertEqual(service.abandon_preparation(self.project, abandoned_run, processes_stopped=True, reason='fixture child terminated', request_id='abandon'), response)
                self.assertEqual(service.capacity(self.project)['active'], 0)
                self.assertEqual(reopened.get('runs', abandoned_run)['state'], 'cancelled')
                from pathlib import Path
                self.assertEqual((Path(reopened.get('runs', abandoned_run)['workspace']) / 'partial.txt').read_text(), 'preserve preparation fixture')
                from agent_platform.snapshots import SnapshotService
                snapshot = self.root / 'abandoned-snapshot'
                SnapshotService(reopened).create(snapshot)
                SnapshotService.restore(snapshot, self.root / 'abandoned-restored')
                restored = Store(self.root / 'abandoned-restored')
                try:
                    self.assertEqual(restored.get('runs', abandoned_run)['state'], 'cancelled')
                    self.assertEqual((Path(restored.get('runs', abandoned_run)['workspace']) / 'partial.txt').read_text(), 'preserve preparation fixture')
                    self.assertEqual(Orchestrator(restored).capacity(self.project)['active'], 0)
                finally:
                    restored.close()
            finally:
                reopened.close()
            self.assertEqual(self.store.get('runs', self.harness.start(self.task('other'), 'fake'))['state'], 'created')
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)
            reader.join(timeout=1)
            for stream in (child.stdin, child.stdout, child.stderr):
                stream.close()

    def test_preparation_abandonment_refuses_initialized_run_and_cross_project(self):
        task = self.task()
        run = self.harness.start(task, 'fake')
        for project in (self.project, 'wrong-project'):
            with self.assertRaises(PlatformError):
                self.service().abandon_preparation(project, run, processes_stopped=True, reason='cannot bypass', request_id=project)
        self.assertEqual(self.store.get('runs', run)['state'], 'created')

    def test_missing_abandoned_preparation_directory_stays_missing_after_snapshot(self):
        import os
        import subprocess
        import sys
        from pathlib import Path
        from agent_platform.snapshots import SnapshotService
        from agent_platform.storage import Store
        task = self.task()
        program = '''
import os,sys
from pathlib import Path
import agent_platform.runtime as runtime
from agent_platform.storage import Store
runtime.create_worktree=lambda *args: os._exit(86)
runtime.Harness(Store(Path(sys.argv[1]))).start(sys.argv[2],'fake')
'''
        env = {key: value for key, value in os.environ.items() if key.upper() in {'PATH','SYSTEMROOT','WINDIR','TEMP','TMP'}}
        child = subprocess.run([sys.executable, '-B', '-c', program, str(self.store.root), task], cwd=support.ROOT,
                               env=env, capture_output=True, timeout=20)
        self.assertEqual(child.returncode, 86, child.stderr)
        run = self.store.db.execute('SELECT id FROM runs').fetchone()[0]
        self.service().abandon_preparation(self.project, run, processes_stopped=True, reason='fixture child exited', request_id='missing-abandon')
        snapshot = self.root / 'missing-snapshot'
        SnapshotService(self.store).create(snapshot)
        SnapshotService.restore(snapshot, self.root / 'missing-restored')
        restored = Store(self.root / 'missing-restored')
        try:
            self.assertFalse(Path(restored.get('runs', run)['workspace']).exists())
            self.assertEqual(self.service().capacity(self.project)['active'], 0)
        finally:
            restored.close()
