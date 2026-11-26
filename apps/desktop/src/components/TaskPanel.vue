<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import type { Agent, ModelConfig, Recovery, Result, RunBudget, RunEvent, RunEventData, RunStatus, Task } from '../../shared/contracts'
import DeliveryPanel from './DeliveryPanel.vue'
import TaskPlanningPanel from './TaskPlanningPanel.vue'
import EvaluationPanel from './EvaluationPanel.vue'

const props = defineProps<{ agents: Agent[] }>()
const emit = defineEmits<{ changed: [tasks: Task[]]; activity: [busy: boolean]; settings: [] }>()
type DisplayEvent = RunEvent & { data: RunEventData }
const tasks = ref<Task[]>([]), selected = ref<RunStatus | null>(null), events = ref<DisplayEvent[]>([])
const creating = ref(false), working = ref(false), deliveryBusy = ref(false), error = ref('')
const planningOpen = ref(false), planningBusy = ref(false)
const evaluationBusy = ref(false)
const busy = computed(() => working.value || deliveryBusy.value || planningBusy.value || evaluationBusy.value)
const model = ref<ModelConfig | null>(null), recovery = ref<Recovery | null>(null)
const stopped = ref(false), reason = ref('')
const form = reactive({ agent: '', goal: '', paths: '', argv: '', approved: false })
const budget = reactive<RunBudget>({ max_steps: 12, max_seconds: 180, max_context_chars: 16000, max_output_tokens: 2000 })
const startRequests = new Map<string, { id: string; version: number; budget: RunBudget }>()
let createRequest = crypto.randomUUID(), after = 0, selection = 0, mounted = true, polling = false
let timer: ReturnType<typeof setInterval> | undefined
const states: Record<string, string> = { ready: '待执行', created: '待启动', running: '进行中', recovering: '核对恢复中', paused: '已暂停', blocked: '需要核对', verifying: '候选待审阅', integration: '集成中', completed: '已完成', failed: '未通过', cancelled: '已取消' }
const labels: Record<string, string> = { 'workspace.created': '隔离工作区已建立', 'run.started': '执行已开始', 'run.paused': '运行已暂停', 'run.cancelled': '运行已取消', 'run.completed': '候选已完成', 'run.control.requested': '已收到停止请求', 'run.control.applied': '停止已确认', 'run.execution.requested': '执行已排队', 'run.execution.started': '执行进程已接手', 'run.execution.skipped': '本次排队已停止', 'tool.requested': '准备执行工具', 'tool.completed': '工具结果已保存', 'tool.denied': '工具未获授权', 'model.turn.completed': '模型完整回复已保存', 'model.turn.failed': '模型请求中断', 'verification.completed': '独立复验已通过', 'checkpoint.recovered': '检查点已核对恢复', 'context.rebuilt': '上下文已重建', 'tool.test.resolved': '已记录测试中断核对' }
const tools: Record<string, string> = { test_run: '测试', file_read: '读取文件', file_edit: '局部编辑', file_patch: '文件补丁', file_search: '搜索文件', git_diff: '查看改动', git_status: '查看代码状态' }
function testOutcome(test: NonNullable<RunEventData['test']>) {
  if (test.code === 'VERIFICATION_MUTATED') return '复验输入被修改，不作为通过证据'
  if (test.interrupted) return '已中断，不作为通过证据'
  if (test.timed_out) return '超时，不作为通过证据'
  if (test.code || test.exit_code !== 0) return '未通过'
  return '已结束'
}
const active = computed(() => selected.value && !['completed', 'failed', 'cancelled'].includes(selected.value.run_state))
const completedHeading = computed(() => selected.value?.task_state === 'completed' ? '任务已集成并完成复验' : selected.value?.task_state === 'integration' ? '候选已完成，正在核对集成' : selected.value?.task_state === 'verifying' ? '候选已完成，等待审阅与集成' : '候选执行已结束，请查看任务与交付状态')
const unknownTests = computed(() => recovery.value?.operations.filter(op => ['test_run', 'integration_test'].includes(op.tool) && ['executing', 'unknown'].includes(op.status)) ?? [])
function unwrap<T>(value: Result<T>): T { if (!value.ok) throw new Error(value.error.message); return value.value }
async function action(work: () => Promise<void>) {
  if (busy.value) return
  working.value = true; emit('activity', true); error.value = ''
  try { await work() } catch (failure) { error.value = failure instanceof Error ? failure.message : '操作未完成' }
  finally { working.value = false; emit('activity', busy.value) }
}
async function refreshTasks() {
  const loaded = unwrap(await window.agentStudio.tasks.list())
  if (mounted) { tasks.value = loaded; emit('changed', loaded) }
}
async function loadEvents(id: string, epoch: number) {
  let cursor = after
  const added: DisplayEvent[] = []
  while (true) {
    const page = unwrap(await window.agentStudio.runtime.events(id, cursor))
    added.push(...page.events); cursor = page.next_after
    if (!page.has_more) break
  }
  if (!mounted || epoch !== selection) return
  for (const event of added) if (!events.value.some(item => item.sequence === event.sequence)) events.value.push(event)
  after = cursor
}
async function selectRun(id: string) {
  const epoch = ++selection
  selected.value = null; events.value = []; after = 0; recovery.value = null
  const run = unwrap(await window.agentStudio.runtime.status(id))
  if (!mounted || epoch !== selection) return
  selected.value = run
  await loadEvents(id, epoch)
}
async function create() {
  await action(async () => {
    if (!form.approved) throw new Error('请核对并批准文件范围和测试命令')
    const argv = JSON.parse(form.argv)
    if (!Array.isArray(argv) || !argv.length || argv.some(value => typeof value !== 'string')) throw new Error('测试命令需要程序和参数组成的文本数组')
    const task = unwrap(await window.agentStudio.tasks.create(form.agent, form.goal, form.paths.split('\n').map(value => value.trim()).filter(Boolean), argv, createRequest))
    creating.value = false; createRequest = crypto.randomUUID(); form.goal = ''; form.paths = ''; form.approved = false
    await refreshTasks()
    if (!tasks.value.some(item => item.id === task.task_id)) throw new Error('任务已保存，请刷新查看')
  })
}
async function start(task: Task) {
  await action(async () => {
    const profileVersion = props.agents.find(agent => agent.id === task.agent_id)?.version
    if (!profileVersion) throw new Error('负责人记录已改变，请重新选择任务并核对分工')
    const key = startKey(task)
    let request = startRequests.get(key)
    if (!request) {
      const config = unwrap(await window.agentStudio.models.current()); model.value = config
      if (!config.configured || !config.credential_available) throw new Error('请先在模型设置中连接可用凭据')
      request = { id: crypto.randomUUID(), version: config.version, budget: { ...budget } }
      startRequests.set(key, request)
    }
    const run = unwrap(await window.agentStudio.planning.dispatch(task.id, task.version, profileVersion, request.version, request.budget, request.id))
    startRequests.delete(key)
    await refreshTasks(); await selectRun(run.run_id)
  })
}
function startKey(task: Task) { return `${task.id}:${task.version}:${props.agents.find(agent => agent.id === task.agent_id)?.version}` }
function hasWriter(task: Task) { return task.runs.some(run => ['created','running','recovering','paused'].includes(run.state)) }
async function decide(task: Task, kind: 'retry' | 'cancel') {
  await action(async () => { unwrap(await window.agentStudio.tasks.decide(task.id, kind, task.version, crypto.randomUUID())); await refreshTasks() })
}
async function control(kind: 'resume' | 'pause' | 'cancel') {
  if (!selected.value) return
  const id = selected.value.run_id
  await action(async () => {
    selected.value = unwrap(await (kind === 'resume' ? window.agentStudio.runtime.resume(id, crypto.randomUUID()) : window.agentStudio.runtime.control(id, kind, crypto.randomUUID())))
    await refreshTasks(); await loadEvents(id, selection)
  })
}
async function inspect() {
  if (!selected.value) return
  await action(async () => { recovery.value = unwrap(await window.agentStudio.runtime.recovery(selected.value!.run_id)); stopped.value = false; reason.value = '' })
}
async function resolve(operation: Recovery['operations'][number]) {
  const confirmed = stopped.value, explanation = reason.value
  if (!selected.value || !confirmed || !explanation.trim()) return
  await action(async () => {
    const id = selected.value!.run_id
    unwrap(await window.agentStudio.runtime.resolveTest(id, operation.operation_id, operation.workspace_hash, confirmed, explanation, crypto.randomUUID()))
    selected.value = unwrap(await window.agentStudio.runtime.status(id))
    recovery.value = unwrap(await window.agentStudio.runtime.recovery(id))
    await refreshTasks(); await loadEvents(id, selection)
  })
}
async function bind() {
  if (!selected.value || !model.value?.configured) return
  await action(async () => { selected.value = unwrap(await window.agentStudio.runtime.bindModel(selected.value!.run_id, model.value!.version, crypto.randomUUID())) })
}
function deliveryActivity(value: boolean) { deliveryBusy.value = value; emit('activity', busy.value) }
async function deliveryChanged() {
  await refreshTasks()
  if (selected.value) { selected.value = unwrap(await window.agentStudio.runtime.status(selected.value.run_id)); await loadEvents(selected.value.run_id, selection) }
}
async function poll() {
  if (!mounted || polling || busy.value) return
  polling = true
  const epoch = selection, id = selected.value?.run_id
  try {
    await refreshTasks()
    if (id) {
      const status = unwrap(await window.agentStudio.runtime.status(id))
      if (mounted && epoch === selection) selected.value = status
      await loadEvents(id, epoch)
    }
  } catch (failure) { if (mounted) error.value = failure instanceof Error ? failure.message : '刷新失败' }
  finally { polling = false }
}
onMounted(async () => {
  try {
    const defaults = unwrap(await window.agentStudio.runtime.defaults())
    Object.assign(budget, defaults.budget); form.argv = JSON.stringify(defaults.test_argv, null, 2)
    form.agent = props.agents.find(agent => agent.status === 'active')?.id ?? ''
    model.value = unwrap(await window.agentStudio.models.current())
    await refreshTasks()
    const latest = tasks.value.flatMap(task => task.runs).at(-1)
    if (latest) await selectRun(latest.id)
  } catch (failure) { error.value = failure instanceof Error ? failure.message : '任务记录读取失败' }
  if (mounted) timer = setInterval(() => { void poll() }, 1500)
})
onBeforeUnmount(() => { mounted = false; ++selection; if (timer) clearInterval(timer) })
</script>

