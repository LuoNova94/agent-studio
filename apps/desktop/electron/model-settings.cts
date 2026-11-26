import type { Backend } from './backend.cjs'
import { CredentialVault } from './vault.cjs'

interface Config { configured: boolean; project_id: string; version: number; provider?: string; model?: string; credential_ref?: string }

export class DesktopModels {
  constructor(private backend: Backend, private vault: CredentialVault) {}
  private async publicConfig(config: Config) {
    return { configured: config.configured, version: config.version, provider: config.provider ?? null, model: config.model ?? null,
      credential_available: !!config.credential_ref && await this.vault.has(config.credential_ref), encryption_available: await this.vault.available() }
  }
  async current(project: string) { return this.publicConfig(await this.backend.call<Config>('models.current', { project_id: project })) }
  async save(project: string, model: unknown, key: unknown, version: unknown, request: unknown) {
    if (typeof model !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$/.test(model) || typeof key !== 'string' || !Number.isInteger(version) || (version as number) < 0 || typeof request !== 'string' || !request.trim() || request.length > 200) throw Object.assign(new Error('模型设置字段无效'), { code: 'VALIDATION_ERROR' })
    const reference = key ? this.vault.reference(project, request) :
      (await this.backend.call<Config>('models.get', { project_id: project, version })).credential_ref!
    if (key) await this.vault.put(reference, key)
    else await this.vault.get(reference)
    return this.publicConfig(await this.backend.call<Config>('models.configure', { project_id: project, model, credential_ref: reference, expected_version: version, request_id: request }))
  }
  async reconnect(project: string, version: unknown, key: unknown) {
    if (!Number.isInteger(version) || (version as number) < 1 || typeof key !== 'string') throw Object.assign(new Error('凭据版本或密钥无效'), { code: 'VALIDATION_ERROR' })
    const config = await this.backend.call<Config>('models.get', { project_id: project, version })
    await this.vault.put(config.credential_ref!, key)
    return this.publicConfig(config)
  }
  async maintain(project: string, version: number) {
    const config = await this.backend.call<Config>('models.get', { project_id: project, version })
    return { version, updated: await this.vault.maintain(config.credential_ref!) }
  }
}
