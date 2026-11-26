const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises'), os = require('node:os'), path = require('node:path')
const { spawnSync } = require('node:child_process')
const { Backend } = require('../dist-main/backend.cjs')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')
const { EvaluationWorkers } = require('../dist-main/evaluation-workers.cjs')

test('evaluation subprocess receives copied evidence, preserves independent results and stops on close', { timeout: 60000 }, async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'studio-evaluation-'))
  const root = path.resolve(__dirname, '../../..'), state = path.join(directory, 'state'), env = privateEnvironment()
  const setup = `import json,sys
from pathlib import Path
from agent_platform.cli import fixture
from agent_platform.storage import Store
from agent_platform.runtime import Harness
from agent_platform.integration import DeliveryService
from agent_platform.models import ScriptedAdapter
from agent_platform.contracts import BACKEND_EXAMPLE
from agent_platform.settings import ModelSettings
from agent_platform.evaluation import EvaluationService
root=Path(sys.argv[1]);fixture(root/'repo');s=Store(root/'state');p=s.project(root/'repo')
a=s.create_agent(p,BACKEND_EXAMPLE,'a');h=Harness(s)
t=h.create_task(p,a,'Fix add',[sys.executable,'-B','-m','unittest'],'t',['calculator.py'])
r=h.start(t,'fake');h.execute(r,ScriptedAdapter());d=DeliveryService(s)
d.commit(r,d.review_commit(r)['hash'],'commit');review=d.review_integration(r,'fixture-base');d.integrate(r,review['hash'],'integrate')
ModelSettings(s).configure(p,'fixture-pass','a'*32,0,'m1')
first=EvaluationService(s).prepare(p,r,'e1',model_version=1)
ModelSettings(s).configure(p,'fixture-wait','b'*32,1,'m2')
second=EvaluationService(s).prepare(p,r,'e2',model_version=2)
print(json.dumps({'project':p,'first':first['id'],'second':second['id']}));s.close()`
  const output = spawnSync(pythonExecutable(env), ['-B','-c',setup,directory], { cwd:root,env,windowsHide:true,encoding:'utf8',timeout:35000 })
  assert.equal(output.status, 0, output.stderr)
  const ids = JSON.parse(output.stdout), fixtureRoot = path.join(directory,'controlled-worker')
  await fs.mkdir(path.join(fixtureRoot,'agent_platform'), {recursive:true})
  await fs.writeFile(path.join(fixtureRoot,'agent_platform','__init__.py'),'')
  await fs.writeFile(path.join(fixtureRoot,'agent_platform','evaluation_worker.py'), `import json,os,sys
frame=json.loads(sys.stdin.buffer.readline())
with open('audit.jsonl','a') as audit: audit.write(json.dumps({'model':frame['model'],'key_received':frame['api_key']=='controlled-key','inherited_secret':bool(os.environ.get('STUDIO_TEST_SECRET')),'argv':sys.argv})+'\\n')
if frame['model']=='fixture-wait': sys.stdin.buffer.read(1); sys.exit(2)
report={'subject_hash':frame['bundle']['subject_hash'],'rubric_version':'p5-v1','dimensions':[{'name':name,'score':4,'verdict':'pass','reason':'offline fixture','uncertainty':'fixture only','evidence':['tests']} for name in frame['bundle']['rubric']['dimensions']]}
print(json.dumps({'ok':True,'subject_hash':report['subject_hash'],'report':report}))
`)
  const backend = new Backend(root,state), workers = new EvaluationWorkers(fixtureRoot,backend,{get:async()=> 'controlled-key'})
  const old = process.env.STUDIO_TEST_SECRET; process.env.STUDIO_TEST_SECRET = 'inherited-secret'
  try {
    const first = workers.execute(ids.project,ids.first)
    const duplicate = workers.execute(ids.project,ids.first)
    const [result, same] = await Promise.all([first,duplicate])
    assert.equal(result.effective_verdict,'pass'); assert.deepEqual(result,same)
    const pending = workers.execute(ids.project,ids.second)
    const deadline = Date.now()+5000
    while (true) {
      const rows = (await fs.readFile(path.join(fixtureRoot,'audit.jsonl'),'utf8')).trim().split('\n')
      if (rows.length===2) break
      assert.ok(Date.now()<deadline); await new Promise(resolve=>setTimeout(resolve,25))
    }
    await workers.close(); await pending
    const current = await backend.call('evaluation.status',{project_id:ids.project,key:ids.second})
    assert.equal(current.result.verdict,'inconclusive')
    const rows = (await fs.readFile(path.join(fixtureRoot,'audit.jsonl'),'utf8')).trim().split('\n').map(JSON.parse)
    assert.equal(rows.length,2); assert.ok(rows.every(row=>row.key_received&&!row.inherited_secret))
    assert.ok(rows.every(row=>!row.argv.includes('--state')))
  } finally {
    await workers.close(); await backend.close()
    if (old===undefined) delete process.env.STUDIO_TEST_SECRET; else process.env.STUDIO_TEST_SECRET=old
  }
})
test('closing during a pending claim cannot launch another model process', {timeout:10000}, async()=>{
  const directory=await fs.mkdtemp(path.join(os.tmpdir(),'studio-eval-close-'))
  await fs.mkdir(path.join(directory,'agent_platform'))
  await fs.writeFile(path.join(directory,'agent_platform','__init__.py'),'')
  await fs.writeFile(path.join(directory,'agent_platform','evaluation_worker.py'),`from pathlib import Path
Path('spawned').write_text('unexpected spawn')
print('{"ok":false,"code":"EVALUATION_WORKER_FAILED"}')`)
  let release, claimed, completed=false
  const gate=new Promise(resolve=>{release=resolve}), entered=new Promise(resolve=>{claimed=resolve})
  const backend={call:async method=>{
    if(method==='evaluation.status')return{id:'review',subject_hash:'a'.repeat(64),state:completed?'completed':'pending',effective_verdict:'inconclusive'}
    if(method==='evaluation.config')return{model:'fixture',credential_ref:'a'.repeat(32)}
    if(method==='evaluation.claim'){claimed();return gate}
    if(method==='evaluation.complete'){completed=true;return{}}
    throw new Error(method)
  }}
  const workers=new EvaluationWorkers(directory,backend,{get:async()=> 'fixture'})
  const execution=workers.execute('project','review');await entered
  const closing=workers.close();release({id:'review',token:'token',eligible:true,bundle_json:'{}'})
  await Promise.all([execution,closing])
  assert.equal(completed,true)
  assert.equal(await fs.stat(path.join(directory,'spawned')).then(()=>true,()=>false),false)
})
