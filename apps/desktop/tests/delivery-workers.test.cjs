const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const { DeliveryWorkers } = require('../dist-main/delivery-workers.cjs')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')
const root = path.resolve(__dirname, '../../..')
const delay = ms => new Promise(resolve => setTimeout(resolve, ms))

async function fixture() {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-delivery-'))
  const program = `from pathlib import Path
import json,sys
from agent_platform.cli import fixture
from agent_platform.storage import Store
from agent_platform.contracts import BACKEND_EXAMPLE
from agent_platform.runtime import Harness
from agent_platform.models import ScriptedAdapter
root=Path(sys.argv[1]); repo=root/'repo'; fixture(repo)
s=Store(root/'state'); p=s.project(repo); a=s.create_agent(p,BACKEND_EXAMPLE,'specialist'); h=Harness(s)
t=h.create_task(p,a,'明确标为 fake 的交付进程验收',[sys.executable,'-B','-m','unittest'],'task',['calculator.py'])
r=h.start(t,'fake'); h.execute(r,ScriptedAdapter()); print(json.dumps({'project':p,'run':r,'repo':str(repo)})); s.close()`
  const env = privateEnvironment()
  const created = spawnSync(pythonExecutable(env), ['-B', '-c', program, directory], { cwd: root, env, windowsHide: true, encoding: 'utf8', timeout: 30000 })
  assert.equal(created.status, 0)
  return { directory, ...JSON.parse(created.stdout) }
}

test('actual delivery workers preserve displayed approvals across restart and integrate the exact fixture', { timeout: 60000 }, async () => {
  const value = await fixture(), state = path.join(value.directory, 'state')
  let workers = new DeliveryWorkers(root, state)
  const command = (action, params = {}) => workers.execute(value.project, value.run, action, params)
  try {
    const review = await command('candidate.review')
    assert.deepEqual(review.changed_files, ['calculator.py'])
    assert.ok(review.diff.includes('return a + b'))
    assert.ok(review.scope.goal.includes('fake'))
    await workers.close(); workers = new DeliveryWorkers(root, state)
    const reopened = await command('overview')
    assert.equal(reopened.reviews.candidate.hash, review.hash)
    await command('candidate.commit', { review_hash: review.hash, request_id: 'commit' })
    await assert.rejects(workers.execute('wrong-project', value.run, 'overview', {}), error => error.code === 'FORBIDDEN')
    assert.ok((await fs.readFile(path.join(value.repo, 'calculator.py'), 'utf8')).includes('return a - b'))
    const combined = await command('integration.review', { target_branch: 'fixture-base' })
    assert.equal(combined.test.exit_code, 0)
    await command('integration.apply', { review_hash: combined.hash, request_id: 'integrate' })
    const completed = await command('overview')
    assert.equal(completed.task_state, 'completed')
    assert.ok(completed.deliveries.every(item => item.status === 'completed'))
    assert.ok((await fs.readFile(path.join(value.repo, 'calculator.py'), 'utf8')).includes('return a + b'))
  } finally { await workers.close() }
})

test('closing an actual delivery worker stops test descendants and preserves the candidate', { timeout: 60000 }, async () => {
  const value = await fixture(), state = path.join(value.directory, 'state')
  const workers = new DeliveryWorkers(root, state)
  const command = (action, params = {}) => workers.execute(value.project, value.run, action, params)
  try {
    const review = await command('candidate.review')
    await command('candidate.commit', { review_hash: review.hash, request_id: 'commit' })
    // The target adds a controlled slow test after candidate validation. It is
    // merged and run only in the independent integration-preview worktree.
    const marker = path.join(value.directory, 'child-ready'), escaped = path.join(value.directory, 'escaped')
    const env = privateEnvironment(), python = pythonExecutable(env)
    const program = `import subprocess,sys
from pathlib import Path
from agent_platform.workspace import git
repo=Path(sys.argv[1]); marker=sys.argv[2]; escaped=sys.argv[3]
child=f"from pathlib import Path; import time; Path({marker!r}).write_text('ready'); time.sleep(2); Path({escaped!r}).write_text('bad')"
test="import unittest,subprocess,sys,time\\nclass Slow(unittest.TestCase):\\n def test_slow(self):\\n  subprocess.Popen([sys.executable,'-B','-c',"+repr(child)+"]); time.sleep(30)\\n"
(repo/'test_slow.py').write_text(test.replace('\\\\n','\\n'))
git(repo,'add','test_slow.py'); git(repo,'-c','user.name=Fixture','-c','user.email=fixture@localhost','commit','-m','controlled slow preview')`
    const seeded = spawnSync(python, ['-B', '-c', program, value.repo, marker, escaped], { cwd: root, env, windowsHide: true, encoding: 'utf8', timeout: 10000 })
    assert.equal(seeded.status, 0, seeded.stderr)
    const pending = command('integration.review', { target_branch: 'fixture-base' })
    const settled = pending.then(value => ({ value }), error => ({ error }))
    const deadline = Date.now() + 15000
    while (true) {
      try { await fs.stat(marker); break } catch {}
      assert.ok(Date.now() < deadline, 'preview test did not start')
      await delay(50)
    }
    const child = workers.active.child
    await assert.rejects(command('overview'), error => error.code === 'DELIVERY_BUSY')
    await workers.close()
    const outcome = await settled
    assert.ok(outcome.error)
    assert.ok(child.exitCode !== null || child.signalCode !== null)
    await delay(2100)
    await assert.rejects(fs.stat(escaped), error => error.code === 'ENOENT')
    const reopened = new DeliveryWorkers(root, state)
    try {
      const saved = await reopened.execute(value.project, value.run, 'overview', {})
      assert.equal(saved.task_state, 'verifying')
      assert.equal(saved.deliveries.length, 1)
      assert.equal(saved.deliveries[0].status, 'completed')
    } finally { await reopened.close() }
  } finally { await workers.close() }
})
