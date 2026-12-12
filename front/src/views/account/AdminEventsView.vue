<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { listAdminEvents, type AdminEvent } from '@/api/accounts'
import WorkspacePage from '@/components/layout/WorkspacePage.vue'
import WorkspaceTable from '@/components/shared/WorkspaceTable.vue'
import { useListSessionsStore } from '@/stores/listSessions'
import { formatDateTime } from '@/utils/format'

const labels: Record<string, string> = {
  create: '创建用户', rename: '修改显示名称', enable: '启用用户', disable: '禁用用户',
  reset_password: '重置密码', sign_out: '强制下线', quota: '调整万邦额度', settings: '企业共享配置',
}
const empty = () => ({ action: '', actor: '', target: '', from: '', until: '' })
const session = useListSessionsStore().get('account:events', () => ({ draft: empty(), applied: empty(), page: 1 }))
const rows = ref<AdminEvent[]>([])
const total = ref(0)
const limit = ref(30)
const error = ref('')
const reading = ref(false)
let disposed = false
onBeforeUnmount(() => { disposed = true })
function boundary(day: string, next = false) {
  if (!day) return undefined
  const date = new Date(day + 'T00:00:00')
  if (next) date.setDate(date.getDate() + 1)
  return date.getTime() / 1000
}
async function load(page: number, filters = session.applied) {
  if (reading.value) return
  reading.value = true
  error.value = ''
  const snapshot = { ...filters }
  try {
    const data = await listAdminEvents({
      page, action: snapshot.action, actor: snapshot.actor.trim(), target: snapshot.target.trim(),
      start: boundary(snapshot.from), end: boundary(snapshot.until, true),
    })
    if (disposed) return
    rows.value = data.items
    total.value = data.total
    limit.value = data.limit
    session.applied = snapshot
    session.page = page
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '读取操作记录失败，请重试。'
  } finally { reading.value = false }
}
function reset() {
  session.draft = empty()
  void load(1, session.draft)
}
onMounted(() => load(session.page))
</script>

<template>
  <WorkspacePage>
    <template #toolbar>
      <form class="list-tools control-row !justify-start" aria-label="筛选操作记录" @submit.prevent="load(1, session.draft)">
        <select v-model="session.draft.action" class="input !w-auto" aria-label="操作类型">
          <option value="">全部操作</option>
          <option v-for="(label, key) in labels" :key="key" :value="key">{{ label }}</option>
        </select>
        <input v-model="session.draft.actor" type="search" class="input max-w-52" placeholder="操作人姓名或邮箱" aria-label="操作人" maxlength="254" />
        <input v-model="session.draft.target" type="search" class="input max-w-52" placeholder="目标用户姓名或邮箱" aria-label="目标用户" maxlength="254" />
        <input v-model="session.draft.from" type="date" class="input !w-auto" aria-label="开始日期" :max="session.draft.until || undefined" />
        <span class="muted">至</span>
        <input v-model="session.draft.until" type="date" class="input !w-auto" aria-label="结束日期" :min="session.draft.from || undefined" />
        <button class="btn btn-primary" type="submit" :disabled="reading">查询</button>
        <button class="btn btn-ghost" type="button" :disabled="reading" @click="reset">重置</button>
      </form>
    </template>
    <template #feedback>
      <p v-if="error" role="alert" class="text-sm text-danger-600 dark:text-danger-300">{{ error }}</p>
    </template>
    <WorkspaceTable
      :key="session.page" caption="管理员操作记录" :fixed="false" sticky-header min-width="850px"
      :loading="reading" :empty="!rows.length" :empty-colspan="5"
      :empty-text="reading ? '正在读取操作记录…' : error ? '读取失败，请重新查询。' : '暂无符合条件的操作记录。'"
    >
      <template #head>
        <tr><th>操作时间</th><th>操作人</th><th>操作类型</th><th>操作对象</th><th>详情</th></tr>
      </template>
      <tr v-for="event in rows" :key="event.id">
        <td class="whitespace-nowrap">{{ formatDateTime(event.created_at * 1000) }}</td>
        <td class="max-w-56 break-all">{{ event.actor_name }}<div class="text-accent-500 dark:text-accent-300">{{ event.actor_email }}</div></td>
        <td class="whitespace-nowrap">{{ labels[event.action] || event.action }}</td>
        <td class="max-w-56 break-all">
          {{ event.target_name || '企业共享配置' }}
          <div v-if="event.target_email" class="text-accent-500 dark:text-accent-300">{{ event.target_email }}</div>
        </td>
        <td class="max-w-sm break-words">{{ event.detail || '—' }}</td>
      </tr>
      <template #footer>
        <span>共 {{ total }} 条记录</span>
        <div class="ws-table-actions">
          <button class="ws-row-btn" :disabled="reading || session.page <= 1" @click="load(session.page - 1)">上一页</button>
          <span>{{ session.page }} / {{ Math.max(1, Math.ceil(total / limit)) }}</span>
          <button class="ws-row-btn" :disabled="reading || session.page * limit >= total" @click="load(session.page + 1)">下一页</button>
        </div>
      </template>
    </WorkspaceTable>
  </WorkspacePage>
</template>
