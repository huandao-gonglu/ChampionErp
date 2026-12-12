<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '@/components/layout/PageHeader.vue'
import { useAccountStore } from '@/stores/account'
import { focusTab, tabState } from '@/utils/tabNavigation'
import PersonalAccountView from './PersonalAccountView.vue'
import AccountUsersView from './AccountUsersView.vue'
import AdminEventsView from './AdminEventsView.vue'

const route = useRoute()
const router = useRouter()
const account = useAccountStore()
const tabs = [
  { key: 'profile', title: '我的账号' },
  { key: 'users', title: '用户管理' },
  { key: 'events', title: '操作记录' },
]
const section = computed(() => {
  const key = route.query.account_section
  return account.isAdmin && (key === 'users' || key === 'events') ? key : 'profile'
})
const loggingOut = ref(false)
const error = ref('')
function select(key: string) {
  if (key === section.value) return
  void router.push({ name: 'WorkflowHome', query: { tab: 'account', ...(key === 'profile' ? {} : { account_section: key }) } })
}
async function logout() {
  loggingOut.value = true
  error.value = ''
  try { await account.logout() }
  catch (cause) { error.value = cause instanceof Error ? cause.message : '退出失败，请重试。' }
  finally { loggingOut.value = false }
}
</script>

<template>
  <section class="flex min-h-0 flex-1 flex-col gap-3">
    <PageHeader title="账号中心" class="shrink-0" :sticky="section === 'profile'">
      <template #actions>
        <span class="muted max-w-56 truncate">{{ account.user?.display_name }}</span>
        <button class="btn btn-outline" :disabled="loggingOut" @click="logout">退出登录</button>
      </template>
    </PageHeader>
    <p v-if="error" role="alert" class="text-sm text-danger-600 dark:text-danger-300">{{ error }}</p>
    <nav v-if="account.isAdmin" class="list-tabs !mb-0 shrink-0 border-b border-accent-200 dark:border-dark-700" role="tablist" aria-label="账号中心" @keydown="focusTab">
      <button
        v-for="item in tabs" :id="'account-tab-' + item.key" :key="item.key"
        type="button" role="tab" aria-controls="account-panel"
        v-bind="tabState(item.key === section)" @click="select(item.key)"
      >
        {{ item.title }}
      </button>
    </nav>
    <div
      id="account-panel" class="flex min-h-0 flex-1 flex-col" :role="account.isAdmin ? 'tabpanel' : undefined"
      :aria-labelledby="account.isAdmin ? 'account-tab-' + section : undefined"
    >
      <AccountUsersView v-if="section === 'users'" />
      <AdminEventsView v-else-if="section === 'events'" />
      <PersonalAccountView v-else />
    </div>
  </section>
</template>
