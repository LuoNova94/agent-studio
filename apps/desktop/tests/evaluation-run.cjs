const {spawnSync}=require('node:child_process'),path=require('node:path')
const {privateEnvironment}=require('../dist-main/python.cjs')
const source=process.argv[2]
if(!source)throw new Error('Pass an offline evaluation acceptance snapshot directory')
const result=spawnSync(require('electron'),[path.join(__dirname,'evaluation-main.cjs')],{
  env:{...privateEnvironment(),AGENT_STUDIO_EVALUATION_SNAPSHOT:path.resolve(source)},windowsHide:true,stdio:'inherit',timeout:150000})
if(result.error||result.status!==0)process.exit(result.status||1)
