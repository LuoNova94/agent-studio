<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import type { EvaluationCheckCommands, EvaluationStatus, EvaluationEvidence, ModelConfig, Result } from '../../shared/requests'

const props = defineProps<{ runId: string; disabled: boolean }>()
const emit = defineEmits<{ activity: [busy: boolean] }>()
const entries = ref<EvaluationStatus[]>([]), model = ref<ModelConfig | null>(null)
const busy = ref(false), error = ref(''), approved = ref(false), localApproved = ref(false)
const checkKinds = ['build', 'types', 'static'] as const
const selected = reactive({ build: false, types: false, static: false })
const commandText = reactive({ build: '', types: '', static: '' })
const extraChecks = computed(() => checkKinds.filter(kind => selected[kind]))
const parent = ref<string | null>(null), reason = ref(''), stopped = ref(false), more = ref(false)
const evidence = ref<EvaluationEvidence | null>(null), evidenceText = ref('')
const locked = computed(() => props.disabled || busy.value)
let requestId = crypto.randomUUID()
const labels: Record<string, string> = { pass: '通过', fail: '未通过', inconclusive: '证据不足',
  snapshot: '代码与审批证据', integration: '受控集成', code_coverage: '源码与测试内容', diff: '代码改动',
  tests: '独立测试', checks: '本机检查报告', build: '构建', types: '类型检查', static: '静态检查',
  requirements: '需求符合度', correctness: '正确性', architecture: '架构符合度', verification: '验证充分性', maintainability: '维护性' }
function unwrap<T>(value: Result<T>): T { if (!value.ok) throw new Error(value.error.message); return value.value }
async function load(append = false) {
  const after = append ? entries.value.at(-1)?.cursor ?? 0 : 0
  const page = unwrap(await window.agentStudio.evaluation.history(props.runId, after))
  entries.value = append ? [...entries.value, ...page] : page
  more.value = page.length === 20
}
async function refresh() {
  const results = await Promise.allSettled([load(), window.agentStudio.models.current().then(value => { model.value = unwrap(value) })])
  for (const result of results) if (result.status === 'rejected') throw result.reason
}
async function act(work: () => Promise<void>) {
  if (locked.value) return
  busy.value = true; emit('activity', true); error.value = ''
  try { await work() } catch (failure) { error.value = failure instanceof Error ? failure.message : '评价未完成' }
  finally { busy.value = false; emit('activity', false) }
}
async function start() {
  if (!approved.value || !model.value?.configured || !model.value.credential_available ||
      parent.value && !reason.value.trim() || extraChecks.value.length && !localApproved.value) return
  await act(async () => {
    const commands: EvaluationCheckCommands = {}
    for (const kind of extraChecks.value) {
      let argv: unknown
      try { argv = JSON.parse(commandText[kind]) }
      catch { throw new Error(`${labels[kind]}需要数组格式的程序与参数`) }
      if (!Array.isArray(argv) || !argv.length || argv.length > 30 ||
          argv.some(value => typeof value !== 'string' || !value || value.length > 1000 || value.includes('\0')) || !argv[0].trim()) {
        throw new Error(`${labels[kind]}需要有效的程序与参数`)
      }
      commands[kind] = argv
    }
    try {
      unwrap(await window.agentStudio.evaluation.start(props.runId, model.value!.version, ['tests', ...extraChecks.value], parent.value,
        parent.value ? reason.value : null, requestId, extraChecks.value.length ? commands : undefined))
      resetLocalApproval(); approved.value = false; parent.value = null; reason.value = ''
    } finally { await load() }
  })
}
function renewRequest() { requestId = crypto.randomUUID() }
function resetLocalApproval() { renewRequest(); localApproved.value = false }
function appeal(id: string) { parent.value = id; reason.value = ''; approved.value = false; resetLocalApproval() }
function cancelAppeal() { parent.value = null; approved.value = false; resetLocalApproval() }
async function readEvidence(id: string, section: string, append = false) {
  await act(async () => {
    const allowed = ['task','identity','snapshot','tests','checks','diff','code','unavailable_code','audit','integration'] as const
    const selected = allowed.find(name => name === section)
    if (!selected) throw new Error('此证据名称未开放')
    const page = unwrap(await window.agentStudio.evaluation.evidence(id, selected, append ? evidence.value?.next_after ?? 0 : 0))
    if (append && evidence.value?.subject_hash !== page.subject_hash) throw new Error('证据来源改变，请重新打开')
    evidenceText.value = append ? evidenceText.value + page.content : page.content
    evidence.value = page
  })
}
async function settle(id: string) {
  if (!stopped.value || !reason.value.trim()) return
  await act(async () => {
    unwrap(await window.agentStudio.evaluation.settle(id, true, reason.value, crypto.randomUUID()))
    stopped.value = false; reason.value = ''; await load()
  })
}
onMounted(async () => {
  busy.value = true; emit('activity', true)
  try { await refresh() }
  catch (failure) { error.value = failure instanceof Error ? failure.message : '评价记录未加载' }
  finally { busy.value = false; emit('activity', false) }
})
</script>

