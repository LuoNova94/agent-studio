<script setup lang="ts">
import { computed, ref } from 'vue'
import type { SnapshotSummary } from '../../shared/requests'

const props = defineProps<{ dataPath?: string; disabled: boolean }>()
const emit = defineEmits<{ close: []; activity: [busy: boolean] }>()
const labels = { create: '创建备份', verify: '校验备份', restore: '从备份恢复', open: '打开已恢复的工作区' } as const
type Action = keyof typeof labels
const completed = { create: '备份已创建', verify: '校验通过', restore: '新工作区已恢复' } as const
const active = ref<Action | null>(null)
const summary = ref<{ action: keyof typeof completed; result: SnapshotSummary } | null>(null)
const error = ref('')
const locked = computed(() => props.disabled || active.value !== null)

async function run(action: Action) {
  if (locked.value) return
  active.value = action
  emit('activity', true)
  error.value = ''
  if (action !== 'open') summary.value = null
  try {
    const response = await window.agentStudio.snapshots[action]()
    if (!response.ok) throw new Error(response.error.message)
    if (action !== 'open' && response.value) summary.value = { action, result: response.value }
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : '备份操作未完成'
  } finally {
    active.value = null
    emit('activity', false)
  }
}
</script>

<template>
  <section class="snapshot-panel" aria-label="本地备份与恢复">
    <div class="section-line">
      <h2>本地备份与恢复</h2>
      <button class="text-button" :disabled="!!active" @click="emit('close')">收起</button>
    </div>
    <p>备份包含当前工作区的所有项目、任务和评价。恢复会创建独立工作区，模型密钥需重新连接。</p>
    <div class="snapshot-actions">
      <button v-for="(label, action) in labels" :key="action"
        :class="action === 'create' ? 'primary-button small' : 'quiet-button'" :disabled="locked" @click="run(action)">{{ label }}</button>
    </div>
    <p v-if="active" role="status">正在{{ labels[active] }}…</p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <div v-if="summary" class="snapshot-summary" role="status">
      <strong>{{ completed[summary.action] }}</strong>
      <p>{{ summary.result.projects }} 个项目 · {{ summary.result.runs }} 次任务运行</p>
      <code>{{ summary.result.path }}</code>
      <p v-if="summary.action === 'restore'">点击「打开已恢复的工作区」进入。正常启动应用可回到默认工作区。</p>
    </div>
    <details v-if="dataPath"><summary>当前数据目录</summary><code>{{ dataPath }}</code></details>
  </section>
</template>

<style scoped>
.snapshot-panel { padding: 19px 35px; border-bottom: 1px solid var(--line); background: var(--wash); }
h2 { margin: 0; font-size: 15px; }
p, details { margin: 8px 0; font-size: 12px; line-height: 1.7; color: var(--muted); }
.snapshot-actions { display: flex; flex-wrap: wrap; gap: 8px; margin: 14px 0; }
.snapshot-summary { border-left: 2px solid var(--green); padding-left: 12px; margin: 14px 0; font-size: 13px; }
code { font-size: 11px; overflow-wrap: anywhere; user-select: text; }
</style>
