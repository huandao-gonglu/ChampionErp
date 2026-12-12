<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { PhArrowsClockwise } from '@phosphor-icons/vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { fetchConversationContextUsage } from '@/api/aiWork'
import type { AiContextDiagnosticsResponse, ContextUsageSnapshot } from '@/types/aiWork'

const props = defineProps<{
  open: boolean
  conversationId: string
  historyVersion?: number
  liveUsage?: ContextUsageSnapshot | null
}>()

const emit = defineEmits<{ close: [] }>()

const loading = ref(false)
const error = ref('')
const diagnostics = ref<AiContextDiagnosticsResponse | null>(null)
let controller: AbortController | null = null

const PALETTE = [
  '#2563eb',
  '#7c3aed',
  '#0891b2',
  '#d97706',
  '#059669',
  '#e11d48',
  '#64748b',
  '#4f46e5',
]

function formatTokens(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(2)}M`
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}K`
  return String(value)
}

function formatPercent(value: number): string {
  return `${(Math.max(0, value) * 100).toFixed(1)}%`
}

function formatTime(value: string): string {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value.slice(11, 19)
  return date.toLocaleTimeString('zh-CN', { hour12: false })
}

function isNotPersistedChatError(cause: unknown): boolean {
  if (!cause || typeof cause !== 'object') return false
  const err = cause as { status?: unknown; code?: unknown; response?: { status?: unknown; data?: { error_code?: unknown } } }
  const status = err.status ?? err.response?.status
  const code = err.code ?? err.response?.data?.error_code
  return status === 404 || code === 'CHAT_NOT_FOUND'
}

async function loadDiagnostics() {
  if (!props.conversationId) {
    diagnostics.value = null
    error.value = ''
    return
  }
  controller?.abort()
  controller = new AbortController()
  loading.value = true
  error.value = ''
  try {
    diagnostics.value = await fetchConversationContextUsage(props.conversationId, controller.signal)
  } catch (cause) {
    if ((cause as { name?: string })?.name === 'CanceledError' || (cause as { code?: string })?.code === 'ERR_CANCELED') {
      return
    }
    if (isNotPersistedChatError(cause)) {
      diagnostics.value = null
      error.value = ''
      return
    }
    error.value = cause instanceof Error ? cause.message : '读取上下文诊断失败。'
  } finally {
    loading.value = false
  }
}

watch(
  [() => props.open, () => props.conversationId, () => props.historyVersion],
  ([isOpen]) => {
    if (isOpen) void loadDiagnostics()
  },
  { immediate: true },
)

const displayUsage = computed(() => {
  if (props.liveUsage && props.liveUsage.window_tokens > 0) {
    return {
      used: props.liveUsage.used_tokens,
      window: props.liveUsage.window_tokens,
      fraction: props.liveUsage.fraction,
      resolved: props.liveUsage.resolved,
      live: true,
    }
  }
  const summary = diagnostics.value?.summary
  if (!summary) return null
  return {
    used: summary.used_tokens,
    window: summary.window_tokens,
    fraction: summary.used_fraction,
    resolved: summary.window_resolved,
    live: false,
  }
})

const donutSegments = computed(() => {
  const items = diagnostics.value?.breakdown ?? []
  if (!items.length) return []
  const top = items.slice(0, 7)
  const restShare = items.slice(7).reduce((sum, item) => sum + item.share, 0)
  const entries = restShare > 0
    ? [...top, { key: '__other__', label: '其他', share: restShare }]
    : top
  const radius = 38
  const circumference = 2 * Math.PI * radius
  let offset = 0
  return entries.map((item, idx) => {
    const length = Math.max(0, item.share) * circumference
    const segment = {
      key: item.key,
      label: item.label,
      color: PALETTE[idx % PALETTE.length],
      dasharray: `${length} ${Math.max(0, circumference - length)}`,
      dashoffset: -offset,
    }
    offset += length
    return segment
  })
})
</script>

