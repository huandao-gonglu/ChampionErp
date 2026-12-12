import { useListSessionsStore } from './listSessions'
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { fetchAccountSession, loginAccount, logoutAccount, type AccountUser } from '@/api/accounts'
import { clearCategoryAttrsCache } from '@/api/workflow/publishing'
import { accountDestination, clearBusinessStorage, setCsrfToken, setAccountIdentity } from '@/utils/accountTransport'

export const useAccountStore = defineStore('account', () => {
  const user = ref<AccountUser | null>(null)
  const ready = ref(false)
  const initialized = ref(true)
  const error = ref('')
  const isAdmin = computed(() => user.value?.role === 'admin')
  let loading: Promise<void> | null = null

  function refresh() {
    if (loading) return loading
    loading = (async () => {
      try {
        const data = await fetchAccountSession()
        user.value = data.user
        setAccountIdentity(data.user?.id || '')
        setCsrfToken(data.csrf_token)
        initialized.value = data.initialized !== false
        error.value = ''
        ready.value = true
      } catch (cause) {
        error.value = cause instanceof Error ? cause.message : String(cause)
        throw cause
      } finally { loading = null }
    })()
    return loading
  }

  function reloadIdentity(destination: string) {
    clearCategoryAttrsCache()
    useListSessionsStore().clear()
    clearBusinessStorage()
    try {
      const channel = new BroadcastChannel('champion-account')
      channel.postMessage('changed')
      channel.close()
    } catch { /* 当前标签仍会完整清理。 */ }
    window.location.replace(destination)
  }

  async function login(email: string, password: string, destination: unknown, preferences?: { remember: boolean; auto: boolean }) {
    if (!ready.value) {
      try { await refresh() } catch { /* 仍继续提交登录，由登录接口返回明确错误。 */ }
    }
    const data = await loginAccount({ email, password })
    if (preferences) await window.championDesktop?.rememberLogin?.({ email, password, ...preferences })
    user.value = data.user
    setCsrfToken(data.csrf_token)
    reloadIdentity(accountDestination(destination))
  }

  function signedOut() {
    user.value = null
    setAccountIdentity('')
    setCsrfToken('')
    clearCategoryAttrsCache()
    useListSessionsStore().clear()
    clearBusinessStorage()
    // 清除 KeepAlive、Pinia、进行中的订阅和页面缓存，不向领域任务发送取消。
    window.location.replace('/login')
  }

  async function logout() {
    await logoutAccount()
    reloadIdentity('/login')
  }

  return { user, ready, initialized, error, isAdmin, refresh, login, logout, signedOut, reloadIdentity }
})
