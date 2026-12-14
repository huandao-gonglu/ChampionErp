<script setup lang="ts">
import { computed, inject, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue'
import { routerKey } from 'vue-router'
import { fetchCanvasAccountsStatus, loginCanvasAccount, logoutCanvasAccount, toggleCanvasAccount } from '@/api/workflow/settings'
import { formatDateTime } from '@/utils/format'
import type {
  BackendCanvasAccountStatus,
  BackendCanvasAccountSummary,
  BackendCanvasImageModelOption,
  BackendCanvasThinkingLevelOption,
  UnknownRecord,
} from '@/types/workflow'

const DEFAULT_CANVAS_IMAGE_MODEL = 'gemini-3.1-flash-image-preview'
const CUSTOM_MODEL_VALUE = '__custom__'
const CANVAS_CONCURRENCY_OPTIONS = [1, 2, 3, 4, 5, 6, 7, 8] as const

const FALLBACK_CANVAS_IMAGE_MODELS: BackendCanvasImageModelOption[] = [
  {
    id: 'gemini-3.1-flash-image-preview',
    label: 'Gemini 3.1 Flash Image（Canvas 默认）',
    supports_thinking_level: true,
    description: '当前 Gemini Canvas 实测可用生图模型，支持切换极简/深度思考；如需尝试其他模型，可切换下方「自定义模型名」。',
  },
]

const FALLBACK_CANVAS_THINKING_LEVELS: BackendCanvasThinkingLevelOption[] = [
  {
    value: '',
    label: '默认（推荐 · 深度 High 视觉自检）',
    description: '默认启用深度视觉自检（2~3 轮推理），搭配精简提示词约 30~46 秒/张，复杂海报去字与多配件还原最稳。',
  },
  {
    value: 'high',
    label: '深度（High · 视觉自检）',
    description: '显式启用 2~3 轮内部视觉自检，显著减少多配件畸变与中文残留。',
  },
  {
    value: 'minimal',
    label: '极简（Minimal · 最快）',
    description: '单轮快速出图（约 20~35 秒/张），适合简单纯白底微调；复杂多配件海报偶发结构畸变。',
  },
]

const props = withDefaults(defineProps<{
  model: UnknownRecord
  canvasStatus: BackendCanvasAccountStatus
  canvasImageModels?: BackendCanvasImageModelOption[]
  canvasThinkingLevels?: BackendCanvasThinkingLevelOption[]
  isBoundToImageTranslate: boolean
  desktopShell: boolean
  localOperations: boolean
  desktopReason: string
  locked: boolean
  isAdmin?: boolean
  active?: boolean
}>(), { active: true, canvasImageModels: () => [], canvasThinkingLevels: () => [] })

const router = inject(routerKey, undefined)

const emit = defineEmits<{
  updateField: [field: string, value: string | boolean]
  accountsUpdated: [status: BackendCanvasAccountStatus]
  bindImageTranslate: []
  handoffDesktop: []
}>()

const pendingAction = ref('')
const feedback = ref<{ type: 'success' | 'error' | 'info'; text: string } | null>(null)
const customModelMode = ref(false)
const statusRefreshFailed = ref(false)
let statusRequestSequence = 0
let statusTimer: ReturnType<typeof setTimeout> | undefined
let pollingEnabled = false
let pollingInFlight = false

function scheduleStatusRefresh() {
  clearTimeout(statusTimer)
  if (pollingEnabled && props.active !== false && document.visibilityState !== 'hidden') {
    statusTimer = setTimeout(() => { void refreshStatusInBackground() }, 5000)
  }
}

async function refreshStatusInBackground() {
  if (!pollingEnabled || props.active === false || document.visibilityState === 'hidden') return
  if (!pendingAction.value && !pollingInFlight) {
    pollingInFlight = true
    try { await reconcileCanvasStatusFromServer({ background: true }) }
    finally { pollingInFlight = false }
  }
  scheduleStatusRefresh()
}

function stopStatusRefresh() {
  pollingEnabled = false
  statusRequestSequence += 1
  clearTimeout(statusTimer)
}

function startStatusRefresh() {
  pollingEnabled = true
  scheduleStatusRefresh()
}

function onVisibilityChange() {
  if (document.visibilityState === 'hidden') {
    statusRequestSequence += 1
    clearTimeout(statusTimer)
  } else if (pollingEnabled) void refreshStatusInBackground()
}

// 操作回执优先于先前发出的后台查询，避免登录/退出后被旧状态覆盖。
watch(pendingAction, () => { statusRequestSequence += 1 }, { flush: 'sync' })
watch(() => props.active, active => {
  statusRequestSequence += 1
  clearTimeout(statusTimer)
  if (active !== false && pollingEnabled) void refreshStatusInBackground()
})
onMounted(() => {
  startStatusRefresh()
  document.addEventListener('visibilitychange', onVisibilityChange)
})
onActivated(startStatusRefresh)
onDeactivated(stopStatusRefresh)
onBeforeUnmount(() => {
  stopStatusRefresh()
  document.removeEventListener('visibilitychange', onVisibilityChange)
})

const accounts = computed<BackendCanvasAccountSummary[]>(() => props.canvasStatus.accounts || [])
const enabledAccounts = computed(() => accounts.value.filter(item => item.enabled !== false))
const signedInCount = computed(() => accounts.value.filter(item => item.status === 'signed_in').length)
const healthyEnabledCount = computed(() => (
  accounts.value.filter(item => item.enabled !== false && item.status === 'signed_in').length
))
const configuredMaxConcurrency = computed<number | null>(() => {
  const raw = fieldText('max_concurrency').trim()
  if (!raw) return null
  const parsed = Number(raw)
  if (!Number.isInteger(parsed) || parsed < 1 || parsed > 8) return null
  return parsed
})
const maxConcurrencySelectValue = computed(() => (
  configuredMaxConcurrency.value ? String(configuredMaxConcurrency.value) : ''
))
const estimatedMaxConcurrency = computed(() => {
  const autoCapacity = Math.min(8, healthyEnabledCount.value * 2)
  return configuredMaxConcurrency.value
    ? Math.min(configuredMaxConcurrency.value, autoCapacity)
    : autoCapacity
})
const expiredAccounts = computed(() => accounts.value.filter(isExpiredAccount))
const enabledExpiredCount = computed(() => expiredAccounts.value.filter(item => item.enabled !== false).length)
const restrictedAccounts = computed(() => accounts.value.filter(isRestrictedAccount))
const enabledRestrictedCount = computed(() => restrictedAccounts.value.filter(item => item.enabled !== false).length)
const desktopBlocked = computed(() => props.desktopShell && !props.localOperations)
const controlsBusy = computed(() => props.locked || Boolean(pendingAction.value))
const managedCanvasUrl = computed(() => fieldText('canvas_url') || fieldText('browser_url'))
const imageModelOptions = computed<BackendCanvasImageModelOption[]>(() => (
  props.canvasImageModels?.length ? props.canvasImageModels : FALLBACK_CANVAS_IMAGE_MODELS
))
const thinkingLevelOptions = computed<BackendCanvasThinkingLevelOption[]>(() => (
  props.canvasThinkingLevels?.length ? props.canvasThinkingLevels : FALLBACK_CANVAS_THINKING_LEVELS
))
const rawModelName = computed(() => fieldText('model').trim())
const presetModelIds = computed(() => new Set(imageModelOptions.value.map(item => item.id)))
const selectModelValue = computed(() => {
  if (customModelMode.value) return CUSTOM_MODEL_VALUE
  if (!rawModelName.value) return DEFAULT_CANVAS_IMAGE_MODEL
  return presetModelIds.value.has(rawModelName.value) ? rawModelName.value : CUSTOM_MODEL_VALUE
})
const showCustomModelInput = computed(() => selectModelValue.value === CUSTOM_MODEL_VALUE)
const effectiveModelId = computed(() => rawModelName.value || DEFAULT_CANVAS_IMAGE_MODEL)
const selectedModelOption = computed(() => (
  imageModelOptions.value.find(item => item.id === effectiveModelId.value) || null
))

function modelSupportsThinkingLevel(modelId: string): boolean {
  const option = imageModelOptions.value.find(item => item.id === modelId)
  if (option) return option.supports_thinking_level
  const lower = (modelId || DEFAULT_CANVAS_IMAGE_MODEL).trim().toLowerCase()
  if (lower.includes('pro') || lower.includes('2.5') || lower.includes('2.0')) return false
  return lower.includes('flash-image') && lower.includes('3')
}

const supportsThinkingLevel = computed(() => modelSupportsThinkingLevel(effectiveModelId.value))
const effectiveThinkingLevel = computed(() => (
  supportsThinkingLevel.value ? fieldText('thinking_level').trim().toLowerCase() : ''
))
const selectedThinkingOption = computed(() => (
  thinkingLevelOptions.value.find(item => item.value === effectiveThinkingLevel.value)
  || thinkingLevelOptions.value[0]
))
const modelDescription = computed(() => (
  selectedModelOption.value?.description
  || '自定义 Gemini 图片模型 ID；修改后点击右上角「保存 AI 设置」生效。'
))
const thinkingLevelHint = computed(() => {
  if (supportsThinkingLevel.value) {
    return selectedThinkingOption.value?.description || ''
  }
  if (effectiveModelId.value.toLowerCase().includes('pro')) {
    return '当前模型默认内置深度思考，不支持单独降级或切换思考深度。'
  }
  return '当前所选模型不支持思考深度调节，运行时将自动忽略此项。'
})

function openManagedCanvasSettings() {
  if (router) {
    void router.push('/settings?settings_section=managed')
  }
}

function fieldText(field: string, fallback = ''): string {
  return String(props.model[field] ?? fallback)
}

function eventText(event: Event): string {
  return (event.target as HTMLInputElement).value
}

function eventChecked(event: Event): boolean {
  return (event.target as HTMLInputElement).checked
}

function isExpiredAccount(account: BackendCanvasAccountSummary): boolean {
  return account.status === 'login_required' || account.status === 'signed_out'
}

function isRestrictedAccount(account: BackendCanvasAccountSummary): boolean {
  return account.status === 'restricted'
}

function accountTitle(account: BackendCanvasAccountSummary): string {
  return String(account.email || account.name || '已登录 Google 账号（未识别邮箱）')
}

function accountStatusLabel(account: BackendCanvasAccountSummary): string {
  switch (account.status) {
    case 'signed_in': return '已登录'
    case 'login_required': return '已过期 · 需重新登录'
    case 'restricted': return '受限 · 需解除限制'
    case 'rate_limited': return account.cooldown_seconds ? `限流冷却中（${account.cooldown_seconds}s）` : '限流冷却中'
    case 'signed_out': return '未登录 · 需重新登录'
    default: return '待核验'
  }
}

function accountStatusClass(account: BackendCanvasAccountSummary): string {
  switch (account.status) {
    case 'signed_in': return 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-200'
    case 'login_required':
    case 'signed_out':
      return 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-200'
    case 'restricted':
      return 'bg-rose-100 text-rose-800 dark:bg-rose-500/20 dark:text-rose-200'
    case 'rate_limited': return 'bg-orange-100 text-orange-800 dark:bg-orange-500/15 dark:text-orange-200'
    default: return 'bg-slate-200 text-slate-700 dark:bg-dark-700 dark:text-slate-300'
  }
}

function requireDesktopOrRun(action: () => Promise<void>) {
  if (!props.desktopShell) {
    emit('handoffDesktop')
    return
  }
  if (desktopBlocked.value || controlsBusy.value) return
  void action()
}

async function reconcileCanvasStatusFromServer(
  options: { background?: boolean } = {},
): Promise<BackendCanvasAccountStatus | null> {
  const sequence = ++statusRequestSequence
  try {
    const status = await fetchCanvasAccountsStatus()
    if (sequence !== statusRequestSequence) return null
    // 桌面端修图繁忙时偶发 RPC 超时会回落 desktop_online=false 且空列表；保留已有账号列表，避免闪空。
    if (
      options.background
      && !status.desktop_online
      && status.accounts.length === 0
      && accounts.value.length > 0
    ) {
      statusRefreshFailed.value = true
      return null
    }
    emit('accountsUpdated', status)
    statusRefreshFailed.value = false
    return status
  } catch {
    if (sequence === statusRequestSequence) statusRefreshFailed.value = true
    return null
  }
}

async function handleRefreshAccounts() {
  if (controlsBusy.value) return
  pendingAction.value = 'refresh'
  feedback.value = null
  try {
    const refreshed = await reconcileCanvasStatusFromServer()
    if (!refreshed) {
      feedback.value = { type: 'error', text: '刷新 Google 账号状态失败，请稍后重试。' }
      return
    }
    const expired = (refreshed.accounts || []).filter(isExpiredAccount)
    const restricted = (refreshed.accounts || []).filter(isRestrictedAccount)
    if (expired.length || restricted.length) {
      const parts: string[] = []
      if (expired.length) parts.push(`${expired.map(accountTitle).join('、')} 登录已过期`)
      if (restricted.length) parts.push(`${restricted.map(accountTitle).join('、')} 受 Google 限制`)
      feedback.value = {
        type: 'info',
        text: `状态已刷新：${parts.join('；')}，请按提示处理。`,
      }
      return
    }
    feedback.value = { type: 'success', text: '已刷新 Google 账号状态。' }
  } finally {
    pendingAction.value = ''
  }
}

function handleAddAccount() {
  requireDesktopOrRun(async () => {
    const previousSignedInProfiles = new Set(
      accounts.value
        .filter(item => item.status === 'signed_in')
        .map(item => String(item.profile || item.id || '')),
    )
    pendingAction.value = 'add'
    feedback.value = { type: 'info', text: '正在打开 Google 登录窗口，请在弹出的内置浏览器中完成登录…' }
    try {
      const result = await loginCanvasAccount({ model: props.model, forceLogin: true })
      if (result.canvasStatus) emit('accountsUpdated', result.canvasStatus)
      if (!result.ok) {
        if (result.gatewayError) {
          const refreshed = await reconcileCanvasStatusFromServer()
          const newlySignedIn = refreshed?.accounts.find(
            item => item.status === 'signed_in' && !previousSignedInProfiles.has(String(item.profile || item.id || '')),
          )
          if (newlySignedIn) {
            feedback.value = { type: 'success', text: `已登录：${accountTitle(newlySignedIn)}` }
            return
          }
        }
        feedback.value = { type: 'error', text: result.error || '添加 Google 账号失败。' }
        return
      }
      const label = result.account ? accountTitle(result.account) : 'Google 账号'
      feedback.value = { type: 'success', text: `已登录：${label}` }
    } catch (error) {
      const refreshed = await reconcileCanvasStatusFromServer()
      const newlySignedIn = refreshed?.accounts.find(
        item => item.status === 'signed_in' && !previousSignedInProfiles.has(String(item.profile || item.id || '')),
      )
      if (newlySignedIn) {
        feedback.value = { type: 'success', text: `已登录：${accountTitle(newlySignedIn)}` }
        return
      }
      feedback.value = { type: 'error', text: error instanceof Error ? error.message : '添加 Google 账号失败。' }
    } finally {
      pendingAction.value = ''
    }
  })
}

function handleCheckAccount(account: BackendCanvasAccountSummary) {
  const profile = String(account.profile || account.id || '')
  if (!profile) return
  requireDesktopOrRun(async () => {
    pendingAction.value = `check:${profile}`
    feedback.value = { type: 'info', text: `正在检查 ${accountTitle(account)} 的登录与 Canvas 通道状态…` }
    try {
      const result = await loginCanvasAccount({ model: props.model, profile, checkOnly: true })
      if (result.canvasStatus) emit('accountsUpdated', result.canvasStatus)
      if (!result.ok) {
        if (result.gatewayError) await reconcileCanvasStatusFromServer()
        feedback.value = { type: 'error', text: result.error || '当前账号未登录或登录已过期，请点击「重新登录」。' }
        return
      }
      const label = result.account ? accountTitle(result.account) : accountTitle(account)
      feedback.value = { type: 'success', text: `通道正常：${label}` }
    } catch (error) {
      feedback.value = { type: 'error', text: error instanceof Error ? error.message : '检查登录状态失败。' }
    } finally {
      pendingAction.value = ''
    }
  })
}

function handleReloginAccount(account: BackendCanvasAccountSummary) {
  const profile = String(account.profile || account.id || '')
  if (!profile) return
  requireDesktopOrRun(async () => {
    pendingAction.value = `relogin:${profile}`
    feedback.value = { type: 'info', text: `正在打开 ${accountTitle(account)} 的 Google 登录窗口…` }
    try {
      const result = await loginCanvasAccount({ model: props.model, profile, forceLogin: true })
      if (result.canvasStatus) emit('accountsUpdated', result.canvasStatus)
      if (!result.ok) {
        if (result.gatewayError) {
          const refreshed = await reconcileCanvasStatusFromServer()
          const matched = refreshed?.accounts.find(
            item => String(item.profile || item.id || '') === profile && item.status === 'signed_in',
          )
          if (matched) {
            feedback.value = { type: 'success', text: `已重新登录：${accountTitle(matched)}` }
            return
          }
        }
        feedback.value = { type: 'error', text: result.error || '重新登录失败。' }
        return
      }
      const label = result.account ? accountTitle(result.account) : accountTitle(account)
      feedback.value = { type: 'success', text: `已重新登录：${label}` }
    } catch (error) {
      const refreshed = await reconcileCanvasStatusFromServer()
      const matched = refreshed?.accounts.find(
        item => String(item.profile || item.id || '') === profile && item.status === 'signed_in',
      )
      if (matched) {
        feedback.value = { type: 'success', text: `已重新登录：${accountTitle(matched)}` }
        return
      }
      feedback.value = { type: 'error', text: error instanceof Error ? error.message : '重新登录失败。' }
    } finally {
      pendingAction.value = ''
    }
  })
}

function handleLogoutAccount(account: BackendCanvasAccountSummary) {
  const profile = String(account.profile || account.id || '')
  if (!profile) return
  requireDesktopOrRun(async () => {
    pendingAction.value = `logout:${profile}`
    feedback.value = null
    try {
      const result = await logoutCanvasAccount(profile)
      if (result.canvasStatus) emit('accountsUpdated', result.canvasStatus)
      feedback.value = { type: 'success', text: `已取消登录并清除本机会话：${accountTitle(account)}` }
    } catch (error) {
      feedback.value = { type: 'error', text: error instanceof Error ? error.message : '取消登录失败。' }
    } finally {
      pendingAction.value = ''
    }
  })
}

function handleToggleAccount(account: BackendCanvasAccountSummary, enabled: boolean) {
  const profile = String(account.profile || account.id || '')
  if (!profile) return
  requireDesktopOrRun(async () => {
    pendingAction.value = `toggle:${profile}`
    feedback.value = null
    try {
      const result = await toggleCanvasAccount(profile, enabled)
      if (result.canvasStatus) emit('accountsUpdated', result.canvasStatus)
    } catch (error) {
      feedback.value = { type: 'error', text: error instanceof Error ? error.message : '更新账号状态失败。' }
    } finally {
      pendingAction.value = ''
    }
  })
}

function handleWebInputClick() {
  if (!props.desktopShell) emit('handoffDesktop')
}

function handleWebSelectPointerDown(event: Event) {
  if (!props.desktopShell) {
    event.preventDefault()
    emit('handoffDesktop')
  }
}

function handleModelSelectChange(event: Event) {
  const select = event.target as HTMLSelectElement
  if (!props.desktopShell) {
    select.value = selectModelValue.value
    emit('handoffDesktop')
    return
  }
  const value = select.value
  if (value === CUSTOM_MODEL_VALUE) {
    customModelMode.value = true
    return
  }
  customModelMode.value = false
  emit('updateField', 'model', value)
  if (!modelSupportsThinkingLevel(value) && fieldText('thinking_level')) {
    emit('updateField', 'thinking_level', '')
  }
}

function handleCustomModelInput(event: Event) {
  if (!props.desktopShell) return
  const value = eventText(event)
  emit('updateField', 'model', value)
  if (!modelSupportsThinkingLevel(value.trim() || DEFAULT_CANVAS_IMAGE_MODEL) && fieldText('thinking_level')) {
    emit('updateField', 'thinking_level', '')
  }
}

function handleThinkingLevelChange(event: Event) {
  const select = event.target as HTMLSelectElement
  if (!props.desktopShell) {
    select.value = effectiveThinkingLevel.value
    emit('handoffDesktop')
    return
  }
  if (!supportsThinkingLevel.value) return
  emit('updateField', 'thinking_level', select.value)
}

function handleMaxConcurrencyChange(event: Event) {
  const select = event.target as HTMLSelectElement
  if (!props.desktopShell) {
    select.value = maxConcurrencySelectValue.value
    emit('handoffDesktop')
    return
  }
  emit('updateField', 'max_concurrency', select.value)
}
</script>

<template>
  <div class="min-w-0 space-y-4" data-testid="gemini-canvas-panel">
    <div class="rounded-lg border border-accent-200 bg-white p-4 dark:border-dark-700 dark:bg-dark-900">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div class="flex flex-wrap items-center gap-2">
            <h4 class="font-semibold text-accent-950 dark:text-white">{{ fieldText('name', 'Gemini Canvas 修图') }}</h4>
            <span class="rounded-full bg-primary-50 px-2 py-0.5 text-xs font-medium text-primary-700 dark:bg-primary-500/15 dark:text-primary-200">内置通道</span>
            <span class="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-600 dark:bg-dark-800 dark:text-slate-300">图像编辑</span>
          </div>
          <p class="mt-1 text-sm text-accent-500 dark:text-accent-400">
            通过本机桌面端登录的 Google 账号免费修图；启用多个 Google 账号后自动并行（单账号 2 路、最高 8 路），限流或过期时自动轮换跳过。
          </p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <span
            v-if="isBoundToImageTranslate"
            data-testid="canvas-bound-badge"
            class="rounded-full bg-emerald-100 px-3 py-1 text-xs font-semibold text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-200"
          >
            已绑定为图片翻译/重绘模型
          </span>
          <button
            v-else
            data-testid="canvas-bind-image-translate"
            class="btn btn-outline py-1.5 text-sm"
            type="button"
            :disabled="controlsBusy || desktopBlocked"
            @click="emit('bindImageTranslate')"
          >
            设为图片翻译/重绘模型
          </button>
        </div>
      </div>

      <div
        v-if="!desktopShell"
        data-testid="canvas-web-handoff-banner"
        class="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-sky-200 bg-sky-50 px-3 py-2.5 text-sm text-sky-900 dark:border-sky-500/30 dark:bg-sky-500/10 dark:text-sky-100"
      >
        <p v-if="canvasStatus.desktop_online">
          在线桌面已连接（已启用 {{ enabledAccounts.length }} 个 / 已登录 {{ signedInCount }} 个 Google 账号<template v-if="expiredAccounts.length"> / {{ expiredAccounts.length }} 个已过期需重新登录</template>），网页端修图可直接由桌面代执行。登录、取消登录或修改代理需在桌面端操作。
        </p>
        <p v-else>
          当前为网页端视图。Google 账号登录、取消登录与本机代理配置需在桌面端完成。
        </p>
        <button
          data-testid="canvas-open-desktop"
          class="btn btn-primary shrink-0 py-1.5 text-sm"
          type="button"
          @click="emit('handoffDesktop')"
        >
          前往桌面端配置
        </button>
      </div>

      <p v-if="desktopBlocked" role="status" class="mt-3 text-sm text-amber-700 dark:text-amber-300">
        {{ desktopReason }}
      </p>
    </div>

    <div class="rounded-lg border border-accent-200 bg-white p-4 dark:border-dark-700 dark:bg-dark-900">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h4 class="font-semibold text-accent-950 dark:text-white">Google 账号</h4>
          <p class="mt-0.5 text-xs text-accent-500 dark:text-accent-400">
            已启用 {{ enabledAccounts.length }} / 共 {{ accounts.length }} 个账号<template v-if="accounts.length">（正常 {{ healthyEnabledCount }} 个，约可并行 {{ estimatedMaxConcurrency }} 路）</template><template v-if="expiredAccounts.length"> · <span class="font-medium text-amber-700 dark:text-amber-300">{{ expiredAccounts.length }} 个已过期需重新登录</span></template><template v-if="restrictedAccounts.length"> · <span class="font-medium text-rose-700 dark:text-rose-300">{{ restrictedAccounts.length }} 个受 Google 限制</span></template>（每个账号独立隔离本机登录态，互不影响）。
          </p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <button
            data-testid="canvas-refresh-accounts"
            class="btn btn-outline py-1.5 text-sm"
            type="button"
            :disabled="controlsBusy"
            @click="handleRefreshAccounts"
          >
            {{ pendingAction === 'refresh' ? '刷新中…' : '刷新状态' }}
          </button>
          <button
            data-testid="canvas-add-account"
            class="btn btn-primary py-1.5 text-sm"
            type="button"
            :disabled="controlsBusy || desktopBlocked"
            @click="handleAddAccount"
          >
            {{ pendingAction === 'add' ? '正在等待登录…' : '+ 添加 Google 账号' }}
          </button>
        </div>
      </div>

      <p v-if="statusRefreshFailed" role="status" class="mt-2 text-xs text-amber-700 dark:text-amber-300">
        账号状态暂未更新，正在自动重试。
      </p>

      <div
        v-if="expiredAccounts.length"
        role="alert"
        data-testid="canvas-expired-accounts-banner"
        class="mt-3 rounded-lg border border-amber-300 bg-amber-50 px-3.5 py-3 text-sm text-amber-950 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-100"
      >
        <div class="flex flex-wrap items-start justify-between gap-2">
          <div>
            <p class="font-semibold">
              {{ expiredAccounts.length }} 个 Google 账号登录已过期，请重新登录
            </p>
            <p class="mt-0.5 text-xs text-amber-800 dark:text-amber-200/90">
              <template v-if="enabledExpiredCount">
                已启用的过期账号在修图时会自动跳过，当前并行路数会相应下降。
              </template>
              <template v-else>
                以下账号当前已停用，如需恢复参与轮换请先重新登录。
              </template>
            </p>
          </div>
          <button
            v-if="!desktopShell"
            data-testid="canvas-expired-open-desktop"
            class="btn btn-primary shrink-0 py-1 text-xs"
            type="button"
            @click="emit('handoffDesktop')"
          >
            前往桌面端重新登录
          </button>
        </div>
        <ul class="mt-2 space-y-1.5">
          <li
            v-for="item in expiredAccounts"
            :key="`expired-${String(item.profile || item.id)}`"
            class="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-200/80 bg-white/80 px-2.5 py-1.5 text-xs dark:border-amber-500/30 dark:bg-dark-900/60"
          >
            <div class="min-w-0 flex-1">
              <span class="font-semibold text-amber-950 dark:text-amber-100">{{ accountTitle(item) }}</span>
              <span v-if="item.enabled === false" class="ml-1.5 text-amber-700 dark:text-amber-300">（已停用）</span>
              <span v-if="item.last_checked_at" class="ml-1.5 text-amber-700/90 dark:text-amber-300/80">
                检测于 {{ formatDateTime(item.last_checked_at) }}
              </span>
            </div>
            <button
              v-if="desktopShell"
              class="btn btn-primary shrink-0 py-1 text-xs"
              type="button"
              :disabled="controlsBusy || desktopBlocked"
              :data-testid="`canvas-banner-relogin-${item.profile}`"
              @click="handleReloginAccount(item)"
            >
              {{ pendingAction === `relogin:${item.profile}` ? '登录中…' : '重新登录' }}
            </button>
          </li>
        </ul>
      </div>

      <div
        v-if="restrictedAccounts.length"
        role="alert"
        data-testid="canvas-restricted-accounts-banner"
        class="mt-3 rounded-lg border border-rose-300 bg-rose-50 px-3.5 py-3 text-sm text-rose-950 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-100"
      >
        <div class="flex flex-wrap items-start justify-between gap-2">
          <div>
            <p class="font-semibold">
              {{ restrictedAccounts.length }} 个 Google 账号被 Google 限制访问 Gemini
            </p>
            <p class="mt-0.5 text-xs text-rose-800 dark:text-rose-200/90">
              <template v-if="enabledRestrictedCount">
                受限账号在修图时会自动跳过，当前并行路数会相应下降；请在 Google 账号页面解除限制后重新核验。
              </template>
              <template v-else>
                以下账号当前已停用，如需恢复使用请先在 Google 账号页面解除限制。
              </template>
            </p>
          </div>
          <button
            v-if="!desktopShell"
            class="btn btn-primary shrink-0 py-1 text-xs"
            type="button"
            @click="emit('handoffDesktop')"
          >
            前往桌面端处理
          </button>
        </div>
        <ul class="mt-2 space-y-1.5">
          <li
            v-for="item in restrictedAccounts"
            :key="`restricted-${String(item.profile || item.id)}`"
            class="flex flex-wrap items-center justify-between gap-2 rounded-md border border-rose-200/80 bg-white/80 px-2.5 py-1.5 text-xs dark:border-rose-500/30 dark:bg-dark-900/60"
          >
            <div class="min-w-0 flex-1">
              <span class="font-semibold text-rose-950 dark:text-rose-100">{{ accountTitle(item) }}</span>
              <span v-if="item.enabled === false" class="ml-1.5 text-rose-700 dark:text-rose-300">（已停用）</span>
              <span v-if="item.last_checked_at" class="ml-1.5 text-rose-700/90 dark:text-rose-300/80">
                检测于 {{ formatDateTime(item.last_checked_at) }}
              </span>
            </div>
            <button
              v-if="desktopShell"
              class="btn btn-primary shrink-0 py-1 text-xs"
              type="button"
              :disabled="controlsBusy || desktopBlocked"
              :data-testid="`canvas-banner-restricted-relogin-${item.profile}`"
              @click="handleReloginAccount(item)"
            >
              {{ pendingAction === `relogin:${item.profile}` ? '处理中…' : '查看/重新登录' }}
            </button>
          </li>
        </ul>
      </div>

      <div
        v-if="feedback"
        role="status"
        class="mt-3 rounded-lg border px-3 py-2 text-sm"
        :class="feedback.type === 'error'
          ? 'border-rose-200 bg-rose-50 text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-100'
          : feedback.type === 'success'
            ? 'border-emerald-200 bg-emerald-50 text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-500/10 dark:text-emerald-100'
            : 'border-sky-200 bg-sky-50 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/10 dark:text-sky-100'"
      >
        {{ feedback.text }}
      </div>

      <div v-if="accounts.length" class="mt-3 space-y-2.5">
        <article
          v-for="account in accounts"
          :key="String(account.profile || account.id)"
          data-testid="canvas-account-row"
          class="flex flex-wrap items-center justify-between gap-3 rounded-lg border px-3 py-2.5"
          :class="isRestrictedAccount(account)
            ? 'border-rose-300 bg-rose-50/70 dark:border-rose-500/40 dark:bg-rose-500/10'
            : isExpiredAccount(account)
              ? 'border-amber-300 bg-amber-50/70 dark:border-amber-500/40 dark:bg-amber-500/10'
              : 'border-accent-200 bg-accent-50/50 dark:border-dark-700 dark:bg-dark-950/60'"
        >
          <div class="min-w-0 flex-1">
            <div class="flex flex-wrap items-center gap-2">
              <span class="truncate font-semibold text-accent-950 dark:text-white">{{ accountTitle(account) }}</span>
              <span class="rounded-full px-2 py-0.5 text-xs font-medium" :class="accountStatusClass(account)">
                {{ accountStatusLabel(account) }}
              </span>
              <span v-if="account.busy" class="rounded-full bg-sky-100 px-2 py-0.5 text-xs text-sky-800 dark:bg-sky-500/15 dark:text-sky-200">修图中</span>
            </div>
            <p class="mt-1 text-xs text-accent-500 dark:text-accent-400">
              <span v-if="account.email && account.name">{{ account.name }} · </span>
              <span>会话 {{ account.profile }}</span>
              <span v-if="account.last_checked_at"> · 最近核验 {{ formatDateTime(account.last_checked_at) }}</span>
            </p>
            <p v-if="account.last_error && account.status !== 'signed_in'" class="mt-1 text-xs text-rose-600 dark:text-rose-300">
              {{ account.last_error }}
            </p>
            <p
              v-else-if="account.last_error && account.status === 'signed_in'"
              data-testid="canvas-account-last-error"
              class="mt-1 text-xs text-amber-700 dark:text-amber-300"
            >
              最近检查异常：{{ account.last_error }}
            </p>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <label class="flex cursor-pointer items-center gap-1.5 rounded border border-accent-200 bg-white px-2.5 py-1 text-xs dark:border-dark-700 dark:bg-dark-900">
              <input
                type="checkbox"
                :checked="account.enabled !== false"
                :disabled="controlsBusy || desktopBlocked"
                :aria-label="`启用 ${accountTitle(account)}`"
                @change="handleToggleAccount(account, eventChecked($event))"
              />
              <span>参与轮换</span>
            </label>
            <button
              class="btn btn-outline py-1 text-xs"
              type="button"
              :disabled="controlsBusy || desktopBlocked"
              :data-testid="`canvas-check-${account.profile}`"
              @click="handleCheckAccount(account)"
            >
              {{ pendingAction === `check:${account.profile}` ? '检查中…' : '检查状态' }}
            </button>
            <button
              class="btn py-1 text-xs"
              :class="isExpiredAccount(account) ? 'btn-primary' : 'btn-outline'"
              type="button"
              :disabled="controlsBusy || desktopBlocked"
              :data-testid="`canvas-relogin-${account.profile}`"
              @click="handleReloginAccount(account)"
            >
              {{ pendingAction === `relogin:${account.profile}` ? '登录中…' : '重新登录' }}
            </button>
            <button
              class="btn btn-outline py-1 text-xs text-rose-700 dark:text-rose-300"
              type="button"
              :disabled="controlsBusy || desktopBlocked || account.busy"
              :data-testid="`canvas-logout-${account.profile}`"
              @click="handleLogoutAccount(account)"
            >
              {{ pendingAction === `logout:${account.profile}` ? '退出中…' : '取消登录' }}
            </button>
          </div>
        </article>
      </div>

      <div
        v-else
        data-testid="canvas-accounts-empty"
        class="mt-3 rounded-lg border border-dashed border-accent-300 bg-accent-50/40 p-4 text-center text-sm text-accent-500 dark:border-dark-600 dark:bg-dark-950/40 dark:text-accent-400"
      >
        {{ desktopShell || canvasStatus.desktop_online ? '尚未登录 Google 账号。点击上方「+ 添加 Google 账号」即可在内置浏览器中登录。' : '桌面端未连接，前往桌面端查看并登录 Google 账号。' }}
      </div>
    </div>

    <div class="rounded-lg border border-accent-200 bg-white p-4 dark:border-dark-700 dark:bg-dark-900">
      <div class="control-row grid gap-3 md:grid-cols-2">
        <label class="block">
          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">图片模型</span>
          <select
            data-testid="canvas-image-model-select"
            class="input"
            :value="selectModelValue"
            :disabled="controlsBusy || desktopBlocked"
            @mousedown="handleWebSelectPointerDown"
            @change="handleModelSelectChange"
          >
            <option
              v-for="option in imageModelOptions"
              :key="option.id"
              :value="option.id"
            >
              {{ option.label }}
            </option>
            <option :value="CUSTOM_MODEL_VALUE">自定义模型名…</option>
          </select>
          <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">
            {{ modelDescription }}
          </span>
        </label>
        <label class="block">
          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">思考深度</span>
          <select
            data-testid="canvas-thinking-level-select"
            class="input"
            :value="effectiveThinkingLevel"
            :disabled="controlsBusy || desktopBlocked || !supportsThinkingLevel"
            @mousedown="handleWebSelectPointerDown"
            @change="handleThinkingLevelChange"
          >
            <option
              v-for="option in thinkingLevelOptions"
              :key="option.value || 'default'"
              :value="option.value"
            >
              {{ option.label }}
            </option>
          </select>
          <span
            data-testid="canvas-thinking-level-hint"
            class="mt-1 block text-xs text-accent-500 dark:text-accent-400"
          >
            {{ thinkingLevelHint }}
          </span>
        </label>
        <label v-if="showCustomModelInput" class="block md:col-span-2">
          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">自定义图片模型名</span>
          <input
            data-testid="canvas-image-model-custom"
            class="input font-mono text-sm"
            :value="fieldText('model')"
            :disabled="controlsBusy || desktopBlocked"
            :readonly="!desktopShell"
            placeholder="例如 gemini-3.1-flash-image-preview"
            @click="handleWebInputClick"
            @input="handleCustomModelInput"
          />
          <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">
            填写 Google Generative Language 支持的图片模型 ID；留空将回退到默认模型 {{ DEFAULT_CANVAS_IMAGE_MODEL }}。
          </span>
        </label>
        <label class="block md:col-span-2">
          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">本机浏览器代理（所有 Google 账号共用）</span>
          <input
            data-testid="canvas-browser-proxy"
            class="input"
            :value="fieldText('browser_proxy')"
            :disabled="controlsBusy || desktopBlocked"
            :readonly="!desktopShell"
            placeholder="可选，例如 http://127.0.0.1:7890"
            @click="handleWebInputClick"
            @input="desktopShell && emit('updateField', 'browser_proxy', eventText($event))"
          />
          <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">支持 HTTP、HTTPS 和 SOCKS5，地址中不填写账号密码；模型、思考深度与代理修改后点击右上角「保存 AI 设置」生效。</span>
        </label>
        <label class="block">
          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">并发上限</span>
          <select
            data-testid="canvas-max-concurrency-select"
            class="input"
            :value="maxConcurrencySelectValue"
            :disabled="controlsBusy || desktopBlocked"
            @mousedown="handleWebSelectPointerDown"
            @change="handleMaxConcurrencyChange"
          >
            <option value="">自动（按账号数计算，最高 8 路）</option>
            <option
              v-for="limit in CANVAS_CONCURRENCY_OPTIONS"
              :key="limit"
              :value="String(limit)"
            >
              {{ limit }} 路
            </option>
          </select>
          <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">
            限制生图最大并行路数（单账号最多 2 路、总计最高 8 路）；修改后点击右上角「保存 AI 设置」生效。
          </span>
        </label>
        <label class="block">
          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">超时秒数</span>
          <input
            class="input"
            :value="fieldText('timeout_seconds', '180')"
            :disabled="controlsBusy || desktopBlocked"
            :readonly="!desktopShell"
            placeholder="180"
            @click="handleWebInputClick"
            @input="desktopShell && emit('updateField', 'timeout_seconds', eventText($event))"
          />
        </label>
        <label class="block md:col-span-2">
          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">显示名称</span>
          <input
            class="input"
            :value="fieldText('name')"
            :disabled="controlsBusy || desktopBlocked"
            :readonly="!desktopShell"
            placeholder="Gemini Canvas 修图"
            @click="handleWebInputClick"
            @input="desktopShell && emit('updateField', 'name', eventText($event))"
          />
        </label>
        <details class="md:col-span-2 rounded-lg border border-dashed border-accent-200 bg-accent-50/40 px-3 py-2 text-sm dark:border-dark-700 dark:bg-dark-950/40">
          <summary class="cursor-pointer font-semibold text-accent-700 dark:text-accent-200">高级设置</summary>
          <div class="mt-3 grid gap-3 md:grid-cols-2">
            <div class="block md:col-span-2">
              <div class="mb-1 flex flex-wrap items-center justify-between gap-2">
                <span class="text-xs font-semibold text-accent-600 dark:text-accent-300">Google 修图项目地址（管理员统一配置）</span>
                <button
                  v-if="isAdmin"
                  type="button"
                  data-testid="canvas-open-managed-settings"
                  class="text-xs font-medium text-primary-700 underline hover:text-primary-800 dark:text-primary-300"
                  @click="openManagedCanvasSettings"
                >
                  前往企业共享配置修改
                </button>
              </div>
              <p
                data-testid="canvas-managed-url"
                class="break-all rounded-md border border-accent-200 bg-white px-3 py-2 font-mono text-xs text-accent-700 dark:border-dark-700 dark:bg-dark-900 dark:text-accent-200"
              >
                {{ managedCanvasUrl || '使用系统默认项目地址' }}
              </p>
              <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">
                {{ isAdmin ? '所有账号共用此地址，可在「系统设置 → 企业共享配置」中统一更换。' : '由管理员在「系统设置 → 企业共享配置」统一维护，所有账号自动生效。' }}
              </span>
            </div>
          </div>
        </details>
      </div>
    </div>
  </div>
</template>
