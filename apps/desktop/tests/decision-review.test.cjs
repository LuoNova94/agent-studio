const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')
const { createSSRApp } = require('vue')
const { renderToString } = require('@vue/server-renderer')

test('decision review requires loading every evidence page before acknowledgement', async () => {
  const filename = path.resolve(__dirname,'../src/components/DecisionReviewPanel.vue')
  const { descriptor } = parse(fs.readFileSync(filename,'utf8'), { filename })
  const script = compileScript(descriptor, { id:'decision-review-test', inlineTemplate:true })
  const compiled = ts.transpileModule(script.content, { compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022} }).outputText
  const componentModule = { exports:{} }
  new Function('require','module','exports',compiled)(require,componentModule,componentModule.exports)
  const review = { id:'proposal',hash:'0'.repeat(64),effective:false,resolution:null,stale:false,
    data:{content:'核对后才批准',scope:{project_version:1,message_sequence:21},supersedes_id:null,artifacts:[]},
    evidence_messages:[{id:'message',sequence:1,sender_agent_id:null,profile_version:null,content:'原始依据'}],
    evidence_next_after:20,evidence_has_more:true }
  const render = value => renderToString(createSSRApp(componentModule.exports.default,{review:value,agents:[],disabled:false}))
  const incomplete = await render(review)
  assert.match(incomplete,/继续读取原始依据/)
  assert.match(incomplete,/原始依据尚未全部加载/)
  assert.match(incomplete,/<label class="acknowledgement"[^>]*><input[^>]*disabled/)
  const complete = await render({...review,evidence_next_after:21,evidence_has_more:false})
  assert.doesNotMatch(complete,/继续读取原始依据|原始依据尚未全部加载/)
  const checkbox = complete.match(/<label class="acknowledgement"[^>]*>(<input[^>]*>)/)
  assert.ok(checkbox)
  assert.doesNotMatch(checkbox[1],/disabled/)
})
