const { spawnSync } = require('node:child_process')
const path = require('node:path')
const electron = require('electron')
const { privateEnvironment } = require('../dist-main/python.cjs')
for (const file of ['permissions-main.cjs','permissions-reopen.cjs']) {
  const result=spawnSync(electron,[path.join(__dirname,file)],{env:privateEnvironment(),windowsHide:true,stdio:'inherit',timeout:70000})
  if(result.error || result.status!==0) process.exit(result.status || 1)
}
