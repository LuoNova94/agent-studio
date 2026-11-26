<script setup lang="ts">
import { onMounted, ref } from 'vue'
import type { Agent, ToolPolicy, ToolPolicyView } from '../../shared/contracts'

defineProps<{ agents: Agent[] }>()
const subject = ref(''), loaded = ref<ToolPolicyView | null>(null), draft = ref<ToolPolicy | null>(null)
const inherit = ref(true), readPaths = ref(''), writePaths = ref(''), commandMode = ref('task'), commands = ref('[]')
const busy = ref(false), error = ref(''), saved = ref(false)
const labels: Record<ToolPolicy['tools'][number], string> = {
  file_read: '读取文件', file_search: '搜索文本', file_patch: '整文件补丁', file_edit: '局部编辑',
  git_status: '查看代码状态', git_diff: '查看代码差异', test_run: '运行已批准的测试',
  tool_history: '读取操作历史', tool_result_read: '读取原始工具结果',
  discussion_threads: '查看参与的讨论', discussion_read: '读取共享意见', discussion_post: '引用本轮回复到讨论',
}
let requestId = crypto.randomUUID()
function apply(view: ToolPolicyView) {
  loaded.value = view
  inherit.value = view.member.policy === null
  draft.value = JSON.parse(JSON.stringify(subject.value ? view.member.policy ?? view.project.policy : view.project.policy))
  readPaths.value = draft.value!.read_paths.join('\n'); writePaths.value = draft.value!.write_paths.join('\n')
  commandMode.value = draft.value!.test_commands === null ? 'task' : 'list'
  commands.value = JSON.stringify(draft.value!.test_commands ?? [], null, 2)
}
async function load() {
  busy.value = true; error.value = ''; saved.value = false
  loaded.value = null; draft.value = null
  try {
    const reply = await window.agentStudio.permissions.current(subject.value || undefined)
    if (!reply.ok) throw new Error(reply.error.message)
    apply(reply.value); requestId = crypto.randomUUID()
  } catch (failure) { error.value = failure instanceof Error ? failure.message : '权限读取失败' }
  finally { busy.value = false }
}
const lines = (value: string) => value.split('\n').map(item => item.trim()).filter(Boolean)
async function save() {
  if (!draft.value || !loaded.value) return
  busy.value = true; error.value = ''; saved.value = false
  try {
    const policy = subject.value && inherit.value ? null : {
      ...draft.value, read_paths: lines(readPaths.value), write_paths: lines(writePaths.value),
      test_commands: commandMode.value === 'task' ? null : JSON.parse(commands.value),
    }
    const version = subject.value ? loaded.value.member.version : loaded.value.project.version
    const reply = await window.agentStudio.permissions.save(policy, version, requestId, subject.value || undefined)
    if (!reply.ok) throw new Error(reply.error.message)
    apply(reply.value); requestId = crypto.randomUUID(); saved.value = true
  } catch (failure) { error.value = failure instanceof Error ? failure.message : '权限保存失败' }
  finally { busy.value = false }
}
onMounted(load)
</script>

