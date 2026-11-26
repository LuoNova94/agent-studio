const { spawn } = require('node:child_process')
const path = require('node:path')
const electron = require('electron')
const fs = require('node:fs/promises')
const { spawnSync } = require('node:child_process')
const os = require('node:os')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')
function run(args) {
  return new Promise((resolve, reject) => {
    const child = spawn(electron, args, { cwd: path.resolve(__dirname, '..'), windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] })
    let output = ''
    child.stdout.on('data', data => { output += data; if (output.length > 16384) child.kill() })
    child.stderr.resume()
    child.once('error', reject)
    child.once('close', code => {
      if (code !== 0) return reject(new Error('credential process failed'))
      try { resolve(JSON.parse(output.trim().split(/\r?\n/).find(line => line.startsWith('{')))) } catch { reject(new Error('missing credential result')) }
    })
  })
}
async function verify() {
  const source = process.argv.find(value => value.startsWith('--source='))?.slice('--source='.length)
  let profile, standalone
  if (source) {
    profile = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-vault-diagnostic-'))
    await fs.mkdir(path.join(profile, 'browser')); await fs.mkdir(path.join(profile, 'credentials')); await fs.mkdir(path.join(profile, 'state'))
    try { await fs.copyFile(path.join(source, 'browser', 'Local State'), path.join(profile, 'browser', 'Local State')) }
    catch (error) { if (error.code !== 'ENOENT') throw error }
    for (const file of await fs.readdir(path.join(source, 'credentials'))) if (file.endsWith('.enc')) await fs.copyFile(path.join(source, 'credentials', file), path.join(profile, 'credentials', file))
    const env = privateEnvironment()
    const copied = spawnSync(pythonExecutable(env), ['-B', '-c', 'import sqlite3,sys; source=sqlite3.connect(sys.argv[1]); target=sqlite3.connect(sys.argv[2]); source.backup(target); target.close(); source.close()', path.join(source, 'state', 'state.sqlite'), path.join(profile, 'state', 'state.sqlite')], { env, windowsHide: true, encoding: 'utf8', timeout: 10000 })
    if (copied.status !== 0) throw new Error('diagnostic state copy failed')
  } else {
    const seed = await run([path.join(__dirname, 'vault-native.cjs')])
    profile = path.dirname(seed.evidence)
    standalone = await run([path.join(__dirname, 'vault-native.cjs'), '--reopen=' + profile])
  }
  const production = await run([path.join(__dirname, 'production-vault-probe.cjs'), '--profile=' + profile])
  const after = !source && production.ok ? await run([path.join(__dirname, 'vault-native.cjs'), '--reopen=' + profile]) : null
  const evidence = { profile, copied_source: source ?? null, standalone_reopen: standalone?.ok ?? null, post_maintenance_reopen: after?.ok ?? null, production }
  await fs.writeFile(path.join(profile, 'production-probe.json'), JSON.stringify(evidence, null, 2))
  process.stdout.write(JSON.stringify(evidence) + '\n')
  if (!production.ok) process.exitCode = 1
}
verify().catch(() => { process.stderr.write('Production credential probe failed; no request data logged.\n'); process.exitCode = 1 })
