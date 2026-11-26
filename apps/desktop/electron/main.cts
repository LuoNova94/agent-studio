import { app, BrowserWindow, dialog, ipcMain, safeStorage, type IpcMainInvokeEvent } from 'electron'
import { randomUUID } from 'node:crypto'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import { Backend } from './backend.cjs'
import { CredentialVault } from './vault.cjs'
import { DesktopModels } from './model-settings.cjs'
import { ChatWorkers } from './chat-workers.cjs'
import { configureProfile } from './profile.cjs'
import { RunWorkers } from './run-workers.cjs'
import { DeliveryWorkers } from './delivery-workers.cjs'
import { EvaluationWorkers } from './evaluation-workers.cjs'
import { DesktopSnapshots } from './snapshots.cjs'
import { validateRequest, validateResponse, type IpcRequests, type Project } from './requests.cjs'

const dataDirectory = process.argv.find(value => value.startsWith('--data-dir='))?.slice('--data-dir='.length)
configureProfile(dataDirectory)
const ownsInstance = app.requestSingleInstanceLock()
if (!ownsInstance) app.quit()
const root = app.isPackaged ? path.join(process.resourcesPath, 'backend') : path.resolve(__dirname, '../../..')
const state = process.argv.find(value => value.startsWith('--state='))?.slice('--state='.length) ?? path.join(app.getPath('userData'), 'state')
const entry = path.resolve(__dirname, '../dist-renderer/index.html')
const entryUrl = pathToFileURL(entry).href
const backend = new Backend(root, state)
const vault = new CredentialVault(path.join(app.getPath('userData'), 'credentials'), safeStorage)
const models = new DesktopModels(backend, vault)
const chatWorkers = new ChatWorkers(root, state, backend, vault)
const runWorkers = new RunWorkers(root, state, backend, vault)
const deliveryWorkers = new DeliveryWorkers(root, state)
const evaluationWorkers = new EvaluationWorkers(root, backend, vault)
const snapshots = new DesktopSnapshots(root, state, async () =>
  (await backend.call<Project[]>('projects.list')).map(project => project.repo_path))
let window: BrowserWindow | null = null
let selectedProject: string | null = null
let quitting = false
let shutdownComplete = false

function project(): string {
  if (!selectedProject) throw Object.assign(new Error('请先打开一个项目'), { code: 'PROJECT_REQUIRED' })
  return selectedProject
}
function handle<K extends keyof IpcRequests>(channel: K, action: (input: IpcRequests[K]) => Promise<unknown>): void {
  ipcMain.handle(channel, async (event: IpcMainInvokeEvent, input: unknown) => {
    if (!window || event.sender !== window.webContents || event.senderFrame !== window.webContents.mainFrame || event.senderFrame.url !== entryUrl) return { ok: false, error: { code: 'FORBIDDEN', message: '请求来源未获授权' } }
    try {
      const request = input === undefined ? {} : input
      validateRequest('ipc', channel, request)
      const value = await action(request as IpcRequests[K])
      validateResponse('ipc', channel, value, request as Record<string, unknown>)
      if (channel === 'delivery:command') {
        const delivery = request as IpcRequests['delivery:command']
        validateResponse('delivery', delivery.action, value, { ...delivery.params, run_id: delivery.id })
      }
      return { ok: true, value }
    }
    catch (error) {
      const failure = error as Error & { code?: string }
      return { ok: false, error: { code: typeof failure.code === 'string' ? failure.code : 'SERVICE_ERROR', message: typeof failure.message === 'string' ? Array.from(failure.message).slice(0, 1000).join('') : '操作失败' } }
    }
  })
}
handle('projects:list', async () => backend.call('projects.list'))
handle('projects:add', async () => {
  const choice = await dialog.showOpenDialog(window!, { title: '选择一个可信的 Git 项目', properties: ['openDirectory'] })
  if (choice.canceled || !choice.filePaths[0]) return null
  const repo = choice.filePaths[0]
  const registration = new Backend(root, state, [repo])
  try { return await registration.call('projects.register', { repo, name: path.basename(repo), request_id: randomUUID() }) }
  finally { await registration.close() }
})
handle('projects:open', async input => {
  const { id } = input
  const result = await backend.call('projects.get', { project_id: id })
  selectedProject = id
  return result
})
handle('projects:rename', async input => {
  const { name, version, requestId } = input
  return backend.call('projects.rename', { project_id: project(), name, expected_version: version, request_id: requestId })
})
handle('agents:list', async () => backend.call('agents.list', { project_id: project() }))
handle('learning:list', async input => backend.call('learning.list', { project_id:project(), after:input.after }))
handle('learning:get', async input => backend.call('learning.get', { project_id:project(), experience_id:input.id }))
handle('learning:sources', async input => backend.call('learning.sources', { project_id:project(), after:input.after }))
handle('learning:usage', async input => backend.call('learning.usage', { project_id:project(), experience_id:input.id, after:input.after }))
handle('learning:match', async input => backend.call('learning.match', { project_id:project(), experience_id:input.id, task_id:input.taskId }))
handle('learning:propose', async input => backend.call('learning.propose', { project_id:project(), evaluation_id:input.evaluationId,
  data:input.data, supersedes_id:input.supersedesId, request_id:input.requestId }))
