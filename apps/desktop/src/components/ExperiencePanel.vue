<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import type { Agent, Task, Experience, ExperienceSummary, ExperienceData, ExperienceSourceChoice, ExperienceUsage, ExperienceMatch, EvaluationStatus, EvaluationEvidence, Result } from '../../shared/requests'

const props = defineProps<{ agents: Agent[]; tasks: Task[] }>()
const emit = defineEmits<{ activity: [busy: boolean] }>()
const busy = ref(true), error = ref(''), records = ref<ExperienceSummary[]>([]), sources = ref<ExperienceSourceChoice[]>([])
const selected = ref<Experience | null>(null), uses = ref<ExperienceUsage[]>([]), assessments = ref<EvaluationStatus[]>([])
const more = ref(false), sourceMore = ref(false), usageMore = ref(false), evaluationMore = ref(false)
const editing = ref(false), sourceId = ref(''), supersedes = ref<string | null>(null)
const positive = ref(''), negative = ref(''), targetTask = ref(''), explanation = ref<ExperienceMatch | null>(null)
const approved = ref(false), reason = ref(''), useRun = ref(''), useEvaluation = ref('')
const outcome = ref<'helpful' | 'not_helpful' | 'harmful'>('helpful')
const evidence = ref<EvaluationEvidence | null>(null), evidenceText = ref('')
const form = reactive({ title:'', kind:'success' as 'success' | 'defect', pattern:'', advice:'', direction:'', paths:'', extensions:'.py', include:'', exclude:'', markers:'' })
const labels: Record<string,string> = { candidate:'待验证', validated:'已验证 · 待明确激活', active:'已激活', degraded:'已降级', retired:'已撤下', superseded:'已被新版替代',
  success:'成功模式', defect:'缺陷模式', helpful:'有帮助', not_helpful:'无帮助', harmful:'有害 · 停止推荐',
  candidate_confidence:'尚未验证', applicability_validated:'适用性已验证', supported_by_feedback:'有实际使用反馈支持', disputed:'存在争议',
  role_mismatch:'职责方向不符', file_type_mismatch:'文件类型不符', path_mismatch:'文件范围不符', required_term_missing:'缺少必要目标词', excluded_term:'命中排除词', version_mismatch:'版本标记不符' }
