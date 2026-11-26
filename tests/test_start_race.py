import json
import os
from queue import Queue
import subprocess
import sys
import threading
import unittest

import test_harness as support
from agent_platform.contracts import PlatformError
from agent_platform.models import ScriptedAdapter


class StartRaceTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def test_live_start_reservation_blocks_other_process_and_original_request_retries_once(self):
        task = self.task()
        other_task = self.task('other-reservation')
        program = '''
from contextlib import closing
import json,sys
from pathlib import Path
import agent_platform.runtime as runtime
from agent_platform.storage import Store
original=runtime.create_worktree
def gated(*args):
 print(json.dumps({'stage':'reserved'}),flush=True)
 assert sys.stdin.buffer.read(1)==b'1'
 return original(*args)
runtime.create_worktree=gated
with closing(Store(Path(sys.argv[1]))) as store:
 run=runtime.Harness(store).start(sys.argv[2],'fake',request_id='start-once')
 print(json.dumps({'run_id':run}),flush=True)
'''
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'LANG', 'LC_ALL'}}
        env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        child = subprocess.Popen([sys.executable, '-B', '-c', program, str(self.store.root), task],
                                 cwd=support.ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
        ready = Queue(maxsize=1)
        reader = threading.Thread(target=lambda: ready.put(child.stdout.readline()), daemon=True)
        reader.start()
        try:
            self.assertEqual(json.loads(ready.get(timeout=15)), {'stage': 'reserved'})
            reader.join(timeout=1)
            self.assertIsNone(child.poll(), 'first writer must still be alive and hold the reservation')
            with self.assertRaises(PlatformError) as error:
                self.harness.start(other_task, 'fake', request_id='competing-task')
            self.assertEqual(error.exception.code, 'PROJECT_BUSY')
            rows = self.store.db.execute('SELECT id FROM runs WHERE task_id=?', (task,)).fetchall()
            self.assertEqual(len(rows), 1)
            run = rows[0]['id']
            for request in ('start-once', 'second-request'):
                with self.assertRaises(PlatformError) as error:
                    self.harness.start(task, 'fake', request_id=request)
                self.assertEqual(error.exception.code, 'PROJECT_BUSY')
            with self.assertRaises(PlatformError) as error:
                self.harness.execute(run, ScriptedAdapter())
            self.assertEqual(error.exception.code, 'RUN_BUSY')
            self.assertEqual(self.store.db.execute('SELECT count(*) FROM operations').fetchone()[0], 0)
            child.stdin.write(b'1'); child.stdin.flush()
            output, errors = child.communicate(timeout=30)
            self.assertEqual(child.returncode, 0, errors.decode('utf-8'))
            self.assertEqual(json.loads(output), {'run_id': run})
            with self.assertRaises(PlatformError) as error:
                self.harness.start(other_task, 'fake', request_id='after-reservation')
            self.assertEqual(error.exception.code, 'DISPATCH_CAPACITY')
            self.assertEqual(self.harness.start(task, 'fake', request_id='start-once'), run)
            self.harness.request_control(run, 'pause', 'pause-reservation')
            self.assertEqual(self.harness.start(task, 'fake', request_id='start-once'), run)
            with self.assertRaises(PlatformError):
                self.harness.start(task, 'fake', request_id='new-while-paused')
            with self.assertRaises(PlatformError) as error:
                self.harness.start(task, 'fake', max_steps=11, request_id='start-once')
            self.assertEqual(error.exception.code, 'REQUEST_CONFLICT')
            self.assertEqual(self.store.db.execute('SELECT count(*) FROM runs WHERE task_id=?', (task,)).fetchone()[0], 1)
            self.assertEqual(self.store.db.execute("SELECT count(*) FROM receipts WHERE request_id='start-once'").fetchone()[0], 1)
            self.assertEqual(self.store.db.execute("SELECT count(*) FROM events WHERE type='workspace.created'").fetchone()[0], 1)
        finally:
            if child.poll() is None:
                child.kill(); child.wait(timeout=10)
            for stream in (child.stdin, child.stdout, child.stderr):
                if not stream.closed:
                    stream.close()
            reader.join(timeout=1)
