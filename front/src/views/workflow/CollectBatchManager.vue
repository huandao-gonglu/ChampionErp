<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import {
  PhArrowsDownUp,
  PhBrowsers,
  PhLightning,
  PhListBullets,
  PhPlus,
  PhSortAscending,
  PhSortDescending,
  PhSpinnerGap,
} from '@phosphor-icons/vue'
import { collectBatchStatusLabels } from '@/utils/collectQueue'
import { formatDateTime } from '@/utils/format'
import WorkspaceTable from '@/components/shared/WorkspaceTable.vue'
import type { CollectionLink } from '@/api/workflow/collectionLinks'
import type { CollectBatchStatus } from '@/types/workflow'

const props = defineProps<{
  position?: { top: number }
  rows: CollectionLink[]
  total: number
  hasActiveFilters: boolean
  selectedId: string
  checkedIds: ReadonlySet<string>
  busy: boolean
  ready: boolean
}>()
const table = ref<InstanceType<typeof WorkspaceTable>>()
onMounted(() => table.value?.restoreScroll())
watch([() => props.rows, () => props.position], () => table.value?.restoreScroll(), { flush: 'post' })
const emit = defineEmits<{
  select: [id: string]
  check: [id: string, checked: boolean]
  checkAll: [checked: boolean]
  clearFilters: []
  run: [row: CollectionLink]
  requestAdd: []
  openProduct: [id: string]
}>()
const sort = defineModel<'none' | 'ascending' | 'descending'>('sort', { required: true })
const timeSort = defineModel<'newest' | 'oldest'>('timeSort', { default: 'newest' })

const checkedRows = computed(() => props.rows.filter(row => props.checkedIds.has(row.id)))
const checkedCount = computed(() => checkedRows.value.length)
const allChecked = computed(() => checkedCount.value > 0 && checkedCount.value === props.rows.length)

function cycleSort() {
  sort.value = sort.value === 'none' ? 'ascending' : sort.value === 'ascending' ? 'descending' : 'none'
}
function toggleTimeSort() {
  if (sort.value !== 'none') {
    sort.value = 'none'
    timeSort.value = 'newest'
    return
  }
  timeSort.value = timeSort.value === 'newest' ? 'oldest' : 'newest'
}
function hostname(url: string) {
  try { return new URL(url).hostname } catch { return url }
}
function statusTone(key: CollectBatchStatus): 'success' | 'danger' | 'warning' | 'info' | undefined {
  if (key === 'success') return 'success'
  if (key === 'failed') return 'danger'
  if (key === 'waiting_verification' || key === 'unconfirmed') return 'warning'
  if (key === 'running') return 'info'
  return undefined
}
</script>

