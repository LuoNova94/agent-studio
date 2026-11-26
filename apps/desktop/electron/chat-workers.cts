import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import type { Backend } from './backend.cjs'
import type { CredentialVault } from './vault.cjs'
import { privateEnvironment, pythonExecutable, pythonArguments } from './python.cjs'
import { WorkerOutput } from './protocol.cjs'

interface Job { project: string; id: string }
interface Turn { id: string; state: string; model_version: number }

// One provider request at a time. Descriptors, never credentials, wait in the queue.
// SQLite owns durable status; restarting Main does not replay provider requests.
export class ChatWorkers {
  private queue: Job[] = []
  private accepted = new Set<string>()
  private pumping: Promise<void> | null = null
  private active: ChildProcessWithoutNullStreams | null = null
  private activeId: string | null = null
  private closing = false
  constructor(private root: string, private state: string, private backend: Backend, private vault: CredentialVault) {}

  async enqueue(project: string, id: string): Promise<void> {
    if (this.closing) throw Object.assign(new Error('应用正在关闭'), { code: 'SERVICE_CLOSED' })
    const turn = await this.backend.call<Turn>('chat.status', { project_id: project, turn_id: id })
    if (this.closing) throw Object.assign(new Error('应用正在关闭'), { code: 'SERVICE_CLOSED' })
    if (turn.state !== 'queued' || this.accepted.has(id)) return
    this.accepted.add(id)
    this.queue.push({ project, id })
    this.kick()
  }
  private kick(): void {
    this.pumping ??= this.pump().finally(() => { this.pumping = null; if (!this.closing && this.queue.length) this.kick() })
  }
  private async pump(): Promise<void> {
    while (!this.closing && this.queue.length) {
      const job = this.queue.shift()!
      try {
        const turn = await this.backend.call<Turn>('chat.status', { project_id: job.project, turn_id: job.id })
        if (turn.state !== 'queued') continue
        const config = await this.backend.call<{ credential_ref: string }>('models.get', { project_id: job.project, version: turn.model_version })
        const key = await this.vault.get(config.credential_ref)
        if (this.closing) {
          await this.backend.call('chat.stop', { project_id: job.project, turn_id: job.id, action: 'pause', request_id: randomUUID() })
          break
        }
        const env = privateEnvironment()
        const child = spawn(pythonExecutable(env), pythonArguments(['-B', '-m', 'agent_platform.chat_worker', '--state', this.state, '--turn', job.id]), { cwd: this.root, env, stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true })
        this.active = child
        this.activeId = job.id
        let spawnFailed = false
        const closed = new Promise<void>(resolve => {
          child.once('error', () => { spawnFailed = true })
          child.once('close', () => resolve())
        })
        // The worker sends only a bounded final status. Authoritative messages
        // and failures are read through the metadata API, never inferred from text.
        const output = new WorkerOutput(16384)
        child.stdout.on('data', (chunk: Buffer) => { if (!output.add(chunk)) child.stdin.end() })
        child.stderr.resume()
        child.stdin.on('error', () => {})
        child.stdin.write(JSON.stringify({ api_key: key }) + '\n')
        let kill: NodeJS.Timeout | undefined
        const deadline = setTimeout(() => {
          child.stdin.end()
          kill = setTimeout(() => { if (child.exitCode === null && child.signalCode === null) child.kill() }, 5000)
        }, 40000)
        try { await closed } finally { clearTimeout(deadline); if (kill) clearTimeout(kill) }
        if (spawnFailed) throw new Error('spawn failed')
        output.finished('chat.finished', job.id, 'turn_id', child.stdin.writableEnded || child.signalCode !== null)
        this.active = null
        await this.backend.call('chat.settle', { project_id: job.project, turn_id: job.id, reason: 'WORKER_START_FAILED' })
      } catch (error) {
        const code = (error as { code?: string }).code
        const reason = code === 'CREDENTIAL_MISSING' || code === 'CREDENTIAL_UNAVAILABLE' ? code : 'WORKER_START_FAILED'
        await this.backend.call('chat.settle', { project_id: job.project, turn_id: job.id, reason }).catch(() => {})
      } finally { this.active = null; this.activeId = null; this.accepted.delete(job.id) }
    }
  }
  interrupt(id: string): void { if (this.activeId === id) this.active?.stdin.end() }
  owns(id: string): boolean { return this.accepted.has(id) }
  async close(): Promise<void> {
    this.closing = true
    const queued = this.queue.splice(0)
    for (const job of queued) await this.backend.call('chat.stop', { project_id: job.project, turn_id: job.id, action: 'pause', request_id: randomUUID() }).catch(() => {})
    const child = this.active
    if (child) {
      child.stdin.end()
      const kill = setTimeout(() => { if (child.exitCode === null && child.signalCode === null) child.kill() }, 5000)
      try { await this.pumping } finally { clearTimeout(kill) }
    } else await this.pumping
  }
}
