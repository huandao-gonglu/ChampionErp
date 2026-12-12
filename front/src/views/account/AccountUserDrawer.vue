<script setup lang="ts">
import { ref, watch } from 'vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { fetchOneBoundQuota, type OneBoundQuotaView } from '@/api/alibabaAuthorization'
import type { AccountUser } from '@/api/accounts'
import type { UserAction } from './AccountUserDialog.vue'
import { formatDateTime } from '@/utils/format'

const props = defineProps<{ user: AccountUser }>()
const emit = defineEmits<{ close: []; action: [value: UserAction]; quota: [] }>()
const kinds = { grant: '基础额度', adjust: '人工调整', earn: '下单奖励', spend: '调用支出' }
const categories = { collect: '采集', trade: '交易', auth: '授权', '': '' }
const entries = ref<OneBoundQuotaView['entries']>([])
const offset = ref(0)
const size = 10
const error = ref('')
const reading = ref(false)
let generation = 0
async function read(offsetNext: number) {
  const member = props.user.onebound_quota?.member_id
  const current = ++generation
  if (!member) return
  reading.value = true
  error.value = ''
  try {
    const data = await fetchOneBoundQuota({ entry_member_id: member, entry_offset: offsetNext, entry_limit: size + 1 })
    if (generation !== current) return
    entries.value = data.entries
    offset.value = offsetNext
  } catch (cause) {
    if (generation === current) error.value = cause instanceof Error ? cause.message : '读取额度流水失败。'
  } finally { if (generation === current) reading.value = false }
}
watch(() => props.user.onebound_quota?.member_id, () => { entries.value = []; void read(0) }, { immediate: true })
</script>

<template>
  <WorkspaceDialog :open="true" title="用户详情" width="540px" variant="drawer" :modal="false" @close="emit('close')">
    <div class="space-y-5 text-sm">
      <section class="space-y-2">
        <div class="flex flex-wrap items-center gap-2">
          <h3 class="card-title break-all">{{ user.display_name }}</h3>
          <span class="status-badge" :data-tone="user.status === 'enabled' ? 'success' : 'warning'">{{ user.status === 'enabled' ? '已启用' : '已禁用' }}</span>
        </div>
        <p class="break-all">{{ user.email }} · {{ user.role === 'admin' ? '管理员' : '普通用户' }}</p>
        <p class="muted">注册时间 {{ formatDateTime(user.created_at * 1000) }}</p>
        <p class="muted">最近登录 {{ user.last_login_at ? formatDateTime(user.last_login_at * 1000) : '暂无记录' }}</p>
        <div v-if="user.role === 'user'" class="control-row flex flex-wrap gap-2 pt-2">
          <button class="btn btn-outline" @click="emit('action', { kind: '修改显示名称', user })">修改显示名称</button>
          <button class="btn btn-outline" @click="emit('action', { kind: '重置密码', user })">重置密码</button>
          <button v-if="user.status === 'enabled'" class="btn btn-outline" @click="emit('action', { kind: '强制下线', user })">强制下线</button>
          <button class="btn" :class="user.status === 'enabled' ? 'btn-danger' : 'btn-primary'" @click="emit('action', { kind: user.status === 'enabled' ? '禁用用户' : '启用用户', user })">{{ user.status === 'enabled' ? '禁用用户' : '启用用户' }}</button>
        </div>
      </section>
      <section class="space-y-2 border-t border-accent-200 pt-4 dark:border-dark-700">
        <h3 class="card-title">万邦额度</h3>
        <template v-if="user.onebound_quota?.authorized">
          <p class="break-all">1688 买家 {{ user.onebound_quota.account_name }}（{{ user.onebound_quota.member_id }}）</p>
          <p class="muted">共 {{ user.onebound_quota.shared_user_count }} 个 ERP 账号使用该买家的额度。</p>
          <div class="control-row flex items-center justify-between">
            <strong class="text-lg tabular-nums">{{ user.onebound_quota.balance }} 次</strong>
            <button class="btn btn-outline" @click="emit('quota')">调整额度</button>
          </div>
          <h4 class="pt-2 font-semibold">买家额度流水</h4>
          <p v-if="error" role="alert" class="text-danger-600 dark:text-danger-300">{{ error }} <button class="underline" @click="read(offset)">重试</button></p>
          <p v-if="reading" role="status" class="muted">正在读取流水…</p>
          <p v-else-if="!error && !entries.length" class="muted">暂无流水。</p>
          <ul class="divide-y divide-accent-200 dark:divide-dark-700">
            <li v-for="entry in entries.slice(0, size)" :key="entry.id" class="py-2">
              <div class="flex justify-between gap-3">
                <span>{{ categories[entry.category] }}{{ kinds[entry.kind] }}</span>
                <strong class="tabular-nums">{{ entry.amount > 0 ? '+' : '' }}{{ entry.amount }}</strong>
              </div>
              <p class="muted break-words">{{ formatDateTime(entry.created * 1000) }} {{ entry.note }}</p>
            </li>
          </ul>
          <div v-if="offset || entries.length > size" class="ws-table-actions">
            <button class="ws-row-btn" :disabled="!offset || reading" @click="read(offset - size)">上一页</button>
            <span>{{ offset / size + 1 }}</span>
            <button class="ws-row-btn" :disabled="entries.length <= size || reading" @click="read(offset + size)">下一页</button>
          </div>
        </template>
        <p v-else class="muted">{{ user.onebound_quota?.configured ? '尚未授权 1688 买家。' : '尚未配置万邦服务。' }}</p>
      </section>
    </div>
  </WorkspaceDialog>
</template>
