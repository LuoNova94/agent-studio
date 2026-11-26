<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { Agent, Result, Task } from '../../shared/contracts'
import type { TaskPlan } from '../../shared/requests'

const props = defineProps<{ tasks: Task[]; agents: Agent[]; disabled: boolean }>()
const emit = defineEmits<{ changed: []; activity: [busy: boolean] }>()
const selected = ref(''), plan = ref<TaskPlan | null>(null), error = ref(''), notice = ref(''), working = ref(false)
const owner = ref(''), dependency = ref(''), direction = ref(''), skills = ref<string[]>([]), limit = ref(1)
const task = computed(() => props.tasks.find(item => item.id === selected.value))
const editable = computed(() => task.value?.state === 'ready' && !task.value.runs.some(run => ['created','running','recovering','paused'].includes(run.state)))
const disabled = computed(() => props.disabled || working.value)
const knownSkills = computed(() => plan.value?.skill_choices ?? [])
const directions = computed(() => plan.value?.direction_choices ?? [])
const gaps: Record<string, string> = { AGENT_INACTIVE: '已归档', DIRECTION_MISMATCH: '方向不符', SKILLS_MISSING: '缺少所需技能', POLICY_DENIED: '文件或测试权限不足' }
const requests = new Map<string, string>()
let epoch = 0, mounted = true
function unwrap<T>(value: Result<T>): T { if (!value.ok) throw new Error(value.error.message); return value.value }
async function load() {
  const id = selected.value, token = ++epoch
  if (!id) { plan.value = null; return }
  try {
    const value = unwrap(await window.agentStudio.planning.plan(id))
    if (token !== epoch || !mounted) return
    plan.value = value; owner.value = value.agent_id; skills.value = [...value.requirements.skills]
    direction.value = value.requirements.direction ?? ''; limit.value = value.capacity.max_active
  } catch (failure) { if (token === epoch && mounted) error.value = failure instanceof Error ? failure.message : '未能读取任务分工' }
}
watch(() => props.tasks, () => { if (!props.tasks.some(item => item.id === selected.value)) selected.value = props.tasks[0]?.id ?? '' }, { immediate: true })
watch([selected, () => task.value?.version], () => { plan.value = null; error.value = ''; notice.value = ''; void load() }, { immediate: true })
onBeforeUnmount(() => { mounted = false; epoch++ })
async function change(kind: 'owner' | 'requirements' | 'dependency' | 'capacity') {
  const current = plan.value
  if (!current || disabled.value) return
  const input = { kind, task: current.task_id, version: kind === 'capacity' ? current.capacity.version : current.task_version,
    value: kind === 'owner' ? owner.value : kind === 'requirements' ? { direction: direction.value || null, skills: [...skills.value] } : kind === 'dependency' ? dependency.value : limit.value }
  const key = JSON.stringify(input), request = requests.get(key) ?? crypto.randomUUID()
  requests.set(key, request); working.value = true; emit('activity', true); error.value = ''; notice.value = ''
  try {
    const api = window.agentStudio.planning
    if (kind === 'owner') unwrap(await api.assign(current.task_id, owner.value, current.task_version, request))
    else if (kind === 'requirements') unwrap(await api.requirements(current.task_id, { direction: direction.value || null, skills: [...skills.value] }, current.task_version, request))
    else if (kind === 'dependency') unwrap(await api.depend(current.task_id, dependency.value, current.task_version, request))
    else unwrap(await api.configure_capacity(limit.value, current.capacity.version, request))
    requests.delete(key); dependency.value = ''; notice.value = '已保存，后续启动会重新核对依赖与资格。'
    emit('changed'); await load()
  } catch (failure) { error.value = failure instanceof Error ? failure.message : '未能保存，请核对后重试' }
  finally { working.value = false; if (mounted) emit('activity', false) }
}
</script>

