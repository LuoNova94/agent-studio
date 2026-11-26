<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Agent, Message, Result, Task } from '../../shared/contracts'
import type { DecisionSummary, DecisionReview, DiscussionHistory, DiscussionMessage, DiscussionThread } from '../../shared/requests'
import DecisionReviewPanel from './DecisionReviewPanel.vue'

const props = defineProps<{ agents: Agent[]; tasks: Task[] }>()
const emit = defineEmits<{ activity: [busy: boolean]; projectVersion: [version: number] }>()
const threads = ref<DiscussionThread[]>([]), decisions = ref<DecisionSummary[]>([]), selected = ref('')
const history = ref<DiscussionHistory | null>(null), messages = ref<DiscussionMessage[]>([]), evidence = ref<string[]>([])
const review = ref<DecisionReview | null>(null), working = ref(false), error = ref(''), notice = ref('')
const creating = ref(false), title = ref(''), participants = ref<string[]>([]), taskId = ref(''), draft = ref('')
const conclusion = ref(''), supersedes = ref(''), sourceAgent = ref(''), sourceId = ref(''), sources = ref<Message[]>([])
const sourceAfter = ref(0), sourceMore = ref(false)
const joiningAgent = ref('')
const thread = computed(() => threads.value.find(item => item.id === selected.value))
const threadDecisions = computed(() => decisions.value.filter(item => item.data.thread_id === selected.value))
const activeAgents = computed(() => props.agents.filter(agent => agent.status === 'active'))
const availableMembers = computed(() => activeAgents.value.filter(agent => !thread.value?.participants.some(item => item.agent_id === agent.id)))
const replacements = computed(() => decisions.value.filter(item => item.effective && item.data.task_id === history.value?.task_id))
const sourceMembers = computed(() => props.agents.filter(agent => thread.value?.participants.some(item => item.agent_id === agent.id)))
const requests = new Map<string, string>()
let mounted = true, epoch = 0, sourceEpoch = 0
const api = window.agentStudio.discussions
function unwrap<T>(result: Result<T>): T { if (!result.ok) throw new Error(result.error.message); return result.value }
const name = (id: string | null) => id ? props.agents.find(agent => agent.id === id)?.profile.name ?? '原参与成员' : '你'
async function mutate<T>(kind: string, input: unknown, work: (request: string) => Promise<Result<T>>): Promise<T> {
  const key = JSON.stringify([kind, input]), request = requests.get(key) ?? crypto.randomUUID()
  requests.set(key, request)
  const result = unwrap(await work(request)); requests.delete(key); return result
}
async function action(work: () => Promise<void>) {
  if (working.value) return
  working.value = true; emit('activity', true); error.value = ''; notice.value = ''
  try { await work() } catch (failure) { if (mounted) error.value = failure instanceof Error ? failure.message : '操作未完成，请核对后重试' }
  finally { working.value = false; if (mounted) emit('activity', false) }
}
async function readThread(more = false) {
  const id = selected.value, token = ++epoch
  if (!id) { history.value = null; messages.value = []; return }
  const value = unwrap(await api.history(id, more ? history.value?.next_after ?? 0 : 0))
  if (!mounted || token !== epoch || id !== selected.value) return
  history.value = value
  messages.value = more ? [...messages.value, ...value.messages.filter(item => !messages.value.some(old => old.id === item.id))] : value.messages
  evidence.value = evidence.value.filter(id => messages.value.some(message => message.id === id))
  emit('projectVersion', value.project_version)
}
async function refresh() {
  async function readDecisions() {
    const items: DecisionSummary[] = []
    let after = 0
    while (mounted) {
      const page = unwrap(await api.decision_page(after))
      items.push(...page.items)
      if (!page.has_more) return items
      if (page.next_after <= after) throw new Error('决策记录读取未能继续，请重新核对')
      after = page.next_after
    }
    return items
  }
  const [loadedThreads, loadedDecisions] = await Promise.all([api.threads(), readDecisions()])
  if (!mounted) return
  threads.value = unwrap(loadedThreads); decisions.value = loadedDecisions
  if (!threads.value.some(item => item.id === selected.value)) selected.value = threads.value[0]?.id ?? ''
  await readThread()
}
watch(selected, () => {
  history.value = null; messages.value = []; evidence.value = []; review.value = null
  conclusion.value = ''; supersedes.value = ''; draft.value = ''; sourceAgent.value = ''; sources.value = []; sourceId.value = ''
  joiningAgent.value = ''
  void action(() => readThread())
})
async function create() {
  await action(async () => {
    const input = { title: title.value, participants: [...participants.value], task: taskId.value || null }
    const value = await mutate('create', input, request => api.create(input.title, input.participants, input.task, request))
    title.value = ''; participants.value = []; taskId.value = ''; creating.value = false
    await refresh(); selected.value = value.thread_id; await readThread()
  })
}
async function send() {
  await action(async () => {
    const input = { thread: selected.value, content: draft.value }
    await mutate('send', input, request => api.send(input.thread, input.content, request))
    draft.value = ''; await readThread(); notice.value = '讨论已保存。成为正式事实前仍需单独批准。'
  })
}
async function join() {
  const current = thread.value
  if (!current) return
  await action(async () => {
    const input = { thread: current.id, agent: joiningAgent.value, version: current.version }
    await mutate('join', input, request => api.join(input.thread, input.agent, input.version, request))
    joiningAgent.value = ''; review.value = null; await refresh()
    notice.value = '已追加参与成员。待批准提案需要按新的讨论版本重新整理。'
  })
}
async function close() {
  const current = thread.value
  if (!current) return
  await action(async () => {
    const input = { thread: current.id, version: current.version }
    await mutate('close', input, request => api.close(input.thread, input.version, request))
    review.value = null; await refresh(); notice.value = '讨论已关闭，原始记录和正式决策继续保留。'
  })
}
async function readSources(more = false) {
  const agent = props.agents.find(item => item.id === sourceAgent.value), token = ++sourceEpoch
  sources.value = more ? sources.value : []; sourceId.value = ''
  if (!more) sourceMore.value = false
  if (!agent) return
  const value = unwrap(await window.agentStudio.conversations.history(agent.conversation_id, more ? sourceAfter.value : 0))
  if (!mounted || token !== sourceEpoch || agent.id !== sourceAgent.value) return
  sources.value.push(...value.messages.filter(item => item.sender === 'assistant'))
  sourceAfter.value = value.next_after; sourceMore.value = value.has_more
}
async function share() {
  await action(async () => {
    const input = { thread: selected.value, message: sourceId.value }
    await mutate('share', input, request => api.share(input.thread, input.message, request))
    await readThread(); notice.value = '已引用原始回复，作者与身份版本由后台核对。'
  })
}
async function propose() {
  const current = history.value
  if (!current) return
  await action(async () => {
    const proposal = { thread_id: current.thread_id, content: conclusion.value, message_ids: [...evidence.value], artifact_ids: [],
      expected_project_version: current.project_version, expected_thread_version: current.version,
      expected_task_version: current.task_version, supersedes_id: supersedes.value || null }
    const value = await mutate('propose', proposal, request => api.propose(proposal, request))
    conclusion.value = ''; evidence.value = []; supersedes.value = ''
    await refresh(); review.value = unwrap(await api.review(value.decision_id)); notice.value = '提案已记录，尚未成为正式项目事实。'
  })
}
async function inspect(id: string, more = false) {
  const previous = more && review.value?.id === id ? review.value : null
  await action(async () => {
    const value = unwrap(await api.review(id, previous?.evidence_next_after ?? 0))
    review.value = previous && previous.hash === value.hash ? { ...value, evidence_messages: [...previous.evidence_messages, ...value.evidence_messages] } : value
  })
}
async function resolve(kind: 'approve' | 'reject', reason: string) {
  const current = review.value
  if (!current || kind === 'approve' && current.evidence_has_more) return
  await action(async () => {
    const input = { id: current.id, hash: current.hash, action: kind, reason }
    const result = await mutate('resolve', input, request => api.resolve(input.id, input.action, input.hash, input.reason, request))
    emit('projectVersion', result.project_version)
    await refresh(); review.value = unwrap(await api.review(input.id)); notice.value = kind === 'approve' ? '已批准为正式决策。后续运行使用新的项目事实。' : '提案已驳回，原始讨论保留。'
  })
}
onMounted(() => { void action(refresh) })
onBeforeUnmount(() => { mounted = false; epoch++; sourceEpoch++ })
</script>

