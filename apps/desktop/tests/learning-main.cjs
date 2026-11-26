// Real isolated Main/Preload boundary, using only an offline restored fixture.
const {app,BrowserWindow,ipcMain}=require('electron')
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),{spawnSync}=require('node:child_process')
const {privateEnvironment,pythonExecutable}=require('../dist-main/python.cjs')
const root=path.resolve(__dirname,'../../..'),profile=fs.mkdtempSync(path.join(os.tmpdir(),'studio-learning-main-'))
const source=process.env.AGENT_STUDIO_LEARNING_SNAPSHOT
assert.ok(source,'AGENT_STUDIO_LEARNING_SNAPSHOT must identify the offline desktop snapshot')
const prepared=spawnSync(pythonExecutable(privateEnvironment()),['-B','-c',`import json,sys
from pathlib import Path
from agent_platform.snapshots import SnapshotService
SnapshotService.restore(Path(sys.argv[1]),Path(sys.argv[2]))
print((Path(sys.argv[1]).parent/'ids.json').read_text(encoding='utf-8'))`,source,path.join(profile,'state')],{cwd:root,env:privateEnvironment(),encoding:'utf8',windowsHide:true,timeout:30000})
assert.equal(prepared.status,0,prepared.stderr)
const ids=JSON.parse(prepared.stdout)
process.argv.push('--data-dir='+profile)
const handlers=new Map(),original=ipcMain.handle.bind(ipcMain)
ipcMain.handle=(channel,handler)=>{handlers.set(channel,handler);original(channel,handler)}
app.on('browser-window-created',(_event,window)=>{window.show=()=>{}})
require('../dist-main/main.cjs')
app.whenReady().then(async()=>{
  let foreign,failed=false
  const timer=setTimeout(()=>app.exit(1),60000)
  try{
    const window=BrowserWindow.getAllWindows()[0]
    if(window.webContents.isLoading())await new Promise(resolve=>window.webContents.once('did-finish-load',resolve))
    const invoke=(method,args=[])=>window.webContents.executeJavaScript(`window.agentStudio.learning[${JSON.stringify(method)}](...${JSON.stringify(args)})`)
    assert.equal((await window.webContents.executeJavaScript(`window.agentStudio.projects.open(${JSON.stringify(ids.project_id)})`)).ok,true)
    const list=await invoke('list',[0]);assert.equal(list.ok,true);assert.equal(list.value.length,3)
    const active=await invoke('get',[ids.active_id]);assert.equal(active.ok,true);assert.equal(active.value.effective_status,'active')
    const degraded=await invoke('get',[ids.degraded_id]);assert.equal(degraded.ok,true);assert.equal(degraded.value.effective_status,'degraded')
    const usage=await invoke('usage',[ids.active_id,0]);assert.equal(usage.ok,true);assert.equal(usage.value[0].run_id,ids.usage_run)
    const match=await invoke('match',[ids.active_id,ids.negative_task]);assert.equal(match.ok,true);assert.equal(match.value.applies,false)
    const checked=await invoke('validate',[ids.candidate_id,[ids.positive_task],[ids.negative_task],1,'main-validate'])
    assert.equal(checked.ok,true);assert.equal(checked.value.status,'validated')
    const stale=await invoke('activate',[ids.candidate_id,'0'.repeat(64),2,'过期验证','main-stale'])
    assert.equal(stale.ok,false);assert.equal(stale.error.code,'APPROVAL_STALE')
    const approved=await invoke('activate',[ids.candidate_id,checked.value.validation.hash,2,'已审阅准确验证','main-activate'])
    assert.equal(approved.ok,true);assert.equal(approved.value.status,'active')
    assert.deepEqual(await invoke('activate',[ids.candidate_id,checked.value.validation.hash,2,'已审阅准确验证','main-activate']),approved)
    const retired=await invoke('retire',[ids.candidate_id,3,'主进程离线验收结束后撤下','main-retire'])
    assert.equal(retired.ok,true);assert.equal(retired.value.status,'retired')
    const falseUse=await invoke('feedback',[ids.candidate_id,ids.source_run,ids.source_evaluation,'helpful','未经使用的反馈',4,'main-forged-use'])
    assert.equal(falseUse.ok,false);assert.equal(falseUse.error.code,'FORBIDDEN')
    assert.equal(await window.webContents.executeJavaScript("typeof window.agentStudio.learning.complete"),'undefined')
    foreign=new BrowserWindow({show:false,webPreferences:{sandbox:true,contextIsolation:true,nodeIntegration:false}})
    await foreign.loadURL(window.webContents.getURL())
    let denials=0
    for(const [channel,handler]of handlers)if(channel.startsWith('learning:')){
      assert.equal((await handler({sender:foreign.webContents,senderFrame:foreign.webContents.mainFrame},{})).error.code,'FORBIDDEN');denials++
    }
    assert.equal(denials,11)
    const event={sender:window.webContents,senderFrame:window.webContents.mainFrame}
    assert.equal((await handlers.get('learning:get')(event,{id:ids.active_id,project_id:'forged'})).error.code,'VALIDATION_ERROR')
    assert.equal((await handlers.get('learning:activate')(event,{id:ids.candidate_id,validationHash:'a'.repeat(64),version:4,reason:'forged',requestId:'forged',permissions:['write']})).error.code,'VALIDATION_ERROR')
    process.stdout.write(JSON.stringify({ok:true,actual_main_preload:true,foreign_window_denials:denials,
      exact_activation:true,idempotent_activation:true,usage_and_counterexample:true,forged_authority_rejected:true,provider_calls:0})+'\n')
  }catch(error){failed=true;process.stderr.write((error.stack??error.message)+'\n')}
  finally{clearTimeout(timer);if(foreign&&!foreign.isDestroyed())foreign.destroy();failed?app.exit(1):app.quit()}
})
