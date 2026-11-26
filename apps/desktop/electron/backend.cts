import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { privateEnvironment, pythonExecutable, pythonArguments } from './python.cjs'
import { parseFrame, protocolError } from './protocol.cjs'
import { validateEnvelope, validateMessage, validateResponse } from './requests.cjs'

class ServiceError extends Error {
  constructor(public code: string, message: string) { super(message) }
}

export class Backend {
  private child: ChildProcessWithoutNullStreams | null = null
  private pending = new Map<string, { method: string; params: Record<string, unknown>; resolve(value: unknown): void; reject(error: Error): void; timer: NodeJS.Timeout }>()
  private retired = new Map<string, { method: string; params: Record<string, unknown>; frame?: string }>()
  private buffer: Buffer = Buffer.alloc(0)
  private closed = false

  constructor(private root: string, private state: string, private grants: string[] = []) {}

  private start(): void {
    if (this.closed) throw new ServiceError('SERVICE_CLOSED', '应用服务已关闭')
    if (this.child) {
      if (this.child.stdin.writableEnded || this.child.exitCode !== null || this.child.signalCode !== null) throw new ServiceError('SERVICE_UNAVAILABLE', '应用服务正在退出，请核对状态后重试原请求')
      return
    }
    const env = privateEnvironment()
    const python = pythonExecutable(env)
    const args = pythonArguments(['-B', '-m', 'agent_platform.bridge', '--state', this.state])
    for (const path of this.grants) args.push('--grant-repo', path)
    const child = spawn(python, args, { cwd: this.root, env, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] })
    this.child = child
    child.stdout.on('data', (chunk: Buffer) => {
      if (this.child !== child) return
      this.buffer = Buffer.concat([this.buffer, chunk])
      if (this.buffer.length > 2_100_000) {
        this.rejectProtocol(child)
        return
      }
      let end: number
      while ((end = this.buffer.indexOf(10)) >= 0) {
        const line = this.buffer.subarray(0, end)
        this.buffer = this.buffer.subarray(end + 1)
        try {
          const reply = parseFrame(line) as { id: string | null; ok: boolean; value?: unknown; error?: { code: string; message: string } }
          if (reply?.id === null) {
            validateMessage('bridge.error', reply)
            this.fail(new ServiceError(reply.error!.code, reply.error!.message)); this.stopChild(child); continue
          }
          if (typeof reply?.id !== 'string') throw protocolError()
          const waiting = this.pending.get(reply.id)
          const context = waiting ?? this.retired.get(reply.id)
          if (!context) throw protocolError()
          if (!reply.ok) validateMessage('bridge.error', reply)
          else {
            validateEnvelope('gateway', context.method, reply)
            validateResponse('gateway', context.method, reply.value, context.params)
          }
          const fingerprint = createHash('sha256').update(line).digest('hex')
          if (!waiting) {
            const previous = this.retired.get(reply.id)!
            if (previous.frame && previous.frame !== fingerprint) throw protocolError()
            previous.frame = fingerprint
            continue
          }
          this.pending.delete(reply.id)
          clearTimeout(waiting.timer)
          this.retire(reply.id, { method: waiting.method, params: waiting.params, frame: fingerprint })
          if (reply.ok) waiting.resolve(reply.value)
          else waiting.reject(new ServiceError(reply.error!.code, reply.error!.message))
        } catch { this.rejectProtocol(child); return }
      }
    })
    // Stderr is drained but never reflected into Renderer or written with request data.
    child.stderr.resume()
    child.on('error', () => { if (this.child === child) this.fail(new ServiceError('SERVICE_UNAVAILABLE', '无法启动本地应用服务')) })
    child.on('close', () => {
      if (this.child === child) {
        this.fail(this.buffer.length ? protocolError() : new ServiceError('SERVICE_EXITED', '应用服务已退出；未收到结果的操作可使用原请求重试'))
        this.child = null; this.buffer = Buffer.alloc(0); this.retired.clear()
      }
    })
    child.stdin.on('error', () => { if (this.child === child) this.fail(new ServiceError('SERVICE_EXITED', '应用服务连接已关闭')) })
  }

  call<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    try { this.start() } catch (error) { return Promise.reject(error) }
    const id = randomUUID()
    const frame = JSON.stringify({ schema_version: 1, id, method, params }) + '\n'
    if (Buffer.byteLength(frame, 'utf8') > 1_000_000) return Promise.reject(new ServiceError('REQUEST_LIMIT', '请求内容过大'))
    const context = Object.fromEntries(Object.entries(params).filter(([key, value]) => /(id|version)$/.test(key) &&
      (typeof value === 'number' || typeof value === 'string' && value.length <= 200)))
    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id)
        this.retire(id, { method, params: context })
        reject(new ServiceError('SERVICE_TIMEOUT', '操作结果尚未确认，请保留原请求后重试'))
      }, 30000)
      this.pending.set(id, { method, params: context, resolve: value => resolve(value as T), reject, timer })
      this.child!.stdin.write(frame)
    })
  }

  private retire(id: string, context: { method: string; params: Record<string, unknown>; frame?: string }): void {
    this.retired.set(id, context)
    while (this.retired.size > 256) this.retired.delete(this.retired.keys().next().value!)
  }
  private rejectProtocol(child: ChildProcessWithoutNullStreams): void {
    this.fail(protocolError())
    this.buffer = Buffer.alloc(0)
    this.stopChild(child)
  }
  private stopChild(child: ChildProcessWithoutNullStreams): void {
    child.stdin.end()
    const timer = setTimeout(() => { if (child.exitCode === null && child.signalCode === null) child.kill() }, 5000)
    child.once('close', () => clearTimeout(timer))
  }

  private fail(error: Error): void {
    for (const pending of this.pending.values()) { clearTimeout(pending.timer); pending.reject(error) }
    this.pending.clear()
  }

  async close(): Promise<void> {
    this.closed = true
    const child = this.child
    if (!child) return
    await new Promise<void>(resolve => {
      const timer = setTimeout(() => child.kill(), 5000)
      child.once('close', () => { clearTimeout(timer); resolve() })
      child.stdin.end()
    })
  }
}
