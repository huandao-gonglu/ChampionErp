<script setup lang="ts">
import { ref } from 'vue'
import PageHeader from '@/components/layout/PageHeader.vue'
import NewAPIAccount from '@/components/account/NewAPIAccount.vue'
import { useAccountStore } from '@/stores/account'
import { changeAccountPassword } from '@/api/accounts'

const account = useAccountStore()
const current = ref('')
const password = ref('')
const confirmation = ref('')
const busy = ref(false)
const error = ref('')
async function changePassword() {
  if (password.value !== confirmation.value) { error.value = '两次输入的密码不一致。'; return }
  await perform(async () => {
    const result = await changeAccountPassword({ current_password: current.value, password: password.value })
    account.reloadIdentity(result?.data?.newapi_sync_pending ? '/login?newapi_sync=pending' : '/login')
  })
}
async function perform(action: () => Promise<unknown>) {
  if (busy.value) return
  busy.value = true; error.value = ''
  try { await action() } catch (cause) { error.value = cause instanceof Error ? cause.message : '操作失败，请重试。' }
  finally { busy.value = false }
}
</script>

<template>
  <section class="space-y-3">
    <PageHeader sticky title="个人账号">
      <template #actions>
        <button class="btn btn-outline" :disabled="busy" @click="perform(account.logout)">退出登录</button>
      </template>
    </PageHeader>
    <p v-if="error" role="alert" class="text-sm text-danger-600 dark:text-danger-300">{{ error }}</p>
    <div class="grid items-start gap-4 lg:grid-cols-2">
      <div class="min-w-0 space-y-4">
        <section class="card space-y-2">
          <h2 class="card-title break-words">{{ account.user?.display_name }}</h2>
          <p class="break-all text-sm">{{ account.user?.email }}</p>
          <p class="muted">{{ account.isAdmin ? '管理员' : '普通用户' }}</p>
        </section>
        <NewAPIAccount />
      </div>
      <form :aria-busy="busy" class="card min-w-0 space-y-4" @submit.prevent="changePassword">
        <h2 class="card-title">修改密码</h2>
        <p class="muted">使用 15 至 128 个字符，可直接粘贴密码管理器生成的密码。密码变更后，所有设备需要重新登录。</p>
        <label class="block text-sm font-semibold">原密码<input v-model="current" type="password" autocomplete="current-password" required maxlength="128" class="input mt-2 h-10 w-full !py-0" :disabled="busy" /></label>
        <label class="block text-sm font-semibold">新密码<input v-model="password" type="password" autocomplete="new-password" required minlength="15" maxlength="128" class="input mt-2 h-10 w-full !py-0" :disabled="busy" /></label>
        <label class="block text-sm font-semibold">确认密码<input v-model="confirmation" type="password" autocomplete="new-password" required minlength="15" maxlength="128" class="input mt-2 h-10 w-full !py-0" :disabled="busy" /></label>
        <button type="submit" class="btn btn-primary" :disabled="busy">{{ (busy ? '正在提交…' : '修改密码') }}</button>
      </form>
    </div>
  </section>
</template>
