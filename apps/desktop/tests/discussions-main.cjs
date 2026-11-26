// Real isolated Preload/Main/Gateway contracts; no model or credentials.
const { app, BrowserWindow, ipcMain } = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs'), os = require('node:os'), path = require('node:path')
const { spawnSync } = require('node:child_process')
const { Backend } = require('../dist-main/backend.cjs')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')
const root = path.resolve(__dirname, '../../..')
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'studio-discussions-'))
process.argv.push('--data-dir=' + profile)
const handlers = new Map(), originalHandle = ipcMain.handle.bind(ipcMain)
ipcMain.handle = (channel, handler) => { handlers.set(channel, handler); originalHandle(channel, handler) }
app.on('browser-window-created', (_event, window) => { window.show = () => {} })
require('../dist-main/main.cjs')
app.whenReady().then(async () => {
  let backend, foreign, failed = false
  const deadline = setTimeout(() => { process.stderr.write('Discussion acceptance timed out\n'); app.exit(1) }, 60000)
  try {
    const window = BrowserWindow.getAllWindows()[0]
    if (window.webContents.isLoading()) await new Promise(resolve => window.webContents.once('did-finish-load', resolve))
    const repo = path.join(profile, 'repo'), otherRepo = path.join(profile, 'other')
    const seed = spawnSync(pythonExecutable(privateEnvironment()), ['-B', '-c',
      'from pathlib import Path;import sys;from agent_platform.cli import fixture;fixture(Path(sys.argv[1]));fixture(Path(sys.argv[2]))', repo, otherRepo],
      { cwd: root, env: privateEnvironment(), windowsHide: true, timeout: 20000 })
    assert.equal(seed.status, 0)
    backend = new Backend(root, path.join(profile, 'state'), [repo, otherRepo])
    const project = (await backend.call('projects.register', { repo, name:'共享决策验收', request_id:'register' })).project_id
    const other = (await backend.call('projects.register', { repo:otherRepo, name:'隔离项目', request_id:'other' })).project_id
    const agent = (await backend.call('agents.list', { project_id:project }))[0]
    const outsider = (await backend.call('agents.list', { project_id:other }))[0]
    const invoke = (method, args=[]) => window.webContents.executeJavaScript(`window.agentStudio.discussions[${JSON.stringify(method)}](...${JSON.stringify(args)})`)
    assert.equal((await window.webContents.executeJavaScript(`window.agentStudio.projects.open(${JSON.stringify(project)})`)).ok, true)
    assert.equal((await invoke('create',['跨项目',[outsider.id],null,'foreign'])).error.code,'FORBIDDEN')
    assert.equal((await invoke('create',['空参与者',[],null,'empty'])).error.code,'VALIDATION_ERROR')
    const created = await invoke('create',['接口讨论',[agent.id],null,'thread'])
    assert.equal(created.ok,true); const thread = created.value.thread_id
    assert.deepEqual(await invoke('create',['接口讨论',[agent.id],null,'thread']),created)
    assert.equal((await invoke('threads')).value[0].participants[0].agent_id,agent.id)
    await invoke('send',[thread,'  精确原文\n', 'message'])
    const history = (await invoke('history',[thread,0])).value
    assert.equal(history.messages[0].content,'  精确原文\n')
    const proposal = { thread_id:thread,content:'采用版本化接口',message_ids:[history.messages[0].id],artifact_ids:[],
      expected_project_version:history.project_version,expected_thread_version:history.version,expected_task_version:null,supersedes_id:null }
    const first = await invoke('propose',[proposal,'proposal'])
    assert.equal(first.ok,true)
    const review = (await invoke('review',[first.value.decision_id])).value
    assert.equal(review.stale,false); assert.equal(review.evidence_messages[0].content,'  精确原文\n')
    assert.equal((await invoke('decisions')).value[0].effective,false)
    await invoke('send',[thread,'新增证据使原提案过期','new-message'])
    assert.equal((await invoke('resolve',[first.value.decision_id,'approve',first.value.hash,'旧依据','stale'])).error.code,'APPROVAL_STALE')
    assert.equal((await invoke('review',[first.value.decision_id])).value.stale,true)
    assert.equal((await invoke('resolve',[first.value.decision_id,'reject',first.value.hash,'重新整理','reject'])).value.status,'rejected')
    const next = await invoke('propose',[{...proposal,content:'重新核对的版本化接口'},'next'])
    assert.equal(next.ok,true)
    const approval = [next.value.decision_id,'approve',next.value.hash,'核对全部依据后批准','approve']
    const approved = await invoke('resolve',approval)
    assert.equal(approved.ok,true); assert.deepEqual(await invoke('resolve',approval),approved)
    assert.equal(approved.value.project_version,history.project_version+1)
    const decisions = (await invoke('decisions')).value
    assert.equal(decisions.filter(item=>item.effective).length,1)
    const summaries = await invoke('decision_page',[0])
    assert.equal(summaries.ok,true)
    assert.equal(summaries.value.items.length,2)
    assert.equal(summaries.value.has_more,false)
    assert.equal(summaries.value.project_id,project)
    assert.equal((await invoke('review',[next.value.decision_id])).value.resolution.action,'approve')
    const pagedThread = (await invoke('create',['分页依据',[agent.id],null,'paged-thread'])).value.thread_id
    for (let index=0;index<21;index++) assert.equal((await invoke('send',[pagedThread,'依据 '+index,'page-message-'+index])).ok,true)
    const pageOne = (await invoke('history',[pagedThread,0])).value
    const pageTwo = (await invoke('history',[pagedThread,pageOne.next_after])).value
    const messageIds = [...pageOne.messages,...pageTwo.messages].map(item=>item.id)
    assert.equal(messageIds.length,21); assert.equal(pageOne.has_more,true); assert.equal(pageTwo.has_more,false)
    const paged = (await invoke('propose',[{...proposal,thread_id:pagedThread,content:'逐页核对',message_ids:messageIds,
      expected_project_version:approved.value.project_version},'paged-proposal'])).value
    const firstEvidence = (await invoke('review',[paged.decision_id])).value
    const lastEvidence = (await invoke('review',[paged.decision_id,firstEvidence.evidence_next_after])).value
    assert.equal(firstEvidence.evidence_has_more,true); assert.equal(lastEvidence.evidence_has_more,false)
    assert.equal(firstEvidence.hash,lastEvidence.hash)
    assert.deepEqual(new Set([...firstEvidence.evidence_messages,...lastEvidence.evidence_messages].map(item=>item.id)),new Set(messageIds))
    const joining = (await backend.call('agents.create', {project_id:project, profile:{...agent.profile,name:'后加入的专业成员'},request_id:'joining-agent'})).agent_id
    assert.equal((await invoke('join',[thread,outsider.id,1,'foreign-join'])).error.code,'FORBIDDEN')
    const joined = await invoke('join',[thread,joining,1,'join'])
    assert.equal(joined.ok,true); assert.equal(joined.value.version,2)
    assert.deepEqual(await invoke('join',[thread,joining,1,'join']),joined)
    assert.equal((await invoke('threads')).value.find(item=>item.id===thread).participants.length,2)
    assert.equal((await invoke('close',[thread,1,'stale-close'])).error.code,'VERSION_CONFLICT')
    const closed = await invoke('close',[thread,2,'close'])
    assert.equal(closed.ok,true); assert.equal(closed.value.status,'closed')
    assert.deepEqual(await invoke('close',[thread,2,'close']),closed)
    assert.equal((await invoke('send',[thread,'禁止追加','closed-send'])).error.code,'INVALID_TRANSITION')
    assert.equal((await invoke('propose',[{...proposal,expected_thread_version:3,expected_project_version:approved.value.project_version},'closed-proposal'])).error.code,'INVALID_TRANSITION')
    foreign = new BrowserWindow({show:false,webPreferences:{sandbox:true,contextIsolation:true,nodeIntegration:false}})
    await foreign.loadURL(window.webContents.getURL())
    let denied = 0
    for (const [channel, handler] of handlers) if(channel.startsWith('discussions:')) {
      assert.equal((await handler({sender:foreign.webContents,senderFrame:foreign.webContents.mainFrame},{})).error.code,'FORBIDDEN')
      denied++
    }
    assert.equal(denied,12)
    const trusted = {sender:window.webContents,senderFrame:window.webContents.mainFrame}
    assert.equal((await handlers.get('discussions:send')(trusted,{threadId:thread,content:'伪造身份',requestId:'forged',sender_agent_id:agent.id})).error.code,'VALIDATION_ERROR')
    assert.equal((await handlers.get('discussions:threads')(trusted,{project_id:other})).error.code,'VALIDATION_ERROR')
    assert.equal((await backend.call('discussions.history',{project_id:project,thread_id:thread,after:0})).messages.length,2)
    process.stdout.write(JSON.stringify({ok:true,actual_preload:true,project_scope:true,stale_approval_rejected:true,
      explicit_approval:true,idempotent_approval:true,original_evidence_reviewed:true,paged_evidence:true,
      versioned_join_and_close:true,closed_history_retained:true,foreign_window_denials:denied,provider_calls:0})+'\n')
  } catch(error) { failed=true; process.stderr.write((error.stack ?? error.message)+'\n') }
  finally { clearTimeout(deadline); if(foreign&&!foreign.isDestroyed())foreign.destroy(); if(backend)await backend.close(); failed?app.exit(1):app.quit() }
})
