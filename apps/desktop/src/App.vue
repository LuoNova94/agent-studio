<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import AgentEditor from './components/AgentEditor.vue'
import ModelSettings from './components/ModelSettings.vue'
import PermissionSettings from './components/PermissionSettings.vue'
import TaskPanel from './components/TaskPanel.vue'
import CollaborationPanel from './components/CollaborationPanel.vue'
import ExperiencePanel from './components/ExperiencePanel.vue'
import SnapshotPanel from './components/SnapshotPanel.vue'
import type { Agent, ChatTurn, Message, Project, Result, Task } from '../shared/contracts'

const projects = ref<Project[]>([])
const activeProject = ref<Project | null>(null)
const agents = ref<Agent[]>([])
const selectedAgent = ref<Agent | null>(null)
const messages = ref<Message[]>([])
const tasks = ref<Task[]>([])
const chatTurn = ref<ChatTurn | null>(null)
const chatActive = computed(() => !!chatTurn.value && ['queued', 'running', 'paused'].includes(chatTurn.value.state))
const replyIssue = computed(() => {
  const payload = chatTurn.value?.last_event?.payload
  const code = payload && 'code' in payload ? payload.code : undefined
  const labels: Record<string, string> = { CREDENTIAL_MISSING: '请在模型设置中连接此版本的密钥', CREDENTIAL_UNAVAILABLE: '系统暂时无法读取密钥',
    WORKER_START_FAILED: '回复进程未能正常启动', PROVIDER_ERROR: '模型服务未能完成请求，请检查账户或稍后继续',
    INCOMPLETE_MODEL_TURN: '连接中断，未保存不完整回复', CHAT_PAUSED: '本次回复已暂停' }
  return code ? labels[code] ?? '本次回复中断，可以继续或取消' : ''
})
const unanswered = computed(() => {
  const last = messages.value.at(-1)
  return last?.sender === 'user' && !last.task_id && !chatActive.value && last.id !== chatTurn.value?.user_message_id ? last : null
})
let pollTimer: ReturnType<typeof setInterval> | undefined
let polling = false
const view = ref<'conversation' | 'tasks' | 'collaboration' | 'experience' | 'team' | 'settings'>('conversation')
const editor = ref<{ agent?: Agent } | null>(null)
const busy = ref(false)
const loading = ref(true)
const error = ref('')
const draft = ref('')
const draftRequest = ref(crypto.randomUUID())
const messageEnd = ref<HTMLElement | null>(null)
const showLocalInfo = ref(false)
const snapshotBusy = ref(false)
const systemInfo = ref<{ version: string; platform: string; data_path: string } | null>(null)
let selectionEpoch = 0
const activeAgents = computed(() => agents.value.filter(agent => agent.status === 'active'))
const currentArchitect = computed(() => agents.value.find(agent => agent.kind === 'architect'))
const displaySkills = computed(() => {
  const skills = selectedAgent.value?.profile.skills ?? []
  const result: { skill: (typeof skills)[number]; depth: number }[] = []
  const visited = new Set<string>()
  function walk(parent: string | undefined, depth: number) {
    for (const skill of skills.filter(item => item.parent_id === parent)) {
      if (visited.has(skill.id)) continue
      visited.add(skill.id)
      result.push({ skill, depth })
      if (depth < 8) walk(skill.id, depth + 1)
    }
  }
  walk(undefined, 0)
  for (const skill of skills) if (!visited.has(skill.id)) result.push({ skill, depth: 0 })
  return result
})
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })
function unwrap<T>(result: Result<T>): T { if (!result.ok) throw new Error(result.error.message); return result.value }
function report(failure: unknown) { error.value = failure instanceof Error ? failure.message : '操作未完成，请重试' }
async function scrollEnd() { await nextTick(); messageEnd.value?.scrollIntoView({ behavior: 'smooth', block: 'end' }) }

async function selectAgent(agent: Agent) {
  const epoch = ++selectionEpoch
  selectedAgent.value = agent
  messages.value = []
  chatTurn.value = null
  draft.value = ''
  draftRequest.value = crypto.randomUUID()
  localStorage.setItem('agent:' + activeProject.value!.id, agent.id)
  try {
    let after = 0
    const history: Message[] = []
    while (true) {
      const page = unwrap(await window.agentStudio.conversations.history(agent.conversation_id, after))
      history.push(...page.messages)
      after = page.next_after
      if (!page.has_more) break
    }
    const latest = unwrap(await window.agentStudio.chat.latest(agent.conversation_id))
    if (epoch !== selectionEpoch) return
    messages.value = history
    chatTurn.value = latest
    await scrollEnd()
  } catch (failure) { if (epoch === selectionEpoch) report(failure) }
}

