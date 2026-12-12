import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from '@/App.vue'
import router from '@/router'
import { useAppStore } from '@/stores/app'
import '@/style.css'
import { useAccountStore } from '@/stores/account'
import { SESSION_EXPIRED_EVENT } from '@/utils/accountTransport'

async function bootstrap() {
  const app = createApp(App)
  const pinia = createPinia()

  app.use(pinia)
  useAppStore()
  const account = useAccountStore()
  let leaving = false
  window.addEventListener(SESSION_EXPIRED_EVENT, () => {
    if (leaving || !account.user) return
    leaving = true
    account.signedOut()
  })
  try {
    const channel = new BroadcastChannel('champion-account')
    channel.onmessage = () => { window.location.replace('/') }
  } catch { /* 不支持标签通信时，通过重新聚焦核对账号。 */ }
  window.addEventListener('focus', () => {
    const previous = account.user?.id
    void account.refresh().then(() => {
      if (previous && previous !== account.user?.id) account.signedOut()
    }).catch(() => {})
  })

  app.use(router)

  await router.isReady()
  app.mount('#app')
}

void bootstrap()
