const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const crypto = require('node:crypto')
const { CredentialVault } = require('../dist-main/vault.cjs')
const { DesktopModels } = require('../dist-main/model-settings.cjs')

function encryption() {
  const key = crypto.randomBytes(32)
  return {
    isAsyncEncryptionAvailable: async () => true,
    getSelectedStorageBackend: () => 'test',
    encryptStringAsync: async text => { const iv = crypto.randomBytes(12); const cipher = crypto.createCipheriv('aes-256-gcm', key, iv); const encrypted = Buffer.concat([cipher.update(text), cipher.final()]); return Buffer.concat([iv, cipher.getAuthTag(), encrypted]) },
    decryptStringAsync: async data => { const cipher = crypto.createDecipheriv('aes-256-gcm', key, data.subarray(0, 12)); cipher.setAuthTag(data.subarray(12, 28)); return { result: Buffer.concat([cipher.update(data.subarray(28)), cipher.final()]).toString(), shouldReEncrypt: false } },
  }
}

test('credentials are encrypted, immutable, survive reopen and never echo in errors', async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-vault-'))
  const cipher = encryption()
  const vault = new CredentialVault(directory, cipher)
  const reference = vault.reference('a'.repeat(32), 'save-once')
  const secret = 'controlled-vault-test-key'
  await Promise.all([vault.put(reference, secret), vault.put(reference, secret)])
  const bytes = await fs.readFile(path.join(directory, reference + '.enc'))
  assert.equal(bytes.includes(secret), false)
  const reopened = new CredentialVault(directory, cipher)
  assert.equal(await reopened.get(reference), secret)
  await assert.rejects(reopened.put(reference, 'different-test-key'), error => error.code === 'REQUEST_CONFLICT' && !error.message.includes(secret))
  assert.equal(await reopened.get(reference), secret)
  assert.equal(await reopened.has('b'.repeat(32)), false)
  await assert.rejects(reopened.get('../escape'), error => error.code === 'VALIDATION_ERROR')
})

test('unavailable encryption and Linux plaintext fallback refuse credential storage', async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-vault-unavailable-'))
  for (const cipher of [{ ...encryption(), isAsyncEncryptionAvailable: async () => false },
    { ...encryption(), getSelectedStorageBackend: () => 'gnome_libsecret', encryptStringAsync: async () => Buffer.from('v10-public-key-fallback') }]) {
    const vault = new CredentialVault(directory, cipher, 'linux')
    await assert.rejects(vault.put('a'.repeat(32), 'controlled-test-key'), error => error.code === 'CREDENTIAL_UNAVAILABLE')
  }
  assert.deepEqual(await fs.readdir(directory), [])
})

test('partial or wrong-account ciphertext fails closed without replacing saved entries', async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-vault-corrupt-'))
  const reference = 'c'.repeat(32)
  const original = new CredentialVault(directory, encryption())
  await original.put(reference, 'controlled-test-key')
  const wrongAccount = new CredentialVault(directory, encryption())
  await assert.rejects(wrongAccount.get(reference), error => error.code === 'CREDENTIAL_UNAVAILABLE')
  await fs.writeFile(path.join(directory, reference + '.enc'), Buffer.from('truncated'))
  await assert.rejects(original.put(reference, 'new-controlled-key'), error => error.code === 'CREDENTIAL_UNAVAILABLE')
  assert.equal((await fs.readFile(path.join(directory, reference + '.enc'))).toString(), 'truncated')
})

