<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import type { ModelConfig, Result } from '../../shared/contracts'

const config = ref<ModelConfig | null>(null)
const model = ref('')
const key = ref('')
const reconnectVersion = ref(1)
const maintenanceVersion = ref(1)
const reconnectKey = ref('')
const saving = ref(false)
const error = ref('')
const notice = ref('')
// Held only during a pending save/retry; never written to browser storage.
const pending = ref<{ model: string; key: string; version: number; request: string } | null>(null)
function unwrap<T>(result: Result<T>): T { if (!result.ok) throw new Error(result.error.message); return result.value }
async function refresh() {
  config.value = unwrap(await window.agentStudio.models.current())
  model.value = config.value.model ?? ''
  reconnectVersion.value = config.value.version || 1
  maintenanceVersion.value = config.value.version || 1
}
async function save() {
  if (!config.value || saving.value) return
  pending.value ??= { model: model.value.trim(), key: key.value.trim(), version: config.value.version, request: crypto.randomUUID() }
  key.value = ''
  saving.value = true
  error.value = ''; notice.value = ''
  try {
    config.value = unwrap(await window.agentStudio.models.save(pending.value.model, pending.value.key, pending.value.version, pending.value.request))
    pending.value = null
    notice.value = '模型设置已保存。新运行使用此版本，已有运行保留原配置。'
    await refresh()
  } catch (failure) { error.value = failure instanceof Error ? failure.message : '保存失败' }
  finally { saving.value = false }
}
function editAgain() { pending.value = null; key.value = ''; error.value = ''; void refresh().catch(failure => { error.value = String(failure) }) }
async function reconnect() {
  saving.value = true; error.value = ''; notice.value = ''
  const credential = reconnectKey.value.trim(); reconnectKey.value = ''
  try {
    unwrap(await window.agentStudio.models.reconnect(reconnectVersion.value, credential))
    notice.value = '该版本的凭据已连接。'; await refresh()
  } catch (failure) { error.value = failure instanceof Error ? failure.message : '连接失败，请重新输入密钥' }
  finally { saving.value = false }
}
async function maintain() {
  if (saving.value) return
  saving.value = true; error.value = ''; notice.value = ''
  try {
    const result = unwrap(await window.agentStudio.models.maintain(maintenanceVersion.value))
    notice.value = result.updated ? `版本 ${result.version} 的本机加密已更新。` : `版本 ${result.version} 的本机加密无需更新。`
  } catch (failure) { error.value = failure instanceof Error ? failure.message : '加密维护失败，请稍后重试' }
  finally { saving.value = false }
}
onMounted(() => { void refresh().catch(failure => { error.value = String(failure) }) })
onBeforeUnmount(() => { pending.value = null; key.value = ''; reconnectKey.value = '' })
</script>

<template>
  <section class="editor-panel" aria-label="项目模型设置">
    <div class="eyebrow">PROJECT / MODEL</div><h2>连接你的模型</h2>
    <p class="muted">每个 Agent 保留独立身份与会话，项目模型可以按版本更新。</p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p><p v-if="notice" class="form-hint" role="status">{{ notice }}</p>
    <form v-if="config" @submit.prevent="save">
      <p class="form-hint">{{ config.configured ? `当前版本 ${config.version} · ${config.credential_available ? '本机凭据已连接' : '本机缺少可用凭据'}` : '尚未配置模型' }}</p>
      <p v-if="!config.encryption_available" class="form-error">系统加密保管暂不可用，请稍后重试。</p>
      <label>模型提供方<input value="DeepSeek" disabled /></label>
      <label>模型名称<input v-model="model" required maxlength="100" :disabled="saving || !!pending" placeholder="填写账户可用的模型名称" /></label>
      <label>API 密钥<span class="field-note">{{ config.credential_available ? '留空沿用当前凭据' : '仅在此电脑加密保存' }}</span><input v-model="key" type="password" autocomplete="off" maxlength="4096" :required="!config.credential_available && !pending" :disabled="saving || !!pending" /></label>
      <p class="form-hint">密钥由桌面应用加密保管，不随项目备份迁移。保存后仍需通过实际调用确认模型和账户可用。</p>
      <div class="form-actions"><button v-if="pending && !saving" type="button" class="quiet-button" @click="editAgain">重新填写</button><button class="primary-button" :disabled="saving || !config.encryption_available">{{ saving ? '正在保存…' : pending ? '重试原保存请求' : '保存模型设置' }}</button></div>
    </form>
    <details v-if="config?.configured && !pending" class="credential-reconnect"><summary>从备份恢复后，重新连接某个版本的凭据</summary><form @submit.prevent="reconnect"><label>配置版本<input v-model.number="reconnectVersion" type="number" min="1" required /></label><label>该版本的 API 密钥<input v-model="reconnectKey" type="password" required autocomplete="off" maxlength="4096" /></label><button class="quiet-button" :disabled="saving || !reconnectKey.trim()">连接凭据</button></form><p class="form-hint">已有凭据不能覆盖；更换密钥请保存新的模型设置。</p></details>
    <details v-if="config?.configured && !pending" class="credential-reconnect"><summary>检查并更新本机加密</summary><p class="form-hint">系统账户的加密保护变化后，可检查指定版本；系统要求时更新密文，密钥和模型配置保持原版本。</p><form @submit.prevent="maintain"><label>配置版本<input v-model.number="maintenanceVersion" type="number" min="1" :max="config.version" required :disabled="saving" /></label><button class="quiet-button" :disabled="saving || !config.encryption_available">检查加密</button></form></details>
  </section>
</template>

<style scoped>
.credential-reconnect { margin-top: 35px; padding-top: 22px; border-top: 1px solid var(--line); font-size: 12px; color: var(--muted); }
.credential-reconnect summary { cursor: pointer; }
.credential-reconnect form { margin-top: 22px; }
</style>
