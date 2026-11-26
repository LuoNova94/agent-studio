const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { Backend } = require('../dist-main/backend.cjs')

const root = path.resolve(__dirname, '../../..')
const work = fs.mkdtempSync(path.join(os.tmpdir(), 'agent-studio-backend-'))

test('real worker serves commands and closes before restart', async () => {
  const state = path.join(work, 'real-state')
  const backend = new Backend(root, state)
  assert.deepEqual(await backend.call('projects.list'), [])
  const child = backend.child
  assert.ok(child.pid)
  await assert.rejects(backend.call('executeSql', { sql: 'DELETE FROM projects' }), error => error.code === 'UNKNOWN_COMMAND')
  assert.deepEqual(await backend.call('projects.list'), [])
  await backend.close()
  assert.notEqual(child.exitCode, null)
  await assert.rejects(backend.call('projects.list'), error => error.code === 'SERVICE_CLOSED')
  const reopened = new Backend(root, state)
  try { assert.deepEqual(await reopened.call('projects.list'), []) } finally { await reopened.close() }
})

function fixture(name, program) {
  const directory = path.join(work, name)
  fs.mkdirSync(path.join(directory, 'agent_platform'), { recursive: true })
  fs.writeFileSync(path.join(directory, 'agent_platform', '__init__.py'), '')
  fs.writeFileSync(path.join(directory, 'agent_platform', 'bridge.py'), program)
  return directory
}

test('metadata worker receives no provider credentials from the parent', async () => {
  const directory = fixture('environment', `import json,os,sys
for line in sys.stdin:
    request=json.loads(line)
    with open('environment.json','w') as audit: json.dump({'provider_key':os.environ.get('DEEPSEEK_API_KEY'),'extra_secret':os.environ.get('STUDIO_TEST_SECRET')},audit)
    print(json.dumps({'schema_version':1,'id':request['id'],'ok':True,'value':[]}),flush=True)
`)
  const previousKey = process.env.DEEPSEEK_API_KEY
  const previousSecret = process.env.STUDIO_TEST_SECRET
  process.env.DEEPSEEK_API_KEY = 'controlled-test-key'
  process.env.STUDIO_TEST_SECRET = 'controlled-extra-secret'
  const backend = new Backend(directory, path.join(directory, 'state'))
  try {
    assert.deepEqual(await backend.call('projects.list'), [])
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(directory, 'environment.json'), 'utf8')), { provider_key: null, extra_secret: null })
  }
  finally {
    await backend.close()
    if (previousKey === undefined) delete process.env.DEEPSEEK_API_KEY; else process.env.DEEPSEEK_API_KEY = previousKey
    if (previousSecret === undefined) delete process.env.STUDIO_TEST_SECRET; else process.env.STUDIO_TEST_SECRET = previousSecret
  }
})

test('bad worker frames fail pending requests and terminate without replay', async () => {
  const directory = fixture('bad-frame', `import sys
for line in sys.stdin:
    with open('seen.txt','a') as audit: audit.write('one\\n')
    print('not-a-json-frame',flush=True)
`)
  const backend = new Backend(directory, path.join(directory, 'state'))
  try { await assert.rejects(backend.call('anything'), error => error.code === 'PROTOCOL_ERROR') }
  finally { await backend.close() }
  assert.deepEqual(fs.readFileSync(path.join(directory, 'seen.txt'), 'utf8').split(/\r?\n/).filter(Boolean), ['one'])
})

test('well-formed JSON with a malformed business value is rejected without exposing it', async () => {
  const directory = fixture('bad-value', `import json,sys
for line in sys.stdin:
 request=json.loads(line)
 print(json.dumps({'schema_version':1,'id':request['id'],'ok':True,'value':[{'id':'forged','key':'controlled-value-that-must-not-escape'}]}),flush=True)
`)
  const backend = new Backend(directory, path.join(directory, 'state'))
  try { await assert.rejects(backend.call('projects.list'), error => error.code === 'PROTOCOL_ERROR' && !error.message.includes('controlled-value')) }
  finally { await backend.close() }
})

