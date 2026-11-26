// Actual Main/Preload boundary against an isolated restored offline fixture.
const { app, BrowserWindow, ipcMain } = require('electron')
const assert = require('node:assert/strict'), fs = require('node:fs'), os = require('node:os'), path = require('node:path')
const { spawnSync } = require('node:child_process')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')
const root = path.resolve(__dirname,'../../..'), profile = fs.mkdtempSync(path.join(os.tmpdir(),'studio-evaluation-main-'))
const source = process.env.AGENT_STUDIO_EVALUATION_SNAPSHOT
assert.ok(source,'AGENT_STUDIO_EVALUATION_SNAPSHOT must identify an offline acceptance snapshot')
const prepared = spawnSync(pythonExecutable(privateEnvironment()), ['-B','-c',`import json,sys
from pathlib import Path
from agent_platform.settings import ModelSettings
from agent_platform.snapshots import SnapshotService
from agent_platform.storage import Store
SnapshotService.restore(Path(sys.argv[1]),Path(sys.argv[2]))
s=Store(Path(sys.argv[2]));row=s.db.execute("SELECT project_id,run_id,id FROM evaluation_requests WHERE parent_id IS NOT NULL").fetchone()
model=ModelSettings(s);version=model.current(row['project_id'])['version']
configured=model.configure(row['project_id'],'offline-fixture','f'*32,version,'desktop-check-fixture-config')
print(json.dumps({**dict(row),'model_version':configured['version']}));s.close()`,source,path.join(profile,'state')],{cwd:root,env:privateEnvironment(),encoding:'utf8',windowsHide:true,timeout:30000})
assert.equal(prepared.status,0,prepared.stderr)
const ids = JSON.parse(prepared.stdout)
process.argv.push('--data-dir='+profile)
const handlers=new Map(),original=ipcMain.handle.bind(ipcMain)
ipcMain.handle=(channel,handler)=>{handlers.set(channel,handler);original(channel,handler)}
app.on('browser-window-created',(_event,window)=>{window.show=()=>{}})
require('../dist-main/main.cjs')
app.whenReady().then(async()=>{
  let foreign,failed=false
  const timeout=setTimeout(()=>app.exit(1),105000)
  try{
    const window=BrowserWindow.getAllWindows()[0]
    if(window.webContents.isLoading())await new Promise(resolve=>window.webContents.once('did-finish-load',resolve))
    const invoke=(method,args=[])=>window.webContents.executeJavaScript(`window.agentStudio.evaluation[${JSON.stringify(method)}](...${JSON.stringify(args)})`)
    assert.equal((await window.webContents.executeJavaScript(`window.agentStudio.projects.open(${JSON.stringify(ids.project_id)})`)).ok,true)
    const history=await invoke('history',[ids.run_id,0]);assert.equal(history.ok,true)
    assert.equal(history.value.length,4)
    const appeal=await invoke('status',[ids.id]);assert.equal(appeal.ok,true)
    assert.equal(appeal.value.effective_verdict,'pass');assert.ok(appeal.value.parent_id)
    const evidence=await invoke('evidence',[ids.id,'code',0]);assert.equal(evidence.ok,true)
    assert.equal(evidence.value.subject_hash,appeal.value.subject_hash);assert.match(evidence.value.content,/test_calculator.py/)
    assert.equal(await window.webContents.executeJavaScript("typeof window.agentStudio.evaluation.complete"),'undefined')
    foreign=new BrowserWindow({show:false,webPreferences:{sandbox:true,contextIsolation:true,nodeIntegration:false}})
    await foreign.loadURL(window.webContents.getURL())
    let denials=0
    for(const [channel,handler]of handlers)if(channel.startsWith('evaluation:')){
      assert.equal((await handler({sender:foreign.webContents,senderFrame:foreign.webContents.mainFrame},{})).error.code,'FORBIDDEN');denials++
    }
    assert.equal(denials,5)
    const event={sender:window.webContents,senderFrame:window.webContents.mainFrame}
    assert.equal((await handlers.get('evaluation:status')(event,{id:ids.id,project_id:'forged'})).error.code,'VALIDATION_ERROR')
    assert.equal((await handlers.get('evaluation:start')(event,{runId:ids.run_id,modelVersion:1,checks:['tests'],parentId:null,reason:null,requestId:'forged',report:{verdict:'pass'}})).error.code,'VALIDATION_ERROR')
    assert.deepEqual(await invoke('history',[ids.run_id,0]),history)
    const python=pythonExecutable(privateEnvironment())
    const commands={build:[python,'-c','from pathlib import Path; assert Path("calculator.py").is_file(); print("BUILD_OK")'],
      types:[python,'-c','print("TYPES_OK")'],static:[python,'-c','print("STATIC_FAILED"); raise SystemExit(3)']}
    const args=[ids.run_id,ids.model_version,['tests','build','types','static'],null,null,'desktop-check-fixture',commands]
    const rejected=await invoke('start',[...args.slice(0,2),['tests','build'],...args.slice(3)])
    assert.equal(rejected.error.code,'VALIDATION_ERROR')
    const checked=await invoke('start',args)
    assert.equal(checked.ok,true,JSON.stringify(checked.error))
    assert.equal(checked.value.result.error,'HARD_GATE_NOT_PASSED')
    assert.equal(checked.value.effective_verdict,'fail')
    assert.deepEqual(Object.fromEntries(checked.value.result.hard_checks.slice(-3).map(item=>[item.id,item.verdict])),
      {build:'pass',types:'pass',static:'fail'})
    const checkEvidence=await invoke('evidence',[checked.value.id,'checks',0])
    assert.equal(checkEvidence.ok,true)
    const report=JSON.parse(checkEvidence.value.content)
    assert.equal(report.reports.build.output.trim(),'BUILD_OK')
    assert.equal(report.reports.static.exit_code,3)
    assert.equal((await invoke('status',[ids.id])).value.valid,true)
    assert.deepEqual(await invoke('start',args),checked)
    process.stdout.write(JSON.stringify({ok:true,actual_main_preload:true,append_only_appeal:true,foreign_window_denials:denials,
      forged_score_rejected:true,approved_checks:['build','types','static'],hard_gate_skipped_model:true,provider_calls:0})+'\n')
  }catch(error){failed=true;process.stderr.write((error.stack??error.message)+'\n')}
  finally{clearTimeout(timeout);if(foreign&&!foreign.isDestroyed())foreign.destroy();failed?app.exit(1):app.quit()}
})
