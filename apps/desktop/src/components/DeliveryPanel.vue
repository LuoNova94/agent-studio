<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import type { DeliveryAction, DeliveryOverview, DeliveryReview, Recovery, Result, RunStatus } from '../../shared/contracts'

import type { DeliveryRequests, DeliveryResponses } from '../../shared/requests'
import IntegrationQueuePanel from './IntegrationQueuePanel.vue'

const props = defineProps<{ run: RunStatus }>()
const emit = defineEmits<{ activity: [busy: boolean]; changed: [] }>()
const overview = ref<DeliveryOverview | null>(null), review = ref<DeliveryReview | null>(null)
const localBusy = ref(false), queueBusy = ref(false), queueOwned = ref(false), error = ref(''), approved = ref(false)
const busy = computed(() => localBusy.value || queueBusy.value)
const recovery = ref<Recovery | null>(null), stopped = ref(false), reason = ref('')
const requests = new Map<string, string>()
const committed = computed(() => overview.value?.deliveries.some(item => item.kind === 'commit' && item.status === 'completed'))
const pending = computed(() => overview.value?.deliveries.filter(item => ['prepared', 'executing'].includes(item.status)) ?? [])
const unknown = computed(() => recovery.value?.operations.filter(item => item.tool === 'integration_test' && ['prepared', 'executing', 'unknown'].includes(item.status)) ?? [])
const taskState = computed(() => overview.value?.task_state ?? props.run.task_state)
const statuses: Record<string, string> = { prepared: '等待核对', executing: '尚待核对', completed: '已完成', blocked: '已阻塞或放弃' }
function unwrap<T>(result: Result<T>): T {
  if (!result.ok) throw new Error(result.error.code === 'UNKNOWN_TOOL_OUTCOME' ? '集成测试的原结果未知。请展开“中断与恢复核对”，核对测试及全部子进程停止后再恢复。' : result.error.message)
  return result.value
}
async function call<A extends DeliveryAction>(action: A, params: DeliveryRequests[A]): Promise<DeliveryResponses[A]> { return unwrap(await window.agentStudio.delivery.command(props.run.run_id, action, params)) }
function request(key: string) { if (!requests.has(key)) requests.set(key, crypto.randomUUID()); return requests.get(key)! }
async function load() {
  overview.value = await call('overview', {})
  if (committed.value) review.value = null
  else if (!review.value) review.value = overview.value.reviews.candidate ?? null
}
async function act(work: () => Promise<void>) {
  if (busy.value) return
  localBusy.value = true; emit('activity', true); error.value = ''; approved.value = false
  try { await work() } catch (failure) { error.value = failure instanceof Error ? failure.message : '交付未完成' }
  finally {
    // A lost reply may follow a completed Git effect; inspect durable state.
    try { await load() } catch (failure) { error.value ||= failure instanceof Error ? failure.message : '交付状态未确认' }
    localBusy.value = false; emit('activity', busy.value); emit('changed')
  }
}
async function inspect() {
  await act(async () => { review.value = await call('candidate.review', {}) })
}
function queueActivity(value: boolean) { queueBusy.value = value; emit('activity', busy.value) }
function queueChanged() { void act(async () => {}) }
async function approve() {
  if (!review.value || !approved.value) return
  const displayed = review.value
  await act(async () => {
    const key = displayed.action + ':' + displayed.hash
    await call(displayed.action === 'candidate.commit' ? 'candidate.commit' : 'integration.apply', { review_hash: displayed.hash, request_id: request(key) })
    requests.delete(key); review.value = null
  })
}
async function stop() { const result = await window.agentStudio.delivery.stop(props.run.run_id); if (!result.ok) error.value = result.error.message }
async function inspectRecovery() {
  await act(async () => { recovery.value = unwrap(await window.agentStudio.runtime.recovery(props.run.run_id)); stopped.value = false; reason.value = '' })
}
async function resolve(item: Recovery['operations'][number]) {
  const confirmed = stopped.value, explanation = reason.value
  if (!confirmed || !explanation.trim()) return
  await act(async () => {
    unwrap(await window.agentStudio.runtime.resolveTest(props.run.run_id, item.operation_id, item.workspace_hash, confirmed, explanation, request('resolve:' + item.operation_id)))
    recovery.value = unwrap(await window.agentStudio.runtime.recovery(props.run.run_id)); stopped.value = false; reason.value = ''
  })
}
async function resume(id: string) { await act(async () => { await call('delivery.resume', { delivery_id: id }) }) }
async function abandon(id: string) {
  const confirmed = stopped.value
  if (!confirmed || !reason.value.trim()) return
  await act(async () => { await call('delivery.abandon', { delivery_id: id, request_id: request('abandon:' + id), reason: reason.value, processes_stopped: confirmed }) })
}
onMounted(() => { void act(async () => { await load() }) })
</script>