<template>
  <section class="evaluation-panel" aria-label="独立评价与申诉">
    <div class="section-line"><div><span class="eyebrow">INDEPENDENT REVIEW</span><h2>评价结果，连同依据一起保留。</h2></div><button class="text-button" :disabled="locked" @click="act(refresh)">刷新评价记录 ↗</button></div>
    <p class="intro">测试与集成证据先决定硬门禁；模型按五个维度给出评分、依据和不确定性。代码或证据变化后，需要重新评价。</p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="busy" role="status">正在核对证据或等待独立评价完成…</p>
    <p v-if="!entries.length && !busy" class="empty">此运行还没有独立评价。</p>
    <article v-for="item in entries" :key="item.id" class="evaluation-record">
      <div class="section-line"><strong :class="['verdict', item.valid ? item.effective_verdict : 'inconclusive']">{{ !item.valid ? '已失效 · 需要新评价' : item.state === 'pending' ? '已保存 · 等待评价' : item.state === 'unsettled' ? '原结果未知 · 需要核对' : labels[item.effective_verdict] }}</strong><span class="record-id">{{ item.id.slice(0, 8) }}</span></div>
      <p v-if="item.parent_id">复核来源 {{ item.parent_id.slice(0, 8) }} · 原始评价继续保留</p>
      <template v-if="item.result">
        <p class="record-meta">原结论：{{ labels[item.result.verdict] }} · {{ item.result.rubric_version }} · {{ new Date(item.result.created_at).toLocaleString('zh-CN') }}</p>
        <ul class="hard-checks"><li v-for="check in item.result.hard_checks" :key="check.id"><strong>{{ labels[check.id] ?? check.id }} · {{ check.required === false ? '未要求' : labels[check.verdict] }}</strong><span>{{ check.reason }}</span></li></ul>
        <button v-if="item.result.hard_checks.some(check => ['build', 'types', 'static'].includes(check.id) && check.verdict !== 'inconclusive')" class="text-button" :disabled="locked" @click="readEvidence(item.id, 'checks')">查看本机检查报告 ↗</button>
        <div v-if="item.result.model" class="dimensions"><section v-for="dimension in item.result.model.dimensions" :key="dimension.name"><div class="section-line"><h3>{{ labels[dimension.name] }}</h3><span>{{ dimension.score }} / 4 · {{ labels[dimension.verdict] }}</span></div><p>{{ dimension.reason }}</p><p class="uncertainty">判断限制：{{ dimension.uncertainty }}</p><small>依据：<button v-for="name in dimension.evidence" :key="name" type="button" class="text-button" :disabled="locked" @click="readEvidence(item.id, name)">{{ labels[name] ?? name }} ↗</button></small></section></div>
        <p v-else-if="item.result.error === 'HARD_GATE_NOT_PASSED'">必需检查未全部通过，本次未请求模型审查。</p>
        <p v-else>本次模型审查未完整结束，保留为证据不足。</p>
        <details><summary>精确评价来源</summary><p class="fingerprint">{{ item.subject_hash }}</p><p>评价上下文 {{ item.result.evaluator.context_id }}</p><p v-if="'model' in item.result.evaluator.model_config">{{ item.result.evaluator.model_config.model }} · 配置 {{ item.result.evaluator.model_config.version }}</p><p v-else>离线注入验收记录</p></details>
        <section v-if="evidence?.id === item.id" class="evidence-copy" aria-label="冻结评价证据"><div class="section-line"><h3>{{ labels[evidence.section] ?? evidence.section }} · 原始证据</h3><button class="text-button" :disabled="locked" @click="evidence = null">收起</button></div><pre tabindex="0">{{ evidenceText }}</pre><p>已显示 {{ evidence.next_after }} / {{ evidence.total_chars }} 字符</p><button v-if="evidence.has_more" class="text-button" :disabled="locked" @click="readEvidence(item.id, evidence.section, true)">继续读取原文 ↗</button></section>
        <button class="text-button" :disabled="locked" @click="appeal(item.id)">补充证据并申请复核 ↗</button>
      </template>
      <div v-if="item.state === 'unsettled'" class="recovery"><label><input v-model="stopped" type="checkbox" :disabled="locked" />我已核对原评价进程停止</label><label>核对依据<textarea v-model="reason" rows="2" maxlength="2000" :disabled="locked" /></label><button class="quiet-button" :disabled="locked || !stopped || !reason.trim()" @click="settle(item.id)">记录为证据不足</button></div>
    </article>
    <button v-if="more" class="text-button" :disabled="locked" @click="act(() => load(true))">加载后续评价记录 ↗</button>
    <form class="evaluation-form" @submit.prevent="start">
      <h3>{{ parent ? `复核 ${parent.slice(0, 8)} 的原结论` : '请求新的独立评价' }}</h3>
      <label v-if="parent">补充证据或申诉理由<textarea v-model="reason" rows="3" maxlength="10000" required :disabled="locked" /></label>
      <div class="check-options"><label v-for="kind in checkKinds" :key="kind"><input v-model="selected[kind]" type="checkbox" :disabled="locked" @change="resetLocalApproval" />{{ labels[kind] }}</label></div>
      <p v-if="extraChecks.length">每个检查在一份代码副本中运行。请按数组格式填写程序和参数，例如 ["python", "-m", "compileall", "."]。</p>
      <label v-for="kind in extraChecks" :key="kind">{{ labels[kind] }}的程序与参数<textarea v-model="commandText[kind]" rows="2" :disabled="locked" required spellcheck="false" @input="resetLocalApproval" /></label>
      <label v-if="extraChecks.length" class="consent"><input v-model="localApproved" type="checkbox" :disabled="locked" @change="renewRequest" />我确认在本机运行上面填写的命令。</label>
      <p v-if="!model?.configured || !model.credential_available">请先在模型设置中连接可用模型。</p>
      <label class="consent"><input v-model="approved" type="checkbox" :disabled="locked" />允许将本次代码改动与评价证据发送给已配置的模型 {{ model?.model ?? '' }}，并产生相应调用费用。</label>
      <div class="form-actions"><button v-if="parent" type="button" class="text-button" :disabled="locked" @click="cancelAppeal">取消复核</button><button class="primary-button small" :disabled="locked || !approved || !model?.credential_available || !!parent && !reason.trim() || extraChecks.length > 0 && !localApproved">{{ parent ? '提交独立复核' : '开始独立评价' }}</button></div>
    </form>
  </section>
