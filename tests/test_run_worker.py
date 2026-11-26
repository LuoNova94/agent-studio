import json
import os
import subprocess
import sys
import time
import unittest

import test_harness as support
from agent_platform.settings import ModelSettings


class RunWorkerTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def spawn(self, run, program=None):
        queued = self.harness.queue_execution(run, 'execute-' + run)
        args = ['-c', program] if program else ['-m', 'agent_platform.run_worker']
        env = {key: value for key, value in os.environ.items() if key.upper() in {'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','LANG','LC_ALL'}}
        child = subprocess.Popen([sys.executable, '-B', *args, '--state', str(self.store.root), '--run', run,
            '--execution-id', queued['execution']['request_id']], cwd=support.ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        child.stdin.write(b'{"api_key":"controlled-worker-key"}\n'); child.stdin.flush()
        self.addCleanup(self.close_child, child)
        return child

    def close_child(self, child):
        if child.poll() is None:
            child.stdin.close()
            try:
                child.wait(timeout=7)
            except subprocess.TimeoutExpired:
                child.kill(); child.wait(timeout=5)
        for stream in (child.stdin, child.stdout, child.stderr):
            if not stream.closed:
                stream.close()

    def wait_for(self, predicate, child):
        deadline = time.monotonic() + 12
        while not predicate():
            self.assertIsNone(child.poll(), 'worker exited unexpectedly')
            self.assertLess(time.monotonic(), deadline, 'worker progress deadline exceeded')
            time.sleep(.02)

    def test_real_worker_completes_explicit_offline_fixture_without_replaying_dispatch(self):
        run = self.harness.start(self.task(), 'fake')
        child = self.spawn(run)
        child.wait(timeout=20)
        self.assertEqual(child.returncode, 0, child.stderr.read().decode())
        self.assertEqual(self.harness.status(run)['run_state'], 'completed')
        self.assertFalse(self.harness.execution(run)['pending'])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM events WHERE run_id=? AND type='run.execution.started'", (run,)).fetchone()[0], 1)
        self.assertNotIn('controlled-worker-key', '\n'.join(self.store.db.iterdump()))

    def test_pause_waits_for_test_tree_to_stop_and_preserves_interrupted_result(self):
        marker = self.root / 'test-ready'
        descendant = self.root / 'child-ready'
        escaped = self.root / 'escaped'
        child_code = f"from pathlib import Path; import time; Path({str(descendant)!r}).write_text('ready'); time.sleep(1.5); Path({str(escaped)!r}).write_text('bad')"
        program = (f"from pathlib import Path; import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{child_code!r}]); "
                   f"Path({str(marker)!r}).write_text('ready'); time.sleep(30)")
        task = self.harness.create_task(self.project, self.agent, 'approved lifecycle fixture', [sys.executable, '-B', '-c', program], 'slow-task', ['calculator.py'])
        run = self.harness.start(task, 'fake')
        child = self.spawn(run)
        self.wait_for(descendant.exists, child)
        before = self.harness.status(run)
        requested = self.harness.request_control(run, 'pause', 'pause-test')
        self.assertTrue(requested['control']['pending'])
        child.wait(timeout=8)
        self.assertEqual(child.returncode, 0)
        result = self.harness.status(run)
        self.assertEqual(result['run_state'], 'paused')
        self.assertGreaterEqual(result['elapsed'], before['elapsed'])
        operation = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND name='test_run'", (run,)).fetchone()
        self.assertEqual(operation['status'], 'failed')
        self.assertTrue(json.loads(operation['result'])['interrupted'])
        self.assertTrue(json.loads(operation['result'])['processes_stopped'])
        time.sleep(1.6)
        self.assertFalse(escaped.exists())
        self.assertFalse(self.harness.control(run)['pending'])

    def test_parent_loss_during_blocked_provider_preserves_elapsed_budget(self):
        ModelSettings(self.store).configure(self.project, 'controlled-model', 'a' * 32, 0, 'model')
        run = self.harness.start(self.task(), 'deepseek', model_config=ModelSettings(self.store).snapshot(self.project))
        program = '''import time
from agent_platform import run_worker
class Adapter:
    def __init__(self,model,**kwargs): self.model=model
    def complete(self,messages,tools): time.sleep(120)
run_worker.DeepSeekAdapter=Adapter
raise SystemExit(run_worker.main())
'''
        child = self.spawn(run, program)
        self.wait_for(lambda: self.store.get('runs', run)['elapsed'] >= .5, child)
        child.stdin.close()
        child.wait(timeout=8)
        self.assertEqual(child.returncode, 87)
        elapsed = self.store.get('runs', run)['elapsed']
        self.assertGreaterEqual(elapsed, 2)
        stopped = self.harness.settle(run)
        self.assertEqual(stopped['run_state'], 'paused')
        self.assertGreaterEqual(stopped['elapsed'], elapsed)
        self.assertEqual(stopped['steps'], 0)

    def test_unknown_test_after_owner_exit_blocks_cancel_until_explicit_resolution(self):
        run = self.harness.start(self.task(), 'fake')
        program = '''from agent_platform import run_worker
original=run_worker.Harness.execute
def crash(self,run_id,adapter,**kwargs):
    return original(self,run_id,adapter,fault='after_test',**kwargs)
run_worker.Harness.execute=crash
raise SystemExit(run_worker.main())
'''
        child = self.spawn(run, program)
        child.wait(timeout=15)
        self.assertEqual(child.returncode, 86)
        stopped = self.harness.request_control(run, 'cancel', 'cancel-unknown')
        self.assertEqual(stopped['run_state'], 'paused')
        self.assertEqual(stopped['task_state'], 'blocked')
        self.assertTrue(stopped['control']['pending'])
        inspection = self.harness.inspect_recovery(run)
        operation = inspection['operations'][0]['operation_id']
        self.harness.resolve_test(run, operation, inspection['workspace_hash'], processes_stopped=True,
            reason='专用测试进程树已停止，原结果不作为通过证据', request_id='resolve-owner-loss')
        self.assertEqual(self.harness.settle(run)['run_state'], 'cancelled')
