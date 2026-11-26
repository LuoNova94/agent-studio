const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const { Backend } = require('../dist-main/backend.cjs')
const { ChatWorkers } = require('../dist-main/chat-workers.cjs')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')

test('model workers serialize, deduplicate, strip inherited secrets and actually stop on close', { timeout: 20000 }, async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-chat-workers-'))
  const root = path.resolve(__dirname, '../../..'), state = path.join(directory, 'state')
  const setup = `from pathlib import Path
import json,sys
from agent_platform.cli import fixture
from agent_platform.storage import Store
from agent_platform.application import ApplicationService
from agent_platform.contracts import BACKEND_EXAMPLE
from agent_platform.settings import ModelSettings
from agent_platform.chat import ChatService
root=Path(sys.argv[1]); repo=root/'repo'; fixture(repo)
s=Store(root/'state'); p=s.project(repo); a=s.create_agent(p,BACKEND_EXAMPLE,'specialist')
ModelSettings(s).configure(p,'controlled-model','a'*32,0,'model')
app=ApplicationService(s); turns=[]
for index,agent in enumerate(app.agents(p)):
    message=app.send(p,agent['conversation_id'],'controlled discussion','message-'+str(index))
    turns.append(ChatService(s).prepare(p,message['id'],'prepare-'+str(index))['id'])
print(json.dumps({'project':p,'turns':turns})); s.close()`
  const env = privateEnvironment()
  const prepared = spawnSync(pythonExecutable(env), ['-B', '-c', setup, directory], { cwd: root, env, windowsHide: true, encoding: 'utf8', timeout: 10000 })
  assert.equal(prepared.status, 0)
  const { project, turns } = JSON.parse(prepared.stdout)
  const fixtureRoot = path.join(directory, 'controlled-worker')
  await fs.mkdir(path.join(fixtureRoot, 'agent_platform'), { recursive: true })
  await fs.writeFile(path.join(fixtureRoot, 'agent_platform', '__init__.py'), '')
  // Lifecycle fixture, not a fake provider success: it waits for parent pipe EOF
  // and produces no reply. The real ChatService must retain a paused request.
  await fs.writeFile(path.join(fixtureRoot, 'agent_platform', 'chat_worker.py'), `import json,os,sys
frame=json.loads(sys.stdin.buffer.readline())
turn=sys.argv[sys.argv.index('--turn')+1]
with open('audit.jsonl','a') as audit:
    audit.write(json.dumps({'turn':turn,'private_key_received':frame.get('api_key')=='controlled-worker-key','inherited_secret':bool(os.environ.get('DEEPSEEK_API_KEY') or os.environ.get('STUDIO_TEST_SECRET'))})+'\\n')
sys.stdin.buffer.read(1)
`)
  const backend = new Backend(root, state)
  const workers = new ChatWorkers(fixtureRoot, state, backend, { get: async () => 'controlled-worker-key' })
  const previous = process.env.STUDIO_TEST_SECRET
  process.env.STUDIO_TEST_SECRET = 'controlled-inherited-secret'
  const audit = async () => {
    try { return (await fs.readFile(path.join(fixtureRoot, 'audit.jsonl'), 'utf8')).trim().split('\n').filter(Boolean).map(line => JSON.parse(line)) }
    catch (error) { if (error.code === 'ENOENT') return []; throw error }
  }
  const waitFor = async count => {
    const deadline = Date.now() + 5000
    while ((await audit()).length < count) { assert.ok(Date.now() < deadline, 'worker did not start'); await new Promise(resolve => setTimeout(resolve, 25)) }
    return audit()
  }
  try {
    await workers.enqueue(project, turns[0])
    await workers.enqueue(project, turns[0])
    await workers.enqueue(project, turns[1])
    const first = await waitFor(1)
    assert.equal(first.length, 1)
    const firstChild = workers.active
    workers.interrupt(turns[0])
    const both = await waitFor(2)
    assert.deepEqual(both.map(row => row.turn), turns)
    assert.ok(both.every(row => row.private_key_received && !row.inherited_secret))
    assert.ok(firstChild.exitCode !== null || firstChild.signalCode !== null)
    const secondChild = workers.active
    await workers.close()
    assert.ok(secondChild.exitCode !== null || secondChild.signalCode !== null)
    assert.equal((await audit()).length, 2)
    for (const turn of turns) assert.equal((await backend.call('chat.status', { project_id: project, turn_id: turn })).state, 'paused')
  } finally {
    await workers.close(); await backend.close()
    if (previous === undefined) delete process.env.STUDIO_TEST_SECRET; else process.env.STUDIO_TEST_SECRET = previous
  }
})