const selectable = computed(() => sources.value.filter(row => row.source))
const availableEvaluations = computed(() => assessments.value.filter(row => row.result && row.result.verdict !== 'inconclusive'))
let pending: { key:string; id:string } | null = null
function request(key: unknown) { const value = JSON.stringify(key); if (pending?.key !== value) pending = { key:value, id:crypto.randomUUID() }; return pending!.id }
function unwrap<T>(result: Result<T>): T { if (!result.ok) throw new Error(result.error.message); return result.value }
function split(value:string) { return value.split(/[\n,，]/).map(item => item.trim()).filter(Boolean) }
function lines(value:string) { return value.split(/\r?\n/).map(item => item.trim()).filter(Boolean) }
async function act(work:() => Promise<void>) {
  if (busy.value) return
  busy.value = true; emit('activity',true); error.value = ''
  try { await work() } catch (failure) { error.value = failure instanceof Error ? failure.message : '经验操作未完成' }
  finally { busy.value = false; emit('activity',false) }
}
async function loadRecords(append = false) {
  const page = unwrap(await window.agentStudio.learning.list(append ? records.value.at(-1)?.cursor ?? 0 : 0))
  records.value = append ? [...records.value,...page] : page; more.value = page.length === 20
}
async function loadSources(append = false) {
  const page = unwrap(await window.agentStudio.learning.sources(append ? sources.value.at(-1)?.cursor ?? 0 : 0))
  sources.value = append ? [...sources.value,...page] : page; sourceMore.value = page.length === 20
}
async function loadUses(append = false) {
  if (!selected.value) return
  const page = unwrap(await window.agentStudio.learning.usage(selected.value.id,append ? uses.value.at(-1)?.cursor ?? 0 : 0))
  uses.value = append ? [...uses.value,...page] : page; usageMore.value = page.length === 20
}
async function inspect(id:string) {
  selected.value = unwrap(await window.agentStudio.learning.get(id))
  approved.value = false; reason.value = ''; evidence.value = null; explanation.value = null
  useRun.value = ''; useEvaluation.value = ''; assessments.value = []; editing.value = false
  uses.value = []; usageMore.value = false; evaluationMore.value = false
  await loadUses()
}
async function refresh() {
  const results = await Promise.allSettled([loadRecords(),loadSources()])
  for (const result of results) if (result.status === 'rejected') throw result.reason
  if (selected.value) await inspect(selected.value.id)
}
function begin(row?:Experience) {
  editing.value = true; supersedes.value = row?.id ?? null; sourceId.value = row?.source_evaluation_id ?? ''
  const data = row?.data
  Object.assign(form,{title:data?.title ?? '',kind:data?.kind ?? 'success',pattern:data?.pattern ?? '',advice:data?.advice ?? '',
    direction:data?.scope.direction ?? '',paths:data?.scope.paths.join('\n') ?? '',extensions:data?.scope.extensions.join(', ') ?? '.py',
    include:data?.scope.include_terms.join('\n') ?? '',exclude:data?.scope.exclude_terms.join('\n') ?? '',
    markers:data?.scope.version_markers.map(item => `${item.path} | ${item.sha256}`).join('\n') ?? ''})
}
function sourceDefaults() {
  const task = props.tasks.find(item => item.id === sources.value.find(row => row.id === sourceId.value)?.task_id)
  const agent = props.agents.find(item => item.id === task?.agent_id)
  if (agent) form.direction = agent.profile.direction
  if (task) form.paths = task.write_paths.join('\n')
}
async function propose() {
  await act(async () => {
    const markers = form.markers.split('\n').filter(line => line.trim()).map(line => {
      const parts = line.split('|').map(item => item.trim())
      if (parts.length !== 2) throw new Error('每个版本标记填写：文件路径 | SHA-256')
      return {path:parts[0]!,sha256:parts[1]!}
    })
    const data:ExperienceData = { title:form.title,kind:form.kind,pattern:form.pattern,advice:form.advice,
      scope:{direction:form.direction,paths:lines(form.paths),extensions:split(form.extensions),include_terms:lines(form.include),exclude_terms:lines(form.exclude),version_markers:markers} }
    const result = unwrap(await window.agentStudio.learning.propose(sourceId.value,data,supersedes.value,request(['propose',sourceId.value,data,supersedes.value])))
    selected.value = result; editing.value = false; approved.value = false
    pending = null; await loadRecords(); await inspect(result.id)
  })
}
async function validate() {
  const row = selected.value
  if (!row || !positive.value || !negative.value) return
  await act(async () => {
    const result = unwrap(await window.agentStudio.learning.validate(row.id,[positive.value],[negative.value],row.version,request(['validate',row.id,row.version,positive.value,negative.value])))
    pending = null; selected.value = result; approved.value = false; await loadRecords()
  })
}
async function activate() {
  const row = selected.value
  if (!row?.validation || !approved.value || !reason.value.trim()) return
  await act(async () => {
    selected.value = unwrap(await window.agentStudio.learning.activate(row.id,row.validation!.hash,row.version,reason.value,request(['activate',row.id,row.version,row.validation!.hash,reason.value])))
    pending = null; approved.value = false; reason.value = ''; await loadRecords()
  })
}
async function retire() {
  const row = selected.value
  if (!row || !reason.value.trim()) return
  await act(async () => {
    selected.value = unwrap(await window.agentStudio.learning.retire(row.id,row.version,reason.value,request(['retire',row.id,row.version,reason.value])))
    pending = null; approved.value = false; reason.value = ''; await loadRecords()
  })
}
async function loadEvaluations(append = false) {
  const page = unwrap(await window.agentStudio.evaluation.history(useRun.value,append ? assessments.value.at(-1)?.cursor ?? 0 : 0))
  assessments.value = append ? [...assessments.value,...page] : page; evaluationMore.value = page.length === 20
}
async function selectUse() { assessments.value = []; useEvaluation.value = ''; await act(() => loadEvaluations()) }
async function feedback() {
  const row = selected.value
  if (!row || !useRun.value || !useEvaluation.value || !reason.value.trim()) return
  await act(async () => {
    selected.value = unwrap(await window.agentStudio.learning.feedback(row.id,useRun.value,useEvaluation.value,outcome.value,reason.value,row.version,
      request(['feedback',row.id,row.version,useRun.value,useEvaluation.value,outcome.value,reason.value])))
    pending = null; approved.value = false; reason.value = ''; await loadRecords()
  })
}
async function readSource(append = false) {
  if (!selected.value) return
  const page = unwrap(await window.agentStudio.evaluation.evidence(selected.value.source_evaluation_id,'tests',append ? evidence.value?.next_after ?? 0 : 0))
  if (append && evidence.value?.subject_hash !== page.subject_hash) throw new Error('证据来源已变化，请重新打开')
  evidenceText.value = append ? evidenceText.value + page.content : page.content; evidence.value = page
}
async function checkMatch() {
  if (!selected.value || !targetTask.value) return
  await act(async () => { explanation.value = unwrap(await window.agentStudio.learning.match(selected.value!.id,targetTask.value)) })
}
onMounted(async () => {
  emit('activity',true)
  try { await refresh() } catch (failure) { error.value = failure instanceof Error ? failure.message : '经验未加载' }
  finally { busy.value = false; emit('activity',false) }
})
</script>

