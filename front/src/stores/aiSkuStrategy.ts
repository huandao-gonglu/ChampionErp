import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import {
  DEFAULT_SKU_STRATEGY,
  fetchAiSkuStrategyDefault,
  normalizeSkuStrategySelection,
  saveAiSkuStrategyDefault,
  type AiSkuStrategyMode,
  type AiSkuStrategySelection,
} from '@/api/aiSkuStrategy'
import { businessStorageKey } from '@/utils/accountTransport'

const NEW_CONVERSATION_KEY = '__new__'
const STORAGE_KEY = businessStorageKey('ai-sku-strategy-conversations')

function readStoredMap(): Record<string, AiSkuStrategySelection> {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object') return {}
    const out: Record<string, AiSkuStrategySelection> = {}
    for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
      out[key] = normalizeSkuStrategySelection(value)
    }
    return out
  } catch {
    return {}
  }
}

function writeStoredMap(map: Record<string, AiSkuStrategySelection>): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(map))
  } catch {
    // 忽略本地存储写入失败，不影响内存状态与服务端发送。
  }
}

export const useAiSkuStrategyStore = defineStore('aiSkuStrategy', () => {
  const defaultStrategy = ref<AiSkuStrategySelection>({ ...DEFAULT_SKU_STRATEGY })
  const conversationStrategies = ref<Record<string, AiSkuStrategySelection>>(readStoredMap())
  const refreshing = ref(false)
  const saving = ref(false)
  const error = ref('')
  const loaded = ref(false)
  let requestSeq = 0

  function keyFor(conversationId?: string | null): string {
    const trimmed = String(conversationId || '').trim()
    return trimmed || NEW_CONVERSATION_KEY
  }

  function selectionFor(conversationId?: string | null): AiSkuStrategySelection {
    const key = keyFor(conversationId)
    const entry = conversationStrategies.value[key]
    return entry ? { ...entry } : { ...defaultStrategy.value }
  }

  function setSelection(
    conversationId: string | null | undefined,
    patch: { mode?: AiSkuStrategyMode; custom_note?: string },
  ): void {
    const key = keyFor(conversationId)
    const current = selectionFor(conversationId)
    const nextMode = patch.mode ?? current.mode
    const nextNote = nextMode === 'custom'
      ? (patch.custom_note !== undefined ? patch.custom_note : current.custom_note).slice(0, 1000)
      : ''
    const next: AiSkuStrategySelection = {
      mode: nextMode,
      template_version: defaultStrategy.value.template_version,
      custom_note: nextNote,
    }
    conversationStrategies.value = {
      ...conversationStrategies.value,
      [key]: next,
    }
    writeStoredMap(conversationStrategies.value)
  }

  function hydrateFromHistory(
    conversationId: string | null | undefined,
    strategy: unknown,
  ): void {
    const key = keyFor(conversationId)
    if (key === NEW_CONVERSATION_KEY || conversationStrategies.value[key]) return
    if (!strategy || typeof strategy !== 'object') return
    conversationStrategies.value = {
      ...conversationStrategies.value,
      [key]: normalizeSkuStrategySelection(strategy),
    }
    writeStoredMap(conversationStrategies.value)
  }

  function promoteNewToConversation(conversationId: string): void {
    const key = keyFor(conversationId)
    if (key === NEW_CONVERSATION_KEY) return
    const draft = conversationStrategies.value[NEW_CONVERSATION_KEY]
    if (!draft) return
    const next = { ...conversationStrategies.value, [key]: { ...draft } }
    delete next[NEW_CONVERSATION_KEY]
    conversationStrategies.value = next
    writeStoredMap(next)
  }

  function payloadFor(conversationId?: string | null): AiSkuStrategySelection | undefined {
    const key = keyFor(conversationId)
    const entry = conversationStrategies.value[key]
    return entry ? normalizeSkuStrategySelection(entry) : undefined
  }

  function matchesDefault(conversationId?: string | null): boolean {
    const current = normalizeSkuStrategySelection(selectionFor(conversationId))
    return current.mode === defaultStrategy.value.mode
      && current.custom_note === defaultStrategy.value.custom_note
  }

  async function refresh(options?: { silent?: boolean }): Promise<void> {
    if (refreshing.value || saving.value) return
    const silent = Boolean(options?.silent && loaded.value)
    const seq = ++requestSeq
    refreshing.value = true
    if (!silent) error.value = ''
    try {
      const next = await fetchAiSkuStrategyDefault()
      if (seq === requestSeq) {
        defaultStrategy.value = next
        loaded.value = true
        error.value = ''
      }
    } catch (cause) {
      if (seq === requestSeq && !silent) {
        error.value = cause instanceof Error ? cause.message : '读取默认经营策略失败'
      }
    } finally {
      refreshing.value = false
    }
  }

  async function saveAsDefault(conversationId?: string | null): Promise<boolean> {
    if (saving.value) return false
    const current = normalizeSkuStrategySelection(selectionFor(conversationId))
    const seq = ++requestSeq
    saving.value = true
    error.value = ''
    try {
      const saved = await saveAiSkuStrategyDefault(current)
      if (seq === requestSeq) {
        defaultStrategy.value = saved
        loaded.value = true
      }
      return true
    } catch (cause) {
      if (seq === requestSeq) {
        error.value = cause instanceof Error ? cause.message : '默认经营策略未保存，请重试'
      }
      return false
    } finally {
      saving.value = false
    }
  }

  const busy = computed(() => saving.value || (refreshing.value && !loaded.value))

  return {
    defaultStrategy,
    conversationStrategies,
    refreshing,
    saving,
    loaded,
    busy,
    error,
    selectionFor,
    setSelection,
    hydrateFromHistory,
    promoteNewToConversation,
    payloadFor,
    matchesDefault,
    refresh,
    saveAsDefault,
  }
})
