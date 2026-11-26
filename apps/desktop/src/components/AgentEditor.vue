<script setup lang="ts">
import { reactive, ref } from 'vue'
import type { Agent, Profile, Result } from '../../shared/contracts'

const props = defineProps<{ agent?: Agent }>()
const emit = defineEmits<{ saved: [id: string]; cancel: [] }>()
const initial: Profile = props.agent ? JSON.parse(JSON.stringify(props.agent.profile)) : {
  name: '', direction: '', responsibilities: [''], boundaries: ['仅在用户批准的任务范围内工作'],
  skills: [{ id: crypto.randomUUID(), name: '' }],
}
const form = reactive(initial)
const responsibilities = ref(initial.responsibilities.join('\n'))
const boundaries = ref(initial.boundaries.join('\n'))
const error = ref('')
const saving = ref(false)
const requestId = crypto.randomUUID()
const lines = (value: string) => value.split('\n').map(line => line.trim()).filter(Boolean)
function addSkill() { form.skills.push({ id: crypto.randomUUID(), name: '' }) }

async function save() {
  saving.value = true
  error.value = ''
  try {
    const profile: Profile = { ...form, responsibilities: lines(responsibilities.value), boundaries: lines(boundaries.value), skills: JSON.parse(JSON.stringify(form.skills)) }
    const result: Result<Agent | { agent_id: string }> = props.agent
      ? await window.agentStudio.agents.revise(props.agent.id, profile, props.agent.version, requestId)
      : await window.agentStudio.agents.create(profile, requestId)
    if (!result.ok) throw new Error(result.error.message)
    emit('saved', 'agent_id' in result.value ? result.value.agent_id : result.value.id)
  } catch (failure) { error.value = failure instanceof Error ? failure.message : '保存失败，请重试' }
  finally { saving.value = false }
}
</script>

<template>
  <section class="editor-panel">
    <div class="eyebrow">TEAM / IDENTITY</div>
    <h2>{{ agent ? '编辑身份' : '一位新的协作者' }}</h2>
    <p class="muted">明确专长与边界，让每个 Agent 各有所长。</p>
    <form @submit.prevent="save">
      <div class="form-pair">
        <label>名称<input v-model="form.name" required maxlength="100" placeholder="例如：后端工程师" /></label>
        <label>专业 / 业务方向<input v-model="form.direction" required maxlength="500" placeholder="例如：Python 后端与数据服务" /></label>
      </div>
      <label>职责与目标<span class="field-note">每行一项</span><textarea v-model="responsibilities" required rows="3" placeholder="负责什么，交付什么" /></label>
      <label>职责边界<span class="field-note">每行一项</span><textarea v-model="boundaries" required rows="2" /></label>
      <div class="section-line"><h3>技能树</h3><button class="text-button" type="button" @click="addSkill">＋ 添加技能</button></div>
      <div v-for="(skill, index) in form.skills" :key="skill.id" class="skill-editor">
        <label class="sr-only" :for="'skill-' + index">技能 {{ index + 1 }}</label>
        <input :id="'skill-' + index" v-model="skill.name" required placeholder="具体技能，如单元测试" />
        <select v-model="skill.parent_id" :aria-label="'技能 ' + (index + 1) + ' 的上级'">
          <option :value="undefined">根节点</option>
          <option v-for="parent in form.skills.filter(item => item.id !== skill.id)" :key="parent.id" :value="parent.id">{{ parent.name || '未命名技能' }}</option>
        </select>
        <select v-model="skill.expected_level" :aria-label="'技能 ' + (index + 1) + ' 的预期水平'">
          <option :value="undefined">未设定水平</option><option value="basic">基础 · 用户配置</option><option value="proficient">熟练 · 用户配置</option><option value="advanced">高级 · 用户配置</option>
        </select>
        <button class="icon-button" type="button" :disabled="form.skills.length === 1" :aria-label="'删除技能 ' + (index + 1)" @click="form.skills.splice(index, 1)">×</button>
      </div>
      <p class="form-hint">技能声明不增加权限。可修改文件与验收命令由每次任务单独授权。{{ agent?.kind === 'architect' ? '主架构师的协调职责与授权边界始终保留。' : '' }}</p>
      <p v-if="error" class="form-error" role="alert">{{ error }}</p>
      <div class="form-actions"><button class="quiet-button" type="button" :disabled="saving" @click="emit('cancel')">取消</button><button class="primary-button" :disabled="saving">{{ saving ? '正在保存…' : agent ? '保存新版本' : '创建 Agent' }}</button></div>
    </form>
  </section>
</template>
