const { test } = require('node:test')
const assert = require('node:assert/strict')
const { WorkerOutput, parseFrame } = require('../dist-main/protocol.cjs')
const { validateResponse, validateEnvelope, validateMessage } = require('../dist-main/requests.cjs')
const responseCases = require('../../../tests/fixtures/response-cases.json')

test('a project permission response cannot substitute a member when the optional identity is absent', () => {
  const policy = {tools:[],read_paths:[],write_paths:[],test_commands:null,candidate_commit:false,workspace_integrate:false}
  const value = {project_id:'project',agent_id:'member',project:{version:0,policy},member:{version:0,policy:null},effective:policy,
    environment:{execution:'trusted_host',arbitrary_shell:false,network_isolated:false,task_approval_required:true,delivery_review_required:true}}
  assert.throws(()=>validateResponse('gateway','permissions.current',value,{project_id:'project'}),error=>error.code==='PROTOCOL_ERROR')
  assert.throws(()=>validateResponse('ipc','permissions:current',value,{}),error=>error.code==='PROTOCOL_ERROR')
  assert.doesNotThrow(()=>validateResponse('gateway','permissions.current',value,{project_id:'project',agent_id:'member'}))
  assert.doesNotThrow(()=>validateResponse('ipc','permissions:current',{...value,agent_id:null},{}))
})

test('Python and desktop share explicit response, event and worker boundary cases', () => {
  for (const [index, sample] of responseCases.entries()) {
    const verify = () => {
      if (sample.kind === 'response') validateResponse(sample.surface, sample.method, sample.value, sample.request)
      else if (sample.kind === 'envelope') validateEnvelope(sample.surface, sample.method, sample.value)
      else validateMessage(sample.method, sample.value)
    }
    if (sample.valid) assert.doesNotThrow(verify, `case ${index}: ${sample.method}`)
    else assert.throws(verify, error => error.code === 'PROTOCOL_ERROR' && !error.message.includes('controlled-test-key'), `case ${index}`)
  }
})

test('worker frames bind the exact subject and reject extra, incomplete or duplicate data', () => {
  function output(value) { const captured = new WorkerOutput(16384); captured.add(Buffer.from(value)); return captured }
  const valid = { type: 'finished', ok: true, run_id: 'run', state: 'completed' }
  assert.deepEqual(output(JSON.stringify(valid) + '\n').finished('run.finished', 'run', 'run_id'), valid)
  for (const value of [JSON.stringify({ ...valid, run_id: 'other' }), JSON.stringify({ ...valid, state: 'invented' }),
    JSON.stringify({ ...valid, key: 'controlled-test-key' }), JSON.stringify(valid) + '\n' + JSON.stringify(valid), '{"type":']) {
    assert.throws(() => output(value).finished('run.finished', 'run', 'run_id'), error => error.code === 'PROTOCOL_ERROR' && !error.message.includes('controlled-test-key'))
  }
  assert.equal(output('').finished('run.finished', 'run', 'run_id', true), null)
  assert.throws(() => output('').finished('run.finished', 'run', 'run_id'))
  const bounded = new WorkerOutput(10)
  assert.equal(bounded.add(Buffer.alloc(11)), false)
  assert.throws(() => bounded.finished('run.finished', 'run', 'run_id', true))
  assert.throws(() => parseFrame(Buffer.from([0xff])), error => error.code === 'PROTOCOL_ERROR')
})

test('response contracts reject credential leaks, unknown events and mismatched identities', () => {
  assert.doesNotThrow(() => validateResponse('ipc', 'models:maintain', {version:2,updated:false}, {version:2}))
  assert.throws(() => validateResponse('ipc', 'models:maintain', {version:1,updated:false}, {version:2}))
  assert.throws(() => validateResponse('ipc', 'models:maintain', {version:2,updated:false,key:'controlled-test-key'}, {version:2}))
  const config = { configured: true, version: 1, provider: 'deepseek', model: 'controlled-model', credential_available: false, encryption_available: true }
  assert.doesNotThrow(() => validateResponse('ipc', 'models:current', config))
  assert.throws(() => validateResponse('ipc', 'models:current', { ...config, credential_ref: 'a'.repeat(32) }))
  assert.throws(() => validateEnvelope('ipc', 'models:current', { ok: true, value: config, key: 'controlled-test-key' }))
  assert.throws(() => validateResponse('ipc', 'runtime:events', { events: [{ sequence: 1, type: 'shell.execute', created_at: '2026', data: {} }], has_more: false, next_after: 1 }))
  assert.throws(() => validateResponse('ipc', 'runtime:events', { events: [{ sequence: 1, type: 'model.turn.completed', created_at: '2026', data: { text: 'done', usage: {}, result: {} } }], has_more: false, next_after: 1 }))
  const project = { id: 'other', name: 'Fixture', repo_path: 'fixture', created_at: '2026', version: 1, agent_count: 1 }
  assert.throws(() => validateResponse('gateway', 'projects.get', project, { project_id: 'expected' }))
  assert.throws(() => validateMessage('bridge.request', { schema_version: true, id: 'request', method: 'projects.list', params: {} }))
  assert.throws(() => validateMessage('credential', { api_key: {}, role: 'system' }))
})
