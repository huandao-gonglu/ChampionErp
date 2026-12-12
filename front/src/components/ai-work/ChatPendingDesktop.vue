<script setup lang="ts">
import { computed, ref } from 'vue'
import { useAiChatStore } from '@/stores'
import { describeAiTool } from '@/utils/aiToolLabels'
import { hasLocalOperations } from '@/utils/desktop'

const chat = useAiChatStore()
const isDesktop = hasLocalOperations()
const busy = ref<Record<string, boolean>>({})

const desktopGroups = computed(() => {
  const groups = chat.pendingDesktopGroups ?? []
  return groups.map(group => {
    const first = group.calls[0]
    const firstLabel = first?.summary || describeAiTool(first?.tool_name || '')
    const summary = group.calls.length > 1 ? `${firstLabel} 等 ${group.calls.length} 项` : firstLabel
    return {
      scope: group.scope,
      callIds: group.calls.map(call => call.tool_call_id),
      summary,
      reason: first?.desktop_reason || '',
    }
  })
})

async function retry(scope: string, callIds: string[]) {
  if (busy.value[scope]) return
  busy.value[scope] = true
  try {
    await chat.retryDesktopLaunchForPending(scope, callIds)
  } finally {
    busy.value[scope] = false
  }
}

async function cancel(scope: string, callIds: string[]) {
  if (busy.value[scope]) return
  busy.value[scope] = true
  try {
    await chat.cancelDesktopWait(scope, callIds)
  } finally {
    busy.value[scope] = false
  }
}
</script>

<template>
  <div v-if="desktopGroups.length" class="mb-2 shrink-0 space-y-2">
    <section
      v-for="group in desktopGroups"
      :key="group.scope"
      aria-label="正在启动桌面端"
      data-testid="chat-pending-desktop"
      class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200/90 bg-amber-50/90 px-3.5 py-2.5 text-xs text-amber-900 shadow-sm dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-100"
    >
      <div class="min-w-0 flex-1 space-y-0.5">
        <div class="flex items-center gap-2 font-semibold">
          <span class="h-2 w-2 shrink-0 animate-pulse rounded-full bg-amber-500 dark:bg-amber-400" aria-hidden="true" />
          <span class="truncate">{{ isDesktop ? '正在绑定当前桌面端执行' : '正在启动桌面端继续执行' }} · {{ group.summary }}</span>
        </div>
        <p class="text-caption leading-4 text-amber-800/90 dark:text-amber-200/90">
          {{ isDesktop ? '正在连接本机执行器，若长时间未开始可点击立即执行。' : '桌面端连接后将自动继续；若浏览器弹出确认请点击允许，启动失败或超时后会自动汇报给 AI。' }}
        </p>
      </div>
      <div class="flex shrink-0 items-center gap-2">
        <button
          type="button"
          class="btn btn-primary !min-h-7 !rounded-lg !px-2.5 !py-1 text-xs"
          :disabled="busy[group.scope]"
          data-testid="chat-pending-desktop-retry"
          @click="retry(group.scope, group.callIds)"
        >
          {{ isDesktop ? '立即执行' : '重新打开桌面端' }}
        </button>
        <button
          type="button"
          class="btn btn-outline !min-h-7 !rounded-lg !px-2.5 !py-1 text-xs"
          :disabled="busy[group.scope]"
          data-testid="chat-pending-desktop-cancel"
          @click="cancel(group.scope, group.callIds)"
        >
          取消等待
        </button>
      </div>
    </section>
  </div>
</template>
