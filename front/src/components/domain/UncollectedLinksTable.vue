<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import {
  PhArrowsDownUp,
  PhBrowsers,
  PhLightning,
  PhListBullets,
  PhSortAscending,
  PhSortDescending,
  PhSpinnerGap,
} from '@phosphor-icons/vue'
import WorkspaceTable from '@/components/shared/WorkspaceTable.vue'
import type { CollectionLink, LinkMode } from '@/api/workflow/collectionLinks'
import type { CollectBatchStatus } from '@/types/workflow'
import { collectBatchStatusLabels, supportsApiCollectMode } from '@/utils/collectQueue'
import { formatDateTime } from '@/utils/format'

const props = defineProps<{
  position?: { top: number }
  rows: CollectionLink[]
  total: number
  hasActiveFilters: boolean
  checkedIds: ReadonlySet<string>
  updatingModeIds?: ReadonlySet<string>
  busy: boolean
  ready: boolean
}>()

const emit = defineEmits<{
  check: [id: string, checked: boolean]
  checkAll: [checked: boolean]
  clearFilters: []
  changeMode: [row: CollectionLink, mode: LinkMode]
  run: [row: CollectionLink]
  detail: [row: CollectionLink]
  remove: [row: CollectionLink]
}>()

const sort = defineModel<'none' | 'ascending' | 'descending'>('sort', { required: true })
const timeSort = defineModel<'newest' | 'oldest'>('timeSort', { default: 'newest' })

const table = ref<InstanceType<typeof WorkspaceTable>>()
onMounted(() => table.value?.restoreScroll())
watch([() => props.rows, () => props.position], () => table.value?.restoreScroll(), { flush: 'post' })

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

function isModeBusy(row: CollectionLink) {
  return props.busy || row.status === 'running' || Boolean(props.updatingModeIds?.has(row.id))
}

function actionLabel(status: CollectBatchStatus) {
  if (status === 'pending') return '采集'
  if (status === 'waiting_verification') return '继续'
  return '重试'
}
</script>

