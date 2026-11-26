// Production IPC and delivery processes. Dispatch worker launch is intercepted
// deliberately: no credentials are loaded and no provider is contacted.
const { app, BrowserWindow, ipcMain } = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs'), os = require('node:os'), path = require('node:path')
const { spawnSync } = require('node:child_process')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')
const { RunWorkers } = require('../dist-main/run-workers.cjs')
const queued = []
RunWorkers.prototype.enqueue = async function(project, run) { queued.push({project,run}) }
const root = path.resolve(__dirname,'../../..')
const profile = fs.mkdtempSync(path.join(os.tmpdir(),'studio-queue-'))
process.argv.push('--data-dir='+profile)
const handlers = new Map(), originalHandle = ipcMain.handle.bind(ipcMain)
ipcMain.handle = (channel, handler) => { handlers.set(channel,handler); originalHandle(channel,handler) }
app.on('browser-window-created', (_event, window) => { window.show = () => {} })
require('../dist-main/main.cjs')
app.whenReady().then(async () => {
  let failed = false, foreign
  const deadline = setTimeout(()=>{process.stderr.write('Queue acceptance timed out\n');app.exit(1)},90000)
  try {
    const window = BrowserWindow.getAllWindows()[0]
    if(window.webContents.isLoading()) await new Promise(resolve=>window.webContents.once('did-finish-load',resolve))
    const program = `from pathlib import Path
import sys,json
from agent_platform.cli import fixture
from agent_platform.storage import Store
from agent_platform.contracts import BACKEND_EXAMPLE
from agent_platform.runtime import Harness
from agent_platform.models import ScriptedAdapter
from agent_platform.settings import ModelSettings
root=Path(sys.argv[1]);fixture(root/'repo');fixture(root/'other')
s=Store(root/'state');p=s.project(root/'repo');other=s.project(root/'other');a=s.create_agent(p,BACKEND_EXAMPLE,'backend');h=Harness(s)
t=h.create_task(p,a,'明确标为 fake 的桌面队列验收',[sys.executable,'-B','-m','unittest'],'candidate',['calculator.py'])
r=h.start(t,'fake');h.execute(r,ScriptedAdapter())
next_task=h.create_task(p,a,'仅验证分派预留，不调用模型',[sys.executable,'-B','-m','unittest'],'next',['calculator.py'])
ModelSettings(s).configure(p,'controlled-model','a'*32,0,'config')
print(json.dumps({'project':p,'other':other,'run':r,'task':t,'next_task':next_task}));s.close()`
    const seed = spawnSync(pythonExecutable(privateEnvironment()),['-B','-c',program,profile],{cwd:root,env:privateEnvironment(),windowsHide:true,encoding:'utf8',timeout:30000})
    assert.equal(seed.status,0,seed.stderr);const value=JSON.parse(seed.stdout)
    const invoke = (group,method,args=[]) => window.webContents.executeJavaScript(`window.agentStudio[${JSON.stringify(group)}][${JSON.stringify(method)}](...${JSON.stringify(args)})`)
    assert.equal((await invoke('projects','open',[value.project])).ok,true)
    const command = (action,params={})=>invoke('delivery','command',[value.run,action,params])
    const review=(await command('candidate.review')).value
    assert.ok(review.diff.includes('return a + b'))
    assert.equal((await command('candidate.commit',{review_hash:review.hash,request_id:'commit'})).ok,true)
    const initial=(await command('queue.overview')).value
    const request={target_branch:'fixture-base',expected_version:initial.task_version,request_id:'enqueue'}
    const item=await command('queue.request',request)
    assert.equal(item.ok,true);assert.deepEqual(await command('queue.request',request),item)
    const combined=await command('queue.review',{queue_id:item.value.id})
    assert.equal(combined.ok,true);assert.equal(combined.value.review.test.exit_code,0)
    assert.equal((await command('queue.overview')).value.review.hash,combined.value.review.hash)
    const approval={queue_id:item.value.id,review_hash:combined.value.review.hash,request_id:'approve'}
    const applied=await command('queue.apply',approval)
    assert.equal(applied.ok,true);assert.equal(applied.value.status,'completed');assert.deepEqual(await command('queue.apply',approval),applied)
    assert.equal((await command('queue.reconcile')).value.items[0].status,'completed')
    const budget={max_steps:12,max_seconds:180,max_context_chars:16000,max_output_tokens:2000}
    assert.equal((await invoke('planning','dispatch',[value.next_task,2,1,1,budget,'stale-task'])).error.code,'VERSION_CONFLICT')
    assert.equal((await invoke('planning','dispatch',[value.next_task,1,2,1,budget,'stale-profile'])).error.code,'VERSION_CONFLICT')
    assert.equal(queued.length,0)
    const run=await invoke('planning','dispatch',[value.next_task,1,1,1,budget,'dispatch'])
    assert.equal(run.ok,true);assert.equal(run.value.execution.pending,true)
    assert.equal((await invoke('planning','dispatch',[value.next_task,1,1,1,budget,'dispatch'])).value.run_id,run.value.run_id)
    assert.equal(new Set(queued.map(item=>item.run)).size,1)
    await invoke('projects','open',[value.other])
    assert.equal((await command('queue.overview')).error.code,'FORBIDDEN')
    await invoke('projects','open',[value.project])
    foreign=new BrowserWindow({show:false,webPreferences:{sandbox:true,contextIsolation:true,nodeIntegration:false}})
    await foreign.loadURL(window.webContents.getURL())
    const wrong={sender:foreign.webContents,senderFrame:foreign.webContents.mainFrame}
    for(const channel of ['planning:dispatch','delivery:command']) assert.equal((await handlers.get(channel)(wrong,{})).error.code,'FORBIDDEN')
    process.stdout.write(JSON.stringify({ok:true,actual_preload:true,actual_queue_workers:true,displayed_review_persisted:true,
      exact_integration:true,stale_dispatch_rejected:true,idempotent_dispatch:true,dispatch_worker_intercepted:true,provider_calls:0})+'\n')
  } catch(error) {failed=true;process.stderr.write((error.stack??error.message)+'\n')}
  finally {clearTimeout(deadline);if(foreign&&!foreign.isDestroyed())foreign.destroy();failed?app.exit(1):app.quit()}
})
