// Explicit live acceptance, excluded from normal tests. Reads only the two
// authorized DeepSeek settings; credentials stay out of argv, env and evidence.
const { app, safeStorage } = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const { Backend } = require('../dist-main/backend.cjs')
const { CredentialVault } = require('../dist-main/vault.cjs')
const { DesktopModels } = require('../dist-main/model-settings.cjs')
const { ChatWorkers } = require('../dist-main/chat-workers.cjs')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')
const { configureProfile } = require('../dist-main/profile.cjs')
const root = path.resolve(__dirname, '../../..')
const delay = ms => new Promise(resolve => setTimeout(resolve, ms))

async function verify() {
  const directory = require('node:fs').mkdtempSync(path.join(os.tmpdir(), 'agent-studio-live-chat-'))
  configureProfile(directory)
  await app.whenReady()
  const source = await fs.readFile(path.join(root, '.env'), 'utf8')
  function setting(name) {
    const line = source.split(/\r?\n/).find(line => line.startsWith(name + '='))
    assert.ok(line, 'authorized provider configuration missing')
    return line.slice(name.length + 1).trim().replace(/^(['"])(.*)\1$/, '$2')
  }
  const key = setting('DEEPSEEK_API_KEY')
  const model = setting('DEEPSEEK_MODEL')
  const repo = path.join(directory, 'repo'), state = path.join(directory, 'state')
  const env = privateEnvironment(), python = pythonExecutable(env)
  const invoke = (program, args) => {
    const result = spawnSync(python, ['-B', '-c', program, ...args], { cwd: root, env, encoding: 'utf8', windowsHide: true, timeout: 30_000 })
    assert.equal(result.status, 0, 'local verification failed')
    return result.stdout
  }
  invoke('from pathlib import Path; import sys; from agent_platform.cli import fixture; fixture(Path(sys.argv[1]))', [repo])
  const vault = new CredentialVault(path.join(directory, 'credentials'), safeStorage)
  let backend = new Backend(root, state, [repo])
  let workers = new ChatWorkers(root, state, backend, vault)
  let project, turn, conversation, reply
  const started = Date.now()
  try {
    project = (await backend.call('projects.register', { repo, name: '真实桌面对话验收', request_id: 'register' })).project_id
    await new DesktopModels(backend, vault).save(project, model, key, 0, 'configure-live')
    const agents = await backend.call('agents.list', { project_id: project })
    conversation = agents[0].conversation_id
    const user = await backend.call('conversations.send', { project_id: project, conversation_id: conversation, content: '请用一句中文解释，为什么需求讨论不能算作代码修改已完成。不要调用工具。', request_id: 'live-user' })
    turn = await backend.call('chat.prepare', { project_id: project, message_id: user.id, request_id: 'live-prepare' })
    await workers.enqueue(project, turn.id)
    while (true) {
      turn = await backend.call('chat.status', { project_id: project, turn_id: turn.id })
      if (turn.state === 'completed') break
      if (turn.state === 'paused' || turn.state === 'cancelled') throw Object.assign(new Error('provider turn did not complete; no automatic retry'), { code: turn.last_event?.payload?.code ?? 'LIVE_TURN_PAUSED' })
      assert.ok(Date.now() - started < 50_000, 'live turn exceeded verification deadline')
      await delay(200)
    }
    const history = await backend.call('conversations.history', { project_id: project, conversation_id: conversation })
    assert.equal(history.messages.length, 2)
    reply = history.messages[1]
    assert.equal(reply.id, turn.reply_message_id)
    assert.equal(reply.sender, 'assistant')
    assert.ok(reply.content.length > 8)
    assert.equal(turn.attempts, 1)
    const repeated = await backend.call('chat.prepare', { project_id: project, message_id: user.id, request_id: 'live-prepare' })
    assert.equal(repeated.reply_message_id, reply.id)
    const child = workers.active
    await workers.close()
    if (child) assert.ok(child.exitCode !== null || child.signalCode !== null)
  } finally { await workers.close(); await backend.close() }
  backend = new Backend(root, state)
  try {
    const loaded = await backend.call('conversations.history', { project_id: project, conversation_id: conversation })
    assert.equal(loaded.messages[1].id, reply.id)
    assert.equal((await new DesktopModels(backend, vault).current(project)).credential_available, true)
  } finally { await backend.close() }
  const snapshot = path.join(directory, 'snapshot'), restored = path.join(directory, 'restored')
  const snapshotProgram = `from pathlib import Path
import json,sys
from agent_platform.storage import Store
from agent_platform.snapshots import SnapshotService
s=Store(Path(sys.argv[1]))
assert sys.stdin is not None
SnapshotService(s).create(Path(sys.argv[2]))
s.close()
SnapshotService.restore(Path(sys.argv[2]),Path(sys.argv[3]))
r=Store(Path(sys.argv[3]))
assert r.db.execute("SELECT reply_message_id FROM chat_turns WHERE id=?",(sys.argv[4],)).fetchone()[0]==sys.argv[5]
assert r.db.execute("SELECT json_extract(payload,'$.usage.completion_tokens') FROM chat_events WHERE turn_id=? AND type='chat.completed'",(sys.argv[4],)).fetchone()[0]>0
print('\\n'.join(r.db.iterdump()))
r.close()`
  const dump = invoke(snapshotProgram, [state, snapshot, restored, turn.id, reply.id])
  assert.equal(dump.includes(key), false)
  for (const file of await fs.readdir(path.join(directory, 'credentials'))) assert.equal((await fs.readFile(path.join(directory, 'credentials', file))).includes(key), false)
  const evidence = { platform: process.platform, electron: process.versions.electron, provider: 'deepseek', model,
    project_id: project, conversation_id: conversation, turn_id: turn.id, reply_message_id: reply.id,
    actual_provider_call: true, attempts: turn.attempts, state: turn.state, reply_characters: reply.content.length,
    elapsed_ms: Date.now() - started, restart_preserved: true, snapshot_restored: true, credential_outside_snapshot: true,
    no_plaintext_in_database_or_ciphertext: true, data_directory: directory, snapshot, restored }
  const report = path.join(directory, 'verification.json')
  await fs.writeFile(report, JSON.stringify(evidence, null, 2))
  await fs.copyFile(report, path.join(root, 'work', 'desktop-live-chat-20261110.json'))
  process.stdout.write(JSON.stringify({ ok: true, evidence: report }) + '\n')
}
verify().then(() => app.quit(), error => { process.stderr.write('Live chat verification failed (' + (error.code ?? error.name) + '); no request data logged.\n'); app.exit(1) })