<template>
  <section class="permission-settings" aria-label="项目与成员权限">
    <div class="eyebrow">TOOLS & APPROVALS</div><h2>明确每一层授权。</h2>
    <p class="muted">项目与成员设置限定执行上限；每项任务仍须单独批准文件与测试命令，提交和集成仍须单独审阅。</p>
    <label>设置对象<select v-model="subject" :disabled="busy" @change="load"><option value="">项目执行上限</option><option v-for="agent in agents" :key="agent.id" :value="agent.id">{{ agent.profile.name }}{{ agent.status === 'archived' ? ' · 已归档' : '' }}</option></select></label>
    <p v-if="loaded" class="form-hint">项目权限版本 {{ loaded.project.version }}<span v-if="subject"> · 成员权限版本 {{ loaded.member.version }}</span>。版本 0 表示沿用逐任务批准的默认上限。</p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p><p v-if="saved" class="save-result" role="status">权限版本已保存。原运行、审批和代码记录均保留。</p>
    <form v-if="draft && loaded" @submit.prevent="save">
      <label v-if="subject" class="check"><input v-model="inherit" type="checkbox" :disabled="busy" />继承项目上限；不另外扩大权限。</label>
      <fieldset :disabled="busy || !!subject && inherit">
        <legend>允许使用的工具</legend>
        <div class="tool-options"><label v-for="(label, name) in labels" :key="name" class="check"><input v-model="draft.tools" type="checkbox" :value="name" />{{ label }}</label></div>
        <label>可读取的目录或文件<span class="field-note">每行一个；“.” 表示项目根目录，留空表示不允许读取</span><textarea v-model="readPaths" rows="3" spellcheck="false" /></label>
        <label>可修改的目录或文件<span class="field-note">只是上限，实际写入还须在任务批准清单内</span><textarea v-model="writePaths" rows="3" spellcheck="false" /></label>
        <p class="form-hint">目录限制不能扩大工作区。隐藏文件、依赖目录及链接仍不可访问。缩小读取目录后，全仓库代码状态和 Diff 工具会关闭，搜索只读取允许的文件。</p>
        <label>测试命令范围<select v-model="commandMode"><option value="task">每项任务分别明确批准</option><option value="list">进一步限定为下列命令</option></select></label>
        <label v-if="commandMode === 'list'">允许的测试程序与参数<span class="field-note">填数组，每条命令也是程序和参数组成的数组；[] 表示禁止测试</span><textarea v-model="commands" rows="5" spellcheck="false" placeholder='[["python", "-B", "-m", "unittest"]]' /></label>
        <div class="tool-options"><label class="check"><input v-model="draft.candidate_commit" type="checkbox" />允许单独审阅后提交候选</label><label class="check"><input v-model="draft.workspace_integrate" type="checkbox" />允许单独审阅后集成到项目</label></div>
      </fieldset>
      <div class="effective"><h3>当前已保存的有效上限</h3><p>{{ loaded.effective.tools.map(name => labels[name]).join('、') || '不开放执行工具' }}</p><p>读取：{{ loaded.effective.read_paths.join('、') || '无' }} · 修改：{{ loaded.effective.write_paths.join('、') || '无' }}</p><p>测试命令：{{ loaded.effective.test_commands === null ? '逐项任务批准' : loaded.effective.test_commands.length + ' 条限定命令' }}</p></div>
      <p class="form-hint">先结束受影响的运行再保存，避免执行中改变授权。权限版本改变后，旧候选审批需重新审阅。</p>
      <p class="environment-note">仅对可信项目开放本机测试。自由 Shell 未开放，当前执行器没有网络隔离；测试程序仍可能访问本机资源和网络。文件范围限制不等于测试程序的系统隔离。</p>
      <div class="form-actions"><button class="quiet-button" type="button" :disabled="busy" @click="load">重新读取</button><button class="primary-button" :disabled="busy">{{ busy ? '正在处理…' : '保存权限新版本' }}</button></div>
    </form>
  </section>
</template>

<style scoped>
.permission-settings { width: min(100%, 920px); margin-top: 38px; padding: 30px 0; border-top: 2px solid var(--green); }
h2 { font-size: 28px; margin: 14px 0; } h3 { font-size: 14px; margin-bottom: 12px; }
.muted, .form-hint, .environment-note { line-height: 1.9; }
label { display: block; margin: 20px 0; font-size: 12px; }
select, textarea { display: block; width: 100%; margin-top: 9px; padding: 10px; color: var(--ink); border: 1px solid var(--line-strong); background: var(--surface); }
fieldset { border: 0; padding: 16px 0 0; margin: 18px 0; } legend { font-size: 13px; } fieldset:disabled { opacity: .6; }
.tool-options { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 20px; }
.check { display: flex; align-items: flex-start; gap: 9px; margin: 8px 0; line-height: 1.7; }.check input { width: 15px; height: 15px; margin-top: 3px; flex: none; }
.effective { padding: 20px; margin: 22px 0; background: #efeadf; font-size: 12px; line-height: 1.9; }
.environment-note { font-size: 12px; border-left: 2px solid var(--green); padding-left: 14px; margin-top: 18px; }
.save-result { font-size: 13px; color: var(--green); margin-top: 16px; }
</style>
