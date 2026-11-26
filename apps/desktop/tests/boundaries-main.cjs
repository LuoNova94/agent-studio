// Exercise the actual Main handlers, real frame identities and isolated Preload.
// Only a private fixture is mutated; this test never loads provider credentials.
const { app, ipcMain, BrowserWindow } = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const { Backend } = require('../dist-main/backend.cjs')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')

const root = path.resolve(__dirname, '../../..')
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'studio-boundaries-'))
process.argv.push('--data-dir=' + profile)
const handlers = new Map(), received = new Map(), original = ipcMain.handle.bind(ipcMain)
let injectedReply = null
ipcMain.handle = (channel, handler) => {
  handlers.set(channel, handler)
  original(channel, (...args) => {
    received.set(channel, (received.get(channel) ?? 0) + 1)
    if (channel === 'projects:list' && injectedReply) return injectedReply
    return handler(...args)
  })
}
app.on('browser-window-created', (_event, window) => { window.show = () => {} })
require('../dist-main/main.cjs')

app.whenReady().then(async () => {
  let backend, foreign, failed = false
  let phase = 'main-window'
  const deadline = setTimeout(() => {
    process.stderr.write('Desktop boundary acceptance timed out at ' + phase + '\n')
    app.exit(1)
  }, 30000)
  try {
    const window = BrowserWindow.getAllWindows()[0]
    if (window.webContents.isLoading()) await new Promise(resolve => window.webContents.once('did-finish-load', resolve))
    const contract = JSON.parse(fs.readFileSync(path.join(root, 'agent_platform/request-schema.json'), 'utf8'))
    assert.deepEqual([...handlers.keys()].sort(), Object.keys(contract['x-requests'].ipc).sort(), 'Main and request schemas drifted')
    phase = 'fixture'
    const repo = path.join(profile, 'repo'), env = privateEnvironment()
    const seed = spawnSync(pythonExecutable(env), ['-B', '-c', 'from pathlib import Path; import sys; from agent_platform.cli import fixture; fixture(Path(sys.argv[1]))', repo],
      { cwd: root, env, windowsHide: true, timeout: 30000, encoding: 'utf8' })
    assert.equal(seed.status, 0, 'fixture repository must initialize')
    backend = new Backend(root, path.join(profile, 'state'), [repo])
    const project = (await backend.call('projects.register', { repo, name: 'IPC 来源验收', request_id: 'register' })).project_id
    const trusted = { sender: window.webContents, senderFrame: window.webContents.mainFrame }
    assert.equal((await handlers.get('projects:open')(trusted, { id: project })).ok, true)
    // Even a read-only endpoint must reject fields outside its declared request.
    assert.equal((await handlers.get('projects:list')(trusted, { allowed_projects: [project] })).error?.code, 'VALIDATION_ERROR')
    const agent = { profile: { name: '边界测试工程师', direction: '仅供本地验收', responsibilities: ['验证请求边界'], boundaries: ['不访问用户项目'], skills: [{ id: 'testing', name: '边界测试' }] }, requestId: 'trusted-create' }
    phase = 'preload-request'
    const created = await window.webContents.executeJavaScript(`window.agentStudio.agents.create(${JSON.stringify(agent.profile)}, ${JSON.stringify(agent.requestId)})`)
    assert.equal(created.ok, true, 'actual isolated Preload must reach trusted Main: ' + (created.error?.code ?? ''))
    const before = await backend.call('agents.list', { project_id: project })
    const originalCall = Backend.prototype.call
    Backend.prototype.call = function (method, ...args) {
      if (method === 'projects.list') return Promise.resolve([{ id: 'forged', key: 'controlled-must-not-escape' }])
      return originalCall.call(this, method, ...args)
    }
    try {
      const refused = await handlers.get('projects:list')(trusted, {})
      assert.equal(refused.error?.code, 'PROTOCOL_ERROR')
      assert.equal(JSON.stringify(refused).includes('controlled-must-not-escape'), false)
    } finally { Backend.prototype.call = originalCall }
    const badReplies = [
      { ok: true, value: [{ id: 'forged', key: 'controlled-must-not-escape' }] },
      { ok: false, error: { code: 'CONTROLLED', message: 'controlled', key: 'controlled-must-not-escape' } },
    ]
    for (const value of badReplies) {
      injectedReply = value
      const refused = await window.webContents.executeJavaScript('window.agentStudio.projects.list()')
      assert.equal(refused.error?.code, 'PROTOCOL_ERROR')
      assert.equal(JSON.stringify(refused).includes('controlled-must-not-escape'), false)
    }
    injectedReply = null
    // Invalid renderer values must be refused inside the isolated Preload, before
    // they can reach Main, a vault write, worker launch, or business mutation.
    const preflight = [
      { channel: 'agents:create', code: `window.agentStudio.agents.create({...${JSON.stringify(agent.profile)},skills:[{id:'python',name:'Python',role:'architect'}]}, 'invalid-profile')` },
      { channel: 'models:save', code: `window.agentStudio.models.save('deepseek-flash', {key:'controlled-test-value'}, 0, 'invalid-key')` },
      { channel: 'models:maintain', code: `window.agentStudio.models.maintain(true)` },
      { channel: 'runtime:start', code: `window.agentStudio.runtime.start('task', 1, {max_steps:true,max_seconds:180,max_context_chars:4000,max_output_tokens:2000}, 'invalid-budget')` },
      { channel: 'delivery:command', code: `window.agentStudio.delivery.command('run', 'overview', {target_branch:'forged'})` },
      { channel: 'runtime:events', code: `window.agentStudio.runtime.events('run', -1)` },
    ]
    for (const item of preflight) {
      const count = received.get(item.channel) ?? 0
      const result = await window.webContents.executeJavaScript(item.code)
      assert.equal(result.error?.code, 'VALIDATION_ERROR', item.channel)
      assert.equal(received.get(item.channel) ?? 0, count, 'invalid request escaped Preload: ' + item.channel)
    }
    const invalidMain = [
      ['models:save', { model: 'deepseek-flash', key: {}, version: 0, requestId: 'invalid-key' }],
      ['models:maintain', { version: 1, project_id: project }],
      ['runtime:start', { taskId: 'task', modelVersion: 1, budget: { max_steps: true, max_seconds: 180, max_context_chars: 4000, max_output_tokens: 2000 }, requestId: 'invalid-budget' }],
      ['delivery:command', { id: 'run', action: 'overview', params: { target_branch: 'forged' } }],
      ['conversations:send', { id: 'conversation', content: 'forged', requestId: 'forged', sender: 'assistant' }],
    ]
    for (const [channel, value] of invalidMain) assert.equal((await handlers.get(channel)(trusted, value)).error?.code, 'VALIDATION_ERROR')
    const preference = window.webContents.getLastWebPreferences()
    assert.equal(preference.sandbox, true); assert.equal(preference.contextIsolation, true); assert.equal(preference.nodeIntegration, false)
    const renderer = await window.webContents.executeJavaScript(`({ require: typeof require, process: typeof process, api: Object.keys(window.agentStudio).sort() })`)
    assert.equal(renderer.require, 'undefined'); assert.equal(renderer.process, 'undefined')
    assert.equal(renderer.api.some(name => /exec|sql|file|shell/i.test(name)), false)

    foreign = new BrowserWindow({ show: false, webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false } })
    phase = 'foreign-window'
    await foreign.loadURL(window.webContents.getURL())
    // Request the same entry in a real child. CSP blocks the document;
    // the attached child identity must also be refused by Main.
    phase = 'child-frame'
    await window.webContents.executeJavaScript(`{ const frame = document.createElement('iframe'); frame.src = location.href; document.body.appendChild(frame); true }`)
    let child
    for (let attempt = 0; attempt < 100 && !child; attempt++) {
      child = window.webContents.mainFrame.frames.find(frame => frame !== window.webContents.mainFrame)
      if (!child) await new Promise(resolve => setTimeout(resolve, 10))
    }
    assert.ok(child)
    assert.equal(await window.webContents.executeJavaScript(`document.querySelector('meta[http-equiv="Content-Security-Policy"]').content.includes("frame-src 'none'")`), true)
    const rejected = [
      { name: 'foreign-window-same-url', event: { sender: foreign.webContents, senderFrame: foreign.webContents.mainFrame } },
      { name: 'child-frame-csp-blocked', event: { sender: window.webContents, senderFrame: child } },
      { name: 'missing-frame', event: { sender: window.webContents, senderFrame: null } },
      { name: 'forged-url-object', event: { sender: window.webContents, senderFrame: { url: window.webContents.mainFrame.url } } },
    ]
    phase = 'rejected-requests'
    for (const item of rejected) {
      const answer = await handlers.get('agents:create')(item.event, { ...agent, requestId: item.name })
      assert.equal(answer.ok, false); assert.equal(answer.error.code, 'FORBIDDEN', item.name)
      assert.equal((await handlers.get('models:current')(item.event, {})).error.code, 'FORBIDDEN', item.name)
      assert.equal((await handlers.get('models:maintain')(item.event, {version:1})).error.code, 'FORBIDDEN', item.name)
      assert.equal((await handlers.get('runtime:start')(item.event, {})).error.code, 'FORBIDDEN', item.name)
      assert.equal((await handlers.get('delivery:command')(item.event, {})).error.code, 'FORBIDDEN', item.name)
      assert.equal((await handlers.get('permissions:current')(item.event, {})).error.code, 'FORBIDDEN', item.name)
      assert.equal((await handlers.get('permissions:save')(item.event, {})).error.code, 'FORBIDDEN', item.name)
    }
    for (const extra of [{ project_id: project }, { sender: 'assistant' }, { allowed_projects: [project] }]) {
      const answer = await handlers.get('agents:create')(trusted, { ...agent, ...extra })
      assert.equal(answer.error.code, 'VALIDATION_ERROR')
    }
    // Test-only privileged navigation: this is now the actual selected main
    // frame, but its document URL no longer has the application's authority.
    phase = 'wrong-origin-document'
    await window.loadURL('data:text/html,<title>Untrusted fixture</title>')
    const wrongOrigin = { sender: window.webContents, senderFrame: window.webContents.mainFrame }
    for (const channel of ['agents:create', 'models:current', 'models:maintain', 'runtime:start', 'delivery:command', 'permissions:current', 'permissions:save']) {
      assert.equal((await handlers.get(channel)(wrongOrigin, agent)).error.code, 'FORBIDDEN')
    }
    assert.deepEqual(await backend.call('agents.list', { project_id: project }), before)
    assert.equal((await backend.call('tasks.list', { project_id: project })).length, 0)
    const evidence = { ok: true, actual_preload_request: true, isolated_renderer: true, child_documents_blocked_by_csp: true,
      rejected_origins: [...rejected.map(item => item.name), 'actual-main-frame-untrusted-document'], rejected_origin_calls: rejected.length * 7 + 7,
      rejected_extra_fields: 3, preload_rejected_before_ipc: preflight.length,
      malformed_main_rejected: invalidMain.length + 1, main_rejected_bad_response: 1, preload_rejected_bad_responses: badReplies.length,
      unauthorized_mutations: 0, provider_calls: 0 }
    process.stdout.write(JSON.stringify(evidence) + '\n')
  } catch (error) {
    process.stderr.write('Desktop boundary acceptance failed: ' + (error.code ?? error.name) + ': ' + error.message + '\n')
    failed = true
  } finally {
    clearTimeout(deadline)
    if (foreign && !foreign.isDestroyed()) foreign.destroy()
    if (backend) await backend.close()
    if (failed) app.exit(1)
    else app.quit()
  }
})
