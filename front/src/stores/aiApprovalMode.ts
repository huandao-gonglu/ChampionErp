import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { fetchAiApprovalMode, saveAiApprovalMode } from '@/api/aiApprovalMode'
import type { AiToolApprovalMode } from '@/api/aiApprovalMode'

export const useAiApprovalModeStore = defineStore('aiApprovalMode', () => {
  const mode = ref<AiToolApprovalMode | null>(null)
  const refreshing = ref(false)
  const saving = ref(false)
  const error = ref('')
  const busy = computed(() => saving.value || (refreshing.value && mode.value === null))
  let requestSeq = 0

  async function refresh(options?: { silent?: boolean }): Promise<void> {
    if (refreshing.value || saving.value) return
    const silent = Boolean(options?.silent && mode.value !== null)
    const seq = ++requestSeq
    refreshing.value = true
    if (!silent) error.value = ''
    try {
      const next = await fetchAiApprovalMode()
      if (seq === requestSeq) {
        mode.value = next
        error.value = ''
      }
    } catch (cause) {
      if (seq === requestSeq && !silent) {
        error.value = cause instanceof Error ? cause.message : '读取审批模式失败，请重试'
      }
    } finally {
      refreshing.value = false
    }
  }

  async function setMode(value: AiToolApprovalMode): Promise<boolean> {
    if (saving.value) return false
    const seq = ++requestSeq
    saving.value = true
    error.value = ''
    try {
      const saved = await saveAiApprovalMode(value)
      if (seq === requestSeq) mode.value = saved
      return true
    } catch (cause) {
      if (seq === requestSeq) {
        error.value = cause instanceof Error ? cause.message : '审批模式未保存，请重试'
      }
      return false
    } finally {
      saving.value = false
    }
  }

  return { mode, refreshing, saving, busy, error, refresh, setMode }
})