<template>
  <section class="collaboration-panel" aria-label="共享讨论与正式决策">
    <aside class="discussion-rail">
      <div class="rail-heading"><h2>共同的讨论桌</h2><button class="text-button" :disabled="working" @click="creating = !creating">{{ creating ? '收起' : '＋ 新讨论' }}</button></div>
      <p class="muted rail-note">一份原始记录，多位成员参与。</p>
      <form v-if="creating" class="new-discussion" @submit.prevent="create">
        <label>讨论主题<input v-model="title" maxlength="200" :disabled="working" required /></label>
        <fieldset :disabled="working"><legend>参与成员</legend><label v-for="agent in activeAgents" :key="agent.id" class="check-label"><input v-model="participants" type="checkbox" :value="agent.id" />{{ agent.profile.name }}</label></fieldset>
        <label>关联任务<select v-model="taskId" :disabled="working"><option value="">项目层面的讨论</option><option v-for="task in tasks" :key="task.id" :value="task.id">{{ task.goal }}</option></select></label>
        <button class="primary-button small" :disabled="working || !title.trim() || !participants.length || participants.length > 30">创建共享讨论</button>
      </form>
      <nav aria-label="共享讨论列表"><button v-for="item in threads" :key="item.id" :class="['thread-link', { selected: selected === item.id }]" :disabled="working" @click="selected = item.id"><strong>{{ item.title }}</strong><span>{{ item.participants.length }} 位参与成员 · {{ item.status === 'closed' ? '已关闭' : item.task_id ? '关联任务' : '项目讨论' }}</span></button></nav>
      <button class="text-button rail-refresh" :disabled="working" @click="action(refresh)">刷新讨论与决策</button>
    </aside>
    <div class="discussion-workspace">
      <p v-if="error" role="alert" class="form-error">{{ error }}</p><p v-if="notice" role="status" class="notice">{{ notice }}</p>
      <div v-if="!thread" class="discussion-empty"><span class="eyebrow">DISCUSS → DECIDE</span><h2>先交换依据，再确定结论。</h2><p>创建讨论，邀请已有成员参与。你可以记录意见或引用成员的原始回复，再把选定的依据整理为正式提案。</p></div>
      <template v-else>
        <header class="thread-heading"><h2>{{ thread.title }}</h2><p>{{ thread.participants.map(item => name(item.agent_id)).join(' / ') }}</p><p v-if="thread.task_id" class="muted">关联任务：{{ tasks.find(task => task.id === thread?.task_id)?.goal ?? thread.task_id }}</p></header>
        <div v-if="thread.status === 'open'" class="thread-controls">
          <form v-if="availableMembers.length && thread.participants.length < 30" @submit.prevent="join"><label>追加参与成员<select v-model="joiningAgent" :disabled="working"><option value="">选择同项目成员</option><option v-for="agent in availableMembers" :key="agent.id" :value="agent.id">{{ agent.profile.name }}</option></select></label><button class="quiet-button" :disabled="working || !joiningAgent">加入本讨论</button></form>
          <button class="text-button" :disabled="working" @click="close">关闭讨论并保留记录</button>
        </div>
        <p v-else class="muted closed-thread" role="status">讨论已关闭。你仍可读取原始记录、查看正式决策及处理已有提案；新意见、成员和提案不再追加。</p>
        <p v-if="!history" role="status" class="muted">正在读取共同记录…</p>
        <div class="shared-messages">
          <p v-if="history && !messages.length" class="muted">把需要共同核对的背景写在这里，或引用一条已有成员回复。</p>
          <article v-for="message in messages" :key="message.id" class="shared-message"><div class="message-meta"><strong>{{ name(message.sender_agent_id) }}</strong><span v-if="message.profile_version">身份版本 {{ message.profile_version }}</span><span>#{{ message.sequence }} · {{ message.source_message_id ? '引用原始回复' : '讨论意见' }}</span><label class="evidence-choice"><input v-model="evidence" type="checkbox" :value="message.id" :disabled="working || evidence.length >= 100 && !evidence.includes(message.id)" />作为提案依据</label></div><p>{{ message.content }}</p></article>
          <button v-if="history?.has_more" class="text-button" :disabled="working" @click="action(() => readThread(true))">继续读取讨论记录</button>
        </div>
        <form class="shared-composer" @submit.prevent="send"><label class="sr-only" for="discussion-message">讨论意见</label><textarea id="discussion-message" v-model="draft" rows="3" maxlength="10000" :disabled="working || thread.status !== 'open'" placeholder="补充背景、疑问或需要共同核对的依据…" /><div class="composer-row"><span>意见持久保存；正式结论需要单独批准。</span><button class="primary-button small" :disabled="working || !draft.trim() || thread.status !== 'open'">记录讨论意见</button></div></form>
        <details class="source-picker"><summary>引用成员已有的原始回复</summary><p class="muted">不会代成员生成回复，原始内容和身份来源由后台核对。</p><label>参与成员<select v-model="sourceAgent" :disabled="working" @change="action(() => readSources())"><option value="">选择成员</option><option v-for="agent in sourceMembers" :key="agent.id" :value="agent.id">{{ agent.profile.name }}</option></select></label><label>已保存的回复<select v-model="sourceId" :disabled="working"><option value="">选择原始回复</option><option v-for="message in sources" :key="message.id" :value="message.id">#{{ message.sequence }} · {{ message.content.slice(0, 90) }}</option></select></label><p v-if="sourceId" class="source-preview">{{ sources.find(item => item.id === sourceId)?.content }}</p><button v-if="sourceMore" class="text-button" :disabled="working" @click="action(() => readSources(true))">继续读取原始回复</button><button class="quiet-button" :disabled="working || !sourceId || thread.status !== 'open'" @click="share">引用到本讨论</button></details>
        <section class="formal-decisions"><div class="section-heading"><h2>从讨论走向决策</h2><span>已选 {{ evidence.length }} 条依据</span></div>
          <form v-if="thread.status === 'open'" @submit.prevent="propose"><label>结论提案<textarea v-model="conclusion" rows="3" maxlength="10000" :disabled="working" placeholder="写明准备采用的结论、边界和约束" /></label><label v-if="replacements.length">替代已有正式决策<select v-model="supersedes" :disabled="working"><option value="">新增结论，不替代已有决策</option><option v-for="decision in replacements" :key="decision.id" :value="decision.id">{{ decision.data.content.slice(0, 100) }}</option></select></label><button class="quiet-button" :disabled="working || !history || !conclusion.trim() || !evidence.length">保存提案，进入审阅</button></form>
          <p v-if="!threadDecisions.length" class="muted">这里尚无正式提案。先选取讨论依据，再写明结论。</p>
          <article v-for="decision in threadDecisions" :key="decision.id" class="decision-row"><div><span class="decision-status">{{ decision.effective ? '当前有效' : decision.resolution?.action === 'approve' ? '已被替代' : decision.resolution ? '已驳回' : '待审阅' }}</span><p>{{ decision.data.content }}</p></div><button class="text-button" :disabled="working" @click="inspect(decision.id)">审阅提案 ↗</button></article>
          <DecisionReviewPanel v-if="review" :review="review" :agents="agents" :disabled="working" @resolve="resolve" @refresh="inspect(review.id)" @more="inspect(review.id, true)" />
        </section>
      </template>
    </div>
  </section>
