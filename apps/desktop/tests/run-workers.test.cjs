const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const { Backend } = require('../dist-main/backend.cjs')
const { RunWorkers } = require('../dist-main/run-workers.cjs')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')
const delay = ms => new Promise(resolve => setTimeout(resolve, ms))

test('actual task workers deduplicate dispatch, finish fixture, and stop owned tests before closing', { timeout: 30000 }, async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-run-workers-'))
  const root = path.resolve(__dirname, '../../..'), state = path.join(directory, 'state')
  const program = `from pathlib import Path
import json,sys
from agent_platform.cli import fixture
from agent_platform.storage import Store
from agent_platform.contracts import BACKEND_EXAMPLE
from agent_platform.runtime import Harness
from agent_platform.orchestration import Orchestrator
root=Path(sys.argv[1]); repo=root/'repo'; fixture(repo)
s=Store(root/'state'); p=s.project(repo); a=s.create_agent(p,BACKEND_EXAMPLE,'specialist'); h=Harness(s)
# This lifecycle fixture reserves both attempts before exercising workers in order.
Orchestrator(s).configure_capacity(p,2,0,'two-worker-fixtures')
t=h.create_task(p,a,'controlled offline task',[sys.executable,'-B','-m','unittest'],'task',['calculator.py'])
r=h.start(t,'fake'); h.queue_execution(r,'first-dispatch')
marker=root/'child-ready'; escaped=root/'escaped'
child=f"from pathlib import Path; import time; Path({str(marker)!r}).write_text('ready'); time.sleep(2); Path({str(escaped)!r}).write_text('bad')"
parent=f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{child!r}]); time.sleep(30)"
slow_task=h.create_task(p,a,'approved slow lifecycle fixture',[sys.executable,'-B','-c',parent],'slow-task',['calculator.py'])
slow=h.start(slow_task,'fake'); h.queue_execution(slow,'slow-dispatch')
print(json.dumps({'project':p,'run':r,'slow':slow,'marker':str(marker),'escaped':str(escaped)})); s.close()`
  const env = privateEnvironment()
  const fixture = spawnSync(pythonExecutable(env), ['-B', '-c', program, directory], { cwd: root, env, windowsHide: true, encoding: 'utf8', timeout: 10000 })
  assert.equal(fixture.status, 0, fixture.stderr)
  const value = JSON.parse(fixture.stdout)
  const backend = new Backend(root, state)
  let workers = new RunWorkers(root, state, backend, { get: async () => { throw new Error('offline fixture requested a credential') } })
  const status = id => backend.call('runtime.status', { project_id: value.project, run_id: id })
  async function until(predicate) { const deadline = Date.now() + 15000; while (!await predicate()) { assert.ok(Date.now() < deadline, 'task worker deadline exceeded'); await delay(50) } }
  try {
    await workers.enqueue(value.project, value.run)
    await workers.enqueue(value.project, value.run)
    await until(async () => (await status(value.run)).run_state === 'completed')
    await workers.close()
    const events = await backend.call('runtime.events', { project_id: value.project, run_id: value.run, limit: 100 })
    assert.equal(events.events.filter(row => row.type === 'run.execution.started').length, 1)
    assert.equal(events.events.filter(row => row.type === 'tool.requested' && row.data.name === 'file_patch').length, 1)
    assert.equal((await status(value.run)).task_state, 'verifying')
    workers = new RunWorkers(root, state, backend, { get: async () => '' })
    await workers.enqueue(value.project, value.run)
    assert.equal(workers.owns(value.run), false)
    await workers.enqueue(value.project, value.slow)
    await until(async () => { try { await fs.stat(value.marker); return true } catch { return false } })
    const child = workers.active
    await workers.close()
    assert.ok(child.exitCode !== null || child.signalCode !== null)
    assert.equal((await status(value.slow)).run_state, 'paused')
    assert.equal(workers.owns(value.slow), false)
    await delay(2100)
    await assert.rejects(fs.stat(value.escaped), error => error.code === 'ENOENT')
  } finally { await workers.close(); await backend.close() }
})

test('an advisory completed frame cannot complete a task without durable execution evidence', { timeout: 30000 }, async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-advisory-worker-'))
  const root = path.resolve(__dirname, '../../..'), state = path.join(directory, 'state')
  const program = `from pathlib import Path
import json,sys
from agent_platform.cli import fixture
from agent_platform.storage import Store
from agent_platform.contracts import BACKEND_EXAMPLE
from agent_platform.runtime import Harness
r=Path(sys.argv[1]); fixture(r/'repo'); s=Store(r/'state'); p=s.project(r/'repo'); a=s.create_agent(p,BACKEND_EXAMPLE,'specialist'); h=Harness(s)
t=h.create_task(p,a,'explicit advisory-only fixture',[sys.executable,'-B','-m','unittest'],'task',['calculator.py']); run=h.start(t,'fake'); h.queue_execution(run,'dispatch')
print(json.dumps({'project':p,'run':run})); s.close()`
  const env = privateEnvironment()
  const prepared = spawnSync(pythonExecutable(env), ['-B', '-c', program, directory], { cwd: root, env, windowsHide: true, encoding: 'utf8', timeout: 10000 })
  assert.equal(prepared.status, 0)
  const value = JSON.parse(prepared.stdout), fakeRoot = path.join(directory, 'advisory-only')
  await fs.mkdir(path.join(fakeRoot, 'agent_platform'), { recursive: true })
  await fs.writeFile(path.join(fakeRoot, 'agent_platform', '__init__.py'), '')
  await fs.writeFile(path.join(fakeRoot, 'agent_platform', 'run_worker.py'), `import json,sys
json.loads(sys.stdin.buffer.readline())
run=sys.argv[sys.argv.index('--run')+1]
print(json.dumps({'type':'finished','ok':True,'run_id':run,'state':'completed'}),flush=True)
`)
  const backend = new Backend(root, state)
  const workers = new RunWorkers(fakeRoot, state, backend, { get: async () => { throw new Error('fake advisory requested a credential') } })
  try {
    await workers.enqueue(value.project, value.run)
    const deadline = Date.now() + 10000
    while (workers.owns(value.run)) { assert.ok(Date.now() < deadline); await delay(25) }
    const status = await backend.call('runtime.status', { project_id: value.project, run_id: value.run })
    assert.equal(status.run_state, 'paused'); assert.equal(status.task_state, 'paused')
    const events = await backend.call('runtime.events', { project_id: value.project, run_id: value.run, limit: 100 })
    assert.equal(events.events.some(event => ['run.completed', 'verification.completed', 'tool.requested'].includes(event.type)), false)
  } finally { await workers.close(); await backend.close() }
})
