const { spawnSync } = require('node:child_process')
const path = require('node:path')
const env = {}
for (const [name, value] of Object.entries(process.env)) if (['PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'LANG', 'LC_ALL'].includes(name.toUpperCase())) env[name] = value
env.PYTHONUTF8 = '1'; env.PYTHONDONTWRITEBYTECODE = '1'
const args = [...(process.platform === 'win32' ? ['-3.11'] : []), '-B', path.resolve(__dirname, '../../../scripts/generate_requests.py'), ...process.argv.slice(2)]
const result = spawnSync(process.platform === 'win32' ? 'py' : 'python3', args, { env, windowsHide: true, stdio: 'inherit' })
if (result.error) process.stderr.write('Python 3.11+ is required to verify request contracts.\n')
process.exitCode = result.status ?? 1
