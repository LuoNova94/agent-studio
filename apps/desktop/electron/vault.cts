import { createHash, randomUUID } from 'node:crypto'
import { promises as fs } from 'node:fs'
import path from 'node:path'

interface Encryption {
  isAsyncEncryptionAvailable(): Promise<boolean>
  encryptStringAsync(value: string): Promise<Buffer>
  decryptStringAsync(value: Buffer): Promise<{ result: string; shouldReEncrypt: boolean }>
}
const failure = (code: string, message: string) => Object.assign(new Error(message), { code })

// Entries are immutable: changing a key creates a new reference. Restoring a
// database requires explicitly supplying its missing credentials on this machine.
export class CredentialVault {
  private writes: Promise<unknown> = Promise.resolve()
  constructor(private directory: string, private encryption: Encryption, private platform = process.platform) {}

  reference(project: string, request: string): string {
    if (typeof project !== 'string' || !/^[0-9a-f]{32}$/.test(project) || typeof request !== 'string' || !request.trim() || request.length > 200) throw failure('VALIDATION_ERROR', '凭据请求无效')
    return createHash('sha256').update(JSON.stringify([project, request])).digest('hex').slice(0, 32)
  }
  private file(reference: string): string {
    if (typeof reference !== 'string' || !/^[0-9a-f]{32}$/.test(reference)) throw failure('VALIDATION_ERROR', '凭据引用无效')
    return path.join(this.directory, reference + '.enc')
  }
  async available(): Promise<boolean> {
    try {
      if (!await this.encryption.isAsyncEncryptionAvailable()) return false
      // The synchronous backend label does not describe the async provider.
      // Chromium's async POSIX fallback uses a public constant key and tag v10.
      return this.platform !== 'linux' || this.protectedCiphertext(await this.encryption.encryptStringAsync('agent-studio-vault-probe'))
    }
    catch { return false }
  }
  private protectedCiphertext(bytes: Buffer): boolean { return this.platform !== 'linux' || (bytes.length > 3 && bytes.subarray(0, 3).toString('ascii') !== 'v10') }
  async has(reference: string): Promise<boolean> {
    try { await this.get(reference); return true } catch { return false }
  }
  async get(reference: string): Promise<string> {
    return (await this.read(reference)).key
  }
  private async read(reference: string): Promise<{ key: string; stored: Buffer; shouldReEncrypt: boolean }> {
    const file = this.file(reference)
    if (!await this.available()) throw failure('CREDENTIAL_UNAVAILABLE', '系统加密保管暂不可用，请稍后重试')
    try {
      const stored = await fs.readFile(file)
      if (stored.length > 32_768 || !this.protectedCiphertext(stored)) throw new Error('unsafe ciphertext')
      const decoded = await this.encryption.decryptStringAsync(stored)
      const value = JSON.parse(decoded.result)
      if (value.reference !== reference || typeof value.key !== 'string' || !value.key) throw new Error('format')
      return { key: value.key, stored, shouldReEncrypt: decoded.shouldReEncrypt }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') throw failure('CREDENTIAL_MISSING', '此电脑缺少该版本的密钥，请重新连接凭据')
      throw failure('CREDENTIAL_UNAVAILABLE', '无法解密已保存的密钥，请检查当前系统账户')
    }
  }
  maintain(reference: string): Promise<boolean> {
    const operation = this.writes.then(() => this.reencrypt(reference))
    this.writes = operation.catch(() => {})
    return operation
  }
  private async reencrypt(reference: string): Promise<boolean> {
    const current = await this.read(reference)
    if (!current.shouldReEncrypt) return false
    const file = this.file(reference), temporary = path.join(this.directory, randomUUID() + '.tmp')
    try {
      const encrypted = await this.encryption.encryptStringAsync(JSON.stringify({ reference, key: current.key }))
      if (encrypted.length > 32_768 || !this.protectedCiphertext(encrypted)) throw new Error('unsafe ciphertext')
      // Verify the replacement before publishing it; plaintext never leaves Main.
      const verified = JSON.parse((await this.encryption.decryptStringAsync(encrypted)).result)
      if (verified.reference !== reference || verified.key !== current.key) throw new Error('format')
      const stream = await fs.open(temporary, 'wx', 0o600)
      try { await stream.writeFile(encrypted); await stream.sync() } finally { await stream.close() }
      if (!(await fs.readFile(file)).equals(current.stored)) throw new Error('entry changed')
      // Publish the fully written cipher atomically; any earlier failure leaves
      // the original readable entry in place. Ordinary reads never rewrite it.
      await fs.rename(temporary, file)
      return true
    } catch {
      throw failure('CREDENTIAL_MAINTENANCE_FAILED', '加密维护未完成，原凭据已保留，请稍后重试')
    } finally { await fs.unlink(temporary).catch(() => {}) }
  }
  put(reference: string, key: string): Promise<void> {
    const operation = this.writes.then(() => this.write(reference, key))
    this.writes = operation.catch(() => {})
    return operation
  }
  private async write(reference: string, key: string): Promise<void> {
    const file = this.file(reference)
    if (typeof key !== 'string' || key.length < 8 || key.length > 4096 || /[\s\x00-\x1f\x7f]/.test(key)) throw failure('VALIDATION_ERROR', '密钥格式无效')
    if (!await this.available()) throw failure('CREDENTIAL_UNAVAILABLE', '系统加密保管不可用，未保存密钥')
    try {
      if ((await fs.stat(file)).isFile()) {
        if (await this.get(reference) !== key) throw failure('REQUEST_CONFLICT', '同一凭据保存请求的密钥已改变，请发起新设置')
        return
      }
    } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
    await fs.mkdir(this.directory, { recursive: true, mode: 0o700 })
    const temporary = path.join(this.directory, randomUUID() + '.tmp')
    try {
      const encrypted = await this.encryption.encryptStringAsync(JSON.stringify({ reference, key }))
      if (!this.protectedCiphertext(encrypted)) throw new Error('unsafe ciphertext')
      const stream = await fs.open(temporary, 'wx', 0o600)
      try { await stream.writeFile(encrypted); await stream.sync() } finally { await stream.close() }
      // link publishes a fully written entry and refuses to overwrite an existing
      // reference, even if a second process races with this one.
      await fs.link(temporary, file)
    } catch {
      throw failure('CREDENTIAL_SAVE_FAILED', '密钥未能安全保存，请重试')
    } finally { await fs.unlink(temporary).catch(() => {}) }
  }
}