<template>
  <section class="delivery-panel" aria-label="候选审阅与交付">
    <div class="section-line"><div><span class="eyebrow">REVIEW & DELIVERY</span><h2>{{ taskState === 'completed' ? '已集成，并通过最终复验' : '把已验证的改动，交付到项目。' }}</h2></div><button v-if="busy" class="quiet-button danger" @click="stop">停止当前交付操作</button><button v-else class="text-button" @click="act(async () => { review = null; await load() })">刷新交付记录 ↗</button></div>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="busy" role="status">正在核对代码或执行批准的测试。已有提交和工作区会保留。</p>
    <ol class="delivery-steps"><li :class="{ done: committed }"><span>01</span><strong>候选提交</strong><p>审阅完整改动，仅提交独立工作区。</p></li><li :class="{ done: taskState === 'completed' }"><span>02</span><strong>项目集成</strong><p>测试组合代码，再单独批准目标分支。</p></li></ol>
    <div v-if="taskState === 'verifying' && !pending.length" class="delivery-controls">
      <button v-if="!committed" class="primary-button small" :disabled="busy" @click="inspect">审阅候选改动</button>
      <p v-else>候选已提交。请在下方请求集成排队，再核对队首的组合改动。</p>
    </div>
    <IntegrationQueuePanel v-if="committed" :run="run" :branches="overview?.branches ?? []" :disabled="localBusy" @activity="queueActivity" @owned="queueOwned = $event" @changed="queueChanged" />
    <section v-if="review && !committed && taskState === 'verifying' && !pending.length" class="review-sheet" aria-label="完整改动与审批">
      <div class="section-line"><h3>{{ review.action === 'candidate.commit' ? '候选改动' : '组合改动' }}</h3><span class="review-fingerprint">审阅 {{ review.hash.slice(0, 12) }}</span></div>
      <p>{{ review.scope.goal }}</p><p v-if="review.action === 'workspace.integrate'">目标 {{ review.target_branch }} · {{ review.target_head?.slice(0, 12) }} → 候选 {{ review.candidate_commit?.slice(0, 12) }}</p><p v-if="review.changed_files.length">改动文件：{{ review.changed_files.join('、') }}</p>
      <pre class="candidate-diff" tabindex="0" aria-label="完整代码改动">{{ review.diff || '组合代码与当前目标没有文本差异。' }}</pre>
      <details><summary>身份、授权与测试证据</summary><p>身份版本 {{ review.scope.profile_version }} · 允许修改 {{ review.scope.write_paths.join('、') }}</p><pre>{{ JSON.stringify(review.scope.test_argv, null, 2) }}</pre><pre v-if="review.action === 'workspace.integrate'">测试退出码 {{ review.test.exit_code ?? '未知' }}
{{ review.test.output }}</pre><p class="review-fingerprint">完整审阅指纹 {{ review.hash }}</p></details>
      <label class="approval-line"><input v-model="approved" type="checkbox" :disabled="busy" />{{ review.action === 'candidate.commit' ? '我已审阅上述改动，批准提交到此任务的独立工作区。' : `我已审阅组合改动和测试，批准更新本地分支 ${review.target_branch} 及其已检出的工作区。` }}</label>
      <div class="review-footer"><p>{{ review.action === 'candidate.commit' ? '提交后仍须单独审阅并批准集成。' : '集成后会再次测试准确提交，通过才完成任务。' }}</p><button class="primary-button" :disabled="busy || !approved" @click="approve">{{ review.action === 'candidate.commit' ? '批准候选提交' : '批准本地集成并复验' }}</button></div>
    </section>
    <section v-if="overview?.deliveries.length" class="delivery-history" aria-label="交付历史"><h3>交付记录</h3><div v-for="item in overview.deliveries" :key="item.id"><span>{{ item.kind === 'commit' ? '候选提交' : '本地集成' }} · {{ statuses[item.status] ?? item.status }}</span><code>{{ item.commit.slice(0, 12) }}</code><button v-if="['prepared','executing'].includes(item.status) && !queueOwned" class="text-button" :disabled="busy" @click="resume(item.id)">明确恢复此交付 ↗</button><p v-if="item.test?.output">{{ item.test.output }}</p></div></section>
    <details class="delivery-recovery"><summary>中断与恢复核对</summary><p>未知测试先核对全部子进程停止；放弃保留现有代码和提交，不推断原结果。</p><button class="quiet-button" :disabled="busy" @click="inspectRecovery">检查未知测试与工作区</button><template v-if="recovery"><p>{{ recovery.workspace_matches ? '任务工作区与记录一致。' : '任务工作区存在变化，请核对后处理。' }}</p><p v-if="!unknown.length">没有需要人工核对的未知集成测试。</p></template><template v-if="unknown.length || pending.length"><label class="approval-line"><input v-model="stopped" type="checkbox" :disabled="busy" />我已核对原交付进程、测试及其全部子进程停止。</label><label>核对依据<textarea v-model="reason" rows="2" maxlength="2000" :disabled="busy" /></label><div v-for="item in unknown" :key="item.operation_id"><span>{{ item.operation_id.slice(0, 12) }} · 原结果未知</span><button class="quiet-button" :disabled="busy || !stopped || !reason.trim() || !item.workspace_matches" @click="resolve(item)">记录中断，保留未知结果</button></div><div v-for="item in pending" :key="item.id"><span>{{ item.id.slice(0, 12) }} · {{ item.kind === 'commit' ? '提交' : '集成' }}</span><button class="text-button danger" :disabled="busy || !stopped || !reason.trim() || unknown.length > 0" @click="abandon(item.id)">放弃此交付，保留代码并返工</button></div></template></details>
  </section>