</template>

<style scoped>
.evaluation-panel { margin-top: 32px; padding-top: 28px; border-top: 1px solid var(--line-strong); }
h2 { font-size: 20px; margin: 10px 0; } h3 { font-size: 15px; margin: 0; }
.intro, .record-meta, .uncertainty, small, .evaluation-form p { color: var(--muted); font-size: 13px; line-height: 1.8; }
.evaluation-record { padding: 24px 0; border-bottom: 1px solid var(--line); }
.record-id, .fingerprint { font-family: monospace; font-size: 11px; overflow-wrap: anywhere; color: var(--muted); }
.verdict { font-size: 15px; } .pass { color: #33745d; } .fail { color: #ad4940; } .inconclusive { color: #8b6a36; }
.hard-checks { padding: 0; list-style: none; display: grid; gap: 8px; margin: 18px 0; }
.hard-checks li { display: grid; gap: 5px; font-size: 13px; } .hard-checks span { color: var(--muted); }
.dimensions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; margin: 20px 0; }
.dimensions section { padding: 16px; border: 1px solid var(--line); background: var(--surface); }
.dimensions p { font-size: 13px; line-height: 1.7; white-space: pre-wrap; overflow-wrap: anywhere; }
.dimensions .section-line span { font-size: 12px; white-space: nowrap; }
.evaluation-form { margin-top: 26px; padding: 22px; border: 1px solid var(--line-strong); background: var(--surface); }
.evaluation-form h3 { margin-bottom: 16px; } .check-options { display: flex; flex-wrap: wrap; gap: 22px; margin: 16px 0; }
.consent, .recovery label { display: block; font-size: 13px; line-height: 1.8; } input[type=checkbox] { margin-right: 8px; }
textarea { display: block; width: 100%; box-sizing: border-box; padding: 10px; margin: 8px 0 16px; background: var(--surface); border: 1px solid var(--line-strong); color: var(--ink); }
.empty { color: var(--muted); padding: 16px 0; } details { margin-bottom: 18px; font-size: 13px; }
.evidence-copy { margin: 18px 0; padding: 16px; border: 1px solid var(--line); } .evidence-copy pre { max-height: 360px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; line-height: 1.7; }
@media (max-width: 780px) { .dimensions { grid-template-columns: 1fr; } }
</style>
