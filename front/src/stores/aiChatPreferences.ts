import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import {
  fetchChatModelSettings,
  saveChatPreferences,
  type ChatEffortValue,
  type ChatModelOption,
  type ChatUseCaseBinding,
} from '@/api/aiChatPreferences'
import { useWorkflowSettingsStore } from '@/stores/workflow/settings'
import { useNewApiCatalog } from '@/composables/useNewApiCatalog'
import type { UnknownRecord } from '@/types/workflow'

export interface ChatEffortOption {
  value: ChatEffortValue
  label: string
  description: string
  aliases: string[]
  enabled: boolean
}

export type ModelArgResolution =
  | { status: 'auto' }
  | { status: 'matched'; model: ChatModelOption }
  | { status: 'ambiguous'; matches: ChatModelOption[] }
  | { status: 'not_found' }

export type EffortArgResolution =
  | { status: 'matched'; option: ChatEffortOption }
  | { status: 'ambiguous'; matches: ChatEffortOption[] }
  | { status: 'unsupported'; reason: string }
  | { status: 'not_found' }

export interface ChatPreferenceSwitchResult {
  ok: boolean
  message: string
  reasoningReset?: boolean
}

const EFFORT_CATALOG: Record<
  Exclude<ChatEffortValue, 'default' | 'off' | 'on'>,
  { label: string; description: string; aliases: string[] }
> = {
  minimal: {
    label: '最小',
    description: '最低思考开销，响应最快',
    aliases: ['minimal', 'min', '最小'],
  },
  low: {
    label: '低',
    description: '轻度思考，兼顾速度与准确度',
    aliases: ['low', '低'],
  },
  medium: {
    label: '中',
    description: '均衡思考深度，适合大多数任务',
    aliases: ['medium', 'med', '中', '中等'],
  },
  high: {
    label: '高',
    description: '深度思考，适合复杂推理与多步骤任务',
    aliases: ['high', '高'],
  },
  xhigh: {
    label: '极高',
    description: '更高思考深度，适合高难度分析',
    aliases: ['xhigh', '极高'],
  },
  max: {
    label: '最大',
    description: '最高思考深度（部分服务商支持）',
    aliases: ['max', '最大'],
  },
}

const AUTO_MODEL_ALIASES = new Set(['auto', 'default', '自动', '自动匹配'])

const ALL_KNOWN_EFFORT_ALIASES = new Set([
  'default', 'auto', 'reset', '默认', '自动',
  'off', 'disabled', 'none', '关闭', '关',
  'on', 'enabled', '开启', '开',
  ...Object.values(EFFORT_CATALOG).flatMap((item) => item.aliases),
])

export function formatChatModelDisplay(model: Pick<ChatModelOption, 'id' | 'name' | 'model' | 'displayPrefix'>): string {
  const name = model.name || model.id
  return (model.displayPrefix || '') + (model.model && model.model !== name ? `${name}（${model.model}）` : name)
}

export function formatEffortShortLabel(value: string): string {
  switch (value) {
    case 'default': return '默认'
    case 'off': return '关闭'
    case 'on': return '开启'
    case 'custom': return '自定义预算'
    default: return EFFORT_CATALOG[value as keyof typeof EFFORT_CATALOG]?.label || value
  }
}

