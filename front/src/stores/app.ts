import { computed, onScopeDispose, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import type { UnknownRecord } from '@/types/workflow'

export type ToastKind = 'success' | 'info' | 'warning' | 'error'

export interface ToastMessage {
  id: number
  kind: ToastKind
  message: string
}

export type ThemePreference = 'system' | 'light' | 'dark'

export const useAppStore = defineStore('app', () => {
  const sidebarCollapsed = ref(localStorage.getItem('sidebarCollapsed') === '1')
  const mobileSidebarOpen = ref(false)
  const globalLoading = ref(false)
  const saved = localStorage.getItem('theme')
  const preference = ref<ThemePreference>(saved === 'light' || saved === 'dark' ? saved : 'system')
  const systemTheme = window.matchMedia?.('(prefers-color-scheme: dark)')
  const systemDark = ref(!!systemTheme?.matches)
  const darkMode = computed(() => preference.value === 'system' ? systemDark.value : preference.value === 'dark')
  const publicConfig = ref<UnknownRecord>({})
  const toasts = ref<ToastMessage[]>([])
  let toastId = 0

  function syncSystemTheme() {
    systemDark.value = !!systemTheme?.matches
  }

  function setTheme(value: ThemePreference) {
    preference.value = value
    localStorage.setItem('theme', value)
  }

  function toggleTheme() {
    setTheme(darkMode.value ? 'light' : 'dark')
  }

  systemTheme?.addEventListener?.('change', syncSystemTheme)
  onScopeDispose(() => systemTheme?.removeEventListener?.('change', syncSystemTheme))
  watch(darkMode, dark => document.documentElement.classList.toggle('dark', dark), {
    immediate: true,
    flush: 'sync',
  })

  function setSidebarCollapsed(value: boolean) {
    sidebarCollapsed.value = value
    localStorage.setItem('sidebarCollapsed', value ? '1' : '0')
  }

  function pushToast(message: string, kind: ToastKind = 'info') {
    const toast = { id: ++toastId, kind, message }
    toasts.value.push(toast)
    window.setTimeout(() => dismissToast(toast.id), 4000)
  }

  function dismissToast(id: number) {
    toasts.value = toasts.value.filter((toast) => toast.id !== id)
  }

  return {
    sidebarCollapsed,
    mobileSidebarOpen,
    globalLoading,
    darkMode,
    publicConfig,
    toasts,
    preference,
    setTheme,
    toggleTheme,
    setSidebarCollapsed,
    pushToast,
    dismissToast,
  }
})
