<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { DeliveryAction, Result, RunStatus } from '../../shared/contracts'
import type { DeliveryRequests, DeliveryResponses, IntegrationReview, QueueOverview } from '../../shared/requests'

const props = defineProps<{ run: RunStatus; branches: string[]; disabled: boolean }>()
const emit = defineEmits<{ activity: [busy: boolean]; changed: []; owned: [value: boolean] }>()
const overview = ref<QueueOverview | null>(null), review = ref<IntegrationReview | null>(null)
const working = ref(false), error = ref(''), branch = ref(''), approved = ref(false), reason = ref('')
const disabled = computed(() => working.value || props.disabled)
const current = computed(() => overview.value?.items.filter(item => item.run_id === props.run.run_id).at(-1))
const turn = computed(() => !!current.value && current.value.id === overview.value?.head_id)
const requests = new Map<string,string>()
let initialized = false
const statuses: Record<string,string> = { queued:'等待队首', reviewed:'等待单独批准', executing:'需要核对或明确恢复', completed:'集成与复验已完成', blocked:'需要返工', cancelled:'已撤回排队' }
function unwrap<T>(value: Result<T>): T { if (!value.ok) throw new Error(value.error.message); return value.value }
async function call<A extends DeliveryAction>(action: A, params: DeliveryRequests[A]): Promise<DeliveryResponses[A]> {
  return unwrap(await window.agentStudio.delivery.command(props.run.run_id, action, params))
}
function request(key: string) { if (!requests.has(key)) requests.set(key,crypto.randomUUID()); return requests.get(key)! }
async function load() {
  const value = await call('queue.overview', {})
  overview.value = value; review.value = value.review; approved.value = false
  emit('owned', value.items.some(item => item.run_id === props.run.run_id && item.status !== 'cancelled'))
}
async function act(work: () => Promise<void>) {
  if (disabled.value) return
  working.value = true; emit('activity', true); error.value = ''; approved.value = false
  try { await work() } catch (failure) { error.value = failure instanceof Error ? failure.message : '队列操作尚未确认，请核对记录' }
  finally {
    try { await load() } catch (failure) { error.value ||= failure instanceof Error ? failure.message : '队列状态尚未确认' }
    working.value = false; emit('activity', false); emit('changed')
  }
}
async function enqueue() {
  const version = overview.value?.task_version
  if (!version) return
  const params = { target_branch:branch.value, expected_version:version }
  await act(async () => { const key = JSON.stringify(['enqueue',params]); await call('queue.request',{...params,request_id:request(key)}); requests.delete(key) })
}
async function inspect() {
  const item = current.value
  if (item) await act(async () => { await call('queue.review',{queue_id:item.id}) })
}
async function approve() {
  const item = current.value, displayed = review.value
  if (!item || !displayed || !approved.value || !turn.value || item.review_hash !== displayed.hash) return
  await act(async () => { const key = 'apply:'+item.id+':'+displayed.hash; await call('queue.apply',{queue_id:item.id,review_hash:displayed.hash,request_id:request(key)}); requests.delete(key) })
}
async function resume() {
  const item = current.value
  if (item) await act(async () => { const key = 'resume:'+item.id; await call('queue.resume',{queue_id:item.id,request_id:request(key)}); requests.delete(key) })
}
async function cancel() {
  const item = current.value, explanation = reason.value
  if (item && explanation.trim()) await act(async () => { const key = JSON.stringify(['cancel',item.id,explanation]); await call('queue.cancel',{queue_id:item.id,reason:explanation,request_id:request(key)}); requests.delete(key); reason.value = '' })
}
watch(() => props.disabled, value => { if (!value && !initialized) { initialized = true; void act(async () => {}) } }, {immediate:true})
</script>