<template>
  <section class="tasks-panel" aria-label="代码任务与运行">
    <details class="run-budget" @toggle="planningOpen = ($event.target as HTMLDetailsElement).open"><summary>任务分工与依赖</summary><TaskPlanningPanel v-if="planningOpen || planningBusy" :tasks="tasks" :agents="agents" :disabled="busy" @changed="refreshTasks()" @activity="planningBusy = $event; emit('activity', busy)" /></details>
    <div class="section-line"><p class="muted">明确授权范围，再执行和验收。</p><button class="primary-button small" :disabled="busy" @click="creating = !creating">{{ creating ? '收起表单' : '＋ 创建代码任务' }}</button></div>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <form v-if="creating" class="task-editor" @submit.prevent="create">
      <h2>批准一项代码任务</h2><p class="form-hint">代码在独立工作区修改；以下测试程序将在本机运行。请只批准可信项目和已核对的命令。</p>
      <label>执行成员<select v-model="form.agent" required :disabled="busy"><option v-for="agent in agents.filter(item => item.status === 'active')" :key="agent.id" :value="agent.id">{{ agent.profile.name }} · {{ agent.profile.direction }}</option></select></label>
      <label>任务目标与验收条件<textarea v-model="form.goal" required maxlength="10000" rows="3" :disabled="busy" placeholder="说明需要实现的行为，以及如何证明完成" /></label>
      <label>允许修改的文件<span class="field-note">相对于项目根目录，每行一个</span><textarea v-model="form.paths" required rows="3" :disabled="busy" placeholder="例如：src/calculator.py" /></label>
      <label>已批准的测试程序与参数<span class="field-note">保留数组格式，程序和每个参数分别填写</span><textarea v-model="form.argv" required rows="5" :disabled="busy" spellcheck="false" /></label>
      <label class="approval-check"><input v-model="form.approved" type="checkbox" required :disabled="busy" />我已核对文件范围和测试命令，允许在本机执行这些测试。</label>
      <div class="form-actions"><button class="primary-button" :disabled="busy || !form.approved">{{ busy ? '正在保存…' : '批准并创建任务' }}</button></div>
    </form>
    <details class="run-budget"><summary>新运行预算</summary><div class="budget-fields"><label>最多模型轮数<input v-model.number="budget.max_steps" type="number" min="1" max="100" :disabled="busy" /></label><label>执行时间（秒）<input v-model.number="budget.max_seconds" type="number" min="1" max="3600" :disabled="busy" /></label><label>上下文字符上限<input v-model.number="budget.max_context_chars" type="number" min="4000" max="1000000" :disabled="busy" /></label><label>单轮输出上限<input v-model.number="budget.max_output_tokens" type="number" min="1" max="32768" :disabled="busy" /></label></div><p class="form-hint">恢复保留原运行预算与已用额度。重试未收到结果的启动请求，也沿用首次提交的配置。</p></details>
    <div v-if="!tasks.length && !creating" class="flat-empty"><h2>从一个可验证的目标开始。</h2><p>选择成员，限定文件范围，再明确批准测试命令。模型讨论不会自动创建或执行任务。</p></div>
    <article v-for="task in tasks" :key="task.id" class="task-row"><div class="task-top"><span class="task-index">{{ task.id.slice(0, 6).toUpperCase() }}</span><span :class="['state-label', task.state]">{{ states[task.state] ?? task.state }}</span></div><h3>{{ task.goal }}</h3><p>{{ agents.find(agent => agent.id === task.agent_id)?.profile.name }} · {{ task.runs.length }} 次运行</p><details><summary>查看已批准范围</summary><div class="task-details"><strong>允许修改的文件</strong><pre>{{ task.write_paths.join('\n') }}</pre><strong>本机测试程序与参数</strong><pre>{{ JSON.stringify(task.test_argv, null, 2) }}</pre></div></details><div class="task-actions"><button v-if="task.state === 'ready' && !hasWriter(task)" class="primary-button small" :disabled="busy" @click="start(task)">{{ startRequests.has(startKey(task)) ? '重试原启动请求' : '启动执行' }}</button><button v-if="['paused','blocked','failed'].includes(task.state) && !hasWriter(task)" class="quiet-button" :disabled="busy" @click="decide(task, 'retry')">批准新一轮尝试</button><button v-if="['ready','paused','blocked','failed','verifying'].includes(task.state) && !hasWriter(task)" class="text-button danger" :disabled="busy" @click="decide(task, 'cancel')">取消任务目标</button><button v-for="run in task.runs" :key="run.id" class="quiet-button" :disabled="busy" @click="action(() => selectRun(run.id))">{{ run.adapter === 'fake' ? '离线脚本' : 'DeepSeek' }} · {{ run.state === 'completed' ? '候选完成' : states[run.state] ?? run.state }} · {{ run.steps }} 轮</button></div></article>
    <section v-if="selected" class="execution-panel" aria-label="所选运行详情">
      <div class="section-line"><div><span class="eyebrow">RUN / {{ selected.run_id.slice(0, 8).toUpperCase() }}</span><h2>{{ selected.control.pending ? '正在停止，等待进程与结果核对' : selected.execution.pending ? '执行已排队，等待进程接手' : selected.run_state === 'completed' ? completedHeading : states[selected.run_state] ?? selected.run_state }}</h2></div><span class="count-label">{{ selected.steps }} / {{ selected.max_steps }} 轮 · {{ Math.floor(selected.elapsed) }} / {{ selected.max_seconds }} 秒</span></div>
      <p class="form-hint">{{ selected.provider === 'fake' ? '离线脚本 fixture' : `DeepSeek · 模型配置 ${selected.model_version ?? '尚未固定'}` }} · 独立工作区保留所有已确认改动</p>
      <div class="task-actions" v-if="active"><button v-if="['created','paused'].includes(selected.run_state) && !selected.control.pending" class="primary-button small" :disabled="busy" @click="control('resume')">{{ selected.execution.pending ? '继续排队执行' : '恢复此运行' }}</button><button v-if="['running','recovering','created'].includes(selected.run_state) && !selected.control.pending" class="quiet-button" :disabled="busy" @click="control('pause')">暂停</button><button class="quiet-button danger" :disabled="busy || selected.control.action === 'cancel'" @click="control('cancel')">取消执行</button><button class="text-button" :disabled="busy" @click="inspect">核对恢复状态 ↗</button></div>
      <button v-if="selected.provider === 'deepseek' && !selected.model_version && model?.configured && ['paused','created'].includes(selected.run_state)" class="quiet-button" :disabled="busy" @click="bind">为此旧运行绑定 {{ model.model }} · 配置 {{ model.version }}</button>
      <button v-if="selected.provider === 'deepseek' && !model?.configured" class="text-button" :disabled="busy" @click="emit('settings')">先连接项目模型 ↗</button>
      <DeliveryPanel v-if="selected.run_state === 'completed'" :key="selected.run_id" :run="selected" @activity="deliveryActivity" @changed="action(deliveryChanged)" />
      <EvaluationPanel :key="'evaluation-' + selected.run_id" :run-id="selected.run_id" :disabled="working || deliveryBusy || planningBusy" @activity="evaluationBusy = $event; emit('activity', busy)" />
      <div v-if="recovery" class="recovery-panel"><h3>恢复核对</h3><p>{{ recovery.workspace_matches ? '工作区与已记录内容一致。' : '工作区存在尚未确认的变化，保留当前文件，请先核对。' }}</p><template v-if="unknownTests.length"><p>以下测试的原结果未知。请在本机核对测试及其子进程确已停止；确认中断不代表测试通过。</p><label class="approval-check"><input v-model="stopped" type="checkbox" />我已核对测试进程及其子进程全部停止。</label><label>核对依据<textarea v-model="reason" rows="2" maxlength="2000" /></label><div v-for="operation in unknownTests" :key="operation.operation_id"><span>{{ operation.operation_id.slice(0, 8) }} · 结果未知</span><button class="quiet-button" :disabled="busy || !stopped || !reason.trim() || !(operation.tool === 'test_run' ? recovery.workspace_matches : operation.workspace_matches)" @click="resolve(operation)">记录为中断，保留未知结果</button></div></template><p v-else>没有需要人工确认的未知测试。</p></div>
      <ol class="run-events"><li v-for="event in events" :key="event.sequence"><div class="section-line"><strong>{{ labels[event.type] ?? '运行记录' }}<span v-if="event.data.name"> · {{ tools[event.data.name] ?? event.data.name }}</span></strong><small>{{ new Date(event.created_at).toLocaleTimeString('zh-CN', { hour12: false }) }}</small></div><p v-if="event.data.message">{{ event.data.message }}</p><p v-if="event.data.text">{{ event.data.text }}</p><p v-if="event.data.test">测试退出码 {{ event.data.test.exit_code ?? '未知' }} · {{ testOutcome(event.data.test) }}</p><p v-if="event.data.result && 'exit_code' in event.data.result">测试退出码 {{ event.data.result.exit_code ?? '未知' }} · {{ testOutcome(event.data.result) }}</p><pre v-if="event.data.result?.output || event.data.test?.output">{{ event.data.result?.output ?? event.data.test?.output }}</pre></li></ol>
    </section>
  </section>
