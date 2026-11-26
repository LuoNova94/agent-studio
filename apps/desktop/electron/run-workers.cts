import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import type { Backend } from './backend.cjs'
import type { CredentialVault } from './vault.cjs'
import { privateEnvironment, pythonExecutable, pythonArguments } from './python.cjs'
import { WorkerOutput } from './protocol.cjs'

interface Run { run_id: string; run_state: string; provider: string; max_seconds: number; elapsed: number; execution: { request_id: string | null; pending: boolean } }
interface Job { project: string; id: string; execution: string }

export class RunWorkers {
  private queue: Job[] = []
  private accepted = new Map<string, Job>()
  private pumping: Promise<void> | null = null
  private active: ChildProcessWithoutNullStreams | null = null
  private activeId: string | null = null
  private closing = false
  constructor(private root: string, private state: string, private backend: Backend, private vault: CredentialVault) {}
  owns(id: string): boolean { return [...this.accepted.values()].some(job => job.id === id) }

  async enqueue(project: string, id: string): Promise<void> {
    if (this.closing) throw Object.assign(new Error('应用正在关闭'), { code: 'SERVICE_CLOSED' })
    const run = await this.backend.call<Run>('runtime.status', { project_id: project, run_id: id })
    if (this.closing) throw Object.assign(new Error('应用正在关闭'), { code: 'SERVICE_CLOSED' })
    if (!run.execution.pending || !run.execution.request_id || !['created', 'paused'].includes(run.run_state) || this.accepted.has(run.execution.request_id)) return
    const job = { project, id, execution: run.execution.request_id }
    this.accepted.set(job.execution, job)
    this.queue.push(job)
    this.kick()
  }
  private kick(): void { this.pumping ??= this.pump().finally(() => { this.pumping = null; if (!this.closing && this.queue.length) this.kick() }) }
  private signal(child: ChildProcessWithoutNullStreams): void {
    child.stdin.end()
    const timer = setTimeout(() => { if (child.exitCode === null && child.signalCode === null) child.kill() }, 5000)
    child.once('close', () => clearTimeout(timer))
  }
  interrupt(id: string): void { if (this.activeId === id && this.active) this.signal(this.active) }
  private async pump(): Promise<void> {
    while (!this.closing && this.queue.length) {
      const job = this.queue.shift()!
      try {
        const params = { project_id: job.project, run_id: job.id }
        const run = await this.backend.call<Run>('runtime.status', params)
        if (!run.execution.pending || run.execution.request_id !== job.execution || !['created', 'paused'].includes(run.run_state)) continue
        let key = ''
        if (run.provider === 'deepseek') {
          const config = await this.backend.call<{ credential_ref: string } | null>('runtime.config', params)
          if (!config) throw Object.assign(new Error('此运行需要先绑定模型'), { code: 'WORKER_START_FAILED' })
          key = await this.vault.get(config.credential_ref)
        }
        if (this.closing) {
          await this.backend.call('runtime.control', { ...params, action: 'pause', request_id: randomUUID() })
          break
        }
        const env = privateEnvironment()
        const child = spawn(pythonExecutable(env), pythonArguments(['-B', '-m', 'agent_platform.run_worker', '--state', this.state, '--run', job.id, '--execution-id', job.execution]), { cwd: this.root, env, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] })
        this.active = child; this.activeId = job.id
        const closed = new Promise<void>(resolve => { child.once('error', () => {}); child.once('close', () => resolve()) })
        const output = new WorkerOutput(16384)
        child.stdout.on('data', (chunk: Buffer) => { if (!output.add(chunk)) this.signal(child) })
        child.stderr.resume()
        child.stdin.on('error', () => {})
        child.stdin.write(JSON.stringify({ api_key: key }) + '\n'); key = ''
        const deadline = setTimeout(() => this.signal(child), (Math.max(1, run.max_seconds - run.elapsed) + 10) * 1000)
        try { await closed } finally { clearTimeout(deadline) }
        output.finished('run.finished', job.id, 'run_id', child.stdin.writableEnded || child.signalCode !== null)
        this.active = null
        await this.backend.call('runtime.settle', { ...params, reason: 'WORKER_START_FAILED' })
      } catch (error) {
        const code = (error as { code?: string }).code
        const reason = code === 'CREDENTIAL_MISSING' || code === 'CREDENTIAL_UNAVAILABLE' ? code : 'WORKER_START_FAILED'
        await this.backend.call('runtime.settle', { project_id: job.project, run_id: job.id, reason }).catch(() => {})
      } finally { this.active = null; this.activeId = null; this.accepted.delete(job.execution) }
    }
  }
  async close(): Promise<void> {
    this.closing = true
    for (const job of this.queue.splice(0)) {
      this.accepted.delete(job.execution)
      await this.backend.call('runtime.control', { project_id: job.project, run_id: job.id, action: 'pause', request_id: randomUUID() }).catch(() => {})
    }
    if (this.active) this.signal(this.active)
    await this.pumping
  }
}