<template>
  <section class="planning-panel" aria-label="任务分工与依赖">
    <p v-if="!tasks.length" class="muted">先创建一项明确范围的任务，再设置分工和依赖。</p>
    <template v-else>
      <div class="planning-selector"><label>选择任务<select v-model="selected" :disabled="disabled"><option v-for="item in tasks" :key="item.id" :value="item.id">{{ item.goal }}</option></select></label><button class="text-button" :disabled="disabled" @click="load">刷新分工</button></div>
      <p v-if="error" role="alert" class="form-error">{{ error }}</p><p v-if="notice" role="status" class="planning-notice">{{ notice }}</p>
      <p v-if="selected && !plan && !error" role="status" class="muted">正在读取任务分工…</p>
      <div v-if="plan" class="planning-columns">
        <div>
          <p v-if="!editable" class="form-hint">此任务已有运行或正在交付。先停止并核对，再明确批准新尝试，才能修改分工。</p>
          <form @submit.prevent="change('requirements')">
            <h3>需要谁来完成</h3><label>专业方向<select v-model="direction" :disabled="disabled || !editable"><option value="">不限方向</option><option v-for="value in directions" :key="value.id" :value="value.id">{{ value.name }}</option></select></label>
            <fieldset :disabled="disabled || !editable"><legend>所需技能</legend><label v-for="skill in knownSkills" :key="skill.id" class="skill-choice"><input v-model="skills" type="checkbox" :value="skill.id" />{{ skill.name }}</label></fieldset>
            <button class="quiet-button" :disabled="disabled || !editable">保存能力要求</button>
          </form>
          <form @submit.prevent="change('owner')"><label>负责人<select v-model="owner" :disabled="disabled || !editable"><option v-for="member in plan.members" :key="member.agent_id" :value="member.agent_id" :disabled="!member.eligible">{{ agents.find(agent => agent.id === member.agent_id)?.profile.name }}{{ member.eligible ? '' : ' · 暂不满足要求' }}</option></select></label><button class="quiet-button" :disabled="disabled || !editable || owner === plan.agent_id">明确改派</button></form>
          <form @submit.prevent="change('dependency')"><h3>先完成哪些任务</h3><ul v-if="plan.dependencies.length"><li v-for="item in plan.dependencies" :key="item.depends_on_task_id">{{ tasks.find(task => task.id === item.depends_on_task_id)?.goal ?? '已有依赖任务' }}</li></ul><p v-else class="muted">尚无前置任务。</p><label>添加前置任务<select v-model="dependency" :disabled="disabled || !editable"><option value="">选择一项任务</option><option v-for="item in tasks.filter(item => item.id !== selected && !plan?.dependencies.some(edge => edge.depends_on_task_id === item.id))" :key="item.id" :value="item.id">{{ item.goal }}</option></select></label><button class="quiet-button" :disabled="disabled || !editable || !dependency">确认依赖</button></form>
        </div>
        <aside>
          <h3>成员匹配</h3><p class="form-hint">依据成员配置筛选，并核对实际文件和测试权限。前置任务完成受控集成后才会放行。</p>
          <ul class="match-list"><li v-for="member in plan.members" :key="member.agent_id"><strong>{{ agents.find(agent => agent.id === member.agent_id)?.profile.name }}</strong><span>{{ member.eligible ? '满足当前要求' : member.gaps.map(gap => gaps[gap]).join('、') }}</span></li></ul>
          <p v-if="!plan.capability_available" role="status" class="form-error">当前没有满足要求的成员。请创建或选择合适成员，或调整任务要求。</p>
          <form class="planning-capacity" @submit.prevent="change('capacity')"><h3>项目执行名额</h3><p>已占用 {{ plan.capacity.active }} / {{ plan.capacity.max_active }}，暂停的运行也保留名额。</p><label>同时预留的运行数<input v-model.number="limit" type="number" min="1" max="8" :disabled="disabled" /></label><button class="quiet-button" :disabled="disabled || limit === plan.capacity.max_active">保存项目上限</button></form>
        </aside>
      </div>
    </template>
  </section>
</template>

<style scoped>
.planning-panel { padding: 20px 0; }
.planning-selector { display: flex; align-items: end; gap: 18px; }
.planning-selector label { flex: 1; }
.planning-panel select, .planning-panel input[type=number] { display: block; width: 100%; padding: 9px; margin-top: 7px; background: var(--surface); color: var(--ink); border: 1px solid var(--line-strong); }
.planning-columns { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(240px, 1fr); gap: 36px; margin-top: 18px; }
.planning-panel form { margin: 0 0 22px; }
.planning-panel form button { margin-top: 12px; }
.planning-panel h3 { font-size: 15px; margin: 0 0 12px; }
.planning-panel label, .planning-panel legend { font-size: 13px; }
.planning-panel fieldset { margin: 14px 0; padding: 0; border: 0; }
.planning-panel .skill-choice { display: inline-flex; width: auto; white-space: nowrap; gap: 6px; align-items: center; margin: 8px 16px 0 0; }
.planning-panel .skill-choice input { width: auto; flex-shrink: 0; margin: 0; }
.match-list { list-style: none; margin: 0; padding: 0; }
.match-list li { display: flex; justify-content: space-between; gap: 15px; padding: 12px 0; border-bottom: 1px solid var(--line-strong); font-size: 13px; }
.match-list span { color: var(--muted); text-align: right; }
.planning-capacity { margin-top: 26px !important; }
.planning-notice { color: var(--green); }
@media (max-width: 850px) { .planning-columns { grid-template-columns: 1fr; gap: 12px; } }
</style>
