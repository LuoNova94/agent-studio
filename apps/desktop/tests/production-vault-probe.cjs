// Diagnostic regression seam: invoke the real Main handlers after its real
// window loads. Never inspect, log, or return plaintext credentials.
const { app, ipcMain, BrowserWindow, safeStorage } = require('electron')
const path = require('node:path')
const fs = require('node:fs/promises')
const assert = require('node:assert/strict')
const { Backend } = require('../dist-main/backend.cjs')
const handlers = new Map()
const original = ipcMain.handle.bind(ipcMain)
ipcMain.handle = (channel, handler) => { handlers.set(channel, handler); original(channel, handler) }
const profile = process.argv.find(value => value.startsWith('--profile='))?.slice('--profile='.length)
if (!profile) throw new Error('profile required')
process.argv.push('--data-dir=' + profile)
app.on('browser-window-created', (_event, window) => { window.show = () => {} })
require('../dist-main/main.cjs')
app.whenReady().then(async () => {
  try {
    const window = BrowserWindow.getAllWindows()[0]
    if (window.webContents.isLoading()) await new Promise(resolve => window.webContents.once('did-finish-load', resolve))
    const event = { sender: window.webContents, senderFrame: window.webContents.mainFrame }
    const listed = await handlers.get('projects:list')(event)
    const project = listed.value[0].id
    await handlers.get('projects:open')(event, { id: project })
    const config = await handlers.get('models:current')(event, {})
    const backend = new Backend(path.resolve(__dirname, '../../..'), path.join(profile, 'state'))
    let rawDecryptable = false, bindingMatches = false, credentialPresent = false, maintenance
    try {
      const saved = await backend.call('models.current', { project_id: project })
      const file = path.join(profile, 'credentials', saved.credential_ref + '.enc')
      const bytes = await fs.readFile(file)
      credentialPresent = true
      const initial = await safeStorage.decryptStringAsync(bytes), decoded = JSON.parse(initial.result)
      rawDecryptable = true
      bindingMatches = decoded.reference === saved.credential_ref && typeof decoded.key === 'string' && !!decoded.key
      const call = () => window.webContents.executeJavaScript(`window.agentStudio.models.maintain(${saved.version})`)
      const first = await call()
      assert.deepEqual(first, {ok:true,value:{version:saved.version,updated:initial.shouldReEncrypt}})
      const originalDecrypt = safeStorage.decryptStringAsync.bind(safeStorage)
      // Windows need not request rotation today. Force only the decision flag
      // for this private fixture; encryption/decryption still use the actual OS.
      const before = await fs.readFile(file)
      safeStorage.decryptStringAsync = async value => ({...await originalDecrypt(value),shouldReEncrypt:value.equals(before)})
      let forced
      try { forced = await call() } finally { safeStorage.decryptStringAsync = originalDecrypt }
      assert.deepEqual(forced, {ok:true,value:{version:saved.version,updated:true}})
      const after = await fs.readFile(file)
      assert.notDeepEqual(after, before)
      assert.equal((await originalDecrypt(after)).result, initial.result)
      assert.deepEqual(await backend.call('models.current', {project_id:project}), saved)
      const invalid = await window.webContents.executeJavaScript('window.agentStudio.models.maintain(0)')
      assert.equal(invalid.error?.code, 'VALIDATION_ERROR')
      const missing = await window.webContents.executeJavaScript(`window.agentStudio.models.maintain(${saved.version + 1})`)
      assert.equal(missing.ok, false)
      assert.deepEqual(await fs.readFile(file), after)
      maintenance = {system_requested_rotation:initial.shouldReEncrypt,actual_preload:true,controlled_rotation_with_os_cipher:true,
        same_plaintext_and_reference:true,model_metadata_unchanged:true,invalid_and_missing_version_refused:true}
    } finally { await backend.close() }
    process.stdout.write(JSON.stringify({ ok: config.ok && config.value.credential_available === true,
      configured: config.value?.configured, credential_available: config.value?.credential_available,
      encryption_available: config.value?.encryption_available, model_version: config.value?.version,
      data_path_matches: path.resolve(app.getPath('userData')) === path.resolve(profile),
      credential_file_present: credentialPresent, raw_cipher_decryptable: rawDecryptable, binding_matches: bindingMatches, maintenance }) + '\n')
  } catch (error) {
    process.stdout.write(JSON.stringify({ ok: false, code: error.code ?? error.name }) + '\n')
  } finally { app.quit() }
})