</template>

<style scoped>
.delivery-panel { margin: 28px 0; padding: 28px 0; border-block: 1px solid var(--line-strong); }
h2 { font-family: 'SimSun', serif; font-size: 24px; margin-top: 10px; font-weight: 400; } h3 { font-size: 14px; font-weight: 500; }
.delivery-panel p { font-size: 12px; line-height: 1.9; margin: 12px 0; color: var(--muted); overflow-wrap: anywhere; }
.delivery-steps { display: grid; grid-template-columns: 1fr 1fr; gap: 35px; margin: 30px 0; padding: 0; list-style: none; }
.delivery-steps li { border-top: 1px solid var(--line); padding-top: 14px; }.delivery-steps li.done { border-color: var(--green); }
.delivery-steps span { margin-right: 15px; color: var(--muted); font-size: 11px; }.delivery-steps strong { font-size: 13px; font-weight: 500; }
.delivery-controls { display: flex; gap: 18px; align-items: end; margin: 24px 0; } label { display: block; font-size: 12px; }
select, textarea { display: block; padding: 9px; margin-top: 8px; border: 1px solid var(--line-strong); color: var(--ink); background: var(--surface); }
select { min-width: 220px; max-width: 100%; } textarea { width: 100%; resize: vertical; }
.review-sheet { margin-top: 26px; border-top: 2px solid var(--green); padding-top: 22px; }.review-fingerprint { font-size: 10px; color: var(--muted); overflow-wrap: anywhere; }
.candidate-diff { white-space: pre; overflow: auto; max-height: 480px; padding: 20px; font-size: 12px; tab-size: 4; border-block: 1px solid var(--line); }
details { margin-top: 20px; font-size: 12px; } summary { cursor: pointer; color: var(--green); }
.approval-line { display: flex; align-items: start; gap: 11px; margin: 25px 0 17px; line-height: 1.9; }.approval-line input { margin-top: 5px; flex: 0 0 auto; }
.review-footer { display: flex; justify-content: space-between; align-items: center; gap: 20px; }.review-footer p { font-size: 11px; }
.delivery-history { margin-top: 28px; }.delivery-history>div { border-bottom: 1px solid var(--line); padding: 15px 0; font-size: 12px; }.delivery-history code { margin-inline: 18px; font-size: 11px; color: var(--muted); }.delivery-history p { white-space: pre-wrap; }
.delivery-recovery { margin-top: 28px; }.delivery-recovery>div { display: flex; flex-wrap: wrap; gap: 18px; align-items: center; padding-block: 12px; }
@media (max-width: 1050px) { .review-footer, .delivery-controls { align-items: start; flex-direction: column; }.delivery-steps { gap: 20px; } }
</style>