<template>
  <WorkspaceDialog
    :open="open"
    title="上下文诊断（开发者）"
    variant="drawer"
    width="44rem"
    data-testid="ai-context-debug-drawer"
    @close="emit('close')"
  >
    <template #header-actions>
      <button
        type="button"
        class="btn btn-outline !min-h-8 !px-2.5 !py-1 text-xs"
        :disabled="loading"
        data-testid="ai-context-debug-refresh"
        @click="loadDiagnostics"
      >
        <PhArrowsClockwise :size="13" :class="{ 'motion-safe:animate-spin': loading }" aria-hidden="true" />
        刷新
      </button>
    </template>

    <div class="space-y-5 text-xs">
      <p v-if="error" role="alert" class="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200">
        {{ error }}
      </p>

      <div v-else-if="loading && !diagnostics" class="py-10 text-center text-slate-500 dark:text-accent-300">
        正在分析当前对话上下文…
      </div>

      <template v-else-if="diagnostics">
        <!-- 总览卡片 -->
        <section class="grid grid-cols-2 gap-3 sm:grid-cols-4" data-testid="ai-context-debug-summary">
          <div class="rounded-xl border border-slate-200 bg-slate-50/70 p-3 dark:border-dark-700 dark:bg-dark-800/60">
            <div class="text-caption text-slate-500 dark:text-accent-400">
              窗口占用{{ displayUsage?.live ? '（实时）' : '' }}
            </div>
            <div class="mt-1 text-base font-bold tabular-nums text-slate-900 dark:text-white">
              {{ displayUsage ? formatPercent(displayUsage.fraction) : '-' }}
            </div>
            <div class="mt-0.5 tabular-nums text-caption text-slate-500 dark:text-accent-400">
              {{ displayUsage ? `${formatTokens(displayUsage.used)} / ${formatTokens(displayUsage.window)}` : '-' }}
              <span v-if="displayUsage && !displayUsage.resolved">（估算窗口）</span>
            </div>
          </div>

          <div class="rounded-xl border border-slate-200 bg-slate-50/70 p-3 dark:border-dark-700 dark:bg-dark-800/60">
            <div class="text-caption text-slate-500 dark:text-accent-400">缓存命中率</div>
            <div class="mt-1 text-base font-bold tabular-nums text-slate-900 dark:text-white">
              {{ formatPercent(diagnostics.summary.overall_cache_hit_rate) }}
            </div>
            <div class="mt-0.5 tabular-nums text-caption text-slate-500 dark:text-accent-400">
              最近：{{ formatPercent(diagnostics.summary.latest_cache_hit_rate) }}
            </div>
          </div>

          <div class="rounded-xl border border-slate-200 bg-slate-50/70 p-3 dark:border-dark-700 dark:bg-dark-800/60">
            <div class="text-caption text-slate-500 dark:text-accent-400">累计 Token</div>
            <div class="mt-1 text-base font-bold tabular-nums text-slate-900 dark:text-white">
              {{ formatTokens(diagnostics.summary.total_input_tokens) }}
            </div>
            <div class="mt-0.5 tabular-nums text-caption text-slate-500 dark:text-accent-400">
              输出 {{ formatTokens(diagnostics.summary.total_output_tokens) }} · {{ diagnostics.summary.request_count }} 轮
            </div>
          </div>

          <div class="rounded-xl border border-slate-200 bg-slate-50/70 p-3 dark:border-dark-700 dark:bg-dark-800/60">
            <div class="text-caption text-slate-500 dark:text-accent-400">模型与压缩</div>
            <div class="mt-1 truncate text-sm font-bold text-slate-900 dark:text-white" :title="diagnostics.summary.model_name">
              {{ diagnostics.summary.model_name || '-' }}
            </div>
            <div class="mt-0.5 tabular-nums text-caption text-slate-500 dark:text-accent-400">
              压缩 {{ diagnostics.summary.compaction_count }} 次 · {{ diagnostics.summary.message_count }} 条消息
            </div>
          </div>
        </section>

        <!-- 当前构成饼图与分项 -->
        <section class="space-y-3 rounded-xl border border-slate-200 p-4 dark:border-dark-700" data-testid="ai-context-debug-breakdown">
          <div class="flex items-center justify-between">
            <h4 class="text-sm font-semibold text-slate-900 dark:text-white">当前上下文构成</h4>
            <span class="tabular-nums text-caption text-slate-400 dark:text-accent-400">
              按字符占比分摊 · 合计 {{ diagnostics.summary.history_chars.toLocaleString() }} 字符
            </span>
          </div>

          <div v-if="diagnostics.breakdown.length" class="flex flex-col gap-4 sm:flex-row sm:items-start">
            <svg viewBox="0 0 100 100" class="h-28 w-28 shrink-0 -rotate-90" aria-label="上下文构成饼图">
              <circle cx="50" cy="50" r="38" fill="none" stroke="currentColor" stroke-width="14" class="text-slate-100 dark:text-dark-800" />
              <circle
                v-for="seg in donutSegments"
                :key="seg.key"
                cx="50"
                cy="50"
                r="38"
                fill="none"
                :stroke="seg.color"
                stroke-width="14"
                :stroke-dasharray="seg.dasharray"
                :stroke-dashoffset="seg.dashoffset"
              />
            </svg>

            <div class="min-w-0 flex-1 space-y-2">
              <div
                v-for="(item, idx) in diagnostics.breakdown.slice(0, 12)"
                :key="item.key"
                class="space-y-1"
              >
                <div class="flex items-center justify-between gap-2">
                  <span class="flex min-w-0 items-center gap-1.5 truncate text-slate-700 dark:text-accent-100">
                    <span
                      class="h-2.5 w-2.5 shrink-0 rounded-sm"
                      :style="{ backgroundColor: PALETTE[idx % PALETTE.length] }"
                    />
                    <span class="truncate">{{ item.label }}</span>
                  </span>
                  <span class="shrink-0 tabular-nums text-slate-500 dark:text-accent-300">
                    {{ formatPercent(item.share) }} · ~{{ formatTokens(item.estimated_tokens) }}
                  </span>
                </div>
                <div class="h-1.5 w-full overflow-hidden rounded-full bg-slate-100 dark:bg-dark-800">
                  <div
                    class="h-full rounded-full"
                    :style="{ width: `${Math.max(1, item.share * 100)}%`, backgroundColor: PALETTE[idx % PALETTE.length] }"
                  />
                </div>
              </div>
            </div>
          </div>

          <p v-else class="text-slate-400 dark:text-accent-400">暂无上下文数据。</p>
        </section>

        <!-- 压缩记录 -->
        <section v-if="diagnostics.compactions.length" class="space-y-2 rounded-xl border border-slate-200 p-4 dark:border-dark-700" data-testid="ai-context-debug-compactions">
          <h4 class="text-sm font-semibold text-slate-900 dark:text-white">压缩记录</h4>
          <ul class="divide-y divide-slate-200/80 dark:divide-dark-700">
            <li v-for="(item, idx) in diagnostics.compactions" :key="`${item.timestamp}-${idx}`" class="flex flex-wrap items-center justify-between gap-2 py-2 first:pt-0 last:pb-0">
              <div class="min-w-0">
                <span class="font-semibold text-slate-800 dark:text-white">{{ item.tier }}</span>
                <span v-if="item.stage" class="ml-1.5 rounded bg-primary-500/10 px-1.5 py-0.5 text-caption text-primary-700 dark:text-primary-300">
                  {{ item.stage }}
                </span>
                <span class="ml-1.5 text-slate-500 dark:text-accent-400">{{ item.detail || item.strategy }}</span>
              </div>
              <div class="shrink-0 tabular-nums text-slate-600 dark:text-accent-300">
                {{ formatTokens(item.before_tokens) }} → {{ formatTokens(item.after_tokens) }}
                <span class="text-emerald-600 dark:text-emerald-400">(-{{ formatTokens(item.reclaimed_tokens) }})</span>
                · msg[{{ item.replaced_range[0] }}..{{ item.replaced_range[1] }}]
              </div>
            </li>
          </ul>
        </section>

        <!-- 逐请求时间线 -->
        <section class="space-y-2 rounded-xl border border-slate-200 p-4 dark:border-dark-700" data-testid="ai-context-debug-timeline">
          <h4 class="text-sm font-semibold text-slate-900 dark:text-white">逐请求时间线</h4>
          <div v-if="diagnostics.timeline.length" class="max-h-72 overflow-auto">
            <table class="w-full border-collapse text-left tabular-nums">
              <thead class="sticky top-0 bg-slate-50 text-caption text-slate-500 dark:bg-dark-800 dark:text-accent-400">
                <tr>
                  <th class="px-2 py-1.5 font-semibold">#</th>
                  <th class="px-2 py-1.5 font-semibold">时间</th>
                  <th class="px-2 py-1.5 text-right font-semibold">输入</th>
                  <th class="px-2 py-1.5 text-right font-semibold">缓存</th>
                  <th class="px-2 py-1.5 text-right font-semibold">输出</th>
                  <th class="px-2 py-1.5 font-semibold">工具</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-slate-200/70 dark:divide-dark-700/70">
                <tr v-for="row in [...diagnostics.timeline].reverse()" :key="row.step">
                  <td class="px-2 py-1.5 text-slate-500 dark:text-accent-400">{{ row.step }}</td>
                  <td class="px-2 py-1.5 text-slate-600 dark:text-accent-300">{{ formatTime(row.timestamp) }}</td>
                  <td class="px-2 py-1.5 text-right font-medium text-slate-900 dark:text-white">{{ formatTokens(row.input_tokens) }}</td>
                  <td class="px-2 py-1.5 text-right text-slate-600 dark:text-accent-300">
                    {{ formatPercent(row.cache_hit_rate) }}
                  </td>
                  <td class="px-2 py-1.5 text-right text-slate-600 dark:text-accent-300">{{ formatTokens(row.output_tokens) }}</td>
                  <td class="max-w-[12rem] truncate px-2 py-1.5 text-slate-500 dark:text-accent-400" :title="row.tool_calls.join(', ')">
                    {{ row.tool_calls.length ? row.tool_calls.join(', ') : '回复' }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else class="text-slate-400 dark:text-accent-400">暂无模型请求记录。</p>
        </section>
      </template>

      <div
        v-else
        class="rounded-xl border border-dashed border-slate-200 px-4 py-10 text-center text-slate-500 dark:border-dark-700 dark:text-accent-300"
        data-testid="ai-context-debug-empty"
      >
        当前对话尚未产生模型请求，发送首条消息后将自动展示上下文占用与构成。
      </div>
    </div>
  </WorkspaceDialog>
</template>
