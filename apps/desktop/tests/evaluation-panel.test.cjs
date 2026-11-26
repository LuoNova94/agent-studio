const { test } = require('node:test'), assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path')
const { parse, compileScript } = require('@vue/compiler-sfc'), ts = require('typescript')
const { createRenderer, nextTick, h, ref } = require('vue')

function component() {
  const filename = path.resolve(__dirname,'../src/components/EvaluationPanel.vue')
  const { descriptor } = parse(fs.readFileSync(filename,'utf8'), { filename })
  const script = compileScript(descriptor,{ id:'evaluation-test',inlineTemplate:true })
  const code = ts.transpileModule(script.content,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText
  const record={exports:{}};new Function('require','module','exports',code)(require,record,record.exports)
  return record.exports.default
}
function surface() {
  const node=(type,text='')=>({type,text,children:[],parent:null,props:{},listeners:{},tagName:type.toUpperCase(),
    addEventListener(name,listener){this.listeners[name]=listener},removeEventListener(){},setAttribute(){}})
  const remove=n=>{if(n.parent)n.parent.children.splice(n.parent.children.indexOf(n),1)}
  const renderer=createRenderer({createElement:tag=>node(tag),createText:t=>node('#text',t),createComment:t=>node('#comment',t),
    setText:(n,t)=>{n.text=t},setElementText:(n,t)=>{n.text=t;n.children=[]},patchProp:(n,k,o,v)=>{n.props[k]=v},
    insert:(n,p,a)=>{remove(n);n.parent=p;const i=a?p.children.indexOf(a):-1;if(i<0)p.children.push(n);else p.children.splice(i,0,n)},
    remove,parentNode:n=>n.parent,nextSibling:n=>null})
  const root=node('root'),walk=n=>n.type==='#comment'?'':n.text+n.children.map(walk).join('')
  return {root,renderer,text:()=>walk(root)}
}
async function flush(){for(let i=0;i<20;i++){await Promise.resolve();await nextTick()}}
test('stale evaluations show their original result and the effective invalid state',async()=>{
  const old=global.window,view=surface()
  global.window={agentStudio:{models:{current:async()=>({ok:true,value:{configured:false}})},evaluation:{history:async()=>({ok:true,value:[{
    id:'evaluation',run_id:'run',subject_hash:'a'.repeat(64),valid:false,effective_verdict:'inconclusive',state:'completed',parent_id:null,cursor:1,
    result:{verdict:'pass',created_at:'2026-11-24T00:00:00Z',rubric_version:'p5-v1',hard_checks:[{id:'tests',verdict:'pass',reason:'独立报告'}],
      evaluator:{model_config:{}},model:{dimensions:[{name:'correctness',verdict:'pass',score:4,reason:'原始判断',uncertainty:'未覆盖全部输入',evidence:['tests']}]}}
  }]})}}}
  const app=view.renderer.createApp(component(),{runId:'run',disabled:false})
  try{app.mount(view.root);await flush();assert.match(view.text(),/已失效/);assert.match(view.text(),/原结论.*通过/);assert.match(view.text(),/原始判断/);assert.match(view.text(),/未覆盖全部输入/)}
  finally{app.unmount();global.window=old}
})
test('readonly evaluation data loads while parent selection is busy',async()=>{
  const old=global.window,view=surface(),disabled=ref(true);let histories=0,models=0
  global.window={agentStudio:{models:{current:async()=>{models++;return{ok:true,value:{configured:false}}}},
    evaluation:{history:async()=>{histories++;return{ok:true,value:[]}}}}}
  const Panel=component(),app=view.renderer.createApp({setup:()=>()=>h(Panel,{runId:'run',disabled:disabled.value})})
  try{app.mount(view.root);await flush();disabled.value=false;await flush();assert.equal(histories,1);assert.equal(models,1)}
  finally{app.unmount();global.window=old}
})
test('refresh recovers history and model configuration independently after a transient read failure',async()=>{
  const old=global.window,view=surface();let histories=0,models=0
  global.window={agentStudio:{models:{current:async()=>{models++;return{ok:true,value:{configured:true,credential_available:true,version:1,model:'fixture'}}}},
    evaluation:{history:async()=>{histories++;return histories===1?{ok:false,error:{message:'临时读取失败'}}:{ok:true,value:[]}}}}}
  const app=view.renderer.createApp(component(),{runId:'run',disabled:false})
  try{
    app.mount(view.root);await flush();assert.equal(models,1)
    const find=n=>n.type==='button'&&n.text.includes('刷新评价记录')?n:n.children.map(find).find(Boolean)
    await find(view.root).props.onClick();await flush();assert.equal(histories,2);assert.equal(models,2)
    assert.doesNotMatch(view.text(),/请先在模型设置中连接可用模型/)
  }finally{app.unmount();global.window=old}
})
test('selected local commands require a separate confirmation and edits revoke it',async()=>{
  const old=global.window,view=surface(),submissions=[]
  global.window={agentStudio:{models:{current:async()=>({ok:true,value:{configured:true,credential_available:true,version:1,model:'fixture'}})},
    evaluation:{history:async()=>({ok:true,value:[]}),start:async(...args)=>{submissions.push(args);return{ok:true,value:{}}}}}}
  const app=view.renderer.createApp(component(),{runId:'run',disabled:false})
  const collect=(n,type)=>[...(n.type===type?[n]:[]),...n.children.flatMap(child=>collect(child,type))]
  const labelInput=text=>collect(collect(view.root,'label').find(n=>n.children.some(child=>child.text.includes(text))),'input')[0]
  const change=n=>{n.listeners.change({target:n});n.props.onChange?.({target:n})}
  const submit=()=>collect(view.root,'form')[0].props.onSubmit({preventDefault(){}})
  try{
    app.mount(view.root);await flush()
    const build=collect(view.root,'input')[0];build.checked=true;change(build);await flush()
    const command=collect(view.root,'textarea')[0]
    const setCommand=value=>{command.value=value;command.listeners.input({target:command});command.props.onInput?.({target:command})}
    setCommand('["tool", "build"]');await flush()
    const local=labelInput('我确认在本机'),model=labelInput('允许将本次')
    model.checked=true;change(model);await flush();await submit()
    assert.equal(submissions.length,0)
    local.checked=true;change(local);await flush()
    setCommand('["tool", "build", "--verify"]');await flush();await submit()
    assert.equal(submissions.length,0)
    local.checked=true;change(local);await flush();await submit();await flush()
    assert.equal(submissions.length,1,view.text())
    assert.deepEqual(submissions[0][2],['tests','build'])
    assert.deepEqual(submissions[0][6],{build:['tool','build','--verify']})
  }finally{app.unmount();global.window=old}
})
