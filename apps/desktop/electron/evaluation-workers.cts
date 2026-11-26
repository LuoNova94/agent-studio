import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import type { Backend } from './backend.cjs'
import type { CredentialVault } from './vault.cjs'
import { privateEnvironment, pythonExecutable, pythonArguments } from './python.cjs'
import { WorkerOutput } from './protocol.cjs'
import type { EvaluationStatus, ModelSnapshot } from './requests.cjs'

export class EvaluationWorkers {
  private active: { project: string; id: string; promise: Promise<EvaluationStatus> } | null = null
  private child: ChildProcessWithoutNullStreams | null = null
  private closing = false
  constructor(private root: string, private backend: Backend, private vault: CredentialVault) {}

  owns(project: string, id: string): boolean { return this.active?.project === project && this.active.id === id }
  execute(project: string, id: string): Promise<EvaluationStatus> {
    if (this.closing) return Promise.reject(new Error('应用正在关闭'))
    if (this.active) {
      if (this.owns(project, id)) return this.active.promise
      return Promise.reject(new Error('另一个独立评价尚未结束'))
    }
    const promise = this.run(project, id).finally(() => { this.active = null })
    this.active = { project, id, promise }
    return promise
  }
  private signal(): void {
    const child = this.child
    if (!child) return
    child.stdin.end()
    const kill = setTimeout(() => { if (child.exitCode === null && child.signalCode === null) child.kill() }, 1000)
    child.once('close', () => clearTimeout(kill))
  }
  private async run(project: string, id: string): Promise<EvaluationStatus> {
    const params = { project_id: project, key: id }
    const current = await this.backend.call<EvaluationStatus>('evaluation.status', params)
    if (current.state === 'completed') return current
    const config = await this.backend.call<ModelSnapshot | null>('evaluation.config', params)
    if (!config) throw new Error('该评价未绑定可用模型配置')
    if (this.closing) throw new Error('应用正在关闭')
    const claim = await this.backend.call<{ id: string; token: string; eligible: boolean; bundle_json: string }>('evaluation.claim', params)
    let report: string | null = null
    try {
      if (this.closing) throw new Error('应用正在关闭')
      if (!claim.eligible) {
        await this.backend.call('evaluation.complete', { ...params, token: claim.token, report_json: null, error: 'HARD_GATE_NOT_PASSED' })
        return this.backend.call<EvaluationStatus>('evaluation.status', params)
      }
      const key = await this.vault.get(config.credential_ref)
      if (this.closing) throw new Error('应用正在关闭')
      const env = privateEnvironment()
      const child = spawn(pythonExecutable(env), pythonArguments(['-B', '-m', 'agent_platform.evaluation_worker']),
        { cwd: this.root, env, windowsHide: true, stdio: ['pipe','pipe','pipe'] })
      this.child = child
      const output = new WorkerOutput(100000)
      let failed = false
      const closed = new Promise<void>(resolve => {
        child.once('error', () => { failed = true })
        child.once('close', () => resolve())
      })
      child.stdout.on('data', (data: Buffer) => { if (!output.add(data)) this.signal() })
      child.stderr.resume(); child.stdin.on('error', () => {})
      // No state directory, code path or metadata API is supplied to the reviewer.
      child.stdin.write(JSON.stringify({ model: config.model, api_key: key, bundle: JSON.parse(claim.bundle_json) }) + '\n')
      const timeout = setTimeout(() => this.signal(), 45000)
      try { await closed } finally { clearTimeout(timeout) }
      if (!failed && child.exitCode === 0) {
        const value = output.finished('evaluation.response')
        if (value?.ok && value.subject_hash === current.subject_hash) report = JSON.stringify(value.report)
      }
    } catch { /* Persist an incomplete outcome using the private claim token. */ }
    finally { this.child = null }
    await this.backend.call('evaluation.complete', { ...params, token: claim.token,
      report_json: report, error: report ? null : 'MODEL_REVIEW_INCOMPLETE' })
    return this.backend.call<EvaluationStatus>('evaluation.status', params)
  }
  async close(): Promise<void> {
    this.closing = true
    this.signal()
    await this.active?.promise.catch(() => {})
  }
}
