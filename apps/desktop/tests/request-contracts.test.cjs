const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const { validateRequest } = require('../dist-main/requests.cjs')
const { privateEnvironment, pythonExecutable } = require('../dist-main/python.cjs')
const root = path.resolve(__dirname, '../../..')

test('Python and JavaScript agree on explicit request bounds and hostile structural variants', () => {
  const cases = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/request-cases.json'), 'utf8'))
  for (const item of [
    { value: '😀'.repeat(200), valid: true }, { value: '😀'.repeat(201), valid: false },
    { value: '\ud800', valid: false }, { value: '\udfff', valid: false },
  ]) cases.push({ surface: 'ipc', method: 'projects:open', value: { id: item.value }, valid: item.valid })
  const actual = cases.map(item => { try { validateRequest(item.surface, item.method, item.value); return true } catch { return false } })
  assert.deepEqual(actual, cases.map(item => item.valid))
  const env = privateEnvironment()
  const result = spawnSync(pythonExecutable(env), ['-B', '-c', `import json,sys
from agent_platform.request_validation import validate_request
from agent_platform.contracts import PlatformError
results=[]
for case in json.load(sys.stdin):
 try: validate_request(case['surface'],case['method'],case['value']); results.append(True)
 except PlatformError: results.append(False)
print(json.dumps(results))`], { cwd: root, env, windowsHide: true, input: JSON.stringify(cases), encoding: 'utf8', timeout: 10000 })
  assert.equal(result.status, 0)
  assert.deepEqual(actual, JSON.parse(result.stdout))
  for (const cursor of [NaN, Infinity, -Infinity, 0.5, true]) assert.throws(() => validateRequest('ipc', 'runtime:events', { id: 'run', after: cursor }))
  const sparse = []; sparse.length = 1
  assert.throws(() => validateRequest('ipc', 'tasks:create', { agentId: 'agent', goal: 'test', writePaths: ['one.py'], testArgv: sparse, requestId: 'sparse' }))
  assert.throws(() => validateRequest('ipc', 'projects:open', Object.create({ id: 'inherited' })))
  assert.throws(() => validateRequest('ipc', 'projects:open', { id: 'project', [Symbol('extra')]: true }))
  const optional = { agentId: undefined }
  assert.doesNotThrow(() => validateRequest('ipc', 'tasks:list', optional))
  const required = { id: undefined }
  assert.throws(() => validateRequest('ipc', 'projects:open', required))
})
