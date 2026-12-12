<script setup lang="ts">
import { onMounted, ref } from 'vue'
import NewAPIAccount from '@/components/account/NewAPIAccount.vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { useAccountStore } from '@/stores/account'
import { accountDevices, changeAccountPassword, changeDisplayName, logoutOtherDevices, type AccountDevice } from '@/api/accounts'
import { formatDateTime } from '@/utils/format'

const account = useAccountStore()
const devices = ref<AccountDevice[]>([])
const reading = ref(false)
const loadError = ref('')
const dialog = ref<'' | '修改显示名称' | '修改密码' | '退出其他设备'>('')
const name = ref('')
const current = ref('')
const password = ref('')
const confirmation = ref('')
const busy = ref(false)
const error = ref('')
const notice = ref('')

async function loadDevices() {
  reading.value = true
  loadError.value = ''
  try { devices.value = await accountDevices() }
  catch (cause) { loadError.value = cause instanceof Error ? cause.message : '无法读取登录设备。' }
  finally { reading.value = false }
}
onMounted(loadDevices)

function close() {
  dialog.value = ''
  current.value = password.value = confirmation.value = error.value = ''
}
async function submit() {
  if (busy.value) return
  busy.value = true
  error.value = notice.value = ''
  try {
    if (dialog.value === '修改密码') {
      if (password.value !== confirmation.value) { error.value = '两次输入的密码不一致。'; return }
      const result = await changeAccountPassword({ current_password: current.value, password: password.value })
      account.reloadIdentity(result.data.newapi_sync_pending ? '/login?newapi_sync=pending' : '/login')
    } else if (dialog.value === '修改显示名称') {
      account.user = await changeDisplayName(name.value.trim())
      notice.value = '显示名称已更新。'
    } else if (dialog.value === '退出其他设备') {
      const result = await logoutOtherDevices()
      notice.value = '已结束其他设备的 ' + result.count + ' 个登录。' + (result.newapi_sync_pending ? 'New API 退出状态待同步。' : '')
      devices.value = devices.value.filter(d => d.is_current)
      await loadDevices()
    }
    close()
  } catch (cause) { error.value = cause instanceof Error ? cause.message : '操作失败，请重试。' }
  finally { busy.value = false }
}
</script>

<template>
  <div class="space-y-3">
    <p v-if="notice" role="status" class="text-sm text-success-700 dark:text-success-300">{{ notice }}</p>
    <div class="grid items-start gap-4 lg:grid-cols-2">
      <div class="min-w-0 space-y-4">
        <section class="card space-y-4">
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="card-title break-all">{{ account.user?.display_name }}</h2>
            <span class="status-badge" data-tone="info">{{ account.isAdmin ? '管理员' : '普通用户' }}</span>
          </div>
          <dl class="grid grid-cols-[auto_1fr] gap-x-5 gap-y-3 text-sm">
            <dt class="muted">登录邮箱</dt><dd class="break-all">{{ account.user?.email }}</dd>
            <dt class="muted">注册时间</dt><dd>{{ formatDateTime((account.user?.created_at ?? 0) * 1000) }}</dd>
          </dl>
          <div class="control-row flex flex-wrap gap-2">
            <button class="btn btn-outline" @click="name = account.user?.display_name || ''; dialog = '修改显示名称'">修改显示名称</button>
            <button class="btn btn-outline" @click="dialog = '修改密码'">修改密码</button>
          </div>
        </section>
        <NewAPIAccount />
      </div>
      <section class="card min-w-0 space-y-3">
        <div class="control-row flex flex-wrap items-center justify-between gap-2">
          <h2 class="card-title">登录设备</h2>
          <button class="btn btn-ghost" :disabled="reading || busy" @click="loadDevices">刷新</button>
        </div>
        <p v-if="loadError" role="alert" class="text-sm text-danger-600 dark:text-danger-300">{{ loadError }}</p>
        <p v-else-if="reading" class="muted">正在读取登录设备…</p>
        <ul class="divide-y divide-accent-200 dark:divide-dark-700">
          <li v-for="(device, index) in devices" :key="index" class="flex flex-wrap items-center justify-between gap-2 py-3 text-sm">
            <div>
              <p class="font-medium">{{ device.device }}</p>
              <p class="muted mt-1">登录于 {{ formatDateTime(device.created_at * 1000) }}</p>
            </div>
            <span v-if="device.is_current" class="status-badge" data-tone="success">当前登录</span>
          </li>
        </ul>
        <button class="btn btn-outline min-h-10" :disabled="reading || !devices.some(d => !d.is_current)" @click="dialog = '退出其他设备'">退出其他设备</button>
      </section>
    </div>
    <WorkspaceDialog v-if="dialog" :open="true" :title="dialog" width="30rem" :close-disabled="busy" @close="close">
      <form class="control-row space-y-4" :aria-busy="busy" @submit.prevent="submit">
        <label v-if="dialog === '修改显示名称'" class="block text-sm">显示名称
          <input v-model="name" required maxlength="80" class="input mt-2" :disabled="busy" />
        </label>
        <template v-else-if="dialog === '修改密码'">
          <p class="muted">新密码须为 15 至 128 个字符。修改后，所有设备需要重新登录。</p>
          <label class="block text-sm">原密码<input v-model="current" type="password" autocomplete="current-password" required maxlength="128" class="input mt-2" :disabled="busy" /></label>
          <label class="block text-sm">新密码<input v-model="password" type="password" autocomplete="new-password" required minlength="15" maxlength="128" class="input mt-2" :disabled="busy" /></label>
          <label class="block text-sm">确认密码<input v-model="confirmation" type="password" autocomplete="new-password" required minlength="15" maxlength="128" class="input mt-2" :disabled="busy" /></label>
        </template>
        <p v-else class="text-sm">保留当前登录，其他浏览器和桌面客户端需要重新登录。</p>
        <p v-if="error" role="alert" class="text-sm text-danger-600 dark:text-danger-300">{{ error }}</p>
        <div class="flex justify-end gap-2">
          <button type="button" class="btn btn-outline" :disabled="busy" @click="close">取消</button>
          <button type="submit" class="btn btn-primary" :disabled="busy || (dialog === '修改显示名称' && (!name.trim() || name.trim() === account.user?.display_name))">
            {{ busy ? '提交中…' : dialog === '退出其他设备' ? '确认退出' : '保存' }}
          </button>
        </div>
      </form>
    </WorkspaceDialog>
  </div>
</template>