<template>
  <section class="integration-queue" aria-label="串行集成队列">
    <div class="queue-heading"><h3>按顺序交付到项目</h3><button class="text-button" :disabled="disabled" @click="act(async () => { await call('queue.reconcile',{}) })">核对队列记录</button></div>
    <p>排队后仍需审阅队首的组合代码与测试，再单独批准本地集成。刷新与核对不会重新执行交付。</p>
    <p v-if="error" role="alert" class="form-error">{{ error }}</p>
    <p v-if="working" role="status">正在处理当前明确请求，原候选和交付记录会保留。</p>
    <form v-if="overview && (!current || current.status === 'cancelled') && run.task_state === 'verifying'" class="queue-enqueue" @submit.prevent="enqueue"><label>接收改动的本地分支<select v-model="branch" :disabled="disabled"><option value="" disabled>选择目标分支</option><option v-for="name in branches" :key="name" :value="name">{{ name }}</option></select></label><button class="quiet-button" :disabled="disabled || !branch">请求集成排队</button></form>
    <ol v-if="overview?.items.length" class="queue-list"><li v-for="item in overview.items" :key="item.id" :class="{current:item.run_id === run.run_id}"><span>#{{ item.sequence }}{{ item.id === overview.head_id ? ' · 当前队首' : '' }}</span><strong>{{ item.run_id === run.run_id ? '当前候选' : `任务 ${item.task_id.slice(0,8)}` }} → {{ item.target_branch }}</strong><span>{{ statuses[item.status] }}</span></li></ol>
    <template v-if="current">
      <p v-if="!turn && ['queued','reviewed','executing'].includes(current.status)">请先在任务记录选择队首对应的原运行，处理后再回到此候选。</p>
      <button v-if="turn && ['queued','reviewed'].includes(current.status)" class="primary-button small" :disabled="disabled" @click="inspect">测试并审阅队首组合改动</button>
      <button v-if="turn && current.status === 'executing'" class="quiet-button" :disabled="disabled" @click="resume">明确恢复原集成请求</button>
      <p v-if="current.status === 'executing'">原测试结果未知时，先在下方“中断与恢复核对”确认全部子进程停止并记录依据，再明确恢复。</p>
      <p v-if="current.status === 'blocked'">原候选和记录已保留。先核对冲突或过期事实，再明确批准新尝试完成返工，使用新候选重新排队。</p>
      <section v-if="turn && current.status === 'reviewed' && review && current.review_hash === review.hash" class="queue-review" aria-label="队首完整改动与审批">
        <h3>当前队首的组合审阅</h3><p>{{ review.scope.goal }}</p><p>目标 {{ review.target_branch }} · {{ review.target_head.slice(0,12) }} → 候选 {{ review.candidate_commit.slice(0,12) }}</p><p v-if="review.changed_files.length">改动文件：{{ review.changed_files.join('、') }}</p>
        <pre class="queue-diff" tabindex="0" aria-label="队首完整代码改动">{{ review.diff || '组合代码与目标没有文本差异。' }}</pre>
        <details><summary>身份、授权与测试证据</summary><p>身份版本 {{ review.scope.profile_version }} · 任务版本 {{ review.scope.task_version }}</p><p>允许修改：{{ review.scope.write_paths.join('、') }}</p><pre>{{ JSON.stringify(review.scope.test_argv,null,2) }}</pre><pre>测试退出码 {{ review.test.exit_code ?? '未知' }}
{{ review.test.output }}</pre><p class="fingerprint">完整审阅指纹 {{ review.hash }}</p></details>
        <label class="queue-approval"><input v-model="approved" type="checkbox" :disabled="disabled" />我已核对上述完整组合改动和测试，批准更新本地分支 {{ review.target_branch }} 及其已检出的工作区。</label><button class="primary-button" :disabled="disabled || !approved" @click="approve">批准队首集成并复验</button>
      </section>
      <details v-if="['queued','reviewed','blocked'].includes(current.status)" class="queue-withdraw"><summary>撤回此排队请求</summary><p>只撤回尚未执行的队列请求，保留代码与原记录。</p><label>撤回依据<textarea v-model="reason" maxlength="2000" rows="2" :disabled="disabled" /></label><button class="text-button danger" :disabled="disabled || !reason.trim()" @click="cancel">撤回排队，保留候选</button></details>
    </template>
  </section>
</template>

<style scoped>
.integration-queue { padding: 24px 0; border-top: 1px solid var(--line-strong); }.queue-heading { display: flex; justify-content: space-between; align-items: center; gap: 18px; }
p { font-size: 12px; color: var(--muted); margin: 13px 0; line-height: 1.9; overflow-wrap: anywhere; }.queue-enqueue { display: flex; gap: 18px; align-items: end; margin: 22px 0; }
label, summary { font-size: 12px; }summary { color: var(--green); cursor: pointer; }select, textarea { display: block; padding: 9px; margin-top: 8px; border: 1px solid var(--line-strong); background: var(--surface); color: var(--ink); }select { min-width: 220px; }textarea { width: 100%; resize: vertical; }
.queue-list { padding: 0; list-style: none; margin: 24px 0; }.queue-list li { display: grid; grid-template-columns: 120px minmax(0,1fr) 170px; gap: 15px; padding: 13px 8px; border-bottom: 1px solid var(--line-strong); font-size: 11px; }.queue-list strong { font-weight: 500; overflow-wrap: anywhere; }.queue-list .current { background: var(--surface); }
.queue-review { margin-top: 25px; border-top: 2px solid var(--green); padding-top: 22px; }.queue-diff { max-height: 480px; overflow: auto; padding: 18px; font-size: 12px; border-block: 1px solid var(--line-strong); white-space: pre; }.queue-review details pre { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 11px; }.fingerprint { font-size: 10px; }
.queue-approval { display: flex; align-items: start; gap: 10px; margin: 24px 0 18px; }.queue-approval input { width: auto; flex-shrink: 0; margin-top: 5px; }.queue-withdraw { margin-top: 24px; }.queue-withdraw button { margin-top: 10px; }
@media (max-width:1000px) { .queue-list li { grid-template-columns: 100px minmax(0,1fr); }.queue-list li>span:last-child { grid-column:2; }.queue-enqueue { flex-wrap: wrap; } }
</style>
