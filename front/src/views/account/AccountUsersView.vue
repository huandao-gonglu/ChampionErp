<script setup lang="ts">
import { PhArrowsClockwise } from '@phosphor-icons/vue'
import { useListSessionsStore } from '@/stores/listSessions'
import { useListSearch } from '@/composables/useListSearch'
import { computed, nextTick, onBeforeUnmount, toRefs, onMounted, ref, useId } from 'vue'
import AccountUserDialog, { type UserAction } from './AccountUserDialog.vue'
import AccountUserDrawer from './AccountUserDrawer.vue'
import { formatDateTime } from '@/utils/format'
import WorkspacePage from '@/components/layout/WorkspacePage.vue'
import WorkspaceTable from '@/components/shared/WorkspaceTable.vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import {
  listAccountUsers,
  setAccountUserOneBoundQuota,
  type AccountUser,
} from '@/api/accounts'

const users = ref<AccountUser[]>([])
const total = ref(0)
const statuses = [
  { key: '', label: '全部' }, { key: 'enabled', label: '已启用' }, { key: 'disabled', label: '已禁用' },
] as const
const counts = ref({ '': 0, enabled: 0, disabled: 0 })
const session = useListSessionsStore().get('account:users', () => ({
  page: 1, query: '', applied: '', top: 0, status: '' as '' | AccountUser['status'],
}))
const { page, query, applied, status } = toRefs(session)
const limit = ref(30)
const action = ref<UserAction>()
const selectedId = ref('')
const selectedUser = computed(() => users.value.find(user => user.id === selectedId.value))
const table = ref<InstanceType<typeof WorkspaceTable>>()
const reading = ref(false)
let generation = 0
const search = useListSearch(query, value => {
  applied.value = value
  go(1)
})
function go(next: number) {
  page.value = next
  session.top = 0
  void load()
}
onBeforeUnmount(() => { generation++ })
const busy = ref(false)
const error = ref('')
const notice = ref('')
const syncPending = ref(false)
const quotaUser = ref<AccountUser | null>(null)
const quotaTarget = ref<string | number>('')
const quotaNote = ref('')
const quotaError = ref('')
const quotaFormId = useId()
const quotaPreview = computed(() => {
  const current = quotaUser.value?.onebound_quota?.balance
  if (current === null || current === undefined) return null
  const raw = String(quotaTarget.value ?? '').trim()
  if (!/^\d+$/.test(raw)) return null
  const target = Number(raw)
  if (!Number.isSafeInteger(target) || target < 0 || target > 10_000_000) return null
  return { target, delta: target - current }
})

async function load(): Promise<void> {
  const current = ++generation
  reading.value = true
  error.value = ''
  try {
    const data = await listAccountUsers({ page: page.value, q: applied.value, ...(status.value ? { status: status.value } : {}) })
    if (current !== generation) return
    const last = Math.max(1, Math.ceil(data.total / data.limit))
    if (page.value > last) { go(last); return }
    users.value = data.items
    total.value = data.total
    limit.value = data.limit
    counts.value = { ...data.counts, '': data.counts.enabled + data.counts.disabled }
    await nextTick()
    if (current === generation) table.value?.restoreScroll()
  } catch (cause) {
    if (current === generation) error.value = cause instanceof Error ? cause.message : '读取用户列表失败'
  } finally {
    if (current === generation) reading.value = false
  }
}
function saved(message: string, pending: boolean) {
  const creating = action.value?.kind === '创建用户'
  action.value = undefined
  selectedId.value = ''
  notice.value = message
  syncPending.value = pending
  if (creating) go(1)
  else void load()
}
function resetFilters() {
  status.value = ''
  if (query.value) query.value = ''
  else go(1)
}
function openQuotaDialog(user: AccountUser) {
  const quota = user.onebound_quota
  if (!quota?.authorized || quota.balance === null) return
  quotaUser.value = user
  quotaTarget.value = String(Math.max(0, quota.balance))
  quotaNote.value = ''
  quotaError.value = ''
}
function closeQuotaDialog() {
  if (busy.value) return
  quotaUser.value = null
  quotaTarget.value = ''
  quotaNote.value = ''
  quotaError.value = ''
}
async function submitQuota() {
  const user = quotaUser.value
  const quota = user?.onebound_quota
  if (!user || !quota?.authorized || quota.balance === null || busy.value) return
  const preview = quotaPreview.value
  if (!preview) {
    quotaError.value = '请输入 0 至 10000000 之间的整数目标余额。'
    return
  }
  busy.value = true
  quotaError.value = ''
  error.value = ''
  notice.value = ''
  try {
    const result = await setAccountUserOneBoundQuota({
      user_id: user.id,
      target_balance: preview.target,
      expected_balance: quota.balance,
      expected_member_id: quota.member_id,
      note: quotaNote.value.trim(),
    })
    selectedId.value = ''
    quotaUser.value = null
    quotaTarget.value = ''
    quotaNote.value = ''
    await load()
    const buyerName = result.account_name || result.member_id
    if (!result.changed) {
      notice.value = `买家 ${buyerName} 的万邦余额已为 ${result.balance} 次，无需调整。`
    } else {
      const sign = result.delta > 0 ? `+${result.delta}` : String(result.delta)
      notice.value = `已将买家 ${buyerName} 的万邦余额调整为 ${result.balance} 次（${sign}）。`
    }
  } catch (cause) {
    quotaError.value = cause instanceof Error ? cause.message : '调整万邦额度失败，请重试。'
    if ((cause as { status?: number })?.status === 409) {
      await load()
      const latest = users.value.find(row => row.id === user.id)
      if (latest?.onebound_quota?.authorized && latest.onebound_quota.member_id === quota.member_id && latest.onebound_quota.balance !== null) {
        quotaUser.value = latest
      } else if (!error.value) {
        quotaUser.value = null
        error.value = '用户的买家授权已变更，请核对最新绑定后重新调整额度。'
      }
    }
  } finally {
    busy.value = false
  }
}
onMounted(() => {
  void load()
})
</script>