handle('learning:validate', async input => backend.call('learning.validate', { project_id:project(), experience_id:input.id,
  positive_tasks:input.positiveTasks, negative_tasks:input.negativeTasks, expected_version:input.version, request_id:input.requestId }))
handle('learning:activate', async input => backend.call('learning.activate', { project_id:project(), experience_id:input.id,
  validation_hash:input.validationHash, expected_version:input.version, reason:input.reason, request_id:input.requestId }))
handle('learning:retire', async input => backend.call('learning.retire', { project_id:project(), experience_id:input.id,
  expected_version:input.version, reason:input.reason, request_id:input.requestId }))
handle('learning:feedback', async input => backend.call('learning.feedback', { project_id:project(), experience_id:input.id,
  run_id:input.runId, evaluation_id:input.evaluationId, outcome:input.outcome, reason:input.reason,
  expected_version:input.version, request_id:input.requestId }))
handle('learning:reconcile', async input => backend.call('learning.reconcile', { project_id:project(), request_id:input.requestId }))
handle('evaluation:history', async input => backend.call('evaluation.history', { project_id: project(), run_id: input.runId, after: input.after }))
handle('evaluation:status', async input => backend.call('evaluation.status', { project_id: project(), key: input.id }))
handle('evaluation:evidence', async input => backend.call('evaluation.evidence', { project_id: project(), key: input.id, section: input.section, after: input.after }))
handle('evaluation:start', async input => {
  const selected = project()
  if (input.commands) {
    const required = new Set(input.checks)
    const approved = Object.keys(input.commands)
    if (!required.has('tests') || required.size !== input.checks.length || !approved.length ||
        approved.length !== required.size - 1 || input.checks.some(kind => kind !== 'tests' && !approved.includes(kind))) {
      throw Object.assign(new Error('命令必须与所有选中的额外检查匹配'), { code: 'VALIDATION_ERROR' })
    }
    await deliveryWorkers.execute(selected, input.runId, 'evaluation.checks', { request_id: input.requestId, commands: input.commands })
  }
  const request = await backend.call<{ id: string }>('evaluation.prepare', { project_id: selected, run_id: input.runId,
    model_version: input.modelVersion, required_checks: input.checks, parent_id: input.parentId, appeal_reason: input.reason,
    request_id: input.requestId, ...(input.commands ? { check_request_id: input.requestId } : {}) })
  return evaluationWorkers.execute(selected, request.id)
})
handle('evaluation:settle', async input => {
  const selected = project()
  if (evaluationWorkers.owns(selected, input.id)) throw new Error('评价仍在进行，请等待结束或关闭应用后核对')
  return backend.call('evaluation.settle', { project_id: selected, key: input.id, processes_stopped: input.processesStopped,
    reason: input.reason, request_id: input.requestId })
})
handle('discussions:threads', async () => backend.call('discussions.threads', { project_id: project() }))
handle('discussions:create', async input => backend.call('discussions.create', { project_id: project(),
  title: input.title, participants: input.participants, task_id: input.taskId, request_id: input.requestId }))
