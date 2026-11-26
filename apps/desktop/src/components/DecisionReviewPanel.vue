<script setup lang="ts">
import { ref, watch } from 'vue'
import type { Agent } from '../../shared/contracts'
import type { DecisionReview } from '../../shared/requests'

const props = defineProps<{ review: DecisionReview; agents: Agent[]; disabled: boolean }>()
const emit = defineEmits<{ resolve: [action: 'approve' | 'reject', reason: string]; refresh: []; more: [] }>()
const acknowledged = ref(false), reason = ref('')
watch(() => props.review, () => { acknowledged.value = false; reason.value = '' })
const author = (id: string | null) => id ? props.agents.find(agent => agent.id === id)?.profile.name ?? '原参与成员' : '你'
</script>

<template>
  <section class="decision-review" aria-label="正式决策审阅">
    <div class="review-heading"><h3>核对这份提案</h3><button class="text-button" :disabled="disabled" @click="emit('refresh')">重新核对</button></div>
    <p class="decision-content">{{ review.data.content }}</p>
    <p class="scope">项目版本 {{ review.data.scope.project_version }} · 讨论依据截至 #{{ review.data.scope.message_sequence }}<span v-if="review.data.scope.task_version"> · 任务版本 {{ review.data.scope.task_version }}</span></p>
    <p v-if="review.data.supersedes_id" class="scope">批准后替代原决策 {{ review.data.supersedes_id }}</p>
    <h3>原始依据</h3>
    <article v-for="message in review.evidence_messages" :key="message.id" class="evidence-quote">
      <div class="scope">#{{ message.sequence }} · {{ author(message.sender_agent_id) }}<span v-if="message.profile_version"> · 身份版本 {{ message.profile_version }}</span></div>
      <p>{{ message.content }}</p>
    </article>
    <button v-if="review.evidence_has_more" class="quiet-button" :disabled="disabled" @click="emit('more')">继续读取原始依据</button>
    <details v-if="review.data.artifacts.length"><summary>受控证据对象 · {{ review.data.artifacts.length }}</summary><p v-for="artifact in review.data.artifacts" :key="artifact.id" class="fingerprint">{{ artifact.kind }} · {{ artifact.id }}<br />SHA-256 {{ artifact.sha256 }}</p></details>
    <details class="fingerprint"><summary>提案校验指纹</summary><p>{{ review.hash }}</p></details>
    <p v-if="review.resolution" role="status" class="resolution">{{ review.resolution.action === 'approve' ? (review.effective ? '已批准，当前有效' : '已批准，已由后续决策替代') : '已驳回' }} · {{ review.resolution.reason }}</p>
    <template v-else>
      <p v-if="review.stale" role="status" class="form-error">依据或版本已经改变。请驳回旧提案，再按当前事实提出新结论。</p>
      <p v-if="review.evidence_has_more" role="status" class="scope">原始依据尚未全部加载，读完后才能确认批准。</p>
      <label class="acknowledgement"><input v-model="acknowledged" type="checkbox" :disabled="disabled || review.stale || review.evidence_has_more" />我已核对提案及以上原始依据，批准其成为正式项目事实。</label>
      <label class="reason">处理依据<textarea v-model="reason" rows="2" maxlength="2000" :disabled="disabled" placeholder="写明批准或驳回的理由" /></label>
      <div class="review-actions"><button class="primary-button small" :disabled="disabled || review.stale || review.evidence_has_more || !acknowledged || !reason.trim()" @click="emit('resolve', 'approve', reason)">批准为正式决策</button><button class="text-button danger" :disabled="disabled || !reason.trim()" @click="emit('resolve', 'reject', reason)">驳回提案</button></div>
    </template>
  </section>
</template>

<style scoped>
.decision-review { border-top: 2px solid var(--green); margin-top: 22px; padding-top: 20px; }
.review-heading, .review-actions { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.decision-content { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 16px; margin: 18px 0 12px; }
.scope, .fingerprint { color: var(--muted); font-size: 11px; overflow-wrap: anywhere; margin: 10px 0; }
.evidence-quote { margin: 12px 0; padding: 0 0 12px 16px; border-left: 1px solid var(--line-strong); }
.evidence-quote p { white-space: pre-wrap; overflow-wrap: anywhere; }
.acknowledgement { display: flex; align-items: start; gap: 9px; margin: 22px 0 14px; }
.acknowledgement input { width: auto; flex-shrink: 0; margin-top: 5px; }
.reason textarea { display: block; width: 100%; margin: 8px 0 16px; padding: 10px; background: var(--surface); color: var(--ink); border: 1px solid var(--line-strong); resize: vertical; }
.resolution { color: var(--green); padding: 16px 0; }
</style>