<template>
  <WorkspacePage>
    <template #header>
      <div class="list-tools">
        <nav class="list-tabs" aria-label="用户状态">
          <button v-for="item in statuses" :key="item.key" :aria-pressed="status === item.key" @click="status = item.key; go(1)">
            {{ item.label }} <span class="tab-badge">{{ counts[item.key] }}</span>
          </button>
        </nav>
        <div class="control-row flex min-w-0 flex-wrap items-center gap-2">
          <form class="flex min-w-0 flex-1 basis-64 items-center gap-2" @submit.prevent="search.submit()">
            <input v-model="query" type="search" aria-label="按邮箱或名称查询" placeholder="按邮箱或名称查询" class="input flex-1" maxlength="200" v-on="search.events" />
            <button class="btn btn-ghost shrink-0" type="button" @click="resetFilters">重置</button>
            <button type="button" class="btn btn-outline toolbar-icon" aria-label="刷新列表" title="刷新列表" :disabled="busy || reading" @click="load"><PhArrowsClockwise :size="17" :class="{ 'animate-spin': reading }" /></button>
          </form>
          <button class="btn btn-primary" :disabled="busy" @click="action = { kind: '创建用户' }">创建用户</button>
        </div>
      </div>
    </template>
    <template #feedback>
      <p v-if="error" role="alert" class="text-sm text-danger-600 dark:text-danger-300">{{ error }}</p>
      <p v-if="syncPending" role="status" class="text-sm text-warning-700 dark:text-warning-300">ERP 操作已完成；New API 会话或账号状态同步待重试。同步完成前，请勿假定 New API 已退出或停用。</p>
      <p v-if="notice" role="status" class="text-sm text-success-700 dark:text-success-300">{{ notice }}</p>
    </template>
    <template #default>
      <WorkspaceTable
        ref="table" :position="session" sticky-header min-width="920px"
        caption="用户列表"
        :fixed="false"
        :loading="reading"
        :empty="!users.length"
        :empty-colspan="7"
        :empty-text="reading ? '正在加载…' : error ? '读取失败，请刷新列表。' : applied || status ? '没有匹配的用户。' : '暂无用户。'"
      >
        <template #head>
          <tr>
            <th scope="col">用户信息</th>
            <th scope="col">角色</th>
            <th scope="col">状态</th>
            <th scope="col">万邦额度</th>
            <th scope="col">注册时间</th>
            <th scope="col">最近登录</th>
            <th scope="col" class="text-right">操作</th>
          </tr>
        </template>
        <tr v-for="user in users" :key="user.id" :data-row-key="user.id" data-clickable="true" :data-active="selectedId === user.id" @click="selectedId = user.id">
          <td class="max-w-xs break-all">
            <button class="text-left font-semibold hover:underline" @click.stop="selectedId = user.id">{{ user.display_name }}</button>
            <div class="text-accent-500 dark:text-accent-300">{{ user.email }}</div>
          </td>
          <td class="whitespace-nowrap">{{ user.role === 'admin' ? '管理员' : '普通用户' }}</td>
          <td><span class="status-badge" :data-tone="user.status === 'enabled' ? 'success' : 'warning'">{{ user.status === 'enabled' ? '已启用' : '已禁用' }}</span></td>
          <td>
            <template v-if="user.onebound_quota?.authorized && user.onebound_quota.balance !== null">
              <div class="font-semibold tabular-nums" :class="user.onebound_quota.balance <= 0 ? 'text-danger-600 dark:text-danger-300' : ''">
                {{ user.onebound_quota.balance }} 次
              </div>
              <div class="text-xs text-accent-500 dark:text-accent-300">
                {{ user.onebound_quota.account_name || user.onebound_quota.member_id }}
                <span v-if="user.onebound_quota.shared_user_count > 1" class="ml-1 text-warning-700 dark:text-warning-300">
                  （{{ user.onebound_quota.shared_user_count }} 人共用）
                </span>
              </div>
            </template>
            <span v-else class="text-xs text-accent-500 dark:text-accent-300">未授权</span>
          </td>
          <td class="whitespace-nowrap">{{ formatDateTime(user.created_at * 1000) }}</td>
          <td class="whitespace-nowrap">{{ user.last_login_at ? formatDateTime(user.last_login_at * 1000) : '暂无记录' }}</td>
          <td class="space-x-1 whitespace-nowrap text-right" @click.stop>
            <button v-if="user.onebound_quota?.authorized && user.onebound_quota.balance !== null" class="ws-row-btn" :disabled="busy" @click="openQuotaDialog(user)">调整额度</button>
            <button class="ws-row-btn" @click="selectedId = user.id">详情</button>
          </td>
        </tr>
        <template #footer>
          <span>共 {{ total }} 位用户</span>
          <div class="ws-table-actions">
            <button class="ws-row-btn" :disabled="page <= 1 || busy" @click="go(page - 1)">上一页</button>
            <span class="px-2 tabular-nums">{{ page }}</span>
            <button class="ws-row-btn" :disabled="page * limit >= total || busy" @click="go(page + 1)">下一页</button>
          </div>
        </template>
      </WorkspaceTable>
    </template>
    <template #overlays>
      <AccountUserDrawer
        v-if="selectedUser" :key="selectedUser.id" :user="selectedUser"
        @close="selectedId = ''" @action="action = $event" @quota="openQuotaDialog(selectedUser)"
      />
      <AccountUserDialog v-if="action" :action="action" @close="action = undefined" @saved="saved" />
      <WorkspaceDialog
        :open="Boolean(quotaUser)"
        title="调整万邦调用额度"
        width="30rem"
        :z-index="60"
        :close-disabled="busy"
        @close="closeQuotaDialog"
      >
        <form v-if="quotaUser && quotaUser.onebound_quota" :id="quotaFormId" class="space-y-4" @submit.prevent="submitQuota">
          <div class="space-y-1 rounded-xl border border-accent-200 bg-accent-50/70 p-3 text-sm dark:border-dark-700 dark:bg-dark-800/60">
            <div>ERP 账号：<strong>{{ quotaUser.display_name }}</strong>（{{ quotaUser.email }}）</div>
            <div>1688 买家：<strong>{{ quotaUser.onebound_quota.account_name || quotaUser.onebound_quota.member_id }}</strong>（{{ quotaUser.onebound_quota.member_id }}）</div>
            <div class="tabular-nums">当前余额：<strong>{{ quotaUser.onebound_quota.balance }}</strong> 次</div>
          </div>
          <p
            v-if="quotaUser.onebound_quota.shared_user_count > 1"
            role="status"
            class="rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
          >
            当前共有 {{ quotaUser.onebound_quota.shared_user_count }} 个 ERP 账号授权了同一个 1688 买家，本次调整将同步生效于这些账号。
          </p>
          <label class="block text-sm">
            目标余额（次）
            <input
              v-model="quotaTarget"
              data-testid="quota-target-input"
              type="number"
              min="0"
              max="10000000"
              step="1"
              required
              class="input mt-2 w-full tabular-nums"
              :disabled="busy"
            />
          </label>
          <p v-if="quotaPreview" class="text-xs text-accent-600 tabular-nums dark:text-accent-300">
            <template v-if="quotaPreview.delta === 0">与当前余额一致，提交后不会写入新流水。</template>
            <template v-else-if="quotaPreview.delta > 0">系统将自动记入 <strong>+{{ quotaPreview.delta }}</strong> 次调整流水。</template>
            <template v-else>系统将自动记入 <strong>{{ quotaPreview.delta }}</strong> 次调整流水。</template>
          </p>
          <label class="block text-sm">
            调整备注（可选）
            <input
              v-model="quotaNote"
              data-testid="quota-note-input"
              type="text"
              maxlength="200"
              placeholder="例如：手工补发初始采集额度"
              class="input mt-2 w-full"
              :disabled="busy"
            />
          </label>
          <p v-if="quotaError" role="alert" class="text-sm text-danger-600 dark:text-danger-300">{{ quotaError }}</p>
        </form>
        <template #footer>
          <div class="flex justify-end gap-2">
            <button type="button" class="btn btn-outline" :disabled="busy" @click="closeQuotaDialog">取消</button>
            <button type="submit" :form="quotaFormId" class="btn btn-primary" :disabled="busy || !quotaPreview">
              {{ busy ? '保存中…' : '确认调整' }}
            </button>
          </div>
        </template>
      </WorkspaceDialog>
    </template>
  </WorkspacePage>
</template>