handle('discussions:history', async input => backend.call('discussions.history', { project_id: project(), thread_id: input.threadId, after: input.after }))
handle('discussions:join', async input => backend.call('discussions.join', { project_id: project(), thread_id: input.threadId,
  agent_id: input.agentId, expected_version: input.version, request_id: input.requestId }))
handle('discussions:close', async input => backend.call('discussions.close', { project_id: project(), thread_id: input.threadId,
  expected_version: input.version, request_id: input.requestId }))
handle('discussions:send', async input => backend.call('discussions.send', { project_id: project(), thread_id: input.threadId, content: input.content, request_id: input.requestId }))
handle('discussions:share', async input => backend.call('discussions.share', { project_id: project(), thread_id: input.threadId, message_id: input.messageId, request_id: input.requestId }))
handle('discussions:propose', async input => backend.call('discussions.propose', { ...input.proposal, project_id: project(), request_id: input.requestId }))
handle('discussions:resolve', async input => backend.call('discussions.resolve', { project_id: project(), decision_id: input.decisionId,
  action: input.action, target_hash: input.targetHash, reason: input.reason, request_id: input.requestId }))
handle('discussions:decisions', async () => backend.call('discussions.decisions', { project_id: project() }))
handle('discussions:decision_page', async input => backend.call('discussions.decision_page', { project_id: project(), after: input.after }))
handle('discussions:review', async input => backend.call('discussions.review', { project_id: project(), decision_id: input.decisionId, after: input.after }))
handle('planning:plan', async input => backend.call('planning.plan', { project_id: project(), task_id: input.taskId }))
handle('planning:dispatch', async input => {
  const projectId = project()
  const run = await backend.call<{ run_id: string }>('planning.dispatch', { project_id: projectId, task_id: input.taskId,
    expected_version: input.version, profile_version: input.profileVersion, model_version: input.modelVersion,
    budget: input.budget, request_id: input.requestId })
  await runWorkers.enqueue(projectId, run.run_id)
  return backend.call('runtime.status', { project_id: projectId, run_id: run.run_id })
})
handle('planning:depend', async input => backend.call('planning.depend', { project_id: project(), task_id: input.taskId,
  depends_on_task_id: input.dependsOn, expected_version: input.version, request_id: input.requestId }))
handle('planning:assign', async input => backend.call('planning.assign', { project_id: project(), task_id: input.taskId,
  agent_id: input.agentId, expected_version: input.version, request_id: input.requestId }))
handle('planning:requirements', async input => backend.call('planning.requirements', { project_id: project(), task_id: input.taskId,
  requirements: input.requirements, expected_version: input.version, request_id: input.requestId }))
handle('planning:capacity', async () => backend.call('planning.capacity', { project_id: project() }))
handle('planning:configure_capacity', async input => backend.call('planning.configure_capacity', { project_id: project(),
  max_active: input.maxActive, expected_version: input.version, request_id: input.requestId }))
handle('permissions:current', async input => backend.call('permissions.current', { project_id: project(), agent_id: input.agentId }))
handle('permissions:save', async input => backend.call('permissions.configure', { project_id: project(), agent_id: input.agentId,
  policy: input.policy, expected_version: input.version, request_id: input.requestId }))
