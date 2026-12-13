import { apiClient } from './client'
import { refreshOperationAvailability } from './operationAvailability'

export type ChatEffortValue =
  | 'default'
  | 'off'
  | 'on'
  | 'minimal'
  | 'low'
  | 'medium'
  | 'high'
  | 'xhigh'
  | 'max'

export interface ChatModelReasoningCapabilities {
  status: string
  modes: string[]
  efforts: string[]
  supports_budget_tokens: boolean
  thinking_always_enabled?: boolean
  note?: string
}

export interface ChatModelOption {
  id: string
  name: string
  enabled: boolean
  provider: string
  provider_id?: string
  model: string
  connection_type: string
  capabilities: string[]
  api_style?: string
  thinking_enabled?: boolean
  canvas_managed?: boolean
  system_managed?: boolean
  displayPrefix?: string
  generation_capabilities?: {
    status?: string
    provider_id?: string
    api_style?: string
    reasoning?: ChatModelReasoningCapabilities
  }
}

export interface ChatUseCaseBinding {
  model_id?: string
  timeout_override_seconds?: number
  generation?: {
    temperature?: number
    max_output_tokens?: number
    reasoning?: {
      mode?: string
      effort?: string
      budget_tokens?: number
    }
  }
}

export interface ChatModelSettingsResponse {
  models: ChatModelOption[]
  bindings: Record<string, ChatUseCaseBinding>
}

export interface SaveChatPreferencesResponse extends ChatModelSettingsResponse {
  chat_binding: ChatUseCaseBinding
  resolved_model: ChatModelOption
  reasoning_reset: boolean
}

const CHAT_PREFERENCES_TIMEOUT_MS = 15_000

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {}
}

function normalizeStringArray(value: unknown): string[] {
  return Array.isArray(value)
    ? value.map((item) => String(item ?? '').trim()).filter(Boolean)
    : []
}

function normalizeModelOption(raw: unknown): ChatModelOption | null {
  const row = asRecord(raw)
  const id = String(row.id ?? '').trim()
  if (!id) return null
  const rawCaps = asRecord(row.generation_capabilities)
  const rawReasoning = asRecord(rawCaps.reasoning)
  const hasCaps = Object.keys(rawCaps).length > 0
  return {
    id,
    name: String(row.name ?? id).trim() || id,
    enabled: row.enabled !== false,
    provider: String(row.provider ?? '').trim(),
    ...(row.provider_id ? { provider_id: String(row.provider_id).trim() } : {}),
    model: String(row.model ?? '').trim(),
    connection_type: String(row.connection_type ?? 'api').trim().toLowerCase() || 'api',
    capabilities: normalizeStringArray(row.capabilities),
    ...(row.api_style ? { api_style: String(row.api_style).trim() } : {}),
    ...(typeof row.thinking_enabled === 'boolean' ? { thinking_enabled: row.thinking_enabled } : {}),
    ...(row.canvas_managed === true ? { canvas_managed: true } : {}),
    ...(row.system_managed === true ? { system_managed: true } : {}),
    ...(hasCaps
      ? {
          generation_capabilities: {
            ...(rawCaps.status ? { status: String(rawCaps.status) } : {}),
            ...(rawCaps.provider_id ? { provider_id: String(rawCaps.provider_id) } : {}),
            ...(rawCaps.api_style ? { api_style: String(rawCaps.api_style) } : {}),
            ...(Object.keys(rawReasoning).length > 0
              ? {
                  reasoning: {
                    status: String(rawReasoning.status ?? 'unknown'),
                    modes: normalizeStringArray(rawReasoning.modes),
                    efforts: normalizeStringArray(rawReasoning.efforts),
                    supports_budget_tokens: rawReasoning.supports_budget_tokens === true,
                    ...(typeof rawReasoning.thinking_always_enabled === 'boolean'
                      ? { thinking_always_enabled: rawReasoning.thinking_always_enabled }
                      : {}),
                    ...(rawReasoning.note ? { note: String(rawReasoning.note) } : {}),
                  },
                }
              : {}),
          },
        }
      : {}),
  }
}

function normalizeModels(value: unknown): ChatModelOption[] {
  if (!Array.isArray(value)) return []
  return value
    .map(normalizeModelOption)
    .filter((item): item is ChatModelOption => item !== null)
}

function normalizeBindings(value: unknown): Record<string, ChatUseCaseBinding> {
  const record = asRecord(value)
  const result: Record<string, ChatUseCaseBinding> = {}
  for (const [key, item] of Object.entries(record)) {
    const binding = asRecord(item)
    if (Object.keys(binding).length > 0) {
      result[key] = binding as ChatUseCaseBinding
    }
  }
  return result
}

export async function fetchChatModelSettings(): Promise<ChatModelSettingsResponse> {
  const { data } = await apiClient.get<{ models?: unknown; bindings?: unknown }>(
    '/api/business-queries/settings.models',
    { timeout: CHAT_PREFERENCES_TIMEOUT_MS },
  )
  return {
    models: normalizeModels(data?.models),
    bindings: normalizeBindings(data?.bindings),
  }
}

export async function saveChatPreferences(
  payload: { model_id?: string; effort?: string },
): Promise<SaveChatPreferencesResponse> {
  const { data } = await apiClient.post<{
    ok?: boolean
    error?: string
    chat_binding?: unknown
    resolved_model?: unknown
    reasoning_reset?: unknown
    models?: unknown
    bindings?: unknown
  }>(
    '/api/ai/chat-preferences',
    payload,
    { timeout: CHAT_PREFERENCES_TIMEOUT_MS },
  )
  if (!data?.ok) {
    throw new Error(data?.error || '对话模型配置未保存，请重试')
  }
  const resolved = normalizeModelOption(data.resolved_model)
  if (!resolved) {
    throw new Error('服务端未返回有效的对话模型信息，请刷新重试')
  }
  try {
    await refreshOperationAvailability()
  } catch {
    // 可用性刷新失败不回滚已保存的模型偏好。
  }
  return {
    chat_binding: asRecord(data.chat_binding) as ChatUseCaseBinding,
    resolved_model: resolved,
    reasoning_reset: data.reasoning_reset === true,
    models: normalizeModels(data.models),
    bindings: normalizeBindings(data.bindings),
  }
}
