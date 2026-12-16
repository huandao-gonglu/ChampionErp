<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  PhArrowsClockwise,
  PhArrowSquareOut,
  PhBrowsers,
  PhCheck,
  PhClock,
  PhCopy,
  PhFileHtml,
  PhImage,
  PhInfo,
  PhLightning,
  PhLink,
  PhPencilSimple,
  PhPlay,
  PhShieldWarning,
  PhSpinnerGap,
  PhTrash,
  PhXCircle,
} from '@phosphor-icons/vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { linkHistory, type CollectionLink, type LinkEvent, type LinkMode } from '@/api/workflow/collectionLinks'
import { useClipboard } from '@/composables/useClipboard'
import { collectBatchStatusLabels, supportsApiCollectMode } from '@/utils/collectQueue'
import { formatDateTime } from '@/utils/format'
import type { CollectBatchStatus } from '@/types/workflow'

const props = defineProps<{
  row: CollectionLink | null
  busy: boolean
  updatingMode?: boolean
}>()

const emit = defineEmits<{
  close: []
  edit: [row: CollectionLink]
  remove: [row: CollectionLink]
  changeMode: [row: CollectionLink, mode: LinkMode]
  run: [row: CollectionLink]
}>()

const canUseApi = computed(() => Boolean(props.row && supportsApiCollectMode(props.row.url)))
const events = ref<LinkEvent[]>([])
const historyError = ref('')
const reading = ref(false)
const { copied, copy } = useClipboard()

watch([() => props.row?.id, () => props.row?.revision], async ([id], _, onCleanup) => {
  let active = true
  onCleanup(() => { active = false })
  events.value = []
  historyError.value = ''
  if (!id) return
  reading.value = true
  try {
    const items = await linkHistory(id)
    if (active) events.value = items
  } catch (e) {
    if (active) historyError.value = (e as Error).message
  } finally {
    if (active) reading.value = false
  }
}, { immediate: true })

function hostname(url: string) {
  try { return new URL(url).hostname } catch { return url }
}

function statusTone(status: CollectBatchStatus): 'success' | 'danger' | 'warning' | 'info' | undefined {
  if (status === 'success') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'waiting_verification' || status === 'unconfirmed') return 'warning'
  if (status === 'running') return 'info'
  return undefined
}

function eventDotClass(status: CollectBatchStatus) {
  if (status === 'success') return 'bg-primary-500 ring-primary-100 dark:ring-primary-500/20'
  if (status === 'failed') return 'bg-rose-500 ring-rose-100 dark:ring-rose-500/20'
  if (status === 'running') return 'bg-blue-500 ring-blue-100 dark:ring-blue-500/20'
  if (status === 'waiting_verification' || status === 'unconfirmed') return 'bg-amber-500 ring-amber-100 dark:ring-amber-500/20'
  return 'bg-accent-400 ring-accent-100 dark:ring-dark-700'
}

function runLabel(status: CollectBatchStatus) {
  if (status === 'pending') return '立即采集'
  if (status === 'waiting_verification') return '继续验证采集'
  return '立即重试'
}
</script>