<template>
  <WorkspaceTable
    ref="table"
    sticky-header
    :position="position"
    caption="未采集链接和状态"
    min-width="740px"
    :empty="!rows.length"
  >
    <template #colgroup>
      <col class="w-10" />
      <col />
      <col class="w-[144px]" />
      <col class="w-[112px]" />
      <col class="w-[152px]" />
      <col class="w-[184px]" />
    </template>
    <template #head>
      <tr>
        <th scope="col" class="text-center">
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
            <span class="truncate">待采集链接 / 标题</span>
            <component
              :is="sort === 'ascending' ? PhSortAscending : sort === 'descending' ? PhSortDescending : PhArrowsDownUp"
              :size="13"
              class="shrink-0"
              :class="sort !== 'none' ? 'text-primary-600 dark:text-primary-400' : 'opacity-50'"
              aria-hidden="true"
            />
          </button>
        </th>
        <th scope="col">采集方式</th>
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
      :data-selected="checkedIds.has(row.id) || undefined"
    >
      <td class="text-center">
        <input
          type="checkbox"
          class="size-4 cursor-pointer rounded border-accent-300 align-middle text-primary-600 accent-primary-600"
          :aria-label="`选择 ${row.title || row.url}`"
          :checked="checkedIds.has(row.id)"
          @change="emit('check', row.id, ($event.target as HTMLInputElement).checked)"
        />
      </td>
      <td class="min-w-0">
        <button
          type="button"
          class="block w-full text-left focus:outline-none"
          data-uncollected-row
          @click="emit('detail', row)"
        >
          <strong class="block truncate text-xs font-semibold text-accent-950 transition group-hover:text-primary-700 dark:text-white dark:group-hover:text-primary-300">
            {{ row.title || hostname(row.url) }}
          </strong>
          <span class="mt-0.5 block truncate font-mono text-caption text-accent-500 dark:text-accent-400" :title="row.url">{{ row.url }}</span>
          <span
            v-if="row.error"
            class="mt-0.5 block truncate text-caption font-medium"
            :class="row.status === 'waiting_verification' ? 'text-amber-600 dark:text-amber-400' : 'text-rose-600 dark:text-rose-400'"
            :title="row.error"
          >
            {{ row.error }}
          </span>
        </button>
      </td>
      <td class="whitespace-nowrap">
        <div
          v-if="supportsApiCollectMode(row.url)"
          class="inline-flex items-center rounded-md border border-accent-200/90 bg-accent-100/80 p-0.5 dark:border-dark-600 dark:bg-dark-800/80"
          role="group"
          :aria-label="`切换 ${row.title || row.url} 的采集方式`"
          :title="row.status === 'running' ? '采集中不可切换采集方式' : '点击直接切换采集方式'"
        >
          <button
            type="button"
            class="row-mode-btn"
            :class="row.mode === 'browser' ? 'row-mode-btn--browser' : ''"
            :aria-pressed="row.mode === 'browser'"
            :disabled="isModeBusy(row)"
            @click="row.mode !== 'browser' && emit('changeMode', row, 'browser')"
          >
            <PhSpinnerGap v-if="updatingModeIds?.has(row.id) && row.mode !== 'browser'" :size="11" class="animate-spin" aria-hidden="true" />
            <PhBrowsers v-else :size="11" aria-hidden="true" />
            浏览器
          </button>
          <button
            type="button"
            class="row-mode-btn"
            :class="row.mode === 'api' ? 'row-mode-btn--api' : ''"
            :aria-pressed="row.mode === 'api'"
            :disabled="isModeBusy(row)"
            @click="row.mode !== 'api' && emit('changeMode', row, 'api')"
          >
            <PhSpinnerGap v-if="updatingModeIds?.has(row.id) && row.mode !== 'api'" :size="11" class="animate-spin" aria-hidden="true" />
            <PhLightning v-else :size="11" aria-hidden="true" />
            API
          </button>
        </div>
        <span
          v-else
          class="inline-flex items-center gap-1 whitespace-nowrap rounded-sm bg-accent-100 px-1.5 py-0.5 text-caption font-medium text-accent-700 dark:bg-dark-700 dark:text-accent-200"
          title="仅 1688 商品链接支持切换为 API 采集"
        >
          <PhBrowsers :size="11" aria-hidden="true" />
          浏览器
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
            v-if="row.status !== 'running'"
            type="button"
            class="ws-row-btn"
            :class="row.status === 'failed' ? 'ws-row-btn--danger' : 'ws-row-btn--primary'"
            :disabled="busy || Boolean(updatingModeIds?.has(row.id))"
            @click="emit('run', row)"
          >
            {{ actionLabel(row.status) }}
          </button>
          <span v-else class="inline-flex items-center gap-1 px-1.5 text-caption font-medium text-blue-600 dark:text-blue-400">
            <PhSpinnerGap :size="12" class="animate-spin" aria-hidden="true" />采集中…
          </span>
          <button
            type="button"
            class="ws-row-btn"
            @click="emit('detail', row)"
          >
            详情
          </button>
          <button
            type="button"
            class="ws-row-btn"
            :disabled="busy || row.status === 'running' || Boolean(updatingModeIds?.has(row.id))"
            @click="emit('remove', row)"
          >
            移除
          </button>
        </div>
      </td>
    </tr>

    <template #empty>
      <div class="flex flex-col items-center justify-center gap-2.5 px-6 py-12 text-center">
        <div class="grid size-11 place-items-center rounded-lg bg-accent-100 text-accent-400 dark:bg-dark-800 dark:text-accent-400">
          <PhSpinnerGap v-if="!ready" :size="22" class="animate-spin text-primary-500" aria-hidden="true" />
          <PhListBullets v-else :size="22" aria-hidden="true" />
        </div>
        <p class="text-sm font-semibold text-accent-800 dark:text-accent-100">
          {{ !ready ? '正在读取未采集列表' : total ? '没有匹配的未采集链接' : '暂无未采集链接' }}
        </p>
        <p v-if="ready" class="max-w-md text-xs leading-relaxed text-accent-500 dark:text-accent-400">
          {{ total ? '尝试更换搜索关键词、状态或采集方式筛选。' : '在顶部输入框粘贴链接或 1688 分享文案，回车即可加入；采完自动进入「未推草稿」。' }}
        </p>
        <button
          v-if="ready && total && hasActiveFilters"
          type="button"
          class="btn btn-outline btn-sm mt-1"
          @click="emit('clearFilters')"
        >
          清空筛选条件
        </button>
      </div>
    </template>
  </WorkspaceTable>
</template>

<style scoped>
.row-mode-btn {
  @apply inline-flex items-center gap-0.5 whitespace-nowrap rounded-sm px-1.5 py-0.5 text-caption font-medium text-accent-500 transition hover:text-accent-900 disabled:cursor-not-allowed disabled:opacity-50 dark:text-accent-400 dark:hover:text-white;
}
.row-mode-btn--browser {
  @apply bg-white font-semibold text-accent-900 shadow-sm dark:bg-dark-700 dark:text-white;
}
.row-mode-btn--api {
  @apply bg-sky-50 font-semibold text-sky-700 ring-1 ring-inset ring-sky-200/80 dark:bg-sky-500/20 dark:text-sky-200 dark:ring-sky-400/30;
}
</style>