handle('agents:create', async input => {
  const { profile, requestId } = input
  return backend.call('agents.create', { project_id: project(), profile, request_id: requestId })
})
handle('agents:revise', async input => {
  return backend.call('agents.revise', { project_id: project(), agent_id: input.id, profile: input.profile,
    expected_version: input.version, request_id: input.requestId })
})
handle('agents:archive', async input => {
  return backend.call('agents.archive', { project_id: project(), agent_id: input.id,
    expected_version: input.version, request_id: input.requestId })
})
handle('agents:replace', async input => {
  const value = input
  return backend.call('agents.replace_architect', { project_id: project(), previous_id: value.previous, successor_id: value.successor,
    previous_version: value.previousVersion, successor_version: value.successorVersion, request_id: value.requestId })
})
handle('conversations:history', async input => {
  const { id, after } = input
  return backend.call('conversations.history', { project_id: project(), conversation_id: id, after })
})
handle('conversations:send', async input => {
  const { id, content, requestId } = input
  return backend.call('conversations.send', { project_id: project(), conversation_id: id, content, request_id: requestId })
})
handle('tasks:list', async input => {
  const { agentId } = input
  return backend.call('tasks.list', { project_id: project(), ...(agentId === undefined ? {} : { agent_id: agentId }) })
})
handle('tasks:create', async input => {
  const { agentId, goal, writePaths, testArgv, requestId } = input
  return backend.call('tasks.create', { project_id: project(), agent_id: agentId, goal, write_paths: writePaths, test_argv: testArgv, request_id: requestId })
})
handle('runtime:defaults', async () => { return backend.call('runtime.defaults', { project_id: project() }) })
handle('tasks:decide', async input => {
  const { id, action, version, requestId } = input
  return backend.call('tasks.decide', { project_id: project(), task_id: id, action, expected_version: version, request_id: requestId })
})
handle('runtime:start', async input => {
  const { taskId, modelVersion, budget, requestId } = input
  const projectId = project()
  const run = await backend.call<{ run_id: string }>('runtime.start', { project_id: projectId, task_id: taskId, model_version: modelVersion, budget, request_id: requestId })
  await runWorkers.enqueue(projectId, run.run_id)
  return backend.call('runtime.status', { project_id: projectId, run_id: run.run_id })
})
handle('runtime:resume', async input => {
  const { id, requestId } = input
  const projectId = project()
  await backend.call('runtime.resume', { project_id: projectId, run_id: id, request_id: requestId })
  await runWorkers.enqueue(projectId, id)
  return backend.call('runtime.status', { project_id: projectId, run_id: id })
})
handle('runtime:control', async input => {
  const { id, action, requestId } = input
  const result = await backend.call('runtime.control', { project_id: project(), run_id: id, action, request_id: requestId })
  runWorkers.interrupt(id)
  return result
})
handle('runtime:status', async input => {
  const { id } = input
  const projectId = project()
  const run = await backend.call<{ run_state: string; control: { pending: boolean } }>('runtime.status', { project_id: projectId, run_id: id })
  if (!runWorkers.owns(id) && (['running', 'recovering'].includes(run.run_state) || run.control.pending)) {
    try { return await backend.call('runtime.settle', { project_id: projectId, run_id: id }) }
    catch (error) { if ((error as { code?: string }).code !== 'RUN_BUSY') throw error }
  }
  return run
})
handle('runtime:events', async input => {
  const { id, after } = input
  return backend.call('runtime.events', { project_id: project(), run_id: id, after })
})
handle('runtime:recovery', async input => {
  const { id } = input
  return backend.call('runtime.recovery', { project_id: project(), run_id: id })
})
handle('runtime:resolve', async input => {
  const { id, operationId, workspaceHash, processesStopped, reason, requestId } = input
  return backend.call('runtime.resolve_test', { project_id: project(), run_id: id, operation_id: operationId, expected_workspace_hash: workspaceHash,
    processes_stopped: processesStopped, reason, request_id: requestId })
})
handle('runtime:bind', async input => {
  const { id, modelVersion, requestId } = input
  return backend.call('runtime.bind_model', { project_id: project(), run_id: id, model_version: modelVersion, request_id: requestId })
})
handle('delivery:command', async input => {
  const { id, action, params } = input
  return deliveryWorkers.execute(project(), id, action, params)
})
handle('delivery:stop', async input => {
  const { id } = input
  deliveryWorkers.stop(project(), id)
  return null
})
handle('system:info', async () => ({ version: app.getVersion(), platform: process.platform, data_path: state }))
handle('snapshots:create', async () => snapshots.create(window!))
handle('snapshots:verify', async () => snapshots.verify(window!))
handle('snapshots:restore', async () => snapshots.restore(window!))
handle('snapshots:open', async () => snapshots.open(window!))
handle('models:current', async () => { return models.current(project()) })
handle('models:save', async input => {
  const { model, key, version, requestId } = input
  return models.save(project(), model, key, version, requestId)
})
handle('models:reconnect', async input => {
  const { version, key } = input
  return models.reconnect(project(), version, key)
})
handle('models:maintain', async input => models.maintain(project(), input.version))
handle('chat:latest', async input => {
  const { conversationId } = input
  const projectId = project()
  const turn = await backend.call<{ id: string; state: string } | null>('chat.latest', { project_id: projectId, conversation_id: conversationId })
  if (turn?.state === 'running' && !chatWorkers.owns(turn.id)) {
    try { return await backend.call('chat.settle', { project_id: projectId, turn_id: turn.id }) }
    catch (error) { if ((error as { code?: string }).code !== 'CHAT_BUSY') throw error }
  }
  return turn
})
handle('chat:start', async input => {
  const { messageId, requestId } = input
  const projectId = project()
  const turn = await backend.call<{ id: string }>('chat.prepare', { project_id: projectId, message_id: messageId, request_id: requestId })
  await chatWorkers.enqueue(projectId, turn.id)
  return backend.call('chat.status', { project_id: projectId, turn_id: turn.id })
})
handle('chat:resume', async input => {
  const { id, requestId } = input
  const projectId = project()
  const turn = await backend.call<{ id: string }>('chat.queue', { project_id: projectId, turn_id: id, request_id: requestId })
  await chatWorkers.enqueue(projectId, turn.id)
  return backend.call('chat.status', { project_id: projectId, turn_id: id })
})
handle('chat:stop', async input => {
  const { id, action, requestId } = input
  const result = await backend.call('chat.stop', { project_id: project(), turn_id: id, action, request_id: requestId })
  chatWorkers.interrupt(id)
  return result
})