<template>
  <section class="collection-list min-w-0">
    <!-- 链接列表表格（与草稿箱保持一致的紧凑密度、12px 排版、单行时间与统一行内按钮） -->
    <WorkspaceTable
      ref="table"
      sticky-header
      :position="position"
      caption="采集链接和状态"
      min-width="660px"
      :empty="!rows.length"
    >
      <template #colgroup>
        <col class="w-10" />
        <col />
        <col class="hidden w-[84px] sm:table-column" />
        <col class="w-[116px]" />
        <col class="w-[148px]" />
        <col class="w-[96px]" />
      </template>
      <template #head>
        <tr>
          <th scope="col">
            <input
              type="checkbox"
              class="size-4 cursor-pointer rounded border-accent-300 align-middle text-primary-600 accent-primary-600"
              aria-label="全选当前筛选结果"
              :checked="allChecked"
              :indeterminate="checkedCount > 0 && !allChecked"
              :disabled="!rows.length"
              @change="emit('checkAll', ($event.target as HTMLInputElement).checked)"
            />
          </th>
          <th scope="col" :aria-sort="sort">
            <button
              type="button"
              class="-ml-1 inline-flex max-w-full items-center gap-1 rounded-md px-1 py-0 text-left font-medium transition hover:bg-accent-200/60 hover:text-accent-950 dark:hover:bg-white/10 dark:hover:text-white"
              aria-label="按商品名称或 URL 排序"
              @click="cycleSort"
            >
              <span class="truncate">商品 / URL</span>
              <component
                :is="sort === 'ascending' ? PhSortAscending : sort === 'descending' ? PhSortDescending : PhArrowsDownUp"
                :size="13"
                class="shrink-0"
                :class="sort !== 'none' ? 'text-primary-600 dark:text-primary-400' : 'opacity-50'"
                aria-hidden="true"
              />
            </button>
          </th>
          <th scope="col" class="hidden sm:table-cell">方式</th>
          <th scope="col">状态</th>
          <th scope="col">
            <button
              type="button"
              class="-ml-1 inline-flex max-w-full items-center gap-1 rounded-md px-1 py-0 text-left font-medium transition hover:bg-accent-200/60 hover:text-accent-950 dark:hover:bg-white/10 dark:hover:text-white"
              :aria-label="timeSort === 'newest' ? '按添加时间排序（当前最新在前）' : '按添加时间排序（当前最早在前）'"
              :title="timeSort === 'newest' ? '当前最新在前，点击切为最早在前' : '当前最早在前，点击切为最新在前'"
              @click="toggleTimeSort"
            >
              <span>添加时间</span>
              <component
                :is="sort === 'none' ? (timeSort === 'newest' ? PhSortDescending : PhSortAscending) : PhArrowsDownUp"
                :size="13"
                class="shrink-0"
                :class="sort === 'none' ? 'text-primary-600 dark:text-primary-400' : 'opacity-45'"
                aria-hidden="true"
              />
            </button>
          </th>
          <th scope="col" class="text-right">操作</th>
        </tr>
      </template>

      <tr
        v-for="row in rows"
        :key="row.id"
        :data-row-key="row.id"
        class="group"
        data-clickable="true"
        :data-active="selectedId === row.id || undefined"
        :data-selected="checkedIds.has(row.id) || undefined"
        @click="emit('select', row.id)"
      >
        <td>
          <input
            type="checkbox"
            class="size-4 cursor-pointer rounded border-accent-300 align-middle text-primary-600 accent-primary-600"
            :aria-label="`选择 ${row.title || row.url}`"
            :checked="checkedIds.has(row.id)"
            @click.stop
            @change="emit('check', row.id, ($event.target as HTMLInputElement).checked)"
          />
        </td>
        <td class="min-w-0">
          <button
            type="button"
            class="block w-full text-left focus:outline-none"
            data-collect-row
            :aria-pressed="selectedId === row.id"
            @click.stop="emit('select', row.id)"
          >
            <strong class="block truncate text-xs font-semibold text-accent-950 dark:text-white">
              {{ row.title || hostname(row.url) }}
            </strong>
            <span class="mt-0.5 block truncate font-mono text-caption text-accent-500 dark:text-accent-400" :title="row.url">{{ row.url }}</span>
            <span
              v-if="row.error && (row.status === 'failed' || row.status === 'unconfirmed')"
              class="mt-0.5 block truncate text-caption font-medium text-rose-600 dark:text-rose-400"
              :title="row.error"
            >
              {{ row.error }}
            </span>
          </button>
        </td>
        <td class="hidden whitespace-nowrap sm:table-cell">
          <span
            class="inline-flex items-center gap-1 whitespace-nowrap rounded-sm px-1.5 py-0.5 text-caption font-medium"
            :class="row.mode === 'api'
              ? 'bg-sky-50 text-sky-700 dark:bg-sky-500/15 dark:text-sky-300'
              : 'bg-accent-100 text-accent-700 dark:bg-dark-700 dark:text-accent-200'"
          >
            <PhLightning v-if="row.mode === 'api'" :size="11" aria-hidden="true" />
            <PhBrowsers v-else :size="11" aria-hidden="true" />
            {{ row.mode === 'api' ? 'API' : '浏览器' }}
          </span>
        </td>
        <td class="whitespace-nowrap">
          <span class="status-badge !text-caption" :data-tone="statusTone(row.status)">
            <span
              class="status-dot"
              :class="{ 'animate-pulse': row.status === 'running' || row.status === 'waiting_verification' }"
              aria-hidden="true"
            />
            {{ collectBatchStatusLabels[row.status] }}
          </span>
        </td>
        <td class="whitespace-nowrap tabular-nums text-accent-600 dark:text-accent-300">
          <time v-if="row.createdAt" :datetime="row.createdAt">{{ formatDateTime(row.createdAt) }}</time>
          <span v-else>-</span>
        </td>
        <td class="whitespace-nowrap text-right">
          <div class="ws-table-actions">
            <button
              v-if="row.status === 'success' && row.productId"
              type="button"
              class="ws-row-btn ws-row-btn--primary"
              :disabled="busy"
              @click.stop="emit('openProduct', row.productId)"
            >
              查看商品
            </button>
            <button
              v-else-if="row.status !== 'running'"
              type="button"
              class="ws-row-btn"
              :class="row.status === 'failed' ? 'ws-row-btn--danger' : 'ws-row-btn--primary'"
              :disabled="busy"
              @click.stop="emit('run', row)"
            >
              {{ row.status === 'pending' ? '采集' : row.status === 'waiting_verification' ? '继续' : '重试' }}
            </button>
            <span v-else class="inline-flex items-center gap-1 text-caption font-medium text-blue-600 dark:text-blue-400">
              <PhSpinnerGap :size="12" class="animate-spin" aria-hidden="true" />进行中
            </span>
          </div>
        </td>
      </tr>

      <!-- 空状态 -->
      <template #empty>
        <div class="flex flex-col items-center justify-center gap-2.5 px-6 py-12 text-center">
          <div class="grid size-11 place-items-center rounded-lg bg-accent-100 text-accent-400 dark:bg-dark-800 dark:text-accent-400">
            <PhSpinnerGap v-if="!ready" :size="22" class="animate-spin text-primary-500" aria-hidden="true" />
            <PhListBullets v-else :size="22" aria-hidden="true" />
          </div>
          <p class="text-sm font-semibold text-accent-800 dark:text-accent-100">
            {{ !ready ? '正在读取采集列表' : total ? '没有匹配的链接' : '还没有采集链接' }}
          </p>
          <p v-if="ready" class="max-w-xs text-xs leading-relaxed text-accent-500 dark:text-accent-400">
            {{ total ? '尝试更换搜索关键词、采集方式或状态标签。' : '在上方粘贴商品链接或 1688 分享文案即可加入队列，粘贴多条时会自动展开批量输入框。' }}
          </p>
          <div v-if="ready" class="mt-1">
            <button
              v-if="total && hasActiveFilters"
              type="button"
              class="btn btn-outline btn-sm"
              @click="emit('clearFilters')"
            >
              清空筛选条件
            </button>
            <button
              v-else-if="!total"
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="busy"
              @click="emit('requestAdd')"
            >
              <PhPlus :size="14" weight="bold" aria-hidden="true" />添加第一条链接
            </button>
          </div>
        </div>
      </template>
    </WorkspaceTable>
  </section>
</template>

<style scoped>
@media (height >= 560px) {
  .collection-list { @apply flex h-full min-h-56 flex-col; }
  .collection-list :deep(.ws-table-shell) { @apply flex min-h-32 flex-1 flex-col; }
  .collection-list :deep(.ws-table-scroll) { @apply min-h-0 flex-1 overflow-auto; }
}
</style>
