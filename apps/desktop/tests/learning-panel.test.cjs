const {test}=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path')
const {parse,compileScript}=require('@vue/compiler-sfc'),ts=require('typescript'),{createRenderer,nextTick}=require('vue')
function component(){
  const filename=path.resolve(__dirname,'../src/components/ExperiencePanel.vue')
  const {descriptor}=parse(fs.readFileSync(filename,'utf8'),{filename})
  const script=compileScript(descriptor,{id:'learning-test',inlineTemplate:true})
  const code=ts.transpileModule(script.content,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText
  // This host tests reactive component behavior; native DOM directives are
  // exercised by the separate Electron window acceptance.
  const load=name=>name==='vue'?{...require('vue'),vModelSelect:{},vModelText:{},vModelCheckbox:{}}:require(name)
  const record={exports:{}};new Function('require','module','exports',code)(load,record,record.exports);return record.exports.default
}
function surface(){
  const node=(type,text='')=>({type,text,children:[],parent:null,props:{}})
  const remove=n=>{if(n.parent){n.parent.children.splice(n.parent.children.indexOf(n),1);n.parent=null}}
  const renderer=createRenderer({createElement:tag=>node(tag),createText:text=>node('#text',text),createComment:text=>node('#comment',text),
    setText:(n,text)=>{n.text=text},setElementText:(n,text)=>{n.text=text;n.children=[]},patchProp:(n,key,_old,value)=>{n.props[key]=value},
    insert:(n,parent,anchor)=>{remove(n);n.parent=parent;const i=anchor?parent.children.indexOf(anchor):-1;i<0?parent.children.push(n):parent.children.splice(i,0,n)},
    remove,parentNode:n=>n.parent,nextSibling:n=>n.parent?.children[n.parent.children.indexOf(n)+1]??null})
  const root=node('root'),all=()=>{const out=[];const visit=n=>{out.push(n);n.children.forEach(visit)};visit(root);return out}
  const text=n=>n.type==='#comment'?'':n.text+n.children.map(text).join('')
  return {root,renderer,all,text:()=>text(root),button:label=>all().find(n=>n.type==='button'&&text(n).includes(label)),
    control:label=>{const parent=all().find(n=>n.type==='label'&&text(n).includes(label));const visit=n=>['input','select','textarea'].includes(n.type)?n:n.children.map(visit).find(Boolean);return visit(parent)}}
}
async function flush(){for(let i=0;i<18;i++){await Promise.resolve();await nextTick()}}
const ok=value=>({ok:true,value})
function record(){return {id:'experience',project_id:'project',source_evaluation_id:'source',source:{offline:true,hash:'b'.repeat(64)},
  supersedes_id:null,revision:1,version:2,hash:'a'.repeat(64),status:'validated',effective_status:'validated',confidence:'applicability_validated',source_error:null,
  data:{title:'加法边界验证',kind:'success',pattern:'遗漏边界',advice:'保留断言并补充边界',scope:{direction:'backend',paths:['test.py'],extensions:['.py'],include_terms:['add'],exclude_terms:['binary'],version_markers:[]}},
  validation:{hash:'c'.repeat(64),positive:[{task_id:'yes',goal:'add tests',applies:true,gaps:[]}],negative:[{task_id:'no',goal:'add binary',applies:false,gaps:['excluded_term']}]},feedback:[],feedback_total:0}}

test('initial source reads keep all controls locked and report failures',async()=>{
  const previous=global.window,view=surface();let finish;const activity=[]
  global.window={agentStudio:{learning:{list:async()=>ok([]),sources:()=>new Promise(resolve=>{finish=resolve})}}}
  const app=view.renderer.createApp(component(),{agents:[],tasks:[],onActivity:value=>activity.push(value)})
  try{app.mount(view.root);await flush();assert.equal(view.button('提出候选经验').props.disabled,true);assert.equal(activity.at(-1),true)
    finish({ok:false,error:{message:'来源读取暂不可用'}});await flush();assert.equal(activity.at(-1),false);assert.match(view.text(),/来源读取暂不可用/)
  }finally{app.unmount();global.window=previous}
})

test('activation requires consent and sends the inspected version and validation hash',async()=>{
  const previous=global.window,view=surface(),row=record(),calls=[]
  global.window={agentStudio:{learning:{list:async()=>ok([row]),sources:async()=>ok([]),get:async()=>ok(row),usage:async()=>ok([]),
    activate:async(...args)=>{calls.push(args);return ok({...row,status:'active',effective_status:'active',version:3})}}}}
  const app=view.renderer.createApp(component(),{agents:[],tasks:[]})
  try{app.mount(view.root);await flush();await view.button('加法边界验证').props.onClick();await flush()
    assert.match(view.text(),/离线注入验收记录/);assert.match(view.text(),/反例 · add binary/)
    const activate=view.button('明确激活此版本');assert.equal(activate.props.disabled,true)
    const reason=view.all().find(n=>n.type==='textarea');reason.props['onUpdate:modelValue']('已核对来源和正反例')
    const consent=view.all().find(n=>n.type==='input'&&n.props.type==='checkbox');consent.props['onUpdate:modelValue'](true);await flush()
    assert.equal(activate.props.disabled,false);await activate.props.onClick();await flush()
    assert.equal(calls.length,1);assert.deepEqual(calls[0].slice(0,4),['experience','c'.repeat(64),2,'已核对来源和正反例'])
    assert.match(view.text(),/已激活/)
  }finally{app.unmount();global.window=previous}
})

test('unavailable evidence shows a recoverable error without changing experience state',async()=>{
  const previous=global.window,view=surface(),row=record()
  global.window={agentStudio:{learning:{list:async()=>ok([row]),sources:async()=>ok([]),get:async()=>ok(row),usage:async()=>ok([])},
    evaluation:{evidence:async()=>({ok:false,error:{message:'证据读取暂不可用'}})}}}
  const app=view.renderer.createApp(component(),{agents:[],tasks:[]})
  try{app.mount(view.root);await flush();await view.button('加法边界验证').props.onClick();await flush()
    await view.button('查看来源独立测试证据').props.onClick();await flush();assert.match(view.text(),/证据读取暂不可用/)
    assert.match(view.text(),/已验证 · 待明确激活/);assert.equal(view.button('明确激活此版本').props.disabled,true)
  }finally{app.unmount();global.window=previous}
})

test('saved proposals close before refresh failures and preserve line-delimited comma scopes',async()=>{
  const previous=global.window,view=surface(),calls=[];let reads=0
  global.window={agentStudio:{learning:{list:async()=>++reads===1?ok([]):{ok:false,error:{message:'列表暂不可用'}},
    sources:async()=>ok([{id:'source',task_id:'task',goal:'add tests',source:{offline:true}}]),
    propose:async(...args)=>{calls.push(args);return ok({...record(),status:'candidate',effective_status:'candidate',validation:null})}}}}
  const app=view.renderer.createApp(component(),{agents:[{id:'agent',profile:{direction:'backend'}}],tasks:[{id:'task',agent_id:'agent',write_paths:['reports/2026,11.py']}]})
  try{app.mount(view.root);await flush();view.button('提出候选经验').props.onClick();await flush()
    const source=view.control('可信来源评价');source.props['onUpdate:modelValue']('source');await source.props.onChange()
    view.control('名称').props['onUpdate:modelValue']('加法边界验证')
    view.control('观察到的模式').props['onUpdate:modelValue']('边界遗漏')
    view.control('给未来任务的建议').props['onUpdate:modelValue']('补充回归')
    view.control('目标必须包含').props['onUpdate:modelValue']('add, boundary')
    view.control('文件后缀').props['onUpdate:modelValue']('.py, .ts');await flush()
    await view.all().find(n=>n.type==='form').props.onSubmit({preventDefault(){}});await flush()
    assert.equal(calls.length,1);assert.deepEqual(calls[0][1].scope.paths,['reports/2026,11.py'])
    assert.deepEqual(calls[0][1].scope.include_terms,['add, boundary']);assert.deepEqual(calls[0][1].scope.extensions,['.py','.ts'])
    assert.equal(view.button('保存候选，等待验证'),undefined);assert.match(view.text(),/列表暂不可用/)
    assert.match(view.text(),/加法边界验证/)
  }finally{app.unmount();global.window=previous}
})

test('a failed use read never attributes another experience runs to the new detail',async()=>{
  const previous=global.window,view=surface(),a={...record(),id:'a',data:{...record().data,title:'经验 A'}},b={...record(),id:'b',data:{...record().data,title:'经验 B'}}
  global.window={agentStudio:{learning:{list:async()=>ok([a,b]),sources:async()=>ok([]),get:async id=>ok(id==='a'?a:b),
    usage:async id=>id==='a'?ok([{run_id:'run-a',goal:'A 的实际运行'}]):{ok:false,error:{message:'B 使用记录暂不可用'}}}}}
  const app=view.renderer.createApp(component(),{agents:[],tasks:[]})
  try{app.mount(view.root);await flush();await view.button('经验 A').props.onClick();await flush();assert.match(view.text(),/A 的实际运行/)
    await view.button('经验 B').props.onClick();await flush();assert.match(view.text(),/B 使用记录暂不可用/)
    assert.doesNotMatch(view.text(),/A 的实际运行/);assert.match(view.text(),/尚无任务使用此版本/)
  }finally{app.unmount();global.window=previous}
})
