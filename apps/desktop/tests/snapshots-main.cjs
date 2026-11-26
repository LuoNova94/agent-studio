// Exercise the production Main/Preload and real snapshot CLI with isolated profiles.
const {app,BrowserWindow,dialog,ipcMain}=require('electron')
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path')
const {spawnSync}=require('node:child_process')
const {Backend}=require('../dist-main/backend.cjs')
const {privateEnvironment,pythonExecutable}=require('../dist-main/python.cjs')
const root=path.resolve(__dirname,'../../..'),home=fs.mkdtempSync(path.join(os.tmpdir(),'studio-snapshots-'))
const profile=path.join(home,'当前 工作区'),target=path.join(home,'备份 与恢复')
fs.mkdirSync(target)
const source=process.env.AGENT_STUDIO_SNAPSHOT_FIXTURE
assert.ok(source,'AGENT_STUDIO_SNAPSHOT_FIXTURE must specify an offline fixture')
const seed=spawnSync(pythonExecutable(privateEnvironment()),['-B','-m','agent_platform','snapshot-restore',
  '--snapshot',source,'--target',path.join(profile,'state')],{cwd:root,env:privateEnvironment(),encoding:'utf8',windowsHide:true,timeout:65000})
assert.equal(seed.status,0,seed.stderr)
const externalRepo=path.join(home,'外部 项目')
const registration=spawnSync(pythonExecutable(privateEnvironment()),['-B','-c',`import sys
from pathlib import Path
from agent_platform.cli import fixture
from agent_platform.storage import Store
repo=Path(sys.argv[1]); fixture(repo)
store=Store(Path(sys.argv[2])); store.project(repo,'外部项目'); store.close()`,externalRepo,path.join(profile,'state')],
  {cwd:root,env:privateEnvironment(),encoding:'utf8',windowsHide:true,timeout:30000})
assert.equal(registration.status,0,registration.stderr)

const selections=[],handlers=new Map(),confirmations=[]
const realQuit=app.quit.bind(app),realHandle=ipcMain.handle.bind(ipcMain)
let relaunch,quitRequested=false
dialog.showOpenDialog=async()=>{
  assert.ok(selections.length,'unexpected directory picker')
  const selected=selections.shift()
  return selected?{canceled:false,filePaths:[selected]}:{canceled:true,filePaths:[]}
}
dialog.showMessageBox=async()=>{assert.ok(confirmations.length);return{response:confirmations.shift()}}
app.relaunch=options=>{relaunch=options}
app.quit=()=>{quitRequested=true}
ipcMain.handle=(channel,handler)=>{handlers.set(channel,handler);realHandle(channel,handler)}
process.argv.push('--data-dir='+profile)
app.on('browser-window-created',(_event,window)=>{window.show=()=>{}})
require('../dist-main/main.cjs')

