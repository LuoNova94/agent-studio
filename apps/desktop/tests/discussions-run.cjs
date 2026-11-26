const { spawnSync } = require('node:child_process')
const path = require('node:path')
const { privateEnvironment } = require('../dist-main/python.cjs')
const result = spawnSync(require('electron'), [path.join(__dirname,'discussions-main.cjs')], {
  env: privateEnvironment(), windowsHide: true, stdio:'inherit', timeout:70000,
})
if (result.error || result.status !== 0) process.exit(result.status || 1)