async function refresh(preferredAgent?: string) {
  agents.value = unwrap(await window.agentStudio.agents.list())
  tasks.value = unwrap(await window.agentStudio.tasks.list())
  const preferred = preferredAgent ?? selectedAgent.value?.id ?? localStorage.getItem('agent:' + activeProject.value!.id)
  const chosen = agents.value.find(agent => agent.id === preferred) ?? activeAgents.value[0]
  if (chosen) await selectAgent(chosen)
}

async function openProject(id: string) {
  busy.value = true
  error.value = ''
  try {
    ++selectionEpoch
    activeProject.value = unwrap(await window.agentStudio.projects.open(id))
    selectedAgent.value = null
    localStorage.setItem('project', id)
    await refresh()
  } catch (failure) { report(failure) }
  finally { busy.value = false }
}

async function addProject() {
  busy.value = true
  error.value = ''
  try {
    const created = unwrap(await window.agentStudio.projects.add())
    if (!created) return
    projects.value = unwrap(await window.agentStudio.projects.list())
    await openProject(created.project_id)
  } catch (failure) { report(failure) }
  finally { busy.value = false }
}

async function send() {
  if (!selectedAgent.value || !draft.value.trim() || busy.value || chatActive.value) return
  const conversation = selectedAgent.value.conversation_id
  busy.value = true
  error.value = ''
  try {
    const message = unwrap(await window.agentStudio.conversations.send(conversation, draft.value, draftRequest.value))
    if (selectedAgent.value?.conversation_id === conversation) {
      if (!messages.value.some(item => item.id === message.id)) messages.value.push(message)
      chatTurn.value = unwrap(await window.agentStudio.chat.start(message.id, draftRequest.value + ':reply'))
      draft.value = ''
      draftRequest.value = crypto.randomUUID()
      await scrollEnd()
    }
  } catch (failure) { report(failure) }
  finally { busy.value = false }
}

async function chatAction(action: 'resume' | 'pause' | 'cancel' | 'reply') {
  if (busy.value) return
  busy.value = true; error.value = ''
  try {
    if (action === 'reply' && unanswered.value) chatTurn.value = unwrap(await window.agentStudio.chat.start(unanswered.value.id, crypto.randomUUID()))
    else if (chatTurn.value) chatTurn.value = unwrap(await (action === 'resume'
      ? window.agentStudio.chat.resume(chatTurn.value.id, crypto.randomUUID())
      : window.agentStudio.chat.stop(chatTurn.value.id, action === 'cancel' ? 'cancel' : 'pause', crypto.randomUUID())))
  } catch (failure) { report(failure) }
  finally { busy.value = false }
}

async function pollConversation() {
  if (polling || busy.value || !selectedAgent.value || view.value !== 'conversation') return
  polling = true
  const agent = selectedAgent.value
  const epoch = selectionEpoch
  try {
    const latest = unwrap(await window.agentStudio.chat.latest(agent.conversation_id))
    let after = messages.value.at(-1)?.sequence ?? 0
    const added: Message[] = []
    while (true) {
      const page = unwrap(await window.agentStudio.conversations.history(agent.conversation_id, after))
      added.push(...page.messages); after = page.next_after
      if (!page.has_more) break
    }
    if (epoch !== selectionEpoch) return
    chatTurn.value = latest
    for (const message of added) if (!messages.value.some(item => item.id === message.id)) messages.value.push(message)
    if (added.length) await scrollEnd()
  } catch (failure) { if (epoch === selectionEpoch) report(failure) }
  finally { polling = false }
}

async function saved(id: string) {
  editor.value = null
  busy.value = true
  try { await refresh(id); view.value = 'conversation' } catch (failure) { report(failure) }
  finally { busy.value = false }
}

async function archive(agent: Agent) {
  busy.value = true
  try { unwrap(await window.agentStudio.agents.archive(agent.id, agent.version, crypto.randomUUID())); await refresh() }
  catch (failure) { report(failure) }
  finally { busy.value = false }
}

