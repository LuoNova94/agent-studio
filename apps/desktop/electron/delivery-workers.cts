import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { privateEnvironment, pythonExecutable, pythonArguments } from './python.cjs'
import { WorkerOutput, protocolError } from './protocol.cjs'
import { validateResponse } from './requests.cjs'

function failure(code: string, message: string) { return Object.assign(new Error(message), { code }) }

export class DeliveryWorkers {
  private active: { project: string; run: string; child: ChildProcessWithoutNullStreams; closed: Promise<void> } | null = null
  private starting = false
  private closing = false
  constructor(private root: string, private state: string) {}

  private signal(child: ChildProcessWithoutNullStreams): void {
    child.stdin.end()
    const timer = setTimeout(() => { if (child.exitCode === null && child.signalCode === null) child.kill() }, 5000)
    child.once('close', () => clearTimeout(timer))
  }
  stop(project: string, run: string): void {
    if (this.active && (this.active.project !== project || this.active.run !== run)) throw failure('FORBIDDEN', '交付操作不属于当前运行')
    if (this.active) this.signal(this.active.child)
  }
  async execute(project: string, run: string, action: string, params: Record<string, unknown>): Promise<unknown> {
    if (this.closing) throw failure('SERVICE_CLOSED', '应用正在关闭')
    if (this.active || this.starting) throw failure('DELIVERY_BUSY', '另一个交付操作尚未结束，请等待或停止后核对')
    const frame = JSON.stringify({ project_id: project, run_id: run, action, params }) + '\n'
    if (Buffer.byteLength(frame, 'utf8') > 16384) throw failure('REQUEST_LIMIT', '交付请求超过上限')
    this.starting = true
    try {
      const env = privateEnvironment()
      const child = spawn(pythonExecutable(env), pythonArguments(['-B', '-m', 'agent_platform.delivery_worker', '--state', this.state]),
        { cwd: this.root, env, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] })
      const output = new WorkerOutput(2_000_000)
      let error: Error | null = null
      const closed = new Promise<void>(resolve => {
        child.once('error', () => { error = failure('SERVICE_UNAVAILABLE', '无法启动交付进程') })
        child.once('close', () => resolve())
      })
      this.active = { project, run, child, closed }
      this.starting = false
      child.stdout.on('data', (data: Buffer) => { if (!output.add(data)) { error = failure('RESPONSE_LIMIT', '交付结果超过上限，请核对已保留状态'); this.signal(child) } })
      child.stderr.resume(); child.stdin.on('error', () => {})
      // No model key is loaded: the second frame only opens the shared lifeline.
      child.stdin.write(frame + JSON.stringify({ api_key: '' }) + '\n')
      const deadline = setTimeout(() => this.signal(child), 180000)
      try { await closed } finally { clearTimeout(deadline) }
      if (error) throw error
      const reply = output.finished('delivery.response', undefined, undefined, child.stdin.writableEnded || child.signalCode !== null)
      if (!reply) throw failure('DELIVERY_INTERRUPTED', '交付进程已停止，已有提交与测试状态保留，请核对后明确恢复')
      if (!reply.ok) throw failure(reply.error.code, reply.error.message)
      try { validateResponse('delivery', action, reply.value, { ...params, run_id: run }) } catch { throw protocolError() }
      return reply.value
    } finally { this.starting = false; this.active = null }
  }
  async close(): Promise<void> {
    this.closing = true
    if (this.active) { this.signal(this.active.child); await this.active.closed }
  }
}