</template>

<style scoped>
.collaboration-panel { display: grid; grid-template-columns: 245px minmax(0, 1fr); width: 100%; min-height: 0; padding: 26px 34px 0; }
.discussion-rail, .discussion-workspace { overflow-y: auto; padding-bottom: 42px; }
.discussion-rail { padding-right: 24px; border-right: 1px solid var(--line-strong); }
.discussion-workspace { padding: 0 30px 42px 32px; }
.rail-heading, .section-heading, .composer-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.rail-heading h2 { font-size: 16px; }.rail-heading button { white-space: nowrap; font-size: 11px; }
.rail-note { margin: 8px 0 22px; font-size: 11px; }
.thread-link { display: block; text-align: left; width: 100%; padding: 15px 10px; border-top: 1px solid var(--line-strong); }
.thread-link strong { display: block; font-weight: 500; overflow-wrap: anywhere; }.thread-link span { font-size: 10px; color: var(--muted); }
.thread-link.selected { background: var(--surface); box-shadow: inset 2px 0 var(--green); }.rail-refresh { margin-top: 18px; }
.new-discussion { padding-bottom: 20px; }.new-discussion label { display: block; margin-bottom: 12px; }
input:not([type=checkbox]), select, textarea { display: block; width: 100%; padding: 9px; margin: 7px 0 12px; color: var(--ink); background: var(--surface); border: 1px solid var(--line-strong); }
textarea { resize: vertical; }fieldset { border: 0; padding: 0; margin: 12px 0; }input[type=checkbox] { width: auto; flex-shrink: 0; }
.new-discussion .check-label { display: flex; align-items: center; gap: 8px; margin: 7px 0; }
.discussion-empty { max-width: 530px; padding: 70px 0; }.discussion-empty h2 { font-family: 'SimSun', serif; font-size: 27px; margin: 18px 0; }.discussion-empty p { color: var(--muted); line-height: 2; }
.thread-heading { margin-bottom: 24px; }.thread-heading p { color: var(--muted); font-size: 12px; margin-top: 8px; }
.thread-controls { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 20px; }.thread-controls form { display: flex; align-items: center; gap: 12px; }.thread-controls select { margin-bottom: 0; }.closed-thread { margin-bottom: 20px; }
.shared-message { border-top: 1px solid var(--line-strong); padding: 18px 0; }.message-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; font-size: 11px; color: var(--muted); }.message-meta strong { color: var(--ink); }
.evidence-choice { margin-left: auto; display: flex; align-items: center; gap: 6px; }.shared-message>p, .source-preview { white-space: pre-wrap; overflow-wrap: anywhere; margin-top: 12px; }
.shared-composer { margin: 18px 0 24px; }.composer-row>span, .section-heading>span { font-size: 11px; color: var(--muted); }
.source-picker { border-top: 1px solid var(--line-strong); padding: 16px 0; }.source-picker>p { margin: 10px 0; }.source-picker label { display: block; margin-top: 12px; }.source-preview { max-height: 260px; overflow: auto; }
.formal-decisions { border-top: 1px solid var(--line-strong); margin-top: 16px; padding-top: 24px; }.formal-decisions form { margin: 20px 0; }.formal-decisions form label { display: block; }
.decision-row { display: flex; justify-content: space-between; align-items: start; gap: 18px; padding: 16px 0; border-bottom: 1px solid var(--line-strong); }.decision-row p { white-space: pre-wrap; overflow-wrap: anywhere; }.decision-row button { flex-shrink: 0; }.decision-status { font-size: 10px; color: var(--green); }
.notice { color: var(--green); margin-bottom: 18px; }
@media (max-width: 1000px) { .collaboration-panel { grid-template-columns: 205px minmax(0, 1fr); }.discussion-workspace { padding-left: 20px; padding-right: 10px; }.composer-row { flex-wrap: wrap; } }
</style>
