import { ref } from 'vue'
import { defineStore } from 'pinia'
import { useAppStore } from '@/stores/app'

export const useWorkflowActivityStore = defineStore('workflow-activity', () => {
  const logs = ref<string[]>(['等待读取后端状态。'])
  const loading = ref(false)
  const error = ref('')
  const errorScope = ref('')

  function addLog(message: string) {
    logs.value.unshift(`${new Date().toLocaleTimeString()} ${message}`)
  }

  function setError(message: string, scope = '') {
    error.value = message
    errorScope.value = message ? scope : ''
    if (message) {
      addLog(`错误：${message}`)
      useAppStore().pushToast(message, 'error')
    }
  }

  function clearError(scope?: string) {
    if (!scope || errorScope.value === scope) {
      error.value = ''
      errorScope.value = ''
    }
  }

  return {
    logs,
    loading,
    error,
    errorScope,
    addLog,
    setError,
    clearError,
  }
})
