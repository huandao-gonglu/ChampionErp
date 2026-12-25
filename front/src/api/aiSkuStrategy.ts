import { apiClient } from './client'

export type AiSkuStrategyMode = 'as_is' | 'value_first' | 'profit_first' | 'custom'

export interface AiSkuStrategySelection {
  mode: AiSkuStrategyMode
  template_version: string
  custom_note: string
}

export const DEFAULT_SKU_STRATEGY_TEMPLATE_VERSION = 'v3'

export const DEFAULT_SKU_STRATEGY: AiSkuStrategySelection = {
  mode: 'as_is',
  template_version: DEFAULT_SKU_STRATEGY_TEMPLATE_VERSION,
  custom_note: '',
}

const VALID_MODES = new Set<string>(['as_is', 'value_first', 'profit_first', 'custom'])
const SKU_STRATEGY_TIMEOUT_MS = 15_000

export function normalizeSkuStrategyMode(value: unknown): AiSkuStrategyMode {
  if (typeof value === 'string' && VALID_MODES.has(value)) {
    return value as AiSkuStrategyMode
  }
  return 'as_is'
}

export function normalizeSkuStrategySelection(value: unknown): AiSkuStrategySelection {
  if (!value || typeof value !== 'object') {
    return { ...DEFAULT_SKU_STRATEGY }
  }
  const raw = value as Record<string, unknown>
  const mode = normalizeSkuStrategyMode(raw.mode)
  const version = typeof raw.template_version === 'string' && raw.template_version.trim()
    ? raw.template_version.trim()
    : DEFAULT_SKU_STRATEGY_TEMPLATE_VERSION
  const note = mode === 'custom' && typeof raw.custom_note === 'string'
    ? raw.custom_note.trim().slice(0, 1000)
    : ''
  return {
    mode,
    template_version: version,
    custom_note: note,
  }
}

export async function fetchAiSkuStrategyDefault(): Promise<AiSkuStrategySelection> {
  const { data } = await apiClient.get<{
    mode?: unknown
    custom_note?: unknown
    template_version?: unknown
  }>('/api/business-queries/settings.sku_strategy', { timeout: SKU_STRATEGY_TIMEOUT_MS })
  return normalizeSkuStrategySelection(data)
}

export async function saveAiSkuStrategyDefault(
  selection: Pick<AiSkuStrategySelection, 'mode' | 'custom_note'>,
): Promise<AiSkuStrategySelection> {
  const mode = normalizeSkuStrategyMode(selection.mode)
  const customNote = mode === 'custom' ? (selection.custom_note || '').trim().slice(0, 1000) : ''
  const { data } = await apiClient.post<{
    ok?: boolean
    mode?: unknown
    custom_note?: unknown
    template_version?: unknown
    error?: string
  }>(
    '/api/ai/sku-strategy-default',
    { mode, custom_note: customNote },
    { timeout: SKU_STRATEGY_TIMEOUT_MS },
  )
  if (!data.ok) throw new Error(data.error || '默认经营策略未保存')
  return normalizeSkuStrategySelection(data)
}