test('explicit maintenance rotates only ciphertext, serializes saves and survives reopen', async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-vault-maintain-'))
  const cipher = encryption(), reference = 'd'.repeat(32), secret = 'controlled-maintenance-key'
  const vault = new CredentialVault(directory, cipher)
  await vault.put(reference, secret)
  const file = path.join(directory, reference + '.enc'), before = await fs.readFile(file)
  const decrypt = cipher.decryptStringAsync
  cipher.decryptStringAsync = async bytes => ({ ...await decrypt(bytes), shouldReEncrypt: bytes.equals(before) })
  // Ordinary reads must leave the old encrypted representation untouched.
  assert.equal(await vault.get(reference), secret)
  assert.deepEqual(await fs.readFile(file), before)
  const [updated, again] = await Promise.all([vault.maintain(reference), vault.maintain(reference), vault.put(reference, secret)])
  assert.equal(updated, true); assert.equal(again, false)
  assert.notDeepEqual(await fs.readFile(file), before)
  assert.equal((await fs.readFile(file)).includes(secret), false)
  assert.equal(await new CredentialVault(directory, cipher).get(reference), secret)
  await assert.rejects(vault.put(reference, 'different-maintenance-key'), { code: 'REQUEST_CONFLICT' })
  assert.deepEqual(await fs.readdir(directory), [reference + '.enc'])
})

test('maintenance failure preserves old ciphertext and never leaks a key or leaves temporary files', async () => {
  for (const stage of ['encrypt', 'decrypt-new', 'rename', 'linux-fallback']) {
    const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-vault-maintain-fail-'))
    const cipher = encryption(), reference = 'e'.repeat(32), secret = 'controlled-failure-key'
    // The controlled Linux cipher uses v11, while the injected replacement is v10.
    if (stage === 'linux-fallback') {
      const encrypt = cipher.encryptStringAsync, decrypt = cipher.decryptStringAsync
      cipher.encryptStringAsync = async value => Buffer.concat([Buffer.from('v11'), await encrypt(value)])
      cipher.decryptStringAsync = async bytes => decrypt(bytes.subarray(3))
    }
    const vault = new CredentialVault(directory, cipher, stage === 'linux-fallback' ? 'linux' : 'win32')
    await vault.put(reference, secret)
    const file = path.join(directory, reference + '.enc'), before = await fs.readFile(file)
    const decrypt = cipher.decryptStringAsync, encrypt = cipher.encryptStringAsync
    cipher.decryptStringAsync = async bytes => {
      if (stage === 'decrypt-new' && !bytes.equals(before)) throw new Error(secret)
      return { ...await decrypt(bytes), shouldReEncrypt: true }
    }
    cipher.encryptStringAsync = async value => {
      if (value === 'agent-studio-vault-probe') return encrypt(value)
      if (stage === 'encrypt') throw new Error(secret)
      if (stage === 'linux-fallback') return Buffer.from('v10-public-key-fallback')
      return encrypt(value)
    }
    const rename = fs.rename
    if (stage === 'rename') fs.rename = async () => { throw new Error(secret) }
    try { await assert.rejects(vault.maintain(reference), error => error.code === 'CREDENTIAL_MAINTENANCE_FAILED' && !error.message.includes(secret)) }
    finally { fs.rename = rename }
    assert.deepEqual(await fs.readFile(file), before, stage)
    assert.equal(await vault.get(reference), secret, stage)
    assert.deepEqual(await fs.readdir(directory), [reference + '.enc'])
  }
})

test('model maintenance resolves the project version without configuring a model or returning secrets', async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-vault-version-'))
  const cipher = encryption(), vault = new CredentialVault(directory, cipher), reference = 'f'.repeat(32)
  await vault.put(reference, 'controlled-version-key')
  const calls = []
  const models = new DesktopModels({ call: async (method, params) => {
    calls.push([method, params])
    if (params.project_id !== 'project' || params.version !== 1) throw Object.assign(new Error('missing'), {code:'NOT_FOUND'})
    return {configured:true,project_id:'project',version:1,credential_ref:reference}
  } }, vault)
  assert.deepEqual(await models.maintain('project', 1), {version:1,updated:false})
  await assert.rejects(models.maintain('foreign', 1), {code:'NOT_FOUND'})
  await assert.rejects(models.maintain('project', 2), {code:'NOT_FOUND'})
  assert.equal(calls.every(([method]) => method === 'models.get'), true)
})
