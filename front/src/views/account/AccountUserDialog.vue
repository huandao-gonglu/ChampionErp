<script setup lang="ts">
import { ref } from 'vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { createAccountUser, renameAccountUser, resetAccountUserPassword, setAccountUserStatus, signOutAccountUser, type AccountUser } from '@/api/accounts'

export type UserAction = { kind: '创建用户' } | {
  kind: '修改显示名称' | '重置密码' | '禁用用户' | '启用用户' | '强制下线'
  user: AccountUser
}
const props = defineProps<{ action: UserAction }>()
const emit = defineEmits<{ close: []; saved: [notice: string, pending: boolean] }>()
const user = props.action.kind === '创建用户' ? null : props.action.user
const name = ref(user?.display_name ?? '')
const email = ref('')
const password = ref('')
const busy = ref(false)
const error = ref('')
async function submit() {
  if (busy.value) return
  error.value = ''
  busy.value = true
  try {
    let pending = false
    let message = ''
    const action = props.action
    switch (action.kind) {
      case '创建用户':
        await createAccountUser({ display_name: name.value.trim(), email: email.value.trim(), password: password.value })
        message = '已创建普通用户 ' + name.value.trim() + '。'
        break
      case '修改显示名称':
        await renameAccountUser(action.user.id, name.value.trim())
        message = '显示名称已更新。'
        break
      case '重置密码':
        pending = (await resetAccountUserPassword(action.user.id, password.value)).data.newapi_sync_pending
        message = '密码已重置，该用户需要重新登录。'
        break
      case '禁用用户':
      case '启用用户':
        pending = (await setAccountUserStatus(action.user.id, action.kind === '禁用用户' ? 'disabled' : 'enabled')).data.newapi_sync_pending
        message = action.kind === '禁用用户' ? '已禁用该用户。' : '已启用该用户。'
        break
      case '强制下线': {
        const result = await signOutAccountUser(action.user.id)
        pending = result.newapi_sync_pending
        message = '已结束该用户的 ' + result.count + ' 个登录。'
        break
      }
    }
    emit('saved', message, pending)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '操作失败，请重试。'
  } finally { busy.value = false }
}
</script>

<template>
  <WorkspaceDialog :open="true" :title="action.kind" width="30rem" :z-index="60" :close-disabled="busy" @close="emit('close')">
    <form class="control-row space-y-4 text-sm" :aria-busy="busy" @submit.prevent="submit">
      <p v-if="user" class="break-all font-semibold">{{ user.display_name }}（{{ user.email }}）</p>
      <label v-if="action.kind === '创建用户' || action.kind === '修改显示名称'" class="block">显示名称
        <input v-model="name" class="input mt-2" required maxlength="80" autocomplete="off" :disabled="busy" />
      </label>
      <label v-if="action.kind === '创建用户'" class="block">登录邮箱
        <input v-model="email" class="input mt-2" type="email" required maxlength="254" autocomplete="off" :disabled="busy" />
      </label>
      <template v-if="action.kind === '创建用户' || action.kind === '重置密码'">
        <label class="block">{{ user ? '新密码' : '初始密码' }}
          <input v-model="password" type="password" class="input mt-2" required minlength="15" maxlength="128" autocomplete="new-password" :disabled="busy" />
        </label>
        <p class="muted">密码须为 15 至 128 个字符。{{ user ? '重置后，该用户的所有设备需要重新登录。' : '新用户将以普通用户身份登录。' }}</p>
      </template>
      <p v-else-if="action.kind === '禁用用户'">禁用后，该用户将退出所有设备且无法再次登录。业务数据会保留。</p>
      <p v-else-if="action.kind === '启用用户'">启用后，该用户可以重新登录。</p>
      <p v-else-if="action.kind === '强制下线'">该用户将退出所有设备，之后仍可使用原密码登录。</p>
      <p v-if="error" role="alert" class="text-danger-600 dark:text-danger-300">{{ error }}</p>
      <div class="flex justify-end gap-2">
        <button type="button" class="btn btn-outline" :disabled="busy" @click="emit('close')">取消</button>
        <button
          type="submit" class="btn" :class="['禁用用户', '强制下线'].includes(action.kind) ? 'btn-danger' : 'btn-primary'"
          :disabled="busy || (action.kind === '修改显示名称' && (!name.trim() || name.trim() === user?.display_name))"
        >
          {{ busy ? '提交中…' : action.kind === '修改显示名称' ? '保存' : '确认' + action.kind }}
        </button>
      </div>
    </form>
  </WorkspaceDialog>
</template>