<template>
  <section class="experience-panel" aria-label="经验学习">
    <div class="section-line"><div><span class="eyebrow">EXPERIENCE LIBRARY</span><h2>让经验，有来源也有边界。</h2></div><button class="text-button" :disabled="busy" @click="act(refresh)">刷新经验 ↗</button></div>
    <p class="intro">从可信评价提出候选，核对正例与反例，再明确激活。新任务只会收到适用的建议；经验不会更改项目规则或工具权限。</p>
    <p v-if="error" role="alert" class="form-error">{{ error }}</p><p v-if="busy" role="status">正在核对经验与来源…</p>
    <div class="section-line"><p class="muted">{{ records.length }} 条已加载记录 · 历史版本继续保留</p><button class="quiet-button" :disabled="busy" @click="begin()">＋ 提出候选经验</button></div>
    <p v-if="!records.length && !busy" class="empty">还没有候选经验。先完成任务和独立评价，再选择可信来源。</p>
    <div class="experience-layout"><aside aria-label="经验记录"><button v-for="row in records" :key="row.id" :class="['record-link',{selected:selected?.id === row.id}]" :disabled="busy" @click="act(() => inspect(row.id))"><strong>{{ row.data.title }}</strong><span>{{ labels[row.effective_status] }} · 版本 {{ row.revision }}</span><small>{{ row.source?.offline ? '离线验收来源' : '评价来源' }} · {{ row.id.slice(0,8) }}</small></button><button v-if="more" class="text-button" :disabled="busy" @click="act(() => loadRecords(true))">继续加载记录 ↗</button></aside>
      <article v-if="selected && !editing" class="detail" aria-label="经验详情">
        <div class="section-line"><h3>{{ selected.data.title }}</h3><strong>{{ labels[selected.effective_status] }}</strong></div>
        <p class="meta">{{ labels[selected.data.kind] }} · 修订 {{ selected.revision }} · {{ selected.confidence === 'candidate' ? '尚未验证' : labels[selected.confidence] }}</p>
        <p v-if="selected.source?.offline" class="notice">离线注入验收记录：证明工程流程可用，真实供应商质量与收益仍待验收。</p>
        <p v-if="selected.source_error" class="notice">来源已失去可信依据，此版本不能继续推荐。请查看来源复核结果并提出新候选。</p>
        <h4>模式与建议</h4><p class="preserve">{{ selected.data.pattern }}</p><blockquote>{{ selected.data.advice }}</blockquote>
        <h4>适用条件</h4><dl><dt>职责方向</dt><dd>{{ selected.data.scope.direction }}</dd><dt>文件范围</dt><dd>{{ selected.data.scope.paths.join('、') }} · {{ selected.data.scope.extensions.join('、') }}</dd><dt>目标必须包含</dt><dd>{{ selected.data.scope.include_terms.join('、') }}</dd><dt>目标排除词</dt><dd>{{ selected.data.scope.exclude_terms.join('、') || '未设置' }}</dd></dl>
        <p v-for="marker in selected.data.scope.version_markers" :key="marker.path" class="fingerprint">版本标记 {{ marker.path }} · {{ marker.sha256 }}</p>
        <details><summary>来源与准确版本</summary><p>来源评价 {{ selected.source_evaluation_id }}</p><p v-if="selected.supersedes_id">替代版本 {{ selected.supersedes_id }}</p><p class="fingerprint">经验指纹 {{ selected.hash }}</p><p class="fingerprint" v-if="selected.source">来源指纹 {{ selected.source.hash }}</p></details>
        <button class="text-button" :disabled="busy" @click="act(() => readSource())">查看来源独立测试证据 ↗</button>
        <section v-if="evidence" aria-label="来源测试证据"><pre tabindex="0">{{ evidenceText }}</pre><p>已显示 {{ evidence.next_after }} / {{ evidence.total_chars }} 字符</p><button v-if="evidence.has_more" class="text-button" :disabled="busy" @click="act(() => readSource(true))">继续读取证据 ↗</button></section>
        <div class="check-form"><h4>核对任务是否适用</h4><label>目标任务<select v-model="targetTask" :disabled="busy"><option value="">选择任务</option><option v-for="task in tasks" :key="task.id" :value="task.id">{{ task.goal }}</option></select></label><button class="quiet-button" :disabled="busy || !targetTask" @click="checkMatch">检查适用条件</button><p v-if="explanation">{{ explanation.applies ? '符合适用条件；激活后可供新任务检索。' : `不适用：${explanation.gaps.map(gap => labels[gap] ?? gap).join('、')}` }}</p></div>
        <section v-if="selected.validation" aria-label="正反例验证"><h4>已保留的正反例</h4><p v-for="sample in selected.validation.positive" :key="sample.task_id">正例 · {{ sample.goal }} · 命中</p><p v-for="sample in selected.validation.negative" :key="sample.task_id">反例 · {{ sample.goal }} · 拒绝（{{ sample.gaps.map(gap => labels[gap] ?? gap).join('、') }}）</p><p class="fingerprint">验证指纹 {{ selected.validation.hash }}</p></section>
        <form v-if="['candidate','validated','degraded'].includes(selected.status) && !selected.source_error" class="check-form" @submit.prevent="validate"><h4>验证迁移适用性</h4><p>正例需不同于来源任务；反例必须被适用条件拒绝。</p><label>正例任务<select v-model="positive" required :disabled="busy"><option value="">选择正例</option><option v-for="task in tasks" :key="task.id" :value="task.id">{{ task.goal }}</option></select></label><label>反例任务<select v-model="negative" required :disabled="busy"><option value="">选择反例</option><option v-for="task in tasks" :key="task.id" :value="task.id">{{ task.goal }}</option></select></label><button class="quiet-button" :disabled="busy || !positive || !negative || positive === negative">验证正例与反例</button></form>
        <section class="check-form"><label>本次核对理由<textarea v-model="reason" maxlength="2000" rows="2" :disabled="busy" /></label><template v-if="selected.status === 'validated' && !selected.source_error"><label class="consent"><input v-model="approved" type="checkbox" :disabled="busy" />我已审阅此版本的来源、适用条件和正反例，明确将其激活为建议。</label><button class="primary-button small" :disabled="busy || !approved || !reason.trim()" @click="activate">明确激活此版本</button></template><button v-if="!['retired','superseded'].includes(selected.status)" class="text-button" :disabled="busy || !reason.trim()" @click="retire">撤下此版本</button><button class="text-button" :disabled="busy" @click="begin(selected)">修订为新候选 ↗</button></section>
        <section aria-label="经验使用与反馈"><h4>实际使用与反馈</h4><p v-if="!uses.length">尚无任务使用此版本。适用的新运行会冻结建议与来源。</p><template v-else><label>使用运行<select v-model="useRun" :disabled="busy" @change="selectUse"><option value="">选择实际使用记录</option><option v-for="use in uses" :key="use.run_id" :value="use.run_id">{{ use.goal }} · {{ use.run_id.slice(0,8) }}</option></select></label><button v-if="usageMore" class="text-button" :disabled="busy" @click="act(() => loadUses(true))">继续加载使用记录 ↗</button><label>使用后的独立评价<select v-model="useEvaluation" :disabled="busy || !useRun"><option value="">选择已完成的评价</option><option v-for="assessment in availableEvaluations" :key="assessment.id" :value="assessment.id">{{ assessment.id.slice(0,8) }} · {{ assessment.result?.verdict === 'pass' ? '通过' : '未通过' }}</option></select></label><button v-if="evaluationMore" class="text-button" :disabled="busy" @click="act(() => loadEvaluations(true))">继续加载评价 ↗</button><label>效果<select v-model="outcome" :disabled="busy"><option value="helpful">有帮助</option><option value="not_helpful">无帮助</option><option value="harmful">有害，立即降级</option></select></label><p>反馈使用上方“本次核对理由”。有害反馈会停止推荐，修订后须重新验证。</p><button class="quiet-button" :disabled="busy || !useEvaluation || !reason.trim()" @click="feedback">保存使用反馈</button></template><p v-for="(item,index) in selected.feedback" :key="index">{{ labels[item.outcome] }}{{ item.source_error ? '（反馈依据需复核）' : '' }} · {{ item.reason }} · 运行 {{ item.run_id.slice(0,8) }}</p><p v-if="selected.feedback_total > selected.feedback.length">显示最近 {{ selected.feedback.length }} 条，共 {{ selected.feedback_total }} 条。完整记录已保留。</p></section>
      </article>
      <form v-if="editing" class="detail candidate-form" @submit.prevent="propose"><h3>{{ supersedes ? '修订为新候选，原版本继续保留' : '提出候选经验' }}</h3><p>候选只保存建议，验证并明确激活后才可供任务使用。</p><label>可信来源评价<select v-model="sourceId" required :disabled="busy" @change="sourceDefaults"><option value="">选择已核对的来源</option><option v-for="source in selectable" :key="source.id" :value="source.id">{{ source.goal }} · {{ source.id.slice(0,8) }}{{ source.source?.offline ? ' · 离线验收' : '' }}</option></select></label><p v-if="!selectable.length">当前已加载记录中没有可用来源。未完成、存在争议或证据不足的评价不能用于经验。</p><button v-if="sourceMore" type="button" class="text-button" :disabled="busy" @click="act(() => loadSources(true))">继续加载来源 ↗</button><label>名称<input v-model="form.title" required maxlength="100" :disabled="busy" /></label><label>类型<select v-model="form.kind" :disabled="busy"><option value="success">成功模式</option><option value="defect">缺陷模式</option></select></label><label>观察到的模式<textarea v-model="form.pattern" required maxlength="2000" rows="2" :disabled="busy" /></label><label>给未来任务的建议<textarea v-model="form.advice" required maxlength="2000" rows="3" :disabled="busy" /></label><label>适用职责方向<input v-model="form.direction" required maxlength="500" :disabled="busy" /></label><label>适用文件或目录（每行一项）<textarea v-model="form.paths" required rows="2" :disabled="busy" /></label><label>文件后缀（逗号分隔）<input v-model="form.extensions" required :disabled="busy" /></label><label>目标必须包含的词（每行一项，全部满足）<textarea v-model="form.include" required rows="2" :disabled="busy" /></label><label>目标排除词（每行一项）<textarea v-model="form.exclude" rows="2" :disabled="busy" /></label><details><summary>限制到明确版本（可选）</summary><p>核对仓库中已提交文件的 SHA-256。每行填写“文件路径 | SHA-256”。</p><textarea v-model="form.markers" rows="2" :disabled="busy" /></details><div class="form-actions"><button type="button" class="text-button" :disabled="busy" @click="editing = false">取消</button><button class="primary-button small" :disabled="busy || !sourceId">保存候选，等待验证</button></div></form>
    </div>
  </section>
