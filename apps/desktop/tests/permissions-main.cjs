// Exercise production IPC/Preload policy APIs and render the saved settings.
// No credentials or providers are used, and no Windows security UI is automated.
const { app, BrowserWindow } = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const { Backend } = require('../dist-main/backend.cjs')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')
const root = path.resolve(__dirname, '../../..')
const parent = path.join(os.homedir(), 'AgentStudioAcceptance')
fs.mkdirSync(parent, { recursive: true })
const profile = fs.mkdtempSync(path.join(parent, 'desktop-policy-20261111-'))
process.argv.push('--data-dir=' + profile)
require('../dist-main/main.cjs')
app.whenReady().then(async () => {
  let backend
  const deadline = setTimeout(() => { process.stderr.write('Permissions acceptance timed out\n'); app.exit(1) }, 60000)
  try {
    const window = BrowserWindow.getAllWindows()[0]
    if (window.webContents.isLoading()) await new Promise(resolve => window.webContents.once('did-finish-load', resolve))
    const repo = path.join(profile, 'repo'), otherRepo = path.join(profile, 'other')
    const seed = spawnSync(pythonExecutable(privateEnvironment()), ['-B', '-c',
      'from pathlib import Path; import sys; from agent_platform.cli import fixture; fixture(Path(sys.argv[1])); fixture(Path(sys.argv[2]))', repo, otherRepo],
      { cwd: root, env: privateEnvironment(), windowsHide: true, timeout: 20000 })
    assert.equal(seed.status, 0, 'fixture initialization')
    backend = new Backend(root, path.join(profile, 'state'), [repo, otherRepo])
    const project = (await backend.call('projects.register', { repo, name:'权限验收项目', request_id:'register' })).project_id
    const other = (await backend.call('projects.register', { repo:otherRepo, name:'另一个隔离项目', request_id:'register-other' })).project_id
    const agent = (await backend.call('agents.list', { project_id:project }))[0]
    const foreign = (await backend.call('agents.list', { project_id:other }))[0]
    const invoke = (group, method, args=[]) => window.webContents.executeJavaScript(`window.agentStudio[${JSON.stringify(group)}][${JSON.stringify(method)}](...${JSON.stringify(args)})`)
    assert.equal((await invoke('projects','open',[project])).ok, true)
    const defaults = await invoke('permissions','current')
    assert.equal(defaults.ok, true)
    assert.equal(defaults.value.project.version, 0)
    assert.equal(defaults.value.environment.network_isolated, false)
    const policy = { ...defaults.value.project.policy, write_paths:['calculator.py'], read_paths:['calculator.py'] }
    const saved = await invoke('permissions','save',[policy,0,'save-project'])
    assert.equal(saved.ok,true)
    assert.equal(saved.value.project.version,1)
    assert.equal(saved.value.effective.tools.includes('git_diff'),false)
    assert.deepEqual(await invoke('permissions','save',[policy,0,'save-project']),saved)
    const member = await invoke('permissions','current',[agent.id])
    assert.equal(member.value.member.policy,null)
    const restricted = await invoke('permissions','save',[{...policy,tools:['file_read'],write_paths:[]},0,'restrict-member',agent.id])
    assert.equal(restricted.ok,true)
    assert.deepEqual(restricted.value.effective.tools,['file_read'])
    assert.deepEqual(restricted.value.effective.write_paths,[])
    const denied = await invoke('permissions','save',[{...policy,tools:['shell.execute']},1,'invalid-shell'])
    assert.equal(denied.error.code,'VALIDATION_ERROR')
    assert.equal((await invoke('permissions','current',[foreign.id])).error.code,'FORBIDDEN')
    const inherit = await invoke('permissions','save',[null,1,'inherit-member',agent.id])
    assert.equal(inherit.ok,true)
    assert.equal(inherit.value.member.version,2)
    assert.equal(inherit.value.member.policy,null)
    assert.deepEqual(inherit.value.effective.write_paths,['calculator.py'])
    await backend.close(); backend = new Backend(root,path.join(profile,'state'))
    const reloaded = await backend.call('permissions.current',{project_id:project,agent_id:agent.id})
    assert.equal(reloaded.member.version,2)
    assert.equal(reloaded.project.version,1)

    // Reload the actual production page, then only navigate to the settings view.
    // Policy changes above use the typed API, not desktop security controls.
    await window.webContents.executeJavaScript(`localStorage.setItem('project',${JSON.stringify(project)})`)
    const loaded = new Promise(resolve => window.webContents.once('did-finish-load', resolve))
    window.webContents.reload(); await loaded
    for (let tries=0; tries<100; tries++) {
      if (await window.webContents.executeJavaScript(`Boolean([...document.querySelectorAll('.view-tabs button')].find(item=>item.textContent==='模型与权限'))`)) break
      await new Promise(resolve=>setTimeout(resolve,50))
    }
    await window.webContents.executeJavaScript(`[...document.querySelectorAll('.view-tabs button')].find(item=>item.textContent==='模型与权限').click()`)
    for (let tries=0; tries<100; tries++) {
      if (await window.webContents.executeJavaScript(`document.querySelector('.permission-settings')?.textContent.includes('项目权限版本 1')`)) break
      await new Promise(resolve=>setTimeout(resolve,50))
    }
    const rendered = await window.webContents.executeJavaScript(`(() => {
      const pane=document.querySelector('.permission-settings'), body=document.querySelector('.settings-panels');
      return {text:pane?.innerText,scrollable:body.scrollHeight>body.clientHeight,fields:[...pane.querySelectorAll('textarea')].map(item=>item.value)};
    })()`)
    assert.ok(rendered.text.includes('项目权限版本 1'))
    assert.ok(rendered.text.includes('当前执行器没有网络隔离'))
    assert.equal(rendered.scrollable,true)
    assert.deepEqual(rendered.fields.slice(0,2),['calculator.py','calculator.py'])
    const evidence=path.join(root,'work','desktop-policy-20261111')
    fs.mkdirSync(evidence,{recursive:true})
    fs.writeFileSync(path.join(evidence,'rendered-settings.txt'),rendered.text)
    window.show()
    await window.webContents.executeJavaScript(`document.querySelector('.permission-settings').scrollIntoView({block:'start',behavior:'instant'})`)
    await new Promise(resolve=>setTimeout(resolve,500))
    fs.writeFileSync(path.join(evidence,'rendered-settings.png'),(await window.webContents.capturePage()).toPNG())
    await window.webContents.executeJavaScript(`(() => { const select=document.querySelector('.permission-settings select'); select.value=${JSON.stringify(agent.id)}; select.dispatchEvent(new Event('change',{bubbles:true})); })()`)
    for(let tries=0; tries<100; tries++) {
      if(await window.webContents.executeJavaScript(`document.querySelector('.permission-settings')?.textContent.includes('成员权限版本 2')`)) break
      await new Promise(resolve=>setTimeout(resolve,50))
    }
    const inheritedForm=await window.webContents.executeJavaScript(`(() => {const pane=document.querySelector('.permission-settings'); return {text:pane.innerText,inherit:pane.querySelector('form>label input').checked,disabled:pane.querySelector('fieldset').disabled};})()`)
    assert.equal(inheritedForm.inherit,true); assert.equal(inheritedForm.disabled,true)
    assert.ok(inheritedForm.text.includes('成员权限版本 2'))
    fs.writeFileSync(path.join(evidence,'rendered-member.txt'),inheritedForm.text)
    await window.webContents.executeJavaScript(`document.querySelector('.permission-settings').scrollIntoView({block:'start',behavior:'instant'})`)
    await new Promise(resolve=>setTimeout(resolve,500))
    fs.writeFileSync(path.join(evidence,'rendered-member.png'),(await window.webContents.capturePage()).toPNG())
    fs.writeFileSync(path.join(evidence,'main-verification.json'),JSON.stringify({profile,project_id:project,agent_id:agent.id,
      actual_main_preload:true,project_version:1,member_version:2,inheritance_verified:true,disabled_tool_rejected:true,
      foreign_member_rejected:true,restart_persisted:true,settings_rendered:true,scrollable:true,provider_calls:0},null,2))
    process.stdout.write(JSON.stringify({ok:true,actual_main_preload:true,project_version:1,member_version:2,settings_rendered:true,provider_calls:0})+'\n')
    clearTimeout(deadline); await backend.close(); backend=null; app.quit()
  } catch(error) {
    process.stderr.write('Permissions acceptance failed: '+error.message+'\n')
    clearTimeout(deadline); if(backend) await backend.close(); app.exit(1)
  }
})