async function handover(agent: Agent) {
  if (!currentArchitect.value) return
  busy.value = true
  try {
    unwrap(await window.agentStudio.agents.replaceArchitect(currentArchitect.value.id, agent.id, currentArchitect.value.version, agent.version, crypto.randomUUID()))
    await refresh(agent.id)
  } catch (failure) { report(failure) }
  finally { busy.value = false }
}

onMounted(async () => {
  try {
    if (!window.agentStudio) throw new Error('请使用桌面应用打开此界面')
    systemInfo.value = unwrap(await window.agentStudio.system.info())
    projects.value = unwrap(await window.agentStudio.projects.list())
    const preferred = localStorage.getItem('project')
    const project = projects.value.find(item => item.id === preferred) ?? projects.value[0]
    if (project) await openProject(project.id)
  } catch (failure) { report(failure) }
  finally { loading.value = false }
  pollTimer = setInterval(() => { void pollConversation() }, 2000)
})
onBeforeUnmount(() => { if (pollTimer) clearInterval(pollTimer) })
</script>

<template>
  <div class="studio-shell">
    <aside class="sidebar">
      <div class="brand"><span class="brand-mark" aria-hidden="true">研</span><div><strong>研作</strong><span>AGENT STUDIO</span></div></div>
      <div class="project-picker">
        <label class="eyebrow" for="project">当前项目</label>
        <select id="project" :value="activeProject?.id ?? ''" :disabled="busy || !!editor" @change="openProject(($event.target as HTMLSelectElement).value)">
          <option v-if="!projects.length" value="">尚未打开项目</option><option v-for="project in projects" :key="project.id" :value="project.id">{{ project.name }}</option>
        </select>
        <button class="sidebar-link" :disabled="busy || !!editor" @click="addProject">＋ 打开其他项目</button>
      </div>
      <div class="sidebar-label"><span>你的团队</span><span>{{ activeAgents.length.toString().padStart(2, '0') }}</span></div>
      <nav class="agent-navigation" aria-label="Agent 会话">
        <button v-for="agent in activeAgents" :key="agent.id" :class="['agent-link', { active: agent.id === selectedAgent?.id }]" :disabled="busy || !!editor" @click="selectAgent(agent); view = 'conversation'">
          <span class="avatar">{{ agent.profile.name.slice(0, 1) }}</span><span class="agent-link-text"><strong>{{ agent.profile.name }}</strong><small>{{ agent.kind === 'architect' ? '主架构师' : agent.profile.direction }}</small></span><span class="status-dot" aria-label="活动身份"></span>
        </button>
        <button v-if="activeProject" class="new-agent" :disabled="busy || !!editor" @click="editor = {}; view = 'team'">＋ 创建 Agent</button>
      </nav>
      <div class="sidebar-bottom"><span class="small-rule"></span><p>各有所长，<br />共成一事。</p><button class="sidebar-link" :disabled="snapshotBusy" @click="showLocalInfo = !showLocalInfo">◌ 本地备份与恢复</button></div>
    </aside>

    <main class="workspace">
      <header class="workspace-header"><div class="breadcrumb">工作空间 <span>/</span> {{ activeProject?.name ?? '开始' }}</div><span class="local-indicator"><i></i> 本地工作空间</span></header>
      <div v-if="error" class="error-banner" role="alert"><span>{{ error }}</span><button class="icon-button" aria-label="关闭提示" @click="error = ''">×</button></div>
      <SnapshotPanel v-if="showLocalInfo" :data-path="systemInfo?.data_path" :disabled="busy || loading || !!editor"
        @close="showLocalInfo = false" @activity="snapshotBusy = $event" />
      <div v-if="loading" class="loading-state">正在打开工作空间…</div>
      <section v-else-if="!activeProject" class="welcome">
        <div class="eyebrow">A PLACE TO BUILD, TOGETHER</div><h1>让想法，<br />有一个共同的工作台。</h1><p>打开一个已有 Git 项目，建立你的研发团队。<br />每个 Agent 都有独立身份、会话与工作记录。</p>
        <button class="primary-button" :disabled="busy" @click="addProject">打开本地项目 <span>↗</span></button><div class="welcome-note"><span>01 /</span> 初始化仅创建架构师，其他成员由你决定。</div>
      </section>
      <template v-else>
        <div class="page-heading"><div><div class="eyebrow">{{ view === 'conversation' ? 'CONVERSATION' : view === 'tasks' ? 'TASKS & EVIDENCE' : view === 'settings' ? 'PROJECT SETTINGS' : view === 'collaboration' ? 'DISCUSSIONS & DECISIONS' : view === 'experience' ? 'EXPERIENCE LEARNING' : 'YOUR TEAM' }}</div><h1>{{ editor ? (editor.agent ? '身份与职责' : '扩展你的团队') : view === 'conversation' ? selectedAgent?.profile.name : view === 'tasks' ? '每一步，都有记录' : view === 'settings' ? '项目设置' : view === 'collaboration' ? '让结论，有据可循' : view === 'experience' ? '把可靠的经验，带到下一步' : '一支按需组建的团队' }}</h1></div><div v-if="selectedAgent && !editor && view === 'conversation'" class="identity-version">身份版本 <strong>{{ selectedAgent.version.toString().padStart(2, '0') }}</strong></div></div>
        <nav class="view-tabs" aria-label="工作区视图"><button :class="{ selected: view === 'conversation' }" :disabled="!!editor || busy" @click="view = 'conversation'">独立会话</button><button :class="{ selected: view === 'tasks' }" :disabled="!!editor || busy" @click="view = 'tasks'">任务记录 <span>{{ tasks.length }}</span></button><button :class="{ selected: view === 'collaboration' }" :disabled="!!editor || busy" @click="view = 'collaboration'">讨论与决策</button><button :class="{ selected: view === 'experience' }" :disabled="!!editor || busy" @click="view = 'experience'">经验学习</button><button :class="{ selected: view === 'team' }" :disabled="!!editor || busy" @click="view = 'team'">团队与身份</button><button :class="{ selected: view === 'settings' }" :disabled="!!editor || busy" @click="view = 'settings'">模型与权限</button></nav>
        <div class="workspace-body">
          <AgentEditor v-if="editor" :key="editor.agent?.id ?? 'new'" :agent="editor.agent" @saved="saved" @cancel="editor = null" />
          <div v-else-if="view === 'settings'" :key="activeProject.id" class="settings-panels"><ModelSettings /><PermissionSettings :agents="agents" /></div>
          <template v-else-if="view === 'conversation' && selectedAgent">
            <section class="conversation-panel" aria-label="当前 Agent 会话">
              <div class="conversation-messages" aria-live="polite">
                <div v-if="!messages.length" class="conversation-empty"><span class="empty-index">01 —</span><h2>从一次清晰的沟通开始。</h2><p>{{ selectedAgent.profile.direction }}</p><div class="empty-prompt">记录目标、补充背景，或在这里回看执行任务的真实回复。这个会话始终属于 {{ selectedAgent.profile.name }}。</div></div>
                <article v-for="message in messages" :key="message.id" :class="['message', message.sender]"><div class="message-meta"><span class="message-author">{{ message.sender === 'user' ? '你' : message.sender === 'assistant' ? selectedAgent.profile.name : '工作空间' }}</span><time>{{ date(message.created_at) }}</time><span v-if="message.task_id" class="source-label">任务记录</span></div><div class="message-content">{{ message.content }}</div></article>
                <div ref="messageEnd"></div>
              </div>
              <div v-if="chatActive" class="chat-progress" role="status"><div><strong>{{ chatTurn?.state === 'running' && chatTurn.stop_requested ? '正在停止本次回复…' : chatTurn?.state === 'running' ? '模型正在生成回复…' : chatTurn?.state === 'queued' ? '回复已排队' : '回复已暂停，未保存不完整的内容' }}</strong><p>模型配置 {{ chatTurn?.model_version }} · 已请求 {{ chatTurn?.attempts }} / {{ chatTurn?.max_attempts }} 次<span v-if="replyIssue"> · {{ replyIssue }}</span></p></div><div class="chat-controls"><button v-if="chatTurn?.state === 'paused' || chatTurn?.state === 'queued'" class="text-button" :disabled="busy" @click="chatAction('resume')">继续回复</button><button v-if="chatTurn?.state === 'running' && !chatTurn.stop_requested" class="text-button" :disabled="busy" @click="chatAction('pause')">暂停</button><button class="text-button danger" :disabled="busy || chatTurn?.stop_requested === 'cancel'" @click="chatAction('cancel')">取消回复</button></div></div>
              <div v-else-if="unanswered && selectedAgent.status === 'active'" class="chat-progress"><span>这条消息尚未生成回复。</span><button class="text-button" :disabled="busy" @click="chatAction('reply')">生成回复 ↗</button></div>
              <form class="composer" @submit.prevent="send"><div class="composer-status"><span class="outline-dot"></span>{{ selectedAgent.status === 'archived' ? '身份已归档，历史记录保留为只读' : '需求讨论会持久保存，讨论不会直接修改代码' }}</div><label class="sr-only" for="message">会话消息</label><textarea id="message" v-model="draft" rows="3" maxlength="10000" :disabled="selectedAgent.status === 'archived' || busy || chatActive" placeholder="描述目标、讨论方案或补充背景…" @keydown.ctrl.enter.prevent="send" /><div class="composer-footer"><span>先在模型设置中连接账户 · Ctrl + Enter 发送</span><button class="primary-button small" :disabled="!draft.trim() || busy || chatActive || selectedAgent.status === 'archived'">{{ busy ? '正在发送…' : '发送消息' }} <span>↑</span></button></div></form>
            </section>
            <aside class="identity-panel"><div class="section-line"><span class="eyebrow">身份概览</span><button v-if="selectedAgent.status === 'active'" class="text-button" :disabled="busy" @click="editor = { agent: selectedAgent }">编辑 ↗</button></div><h2>{{ selectedAgent.profile.direction }}</h2><div class="role-label">{{ selectedAgent.kind === 'architect' ? '主架构师 · 项目协调' : '用户创建的专业 Agent' }}</div><section><h3>职责与目标</h3><ul><li v-for="responsibility in selectedAgent.profile.responsibilities" :key="responsibility">{{ responsibility }}</li></ul></section><section><h3>技能树</h3><ul class="skill-tree"><li v-for="{ skill, depth } in displaySkills" :key="skill.id" :style="{ marginLeft: depth * 12 + 'px' }"><span>{{ skill.name }}</span><small v-if="skill.expected_level">{{ { basic: '基础', proficient: '熟练', advanced: '高级' }[skill.expected_level] }} · 用户配置</small></li></ul></section><section><h3>工作边界</h3><ul><li v-for="boundary in selectedAgent.profile.boundaries" :key="boundary">{{ boundary }}</li></ul></section><div class="identity-footnote">会话归属固定，模型与配置可以更新。已有任务继续绑定原身份版本。</div></aside>
          </template>
          <CollaborationPanel v-else-if="view === 'collaboration'" :key="activeProject.id" :agents="agents" :tasks="tasks" @activity="busy = $event" @project-version="activeProject.version = $event" />
          <ExperiencePanel v-else-if="view === 'experience'" :key="activeProject.id" :agents="agents" :tasks="tasks" @activity="busy = $event" />
          <TaskPanel v-else-if="view === 'tasks'" :key="activeProject.id" :agents="agents" @changed="tasks = $event" @activity="busy = $event" @settings="view = 'settings'" />
          <section v-else-if="view === 'team'" class="team-panel"><div class="section-line"><p class="muted">不预设团队规模，也不让专业标签授予额外权限。</p><button class="primary-button small" :disabled="busy" @click="editor = {}">＋ 创建 Agent</button></div><article v-for="agent in agents" :key="agent.id" class="team-row"><span class="avatar large">{{ agent.profile.name.slice(0, 1) }}</span><div class="team-description"><h2>{{ agent.profile.name }} <span v-if="agent.kind === 'architect'" class="role-tag">主架构师</span><span v-if="agent.status === 'archived'" class="role-tag">已归档</span></h2><p>{{ agent.profile.direction }}</p><span class="muted">{{ agent.profile.skills.length }} 个技能节点 · 身份版本 {{ agent.version }}</span></div><div class="team-actions"><button class="text-button" :disabled="busy" @click="selectAgent(agent); view = 'conversation'">查看会话 ↗</button><template v-if="agent.status === 'active'"><button class="text-button" :disabled="busy" @click="editor = { agent }">编辑</button><details v-if="agent.kind !== 'architect'" class="agent-options"><summary>更多</summary><div><button class="quiet-button" :disabled="busy" @click="handover(agent)">接任主架构师</button><button class="quiet-button danger" :disabled="busy" @click="archive(agent)">归档此身份</button></div></details></template></div></article></section>
        </div>
      </template>
    </main>
  </div>
</template>