</template>

<style scoped>
.task-editor { margin: 23px 0; padding: 24px; border: 1px solid var(--line-strong); background: var(--surface); }
.task-editor h2, .execution-panel h2 { font-size: 20px; margin: 12px 0; }
textarea { width: 100%; display: block; margin-top: 8px; padding: 10px; resize: vertical; background: var(--surface); border: 1px solid var(--line-strong); border-radius: 3px; color: var(--ink); }
.approval-check { display: flex; gap: 10px; align-items: flex-start; line-height: 1.8; margin-top: 20px; }
.approval-check input { width: 15px; height: 15px; flex: 0 0 auto; margin-top: 3px; }
.run-budget { padding: 19px 0; font-size: 12px; color: var(--muted); }
.run-budget summary { cursor: pointer; }
.budget-fields { display: grid; grid-template-columns: repeat(4, 1fr); gap: 18px; margin-top: 20px; }
.budget-fields input { display: block; width: 100%; padding: 8px; margin-top: 8px; color: var(--ink); border: 1px solid var(--line-strong); background: var(--surface); }
.task-actions { display: flex; flex-wrap: wrap; gap: 10px; margin: 17px 0 7px; }
.execution-panel { margin-top: 28px; padding-top: 27px; border-top: 2px solid var(--green); }
.recovery-panel { padding: 20px; margin: 22px 0; background: #efeadf; font-size: 12px; line-height: 1.9; }
.recovery-panel p { margin-top: 10px; }
.run-events { list-style: none; padding: 0; margin-top: 25px; }
.run-events li { padding: 17px 0; border-top: 1px solid var(--line); font-size: 12px; }
.run-events strong { font-weight: 500; }.run-events small { color: var(--muted); font-size: 10px; }
.run-events p { white-space: pre-wrap; overflow-wrap: anywhere; color: var(--muted); line-height: 1.9; margin: 9px 0; }
@media (max-width: 1100px) { .budget-fields { grid-template-columns: repeat(2, 1fr); } }
</style>
