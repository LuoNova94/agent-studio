// Runs in the actual Electron main process, with OS encryption and a real Python
// backend. Controlled fixture credentials only; no provider requests are made.
const { app, safeStorage } = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const { Backend } = require('../dist-main/backend.cjs')
const { CredentialVault } = require('../dist-main/vault.cjs')
const { DesktopModels } = require('../dist-main/model-settings.cjs')
const { configureProfile } = require('../dist-main/profile.cjs')
const root = path.resolve(__dirname, '../../..')

async function verify() {
  const reopen = process.argv.find(value => value.startsWith('--reopen='))?.slice('--reopen='.length)
  if (reopen) {
    configureProfile(reopen)
    await app.whenReady()
    const evidence = JSON.parse(await fs.readFile(path.join(reopen, 'verification.json'), 'utf8'))
    const vault = new CredentialVault(path.join(reopen, 'credentials'), safeStorage)
    const backend = new Backend(root, path.join(reopen, 'state'))
    try {
      assert.equal((await new DesktopModels(backend, vault).current(evidence.project_id)).credential_available, true)
      const config = await backend.call('models.get', { project_id: evidence.project_id, version: 1 })
      assert.equal(await vault.get(config.credential_ref), 'controlled-native-vault-test-key')
    } finally { await backend.close() }
    evidence.second_electron_process_reopened = true
    await fs.writeFile(path.join(reopen, 'verification.json'), JSON.stringify(evidence, null, 2))
    process.stdout.write(JSON.stringify({ ok: true, evidence: path.join(reopen, 'verification.json') }) + '\n')
    return
  }
  // Profile selection must be synchronous, before Electron initializes Local State.
  const acceptance = path.join(os.homedir(), 'AgentStudioAcceptance')
  require('node:fs').mkdirSync(acceptance, {recursive:true})
  const directory = require('node:fs').mkdtempSync(path.join(acceptance, 'native-vault-'))
  configureProfile(directory)
  await app.whenReady()
  const repo = path.join(directory, 'repo')
  const state = path.join(directory, 'state')
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => ['PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'LANG', 'LC_ALL'].includes(key.toUpperCase())))
  const python = process.platform === 'win32' ? 'py' : 'python3'
  const prefix = process.platform === 'win32' ? ['-3.11'] : []
  const fixture = spawnSync(python, [...prefix, '-B', '-c', 'from pathlib import Path; import sys; from agent_platform.cli import fixture; fixture(Path(sys.argv[1]))', repo], { cwd: root, env, encoding: 'utf8', windowsHide: true, timeout: 30_000 })
  assert.equal(fixture.status, 0, 'fixture creation failed')
  const vaultPath = path.join(directory, 'credentials')
  const vault = new CredentialVault(vaultPath, safeStorage)
  assert.equal(await vault.available(), true, 'OS encryption unavailable; not a passing verification')
  let backend = new Backend(root, state, [repo])
  let project
  let reference
  const secret = 'controlled-native-vault-test-key'
  try {
    project = (await backend.call('projects.register', { repo, name: 'Vault verification', request_id: 'register' })).project_id
    const models = new DesktopModels(backend, vault)
    assert.equal((await models.current(project)).configured, false)
    const saved = await models.save(project, 'deepseek-chat', secret, 0, 'save-once')
    assert.equal(saved.version, 1)
    assert.equal(saved.credential_available, true)
    assert.equal('credential_ref' in saved, false)
    assert.equal(JSON.stringify(saved).includes(secret), false)
    assert.deepEqual(await models.save(project, 'deepseek-chat', secret, 0, 'save-once'), saved)
    await assert.rejects(models.save(project, 'deepseek-chat', 'different-controlled-key', 0, 'save-once'), error => error.code === 'REQUEST_CONFLICT')
    const revised = await models.save(project, 'another-model', '', 1, 'save-next')
    assert.equal(revised.version, 2)
    const old = await backend.call('models.get', { project_id: project, version: 1 })
    reference = old.credential_ref
    assert.equal(old.model, 'deepseek-chat')
    assert.equal(await vault.get(reference), secret)
    assert.equal((await fs.readFile(path.join(vaultPath, reference + '.enc'))).includes(secret), false)
  } finally { await backend.close() }
  backend = new Backend(root, state)
  try {
    const models = new DesktopModels(backend, new CredentialVault(vaultPath, safeStorage))
    assert.equal((await models.current(project)).version, 2)
    assert.equal((await models.current(project)).credential_available, true)
    // Simulate state moved to a machine without its independent vault.
    const missingVault = new CredentialVault(path.join(directory, 'restored-credentials'), safeStorage)
    const restored = new DesktopModels(backend, missingVault)
    assert.equal((await restored.current(project)).credential_available, false)
    await restored.reconnect(project, 1, secret)
    assert.equal(await missingVault.get(reference), secret)
    assert.equal((await restored.current(project)).credential_available, true)
  } finally { await backend.close() }
  const dump = spawnSync(python, [...prefix, '-B', '-c', 'import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); print("\\n".join(db.iterdump()))', path.join(state, 'state.sqlite')], { cwd: root, env, encoding: 'utf8', windowsHide: true, timeout: 10_000 })
  assert.equal(dump.status, 0)
  assert.equal(dump.stdout.includes(secret), false)
  await fs.writeFile(path.join(directory, 'verification.json'), JSON.stringify({ platform: process.platform, electron: process.versions.electron, project_id: project, os_encryption: true, versions: 2, idempotent_save: true, backend_restart: true, missing_credentials_reconnected: true, no_plaintext_in_database_or_ciphertext: true }, null, 2))
  process.stdout.write(JSON.stringify({ ok: true, evidence: path.join(directory, 'verification.json') }) + '\n')
}
verify().then(() => app.quit(), () => { process.stderr.write('Native vault verification failed; no request data logged.\n'); app.exit(1) })
