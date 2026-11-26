import { app, dialog, type BrowserWindow } from 'electron'
import { execFile } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { lstat, mkdir, open, readFile, realpath, rmdir, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { privateEnvironment, pythonArguments, pythonExecutable } from './python.cjs'
import { protocolError } from './protocol.cjs'
import { validateResponse, type SnapshotSummary } from './requests.cjs'

function failure(code: string, message: string) { return Object.assign(new Error(message), { code }) }
const markerName = 'restore-complete'

function contains(root: string, candidate: string): boolean {
  const relative = path.relative(root, candidate)
  return !path.isAbsolute(relative) && relative !== '..' && !relative.startsWith('..' + path.sep)
}

export class DesktopSnapshots {
  private operation: Promise<unknown> | null = null
  private closing = false
  private executing = false
  private recentBackup?: string
  private recentRestored?: string

  constructor(private root: string, private state: string, private repositories: () => Promise<string[]>) {}

  private async perform<T>(action: () => Promise<T>): Promise<T> {
    if (this.closing) throw failure('SERVICE_CLOSED', '应用正在关闭')
    if (this.operation) throw failure('SNAPSHOT_BUSY', '请等待当前的备份操作结束')
    const operation = action()
    this.operation = operation
    try { return await operation }
    finally { this.operation = null; this.executing = false }
  }

  private async choose(window: BrowserWindow, title: string, defaultPath?: string): Promise<string | null> {
    const selection = await dialog.showOpenDialog(window, { title, defaultPath, properties: ['openDirectory'] })
    if (this.closing || selection.canceled || !selection.filePaths[0]) return null
    return realpath(selection.filePaths[0])
  }

  private async destination(parent: string, kind: string): Promise<string> {
    const roots = [app.getPath('userData'), this.state, ...await this.repositories()]
    const resolved = await Promise.all(roots.map(directory => realpath(directory).catch(() => path.resolve(directory))))
    if (resolved.some(directory => contains(directory, parent))) {
      throw failure('INVALID_SNAPSHOT_DESTINATION', '请选择当前工作区和已注册项目仓库之外的目录')
    }
    for (let directory = parent; ; directory = path.dirname(directory)) {
      const files = await Promise.all(['manifest.json', 'manifest.sha256'].map(name => lstat(path.join(directory, name)).catch(() => null)))
      if (files.every(Boolean)) throw failure('INVALID_SNAPSHOT_DESTINATION', '请选择现有备份目录之外的位置')
      if (path.dirname(directory) === directory) break
    }
    const date = new Intl.DateTimeFormat('sv-SE', { dateStyle: 'short' }).format(new Date())
    return path.join(parent, `AgentStudio-${kind}-${date}-${randomUUID().slice(0, 8)}`)
  }

  private async execute(...args: string[]): Promise<Record<string, unknown>> {
    if (this.closing) throw failure('SERVICE_CLOSED', '应用正在关闭')
    const env = privateEnvironment()
    const command = pythonArguments(['-B', '-m', 'agent_platform', ...args])
    this.executing = true
    return new Promise<Record<string, unknown>>((resolve, reject) => {
      execFile(pythonExecutable(env), command, { cwd: this.root, env, windowsHide: true, encoding: 'utf8', maxBuffer: 262144 },
        (error, stdout, stderr) => {
          try {
            const data: unknown = JSON.parse(error ? stderr : stdout)
            if (data === null || typeof data !== 'object' || Array.isArray(data)) throw protocolError()
            const value = data as Record<string, unknown>
            if (!error) { resolve(value); return }
            if (value.ok === false && typeof value.code === 'string' && typeof value.message === 'string') {
              reject(failure(value.code, value.message)); return
            }
          } catch {
            if (!error) { reject(protocolError()); return }
          }
          reject(failure('SNAPSHOT_FAILED', '备份操作未完成，请核对所选目录与备份内容'))
        })
    })
  }

  private summary(method: 'create' | 'verify' | 'restore', selected: string, value: Record<string, unknown>): SnapshotSummary {
    const result = { path: selected, projects: value.projects, runs: value.runs }
    validateResponse('ipc', `snapshots:${method}`, result)
    return result as SnapshotSummary
  }

  create(window: BrowserWindow): Promise<SnapshotSummary | null> {
    return this.perform(async () => {
      const selected = await this.choose(window, '选择保存备份的位置')
      if (!selected) return null
      const destination = await this.destination(selected, '备份')
      const value = await this.execute('--state', this.state, 'snapshot-create', '--target', destination)
      if (typeof value.snapshot !== 'string' || path.relative(destination, value.snapshot) ||
          value.includes_app_credentials !== false || value.includes_worktrees !== true) throw protocolError()
      const result = this.summary('create', destination, value)
      this.recentBackup = destination
      return result
    })
  }

  verify(window: BrowserWindow): Promise<SnapshotSummary | null> {
    return this.perform(async () => {
      const selected = await this.choose(window, '选择要校验的备份目录', this.recentBackup)
      if (!selected) return null
      const value = await this.execute('snapshot-verify', '--snapshot', selected)
      if (value.valid !== true) throw protocolError()
      const result = this.summary('verify', selected, value)
      this.recentBackup = selected
      return result
    })
  }

  restore(window: BrowserWindow): Promise<SnapshotSummary | null> {
    return this.perform(async () => {
      const source = await this.choose(window, '选择要恢复的本机备份目录', this.recentBackup)
      if (!source) return null
      const selected = await this.choose(window, '选择新工作区的保存位置')
      if (!selected) return null
      const profile = await this.destination(selected, '恢复')
      const state = path.join(profile, 'state')
      if (this.closing) return null
      this.executing = true
      await mkdir(profile)
      try {
        const value = await this.execute('snapshot-restore', '--snapshot', source, '--target', state)
        if (typeof value.state !== 'string' || path.relative(state, value.state) ||
            value.automatic_execution !== false || value.credentials_restored !== false) throw protocolError()
        const result = this.summary('restore', profile, value)
        await writeFile(path.join(profile, markerName), JSON.stringify({ version: 1, profile }), { flag: 'wx' })
        this.recentRestored = profile
        return result
      } catch (error) {
        // Only remove the empty directory reserved by this action.
        try { await rmdir(profile) }
        catch (cleanup) {
          if ((cleanup as NodeJS.ErrnoException).code !== 'ENOENT') {
            const message = error instanceof Error ? error.message : '恢复未完成'
            throw failure('SNAPSHOT_RESTORE_INCOMPLETE', `${message}\n保留目录供核对：${profile}`)
          }
        }
        throw error
      }
    })
  }

  open(window: BrowserWindow): Promise<null> {
    return this.perform(async () => {
      const profile = await this.choose(window, '选择已恢复的工作区目录', this.recentRestored)
      if (!profile) return null
      const state = path.join(profile, 'state'), database = path.join(state, 'state.sqlite')
      let savedProfile: string
      try {
        const marker = path.join(profile, markerName), info = await lstat(marker)
        if (!info.isFile() || info.size > 131072) throw new Error()
        const restored = JSON.parse(await readFile(marker, 'utf8'))
        if (restored?.version !== 1 || typeof restored.profile !== 'string' || !path.isAbsolute(restored.profile)) throw new Error()
        savedProfile = restored.profile
        if (!(await lstat(state)).isDirectory() || !(await lstat(database)).isFile()) throw new Error()
        const file = await open(database, 'r')
        try {
          const header = Buffer.alloc(16)
          if ((await file.read(header)).bytesRead !== header.length || header.toString() !== 'SQLite format 3\0') throw new Error()
        } finally { await file.close() }
      } catch { throw failure('INVALID_WORKSPACE', '请选择恢复操作生成的工作区目录') }
      if (path.relative(savedProfile, profile)) throw failure('WORKSPACE_MOVED', '工作区位置已改变，请把原备份重新恢复到所需位置')
      const currentState = await realpath(this.state).catch(() => path.resolve(this.state))
      if (!path.relative(currentState, state)) throw failure('WORKSPACE_ALREADY_OPEN', '此工作区已经打开')
      const result = await dialog.showMessageBox(window, { type: 'question', message: '打开已恢复的工作区？',
        detail: `应用将重启并打开以下工作区。\n${profile}`, buttons: ['打开工作区', '取消'], defaultId: 1, cancelId: 1 })
      if (this.closing || result.response !== 0) return null
      app.relaunch({ args: [...(app.isPackaged ? [] : [app.getAppPath()]), '--data-dir=' + profile] })
      this.closing = true
      setImmediate(() => app.quit())
      return null
    })
  }

  async close(): Promise<void> {
    this.closing = true
    if (this.executing) await this.operation?.catch(() => {})
  }
}
