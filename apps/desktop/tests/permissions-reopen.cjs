// A fresh production Main must read the prior process's saved policy versions.
const { app, BrowserWindow } = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const root = path.resolve(__dirname,'../../..')
const evidence = path.join(root,'work','desktop-policy-20261111','main-verification.json')
const record = JSON.parse(fs.readFileSync(evidence,'utf8'))
process.argv.push('--data-dir='+record.profile)
app.on('browser-window-created',(_event,window)=>{window.show=()=>{}})
require('../dist-main/main.cjs')
app.whenReady().then(async()=>{
  const deadline=setTimeout(()=>app.exit(1),30000)
  try {
    const window=BrowserWindow.getAllWindows()[0]
    if(window.webContents.isLoading()) await new Promise(resolve=>window.webContents.once('did-finish-load',resolve))
    const opened=await window.webContents.executeJavaScript(`window.agentStudio.projects.open(${JSON.stringify(record.project_id)})`)
    assert.equal(opened.ok,true)
    const project=await window.webContents.executeJavaScript('window.agentStudio.permissions.current()')
    assert.equal(project.ok,true); assert.equal(project.value.agent_id,null); assert.equal(project.value.project.version,1)
    const member=await window.webContents.executeJavaScript(`window.agentStudio.permissions.current(${JSON.stringify(record.agent_id)})`)
    assert.equal(member.ok,true); assert.equal(member.value.member.version,2); assert.equal(member.value.member.policy,null)
    assert.deepEqual(member.value.effective.read_paths,['calculator.py'])
    assert.deepEqual(member.value.effective.write_paths,['calculator.py'])
    assert.equal(member.value.environment.network_isolated,false)
    record.standalone_main_reopen=true
    fs.writeFileSync(evidence,JSON.stringify(record,null,2))
    process.stdout.write(JSON.stringify({ok:true,standalone_main_reopen:true,project_version:1,member_version:2,provider_calls:0})+'\n')
    clearTimeout(deadline); app.quit()
  } catch(error) {clearTimeout(deadline); process.stderr.write('Permission reopen failed: '+error.message+'\n'); app.exit(1)}
})
