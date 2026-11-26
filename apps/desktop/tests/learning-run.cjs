const {spawnSync}=require('node:child_process'),path=require('node:path')
const {privateEnvironment}=require('../dist-main/python.cjs')
const result=spawnSync(require('electron'),[path.join(__dirname,'learning-main.cjs')],{
  env:{...privateEnvironment(),AGENT_STUDIO_LEARNING_SNAPSHOT:process.env.AGENT_STUDIO_LEARNING_SNAPSHOT},
  windowsHide:true,stdio:'inherit',timeout:90000,
})
if(result.error||result.status!==0)process.exit(result.status||1)