async function createWindow(): Promise<void> {
  window = new BrowserWindow({ width: 1440, height: 920, minWidth: 960, minHeight: 680, show: false,
    title: '研作 · Agent Studio', backgroundColor: '#f5f3ec',
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true, nodeIntegration: false, sandbox: true, webSecurity: true } })
  window.removeMenu()
  window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  window.webContents.on('will-navigate', (event, url) => { if (url !== entryUrl) event.preventDefault() })
  window.webContents.session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false))
  window.webContents.session.setPermissionCheckHandler(() => false)
  window.on('closed', () => { window = null; selectedProject = null })
  window.once('ready-to-show', () => window?.show())
  await window.loadFile(entry)
}
app.whenReady().then(() => { if (ownsInstance) return createWindow() })
app.on('second-instance', () => { window?.show(); window?.focus() })
app.on('activate', () => { if (!window) void createWindow() })
app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit() })
app.on('before-quit', event => {
  if (shutdownComplete) return
  event.preventDefault()
  if (quitting) return
  quitting = true
  void Promise.allSettled([chatWorkers.close(), runWorkers.close(), deliveryWorkers.close(), evaluationWorkers.close(), snapshots.close()])
    .finally(() => backend.close()).finally(() => { shutdownComplete = true; app.quit() })
})
