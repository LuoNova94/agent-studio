const { spawn } = require('node:child_process')
const path = require('node:path')
const fs = require('node:fs/promises')
const electron = require('electron')

function run(args) {
  return new Promise((resolve, reject) => {
    const child = spawn(electron, [path.join(__dirname, 'vault-native.cjs'), ...args], { windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] })
    let output = ''
    child.stdout.on('data', data => { output += data; if (output.length > 16384) child.kill() })
    child.stderr.resume()
    child.once('error', reject)
    child.once('close', code => {
      if (code !== 0) return reject(new Error('Native credential process failed'))
      try { resolve(JSON.parse(output.trim().split(/\r?\n/).find(line => line.startsWith('{')))) } catch { reject(new Error('Missing native evidence')) }
    })
  })
}
async function verify() {
  const saved = await run([])
  const reopened = await run(['--reopen=' + path.dirname(saved.evidence)])
  const evidence = JSON.parse(await fs.readFile(reopened.evidence, 'utf8'))
  if (!evidence.second_electron_process_reopened) throw new Error('Reopen not verified')
  process.stdout.write(JSON.stringify(reopened) + '\n')
}
verify().catch(() => { process.stderr.write('OS credential restart verification failed.\n'); process.exitCode = 1 })