export const useAiChatPreferencesStore = defineStore('aiChatPreferences', () => {
  const models = ref<ChatModelOption[]>([])
  const catalog = useNewApiCatalog()
  const bindings = ref<Record<string, ChatUseCaseBinding>>({})
  const loaded = ref(false)
  const loading = ref(false)
  const saving = ref(false)
  const error = ref('')
  let inFlightRefresh: Promise<boolean> | null = null
  let requestSeq = 0

  const chatModels = computed<ChatModelOption[]>(() => models.value.filter((model) => (
    model.enabled !== false
    && model.connection_type === 'api'
    && model.canvas_managed !== true
    && model.capabilities.includes('chat')
    && model.capabilities.includes('tool_calling')
  )).map(model => model.system_managed ? { ...model, displayPrefix: catalog.prefix(model) } : model))

  const chatBinding = computed<ChatUseCaseBinding>(() => bindings.value['global.chat'] ?? {})

  const explicitModelId = computed(() => String(chatBinding.value.model_id || '').trim())

  const activeModel = computed<ChatModelOption | null>(() => {
    if (explicitModelId.value) {
      return chatModels.value.find((model) => model.id === explicitModelId.value)
        ?? models.value.find((model) => model.id === explicitModelId.value)
        ?? null
    }
    return chatModels.value[0] ?? null
  })

  const currentEffortValue = computed<string>(() => {
    const reasoning = chatBinding.value.generation?.reasoning
    if (!reasoning || typeof reasoning !== 'object') return 'default'
    const mode = String(reasoning.mode || '').trim().toLowerCase()
    const effort = String(reasoning.effort || '').trim().toLowerCase()
    const budget = reasoning.budget_tokens
    if (mode === 'disabled') return 'off'
    if (effort) return effort
    if (typeof budget === 'number' && budget > 0) return 'custom'
    if (mode === 'enabled') return 'on'
    return 'default'
  })

  const currentEffortShortLabel = computed(() => {
    if (currentEffortValue.value === 'custom') {
      const budget = chatBinding.value.generation?.reasoning?.budget_tokens
      return budget ? `预算 ${budget}` : '自定义预算'
    }
    return formatEffortShortLabel(currentEffortValue.value)
  })

  const activeModelShortLabel = computed(() => {
    if (!activeModel.value) return ''
    return catalog.label(activeModel.value)
  })

  const effortUnavailableReason = computed(() => {
    const model = activeModel.value
    if (!model) return '当前没有可用的对话模型，请先通过 /model 选择或配置 API 模型。'
    const reasoning = model.generation_capabilities?.reasoning
    if (reasoning?.status === 'supported') return ''
    return reasoning?.note || `当前模型「${model.name}」暂不支持统一思考深度设置。`
  })

  const effortOptions = computed<ChatEffortOption[]>(() => {
    const model = activeModel.value
    if (!model) return []
    const reasoning = model.generation_capabilities?.reasoning
    if (reasoning?.status !== 'supported') {
      if (currentEffortValue.value !== 'default') {
        return [{
          value: 'default',
          label: '默认',
          description: '清除当前覆盖，跟随模型与服务商默认思考策略',
          aliases: ['default', 'auto', 'reset', '默认', '自动'],
          enabled: true,
        }]
      }
      return []
    }
    const items: ChatEffortOption[] = [
      {
        value: 'default',
        label: '默认',
        description: typeof model.thinking_enabled === 'boolean'
          ? `跟随模型默认（当前模型配置：${model.thinking_enabled ? '开启' : '关闭'}）`
          : '跟随模型与服务商默认思考策略',
        aliases: ['default', 'auto', 'reset', '默认', '自动'],
        enabled: true,
      },
    ]
    if (reasoning.modes.includes('disabled')) {
      const alwaysEnabled = reasoning.thinking_always_enabled === true
      items.push({
        value: 'off',
        label: '关闭',
        description: alwaysEnabled ? '当前模型不支持关闭思考' : '不开启思考 / 推理，响应更快',
        aliases: ['off', 'disabled', 'none', '关闭', '关'],
        enabled: !alwaysEnabled,
      })
    }
    if (reasoning.efforts.length > 0) {
      for (const effort of reasoning.efforts) {
        const meta = EFFORT_CATALOG[effort as keyof typeof EFFORT_CATALOG]
        if (!meta) continue
        items.push({
          value: effort as ChatEffortValue,
          label: meta.label,
          description: meta.description,
          aliases: meta.aliases,
          enabled: true,
        })
      }
    } else if (reasoning.modes.includes('enabled')) {
      items.push({
        value: 'on',
        label: '开启',
        description: '启用模型思考模式',
        aliases: ['on', 'enabled', '开启', '开'],
        enabled: true,
      })
    }
    return items
  })

  function syncWorkflowBindings(nextBindings: Record<string, ChatUseCaseBinding>): void {
    try {
      useWorkflowSettingsStore().syncAiUseCaseBindings(nextBindings as UnknownRecord)
    } catch {
      // Pinia 在非完整工作台场景下不影响对话偏好保存。
    }
  }

  async function refresh(options?: { force?: boolean; silent?: boolean }): Promise<boolean> {
    if (inFlightRefresh) return inFlightRefresh
    if (loaded.value && !options?.force) return true
    const silent = Boolean(options?.silent)
    const seq = ++requestSeq
    loading.value = true
    if (!silent) error.value = ''
    inFlightRefresh = (async () => {
      try {
        const data = await fetchChatModelSettings()
        if (seq === requestSeq) {
          models.value = data.models
          const system = data.models.find(model => model.system_managed)
          if (system) void catalog.load(system.id, options?.force)
          bindings.value = data.bindings
          loaded.value = true
          error.value = ''
        }
        return true
      } catch (cause) {
        if (seq === requestSeq && !silent) {
          error.value = cause instanceof Error ? cause.message : '读取对话模型列表失败，请重试'
        }
        return false
      } finally {
        loading.value = false
        inFlightRefresh = null
      }
    })()
    return inFlightRefresh
  }

  function filterChatModels(query: string): ChatModelOption[] {
    const normalized = query.trim().toLowerCase()
    if (!normalized) return chatModels.value
    return chatModels.value.filter((model) => (
      model.name.toLowerCase().includes(normalized)
      || model.model.toLowerCase().includes(normalized)
      || model.id.toLowerCase().includes(normalized)
      || model.provider.toLowerCase().includes(normalized)
    ))
  }

  function resolveModelArg(query: string): ModelArgResolution {
    const trimmed = query.trim()
    const lower = trimmed.toLowerCase()
    if (!lower) return { status: 'not_found' }
    if (AUTO_MODEL_ALIASES.has(lower)) return { status: 'auto' }
    const candidates = chatModels.value
    const exact = candidates.filter((model) => (
      model.id.toLowerCase() === lower
      || model.name.toLowerCase() === lower
      || model.model.toLowerCase() === lower
    ))
    if (exact.length === 1) return { status: 'matched', model: exact[0]! }
    if (exact.length > 1) return { status: 'ambiguous', matches: exact }

    const prefix = candidates.filter((model) => (
      model.name.toLowerCase().startsWith(lower)
      || model.model.toLowerCase().startsWith(lower)
      || model.id.toLowerCase().startsWith(lower)
    ))
    if (prefix.length === 1) return { status: 'matched', model: prefix[0]! }
    if (prefix.length > 1) return { status: 'ambiguous', matches: prefix }

    const contains = filterChatModels(trimmed)
    if (contains.length === 1) return { status: 'matched', model: contains[0]! }
    if (contains.length > 1) return { status: 'ambiguous', matches: contains }
    return { status: 'not_found' }
  }

  function filterEffortOptions(query: string): ChatEffortOption[] {
    const normalized = query.trim().toLowerCase()
    if (!normalized) return effortOptions.value
    return effortOptions.value.filter((option) => (
      option.value.toLowerCase().includes(normalized)
      || option.label.toLowerCase().includes(normalized)
      || option.aliases.some((alias) => alias.toLowerCase().includes(normalized))
    ))
  }

  function resolveEffortArg(query: string): EffortArgResolution {
    const lower = query.trim().toLowerCase()
    if (!lower) return { status: 'not_found' }
    const options = effortOptions.value
    const exact = options.find((option) => (
      option.value.toLowerCase() === lower
      || option.aliases.some((alias) => alias.toLowerCase() === lower)
    ))
    if (exact) {
      if (exact.enabled) return { status: 'matched', option: exact }
      const modelLabel = activeModel.value ? formatChatModelDisplay(activeModel.value) : '当前模型'
      return {
        status: 'unsupported',
        reason: `${modelLabel}：${exact.description}。`,
      }
    }
    const enabled = options.filter((option) => option.enabled)
    const prefix = enabled.filter((option) => (
      option.value.toLowerCase().startsWith(lower)
      || option.aliases.some((alias) => alias.toLowerCase().startsWith(lower))
    ))
    if (prefix.length === 1) return { status: 'matched', option: prefix[0]! }
    if (prefix.length > 1) return { status: 'ambiguous', matches: prefix }

    if (ALL_KNOWN_EFFORT_ALIASES.has(lower)) {
      if (!enabled.length) {
        return {
          status: 'unsupported',
          reason: effortUnavailableReason.value || '当前模型暂不支持思考深度设置。',
        }
      }
      const allowed = enabled.map((item) => item.value).join('、')
      const modelLabel = activeModel.value ? formatChatModelDisplay(activeModel.value) : '当前模型'
      return {
        status: 'unsupported',
        reason: `当前模型「${modelLabel}」不支持「${query.trim()}」，可选：${allowed}。`,
      }
    }
    return { status: 'not_found' }
  }

  async function switchModel(modelId: string): Promise<ChatPreferenceSwitchResult> {
    if (saving.value) return { ok: false, message: '正在保存模型设置，请稍候…' }
    const seq = ++requestSeq
    saving.value = true
    error.value = ''
    try {
      const saved = await saveChatPreferences({ model_id: modelId })
      if (seq === requestSeq) {
        models.value = saved.models
        bindings.value = saved.bindings
        loaded.value = true
      }
      syncWorkflowBindings(saved.bindings)
      const display = catalog.prefix(saved.resolved_model) + formatChatModelDisplay(saved.resolved_model)
      const base = modelId
        ? `已切换对话模型：${display}`
        : `已恢复自动匹配模型：${display}`
      const message = saved.reasoning_reset
        ? `${base}（原思考深度与新模型不兼容，已重置为默认）`
        : base
      return { ok: true, message, reasoningReset: saved.reasoning_reset }
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : '切换对话模型失败，请重试'
      if (seq === requestSeq) error.value = message
      return { ok: false, message }
    } finally {
      saving.value = false
    }
  }

  async function switchEffort(effort: ChatEffortValue): Promise<ChatPreferenceSwitchResult> {
    if (saving.value) return { ok: false, message: '正在保存思考深度，请稍候…' }
    const seq = ++requestSeq
    saving.value = true
    error.value = ''
    try {
      const saved = await saveChatPreferences({ effort })
      if (seq === requestSeq) {
        models.value = saved.models
        bindings.value = saved.bindings
        loaded.value = true
      }
      syncWorkflowBindings(saved.bindings)
      const modelDisplay = catalog.prefix(saved.resolved_model) + formatChatModelDisplay(saved.resolved_model)
      const message = effort === 'default'
        ? `已重置思考深度为默认（模型：${modelDisplay}）`
        : effort === 'off'
          ? `已关闭思考（模型：${modelDisplay}）`
          : effort === 'on'
            ? `已开启思考（模型：${modelDisplay}）`
            : `已切换思考深度：${formatEffortShortLabel(effort)}（${effort}）（模型：${modelDisplay}）`
      return { ok: true, message }
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : '切换思考深度失败，请重试'
      if (seq === requestSeq) error.value = message
      return { ok: false, message }
    } finally {
      saving.value = false
    }
  }

  return {
    models,
    bindings,
    loaded,
    loading,
    saving,
    error,
    chatModels,
    chatBinding,
    explicitModelId,
    activeModel,
    activeModelShortLabel,
    currentEffortValue,
    currentEffortShortLabel,
    effortUnavailableReason,
    effortOptions,
    refresh,
    filterChatModels,
    resolveModelArg,
    filterEffortOptions,
    resolveEffortArg,
    switchModel,
    switchEffort,
  }
})