<template>
  <WorkspaceDialog
    v-if="row"
    :open="true"
    title="采集诊断与记录"
    width="34rem"
    @close="emit('close')"
  >
    <template #close>关闭</template>
    <template #header-actions>
      <button
        type="button"
        class="btn btn-outline !min-h-8 !px-2.5 !py-1 text-xs"
        aria-label="编辑链接"
        :disabled="busy || updatingMode || row.status === 'running'"
        @click="emit('edit', row)"
      >
        <PhPencilSimple :size="13" aria-hidden="true" />编辑
      </button>
      <button
        type="button"
        class="btn btn-outline !min-h-8 !px-2.5 !py-1 text-xs text-rose-600 hover:border-rose-300 hover:bg-rose-50 dark:text-rose-300 dark:hover:border-rose-500/40 dark:hover:bg-rose-500/10"
        aria-label="移除链接"
        :disabled="busy || updatingMode || row.status === 'running'"
        @click="emit('remove', row)"
      >
        <PhTrash :size="13" aria-hidden="true" />移除
      </button>
    </template>

    <div class="space-y-3 text-xs">
      <!-- 标题、平台、状态与 URL -->
      <div class="space-y-2 rounded-lg border border-accent-200 bg-accent-50/50 p-3 dark:border-dark-700 dark:bg-dark-900/60">
        <div class="flex flex-wrap items-center gap-1.5">
          <span class="rounded-sm border border-primary-300/60 bg-primary-50/70 px-1.5 py-0.5 text-caption font-semibold text-primary-800 dark:border-primary-500/30 dark:bg-primary-500/15 dark:text-primary-200">
            {{ row.platform === 'generic' ? hostname(row.url) : row.platform }}
          </span>
          <span class="status-badge !text-caption" :data-tone="statusTone(row.status)">
            <span
              class="status-dot"
              :class="{ 'animate-pulse': row.status === 'running' || row.status === 'waiting_verification' }"
              aria-hidden="true"
            />
            {{ collectBatchStatusLabels[row.status] }}
          </span>
          <span v-if="row.title" class="min-w-0 flex-1 truncate font-semibold text-accent-950 dark:text-white" :title="row.title">
            {{ row.title }}
          </span>
        </div>

        <div class="flex items-start gap-2">
          <a
            :href="row.url"
            target="_blank"
            rel="noopener noreferrer"
            class="group flex min-w-0 flex-1 items-start gap-1.5 leading-relaxed text-accent-700 hover:text-primary-700 dark:text-accent-200 dark:hover:text-primary-300"
          >
            <PhLink :size="14" class="mt-0.5 shrink-0 text-accent-400 group-hover:text-primary-600" aria-hidden="true" />
            <span class="min-w-0 grow break-all font-mono group-hover:underline">{{ row.url }}</span>
            <PhArrowSquareOut :size="13" class="mt-0.5 shrink-0 opacity-60 group-hover:opacity-100" aria-hidden="true" />
          </a>
          <button
            type="button"
            class="grid size-7 shrink-0 place-items-center rounded-md border border-accent-200 bg-white text-accent-500 transition hover:bg-accent-100 hover:text-accent-900 dark:border-dark-600 dark:bg-dark-800 dark:text-accent-300 dark:hover:bg-dark-700 dark:hover:text-white"
            :aria-label="copied ? '已复制链接' : '复制链接'"
            :title="copied ? '已复制' : '复制链接'"
            @click="copy(row.url)"
          >
            <PhCheck v-if="copied" :size="13" class="text-primary-600 dark:text-primary-400" aria-hidden="true" />
            <PhCopy v-else :size="13" aria-hidden="true" />
          </button>
        </div>

        <div v-if="row.createdAt || row.updatedAt" class="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-accent-200/70 pt-2 text-caption tabular-nums text-accent-500 dark:border-dark-700 dark:text-accent-400">
          <span v-if="row.createdAt" class="inline-flex items-center gap-1">
            <PhClock :size="11" aria-hidden="true" />添加：{{ formatDateTime(row.createdAt) }}
          </span>
          <span v-if="row.updatedAt">更新：{{ formatDateTime(row.updatedAt) }}</span>
        </div>
      </div>

      <!-- 采集方式切换 + 主执行按钮 -->
      <div class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-accent-200 bg-white px-3 py-2 dark:border-dark-700 dark:bg-dark-900/70">
        <div class="flex items-center gap-2">
          <span class="font-medium text-accent-600 dark:text-accent-300">采集方式</span>
          <div
            v-if="canUseApi"
            class="inline-flex items-center rounded-md border border-accent-200/90 bg-accent-100/90 p-0.5 dark:border-dark-600 dark:bg-dark-800"
            role="group"
            aria-label="切换当前链接采集方式"
          >
            <button
              type="button"
              class="detail-mode-btn"
              :class="row.mode === 'browser' ? 'detail-mode-btn--browser' : ''"
              :aria-pressed="row.mode === 'browser'"
              :disabled="busy || updatingMode || row.status === 'running'"
              @click="row.mode !== 'browser' && emit('changeMode', row, 'browser')"
            >
              <PhSpinnerGap v-if="updatingMode && row.mode !== 'browser'" :size="12" class="animate-spin" aria-hidden="true" />
              <PhBrowsers v-else :size="12" aria-hidden="true" />浏览器
            </button>
            <button
              type="button"
              class="detail-mode-btn"
              :class="row.mode === 'api' ? 'detail-mode-btn--api' : ''"
              :aria-pressed="row.mode === 'api'"
              :disabled="busy || updatingMode || row.status === 'running'"
              @click="row.mode !== 'api' && emit('changeMode', row, 'api')"
            >
              <PhSpinnerGap v-if="updatingMode && row.mode !== 'api'" :size="12" class="animate-spin" aria-hidden="true" />
              <PhLightning v-else :size="12" aria-hidden="true" />1688 API
            </button>
          </div>
          <span v-else class="inline-flex items-center gap-1 font-medium text-accent-700 dark:text-accent-200">
            <PhBrowsers :size="13" aria-hidden="true" />浏览器
          </span>
        </div>

        <button
          v-if="row.status !== 'running'"
          type="button"
          class="btn btn-primary !min-h-8 !px-3 !py-1 text-xs"
          :disabled="busy || updatingMode"
          @click="emit('run', row)"
        >
          <PhPlay v-if="row.status === 'pending' || row.status === 'waiting_verification'" :size="12" weight="fill" aria-hidden="true" />
          <PhArrowsClockwise v-else :size="13" aria-hidden="true" />
          {{ runLabel(row.status) }}
        </button>
        <span v-else class="inline-flex items-center gap-1.5 font-semibold text-blue-600 dark:text-blue-400">
          <PhSpinnerGap :size="13" class="animate-spin" aria-hidden="true" />正在采集中…
        </span>
      </div>

      <!-- 错误 / 验证 / 建议提示 -->
      <div
        v-if="row.status === 'waiting_verification'"
        class="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50/90 p-3 text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
      >
        <PhShieldWarning :size="15" weight="fill" class="mt-0.5 shrink-0 text-amber-600 dark:text-amber-400" aria-hidden="true" />
        <p class="min-w-0 leading-relaxed">请在原商品页完成登录或滑块验证，完成后会自动继续并入箱。</p>
      </div>

      <div
        v-if="row.error"
        class="space-y-1.5 rounded-lg border border-rose-200/90 bg-rose-50/90 p-3 text-rose-800 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200"
      >
        <div class="flex items-start gap-2">
          <PhXCircle :size="15" weight="fill" class="mt-0.5 shrink-0 text-rose-500 dark:text-rose-400" aria-hidden="true" />
          <p class="min-w-0 break-words leading-relaxed">{{ row.error }}</p>
        </div>
        <code v-if="row.errorCode" class="inline-block rounded-sm bg-rose-100/90 px-2 py-0.5 text-caption font-medium text-rose-700 dark:bg-rose-500/20 dark:text-rose-200">
          {{ row.errorCode }}
        </code>
      </div>

      <div
        v-if="row.nextAction"
        class="flex items-start gap-2 rounded-lg border border-amber-200/80 bg-amber-50/70 p-2.5 leading-relaxed text-amber-900 dark:border-amber-500/25 dark:bg-amber-500/10 dark:text-amber-200"
      >
        <PhInfo :size="14" class="mt-0.5 shrink-0 text-amber-600 dark:text-amber-400" aria-hidden="true" />
        <p class="min-w-0 break-words"><strong class="font-semibold">建议操作：</strong>{{ row.nextAction }}</p>
      </div>

      <!-- 调试截图与 HTML 快照 -->
      <div v-if="row.screenshot || row.snapshot" class="flex flex-wrap items-center gap-2">
        <a
          v-if="row.screenshot"
          :href="row.screenshot"
          target="_blank"
          rel="noopener"
          class="btn btn-outline !min-h-8 !px-3 !py-1 text-xs"
        >
          <PhImage :size="14" aria-hidden="true" />打开截图
        </a>
        <a
          v-if="row.snapshot"
          :href="row.snapshot"
          target="_blank"
          rel="noopener"
          class="btn btn-outline !min-h-8 !px-3 !py-1 text-xs"
        >
          <PhFileHtml :size="14" aria-hidden="true" />打开 HTML 快照
        </a>
      </div>

      <!-- 执行与诊断日志 -->
      <div class="space-y-2" aria-live="polite">
        <div class="font-semibold text-accent-700 dark:text-accent-200">诊断日志</div>
        <p v-if="historyError" role="alert" class="rounded-lg border border-rose-200 bg-rose-50 p-2.5 text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200">
          {{ historyError }}
        </p>
        <div v-else-if="reading" class="flex items-center gap-2 py-3 text-accent-500 dark:text-accent-400">
          <PhSpinnerGap :size="14" class="animate-spin text-primary-500" aria-hidden="true" />正在读取日志…
        </div>
        <p v-else-if="!events.length" class="muted py-3 text-center">暂无诊断日志记录。</p>
        <ol v-else class="relative max-h-56 space-y-2 overflow-y-auto pl-5 pr-1 before:absolute before:bottom-2 before:left-[7px] before:top-2 before:w-px before:bg-accent-200 dark:before:bg-dark-700">
          <li v-for="(event, index) in events" :key="index" class="relative rounded-lg border border-accent-200 bg-white p-2 dark:border-dark-700 dark:bg-dark-900/70">
            <span
              class="absolute -left-[18px] top-3 size-2.5 rounded-full ring-4"
              :class="eventDotClass(event.status)"
              aria-hidden="true"
            />
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="status-badge !text-caption" :data-tone="statusTone(event.status)">
                {{ collectBatchStatusLabels[event.status] }}
              </span>
              <time class="text-caption tabular-nums text-accent-500 dark:text-accent-400">
                {{ new Date(event.at).toLocaleString('zh-CN') }}
              </time>
            </div>
            <p class="mt-1 break-words leading-relaxed text-accent-800 dark:text-accent-100">
              {{ event.message || collectBatchStatusLabels[event.status] }}
            </p>
            <code
              v-if="event.code"
              class="mt-1 inline-block break-all rounded-sm bg-accent-100 px-1.5 py-0.5 text-caption text-accent-600 dark:bg-dark-950 dark:text-accent-300"
            >
              {{ event.code }}
            </code>
          </li>
        </ol>
      </div>
    </div>
  </WorkspaceDialog>
</template>

<style scoped>
.detail-mode-btn {
  @apply inline-flex items-center gap-1 whitespace-nowrap rounded-sm px-2 py-1 text-caption font-medium text-accent-600 transition hover:text-accent-950 disabled:cursor-not-allowed disabled:opacity-50 dark:text-accent-300 dark:hover:text-white;
}
.detail-mode-btn--browser {
  @apply bg-white font-semibold text-accent-950 shadow-sm dark:bg-dark-700 dark:text-white;
}
.detail-mode-btn--api {
  @apply bg-sky-50 font-semibold text-sky-700 ring-1 ring-inset ring-sky-200/80 dark:bg-sky-500/20 dark:text-sky-200 dark:ring-sky-400/30;
}
</style>
