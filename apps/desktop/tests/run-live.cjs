// Explicit, billable acceptance of the actual desktop task worker. Normal tests
// use labelled fixtures; this driver reads only the authorized provider settings.
const { app, safeStorage } = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const { Backend } = require('../dist-main/backend.cjs')
const { CredentialVault } = require('../dist-main/vault.cjs')
const { DesktopModels } = require('../dist-main/model-settings.cjs')
const { RunWorkers } = require('../dist-main/run-workers.cjs')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')
const { configureProfile } = require('../dist-main/profile.cjs')
const root = path.resolve(__dirname, '../../..')
const delay = ms => new Promise(resolve => setTimeout(resolve, ms))

async function verify() {
  const resumeDirectory = process.argv.find(value => value.startsWith('--resume='))?.slice('--resume='.length)
  const label = process.argv.find(value => value.startsWith('--label='))?.slice('--label='.length) ?? '20261111'
  assert.match(label, /^\d{8}$/)
  const base = path.join(app.getPath('appData'), 'AgentStudioAcceptance')
  require('node:fs').mkdirSync(base, { recursive: true })
  const directory = resumeDirectory ?? require('node:fs').mkdtempSync(path.join(base, 'desktop-run-' + label + '-'))
  configureProfile(directory)
  await app.whenReady()
  const source = await fs.readFile(path.join(root, '.env'), 'utf8')
  function setting(name) { const line = source.split(/\r?\n/).find(line => line.startsWith(name + '=')); assert.ok(line, 'provider configuration missing'); return line.slice(name.length + 1).trim().replace(/^(['"])(.*)\1$/, '$2') }
  const key = setting('DEEPSEEK_API_KEY'), model = setting('DEEPSEEK_MODEL')
  const repo = path.join(directory, 'repo'), state = path.join(directory, 'state')
  const env = privateEnvironment(), python = pythonExecutable(env)
  function invoke(program, args) {
    const result = spawnSync(python, ['-B', '-c', program, ...args], { cwd: root, env, encoding: 'utf8', windowsHide: true, timeout: 30000 })
    assert.equal(result.status, 0, 'local verification failed')
    return result.stdout
  }
  if (!resumeDirectory) invoke('from pathlib import Path; import sys; from agent_platform.cli import fixture; fixture(Path(sys.argv[1]))', [repo])
  const backend = new Backend(root, state, [repo]), vault = new CredentialVault(path.join(directory, 'credentials'), safeStorage)
  const workers = new RunWorkers(root, state, backend, vault)
  let project, run, paused, after = 0
  const events = []
  try {
    const started = Date.now()
    let task
    if (resumeDirectory) {
      const prior = JSON.parse(await fs.readFile(path.join(directory, 'verification-failure.json'), 'utf8'))
      project = prior.project_id
      run = await backend.call('runtime.status', { project_id: project, run_id: prior.run_id })
      assert.equal(run.run_state, 'paused'); assert.equal(run.model_version, 1)
      paused = run; task = { task_id: run.task_id }
    } else {
    project = (await backend.call('projects.register', { repo, name: '真实桌面任务验收', request_id: 'register' })).project_id
    const created = await backend.call('agents.create', { project_id: project, request_id: 'create-specialist', profile: {
      name: 'Python 验收工程师', direction: 'Python 代码修复与测试', responsibilities: ['在批准的文件范围内修复问题并提交测试证据'],
      boundaries: ['不修改测试掩盖失败，不擅自扩大文件或命令权限'], skills: [{ id: 'python', name: 'Python 单元测试与故障定位' }] } })
    await new DesktopModels(backend, vault).save(project, model, key, 0, 'configure-live')
    const defaults = await backend.call('runtime.defaults', { project_id: project })
    if (process.argv.includes('--prepare-only')) {
      const evidence = { project_id: project, agent_id: created.agent_id, model, data_directory: directory, test_argv: defaults.test_argv, provider_calls: 0 }
      const report = path.join(root, 'work', 'desktop-run-prepared-' + label + '.json')
      await fs.writeFile(report, JSON.stringify(evidence, null, 2))
      process.stdout.write(JSON.stringify({ ok: true, evidence: report }) + '\n')
      return
    }
    const argv = [defaults.test_argv[0], '-B', '-c', "import time,unittest; time.sleep(1); result=unittest.TextTestRunner().run(unittest.defaultTestLoader.discover('.')); raise SystemExit(0 if result.wasSuccessful() else 1)"]
    task = await backend.call('tasks.create', { project_id: project, agent_id: created.agent_id, goal: '修复 calculator.py 中的 add，使其返回两个参数的和。不要修改测试文件。先检查失败原因，再作最小修改，并运行已批准的测试证明修复。', write_paths: ['calculator.py'], test_argv: argv, request_id: 'live-task' })
    run = await backend.call('runtime.start', { project_id: project, task_id: task.task_id, model_version: 1, budget: { max_steps: 12, max_seconds: 180, max_context_chars: 100000, max_output_tokens: 2000 }, request_id: 'live-start' })
    await workers.enqueue(project, run.run_id)
    let requested = false
    while (true) {
      run = await backend.call('runtime.status', { project_id: project, run_id: run.run_id })
      const page = await backend.call('runtime.events', { project_id: project, run_id: run.run_id, after })
      events.push(...page.events); after = page.next_after
      const writes = new Set(events.filter(event => event.type === 'tool.requested' && ['file_patch', 'file_edit'].includes(event.data.name)).map(event => event.data.operation_id))
      const confirmed = events.some(event => event.type === 'tool.completed' && event.data.status === 'succeeded' && writes.has(event.data.operation_id))
      if (confirmed && !requested && run.run_state !== 'completed') {
        await backend.call('runtime.control', { project_id: project, run_id: run.run_id, action: 'pause', request_id: 'pause-after-real-edit' })
        workers.interrupt(run.run_id); requested = true
      }
      if (requested && run.run_state === 'paused' && !run.control.pending && !workers.owns(run.run_id)) { paused = run; break }
      if (run.run_state === 'completed' || (run.run_state === 'paused' && !requested)) throw new Error('required pause was not verified')
      assert.ok(Date.now() - started < 160000, 'live run deadline exceeded')
      await delay(100)
    }
    await new DesktopModels(backend, vault).save(project, model, '', 1, 'configure-next')
    }
    await backend.call('runtime.resume', { project_id: project, run_id: run.run_id, request_id: resumeDirectory ? 'resume-after-driver-correction' : 'resume-real-run' })
    await workers.enqueue(project, run.run_id)
    while (true) {
      run = await backend.call('runtime.status', { project_id: project, run_id: run.run_id })
      if (run.run_state === 'completed') break
      if (run.run_state === 'paused' && !run.execution.pending && !workers.owns(run.run_id)) throw new Error('resumed provider execution did not complete; no automatic retry')
      assert.ok(Date.now() - started < 190000, 'live resumed run deadline exceeded')
      await delay(150)
    }
    assert.equal(run.task_state, 'verifying')
    assert.equal(run.model_version, 1)
    assert.ok(run.elapsed >= paused.elapsed)
    await workers.close()
    assert.equal(workers.owns(run.run_id), false)
    const repeated = await backend.call('runtime.start', { project_id: project, task_id: task.task_id, model_version: 1, budget: { max_steps: 12, max_seconds: 180, max_context_chars: 100000, max_output_tokens: 2000 }, request_id: 'live-start' })
    assert.equal(repeated.run_id, run.run_id); assert.equal(repeated.execution.pending, false)
    const snapshot = path.join(root, 'work', 'desktop-run-' + label, path.basename(directory) + '-snapshot'), restored = path.join(directory, 'restored')
    const checked = invoke(`from pathlib import Path
import json,sys
from agent_platform.storage import Store
from agent_platform.runtime import Harness
from agent_platform.settings import ModelSettings
from agent_platform.snapshots import SnapshotService
s=Store(Path(sys.argv[1])); run=s.get('runs',sys.argv[2]); task=s.get('tasks',run['task_id'])
assert task['state']=='verifying' and run['state']=='completed'
assert Harness(s).model_config(run['id'])['version']==1
assert ModelSettings(s).current(task['project_id'])['version']==2
assert 'return a + b' in (Path(run['workspace'])/'calculator.py').read_text()
assert 'return a - b' in (Path(sys.argv[3])/'calculator.py').read_text()
writes=s.db.execute("SELECT args_hash FROM operations WHERE run_id=? AND name IN ('file_patch','file_edit') AND status='succeeded'",(run['id'],)).fetchall()
assert len(writes)>=1 and len({row[0] for row in writes})==len(writes)
SnapshotService(s).create(Path(sys.argv[4])); s.close()
SnapshotService.restore(Path(sys.argv[4]),Path(sys.argv[5]))
r=Store(Path(sys.argv[5])); assert r.get('runs',sys.argv[2])['state']=='completed'; print('\\n'.join(r.db.iterdump())); r.close()`, [state, run.run_id, repo, snapshot, restored])
    assert.equal(checked.includes(key), false)
    const evidence = { project_id: project, run_id: run.run_id, task_id: task.task_id, model, provider: 'deepseek', data_directory: directory,
      state: run.run_state, task_state: run.task_state, steps: run.steps, elapsed: run.elapsed, paused_steps: paused.steps, paused_elapsed: paused.elapsed,
      original_model_version: run.model_version, current_model_version: 2, confirmed_real_edit_before_pause: true, resumed_same_run: true,
      duplicate_start_did_not_dispatch: true, successful_write_hashes_unique: true, original_project_unchanged: true, snapshot_restored: true,
      no_plaintext_credential_in_state: true, continued_original_profile_after_driver_correction: !!resumeDirectory, snapshot, restored }
    const report = path.join(directory, 'verification.json')
    await fs.writeFile(report, JSON.stringify(evidence, null, 2))
    await fs.copyFile(report, path.join(root, 'work', 'desktop-live-run-' + label + '.json'))
    process.stdout.write(JSON.stringify({ ok: true, evidence: report }) + '\n')
  } catch (error) {
    await fs.writeFile(path.join(directory, 'verification-failure.json'), JSON.stringify({ code: error.code ?? error.name, run_id: run?.run_id, state: run?.run_state, project_id: project, automatic_retry: false }, null, 2))
    throw error
  } finally { await workers.close(); await backend.close() }
}
verify().then(() => app.quit(), error => { process.stderr.write('Live task acceptance failed (' + (error.code ?? error.name) + '); request data not logged.\n'); app.exit(1) })