app.whenReady().then(async()=>{
  const timer=setTimeout(()=>app.exit(1),135000)
  let foreign,restoredBackend,failed=false
  try{
    const window=BrowserWindow.getAllWindows()[0]
    if(window.webContents.isLoading())await new Promise(resolve=>window.webContents.once('did-finish-load',resolve))
    const evaluate=code=>window.webContents.executeJavaScript(code)
    assert.equal(await evaluate('typeof window.agentStudio.snapshots?.create'),'function','桌面需要备份入口')
    const invoke=method=>evaluate(`window.agentStudio.snapshots[${JSON.stringify(method)}]()`)
    const original=await evaluate('window.agentStudio.projects.list()')
    assert.equal(original.ok,true)
    const info=await evaluate('window.agentStudio.system.info()')
    assert.equal(info.value.data_path,path.join(profile,'state'))

    selections.push(null)
    assert.deepEqual(await invoke('create'),{ok:true,value:null})
    selections.push(externalRepo)
    assert.equal((await invoke('create')).error.code,'INVALID_SNAPSHOT_DESTINATION')
    selections.push(target)
    const backup=await invoke('create')
    assert.equal(backup.ok,true,JSON.stringify(backup.error))
    assert.equal(path.dirname(backup.value.path),target)
    assert.equal(backup.value.projects,original.value.length)
    assert.ok(backup.value.runs>0)
    assert.ok(fs.existsSync(path.join(backup.value.path,'manifest.sha256')))
    selections.push(backup.value.path)
    assert.equal((await invoke('create')).error.code,'INVALID_SNAPSHOT_DESTINATION')
    selections.push(backup.value.path)
    assert.equal(await evaluate(`(() => {
      const sidebarButton = [...document.querySelectorAll('.sidebar-link')].find(item => item.textContent.includes('本地备份与恢复'))
      sidebarButton.click()
      return true
    })()`),true)
    const until=async code=>{
      for(let attempt=0;attempt<250;attempt++){
        const result=await evaluate(code)
        if(result)return result
        await new Promise(resolve=>setTimeout(resolve,30))
      }
      throw new Error('snapshot panel did not reach its expected state')
    }
    await until(`(() => {
      const button = [...document.querySelectorAll('.snapshot-panel button')].find(item => item.textContent === '校验备份' && !item.disabled)
      if(!button)return false
      button.click()
      return true
    })()`)
    const visible=await until(`document.querySelector('.snapshot-summary')?.innerText.includes('校验通过') && document.querySelector('.snapshot-summary code').textContent`)
    assert.equal(visible,backup.value.path)

    selections.push(backup.value.path,path.join(externalRepo,'.git'))
    assert.equal((await invoke('restore')).error.code,'INVALID_SNAPSHOT_DESTINATION')
    selections.push(backup.value.path,target)
    const restored=await invoke('restore')
    assert.equal(restored.ok,true,JSON.stringify(restored.error))
    assert.notEqual(restored.value.path,profile)
    assert.notEqual(restored.value.path,backup.value.path)
    assert.equal(restored.value.runs,backup.value.runs)
    const project=original.value.find(project=>project.name!=='外部项目').id
    restoredBackend=new Backend(root,path.join(restored.value.path,'state'))
    const projects=await restoredBackend.call('projects.list')
    assert.ok(projects.some(item=>item.id===project))
    const tasks=await restoredBackend.call('tasks.list',{project_id:project})
    const evaluations=(await Promise.all(tasks.flatMap(task=>task.runs.map(run=>
      restoredBackend.call('evaluation.history',{project_id:project,run_id:run.id,after:0}))))).flat()
    assert.ok(evaluations.some(item=>item.valid&&item.result?.verdict==='pass'))
    assert.equal((await evaluate('window.agentStudio.system.info()')).value.data_path,info.value.data_path)
    assert.ok(fs.existsSync(path.join(profile,'state','state.sqlite')))

    fs.writeFileSync(path.join(backup.value.path,'manifest.sha256'),'tampered\n')
    selections.push(backup.value.path)
    assert.equal((await invoke('verify')).ok,false)
    selections.push(backup.value.path,target)
    assert.equal((await invoke('restore')).ok,false)
    assert.equal(fs.readdirSync(target).length,2)

    const event={sender:window.webContents,senderFrame:window.webContents.mainFrame}
    assert.equal((await handlers.get('snapshots:restore')(event,{path:target})).error.code,'VALIDATION_ERROR')
    foreign=new BrowserWindow({show:false,webPreferences:{sandbox:true,contextIsolation:true,nodeIntegration:false}})
    await foreign.loadURL(window.webContents.getURL())
    for(const action of ['create','verify','restore','open']){
      assert.equal((await handlers.get(`snapshots:${action}`)({sender:foreign.webContents,senderFrame:foreign.webContents.mainFrame},{})).error.code,'FORBIDDEN')
    }

    selections.push(restored.value.path);confirmations.push(1)
    assert.deepEqual(await invoke('open'),{ok:true,value:null})
    assert.equal(relaunch,undefined)
    const incomplete=path.join(home,'未完成恢复')
    fs.mkdirSync(path.join(incomplete,'state'),{recursive:true})
    fs.copyFileSync(path.join(profile,'state','state.sqlite'),path.join(incomplete,'state','state.sqlite'))
    selections.push(incomplete)
    assert.equal((await invoke('open')).error.code,'INVALID_WORKSPACE')
    fs.copyFileSync(path.join(restored.value.path,'restore-complete'),path.join(incomplete,'restore-complete'))
    selections.push(incomplete)
    assert.equal((await invoke('open')).error.code,'WORKSPACE_MOVED')
    selections.push(restored.value.path);confirmations.push(0)
    assert.deepEqual(await invoke('open'),{ok:true,value:null})
    await new Promise(resolve=>setTimeout(resolve,35))
    assert.deepEqual(relaunch.args,[app.getAppPath(),'--data-dir='+restored.value.path])
    assert.equal(quitRequested,true)
    assert.equal(selections.length,0)
    process.stdout.write(JSON.stringify({ok:true,main_preload:true,projects:backup.value.projects,runs:backup.value.runs,
      tamper_rejected:true,restored_evaluation:true,separate_profile:true,provider_calls:0,restored_profile:restored.value.path})+'\n')
  }catch(error){failed=true;process.stderr.write((error.stack??error.message)+'\n')}
  finally{
    clearTimeout(timer)
    if(foreign&&!foreign.isDestroyed())foreign.destroy()
    await restoredBackend?.close()
    app.quit=realQuit
    failed?app.exit(1):realQuit()
  }
})
