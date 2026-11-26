import { validateMessage, type ProtocolMessages } from './requests.cjs'

export function protocolError() { return Object.assign(new Error('本地进程通信无效；原任务与记录已保留，请核对状态'), { code: 'PROTOCOL_ERROR' }) }

export function parseFrame(bytes: Buffer): unknown {
  try { return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes)) }
  catch { throw protocolError() }
}

// A worker's final frame is advisory. The database and locks remain authoritative
// for completion/recovery; malformed output never grants a successful outcome.
export class WorkerOutput {
  private chunks: Buffer[] = []
  private size = 0
  private invalid = false
  constructor(private limit: number) {}
  add(chunk: Buffer): boolean {
    this.size += chunk.length
    if (this.size > this.limit) { this.invalid = true; this.chunks = []; return false }
    if (!this.invalid) this.chunks.push(chunk)
    return true
  }
  finished<K extends keyof ProtocolMessages>(kind: K, expectedId?: string, expectedField?: 'run_id' | 'turn_id', stopped = false): ProtocolMessages[K] | null {
    if (this.invalid) throw protocolError()
    if (!this.size && stopped) return null
    const value = parseFrame(Buffer.concat(this.chunks))
    validateMessage(kind, value)
    if (expectedField && (value as Record<string, unknown>)[expectedField] !== expectedId) throw protocolError()
    return value as ProtocolMessages[K]
  }
}