</template>

<style scoped>
.experience-panel { flex:1; min-width:0; overflow-y:auto; padding:27px 35px 40px; }
h2 { font-size:22px; margin:12px 0; } h3 { font-size:18px; margin:0; } h4 { font-size:14px; margin:24px 0 12px; }
.intro,.meta,.notice,.check-form p,.candidate-form p { font-size:13px; line-height:1.8; color:var(--muted); }
.experience-layout { display:grid; grid-template-columns:240px minmax(0,1fr); gap:28px; margin-top:22px; }
.record-link { display:grid; gap:8px; width:100%; padding:18px 14px; margin-bottom:10px; text-align:left; border:1px solid var(--line); color:var(--ink); background:transparent; }
.record-link.selected { border-color:var(--line-strong); background:var(--surface); } .record-link span,.record-link small { font-size:12px; color:var(--muted); }
.detail { min-width:0; padding:24px; border:1px solid var(--line); background:var(--surface); } .detail p,dd,dt { font-size:13px; line-height:1.8; }
.notice { padding:12px; border-left:2px solid #a18b63; } blockquote { margin:16px 0; padding:14px 18px; border-left:2px solid var(--line-strong); line-height:1.9; font-size:14px; white-space:pre-wrap; overflow-wrap:anywhere; }
dl { display:grid; grid-template-columns:110px minmax(0,1fr); gap:8px; } dt { color:var(--muted); } dd { margin:0; overflow-wrap:anywhere; }
.fingerprint { font-family:monospace; font-size:11px!important; color:var(--muted); overflow-wrap:anywhere; } .preserve { white-space:pre-wrap; overflow-wrap:anywhere; }
.check-form { margin-top:22px; padding:16px 0; border-top:1px solid var(--line); } label { display:block; font-size:13px; line-height:1.8; margin:12px 0; }
select,input:not([type=checkbox]),textarea { display:block; box-sizing:border-box; width:100%; margin-top:7px; padding:10px; border:1px solid var(--line-strong); color:var(--ink); background:var(--surface); font:inherit; }
.consent { margin-bottom:16px; } input[type=checkbox] { margin-right:8px; } details { font-size:13px; margin:18px 0; } pre { max-height:300px; overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere; font-size:12px; line-height:1.8; }
@media(max-width:1050px) { .experience-layout { grid-template-columns:1fr; } .experience-layout aside { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; } }
</style>