test('well-shaped replies cannot substitute another project or an unknown request identity', async () => {
  for (const [name, wrongId] of [['wrong-project', false], ['unknown-request', true]]) {
    const directory = fixture(name, `import json,sys
for line in sys.stdin:
 request=json.loads(line)
 value={'id':'other-project','repo_path':'fixture','created_at':'2026-11-11','name':'Fixture','version':1,'agent_count':1}
 print(json.dumps({'schema_version':1,'id':${wrongId ? "'unknown-request'" : "request['id']"},'ok':True,'value':value}),flush=True)
`)
    const backend = new Backend(directory, path.join(directory, 'state'))
    try { await assert.rejects(backend.call('projects.get', { project_id: 'requested-project' }), error => error.code === 'PROTOCOL_ERROR') }
    finally { await backend.close() }
  }
})

test('UTF-8 frames preserve split characters and reject invalid bytes', async () => {
  for (const invalid of [false, true]) {
    const directory = fixture('utf8-' + invalid, `import json,sys,time
for line in sys.stdin:
 request=json.loads(line)
 value={'id':'project','repo_path':'fixture','created_at':'2026-11-11','name':'bad-utf8' if ${invalid ? 'True' : 'False'} else '中😀','version':1,'agent_count':1}
 frame=(json.dumps({'schema_version':1,'id':request['id'],'ok':True,'value':[value]},ensure_ascii=False)+'\\n').encode()
 if ${invalid ? 'True' : 'False'}: frame=frame.replace(b'bad-utf8',b'\\xff')
 cut=frame.index('中'.encode())+1 if not ${invalid ? 'True' : 'False'} else 10
 sys.stdout.buffer.write(frame[:cut]); sys.stdout.buffer.flush(); time.sleep(.03)
 sys.stdout.buffer.write(frame[cut:]); sys.stdout.buffer.flush()
`)
    const backend = new Backend(directory, path.join(directory, 'state'))
    try {
      if (invalid) await assert.rejects(backend.call('projects.list'), error => error.code === 'PROTOCOL_ERROR')
      else assert.equal((await backend.call('projects.list'))[0].name, '中😀')
    } finally { await backend.close() }
  }
})

test('a late valid reply after observation timeout does not restart or replay the live worker', { timeout: 40000 }, async () => {
  const directory = fixture('late-valid-reply', `import json,sys,time
first=True
for line in sys.stdin:
 request=json.loads(line)
 with open('seen.txt','a') as audit: audit.write(request['id']+'\\n')
 if first: time.sleep(30.15); first=False
 print(json.dumps({'schema_version':1,'id':request['id'],'ok':True,'value':[]}),flush=True)
`)
  const backend = new Backend(directory, path.join(directory, 'state'))
  try {
    const initial = backend.call('projects.list'), child = backend.child
    await assert.rejects(initial, error => error.code === 'SERVICE_TIMEOUT')
    assert.equal(child.exitCode, null)
    assert.deepEqual(await backend.call('projects.list'), [])
    assert.equal(backend.child, child)
    const seen = fs.readFileSync(path.join(directory, 'seen.txt'), 'utf8').trim().split(/\r?\n/)
    assert.equal(seen.length, 2); assert.notEqual(seen[0], seen[1])
  } finally { await backend.close() }
})

test('oversized requests are rejected before reaching a worker command', async () => {
  const backend = new Backend(root, path.join(work, 'bounded-state'))
  try { await assert.rejects(backend.call('projects.list', { data: 'x'.repeat(1_000_001) }), error => error.code === 'REQUEST_LIMIT') }
  finally { await backend.close() }
})

test('failed spawn can close without waiting forever for a nonexistent process', { timeout: 3000 }, async () => {
  const backend = new Backend(path.join(work, 'missing-working-directory'), path.join(work, 'missing-state'))
  await assert.rejects(backend.call('projects.list'), error => error.code === 'SERVICE_UNAVAILABLE')
  await backend.close()
})
