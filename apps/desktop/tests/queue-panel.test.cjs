const {test}=require('node:test'), assert=require('node:assert/strict')
const fs=require('node:fs'),path=require('node:path')
const {parse,compileScript}=require('@vue/compiler-sfc'),ts=require('typescript')
const {createRenderer,defineComponent,h,ref,nextTick}=require('vue')
function component(name, child) {
  const filename=path.resolve(__dirname,'../src/components/'+name+'.vue')
  const {descriptor}=parse(fs.readFileSync(filename,'utf8'),{filename})
  const script=compileScript(descriptor,{id:'queue-test',inlineTemplate:true})
  const code=ts.transpileModule(script.content,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText
  const record={exports:{}}
  new Function('require','module','exports',code)(name=>name.endsWith('IntegrationQueuePanel.vue')?{default:child}:require(name),record,record.exports)
  return record.exports.default
}
function surface() {
  const node=(type,text='')=>({type,text,children:[],parent:null,props:{}})
  const remove=child=>{if(child.parent){const siblings=child.parent.children;siblings.splice(siblings.indexOf(child),1);child.parent=null}}
  const renderer=createRenderer({createElement:tag=>node(tag),createText:text=>node('#text',text),createComment:text=>node('#comment',text),
    setText:(n,text)=>{n.text=text},setElementText:(n,text)=>{n.text=text;n.children=[]},patchProp:(n,key,old,value)=>{n.props[key]=value},
    insert:(child,parent,anchor)=>{remove(child);child.parent=parent;const i=anchor?parent.children.indexOf(anchor):-1;if(i<0)parent.children.push(child);else parent.children.splice(i,0,child)},
    remove,parentNode:n=>n.parent,nextSibling:n=>n.parent?.children[n.parent.children.indexOf(n)+1]??null})
  const root=node('root')
  return {root,renderer,text:()=>{const walk=n=>n.type==='#comment'?'':n.text+n.children.map(walk).join('');return walk(root)}}
}
async function flush(){for(let i=0;i<15;i++){await Promise.resolve();await nextTick()}}
test('queue completion refreshes the actual delivery heading and history',async()=>{
  const old=global.window, view=surface();let emitChild, reads=0, state='verifying'
  global.window={agentStudio:{delivery:{command:async()=>{reads++;return{ok:true,value:{run_id:'run',task_state:state,
    deliveries:[{id:'commit',kind:'commit',status:'completed',commit:'a'.repeat(40)},...(state==='completed'?[{id:'integrate',kind:'integrate',status:'completed',commit:'b'.repeat(40)}]:[])],reviews:{},branches:['fixture-base']}}}}}}
  const Child=defineComponent({setup(_props,{emit}){emitChild=emit;return()=>h('div')}})
  const app=view.renderer.createApp(component('DeliveryPanel',Child),{run:{run_id:'run',task_state:'verifying'}})
  try {
    app.mount(view.root);await flush();assert.ok(emitChild)
    assert.match(view.text(),/把已验证的改动/)
    const before=reads;state='completed';emitChild('changed');await flush()
    assert.ok(reads>before);assert.match(view.text(),/已集成，并通过最终复验/)
    assert.match(view.text(),/本地集成 · 已完成/)
  } finally {app.unmount();global.window=old}
})
test('a failed initial queue read does not retry when the parent refresh ends',async()=>{
  const old=global.window,view=surface(),disabled=ref(false);let reads=0,changes=0
  global.window={agentStudio:{delivery:{command:async()=>{reads++;return{ok:false,error:{message:'受控读取失败'}}}}}}
  const Queue=component('IntegrationQueuePanel')
  const app=view.renderer.createApp({setup:()=>()=>h(Queue,{run:{run_id:'run'},branches:[],disabled:disabled.value,onChanged:()=>{
    changes++;disabled.value=true;void nextTick(()=>{disabled.value=false})
  }})})
  try {app.mount(view.root);await flush();assert.equal(reads,1);assert.equal(changes,1);assert.match(view.text(),/受控读取失败/)}
  finally {app.unmount();global.window=old}
})
