<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import { PhCheck } from '@phosphor-icons/vue'
import type { ChatCommandArgumentPanel, ChatCommandEntry } from '@/composables/useChatCommands'

const props = withDefaults(defineProps<{
  entries?: ChatCommandEntry[]
  argumentPanel?: ChatCommandArgumentPanel | null
  activeIndex: number
}>(), {
  entries: () => [],
  argumentPanel: null,
})

const emit = defineEmits<{
  (event: 'select', index: number): void
  (event: 'hover', index: number): void
}>()

const listRef = ref<HTMLElement | null>(null)

watch(() => props.activeIndex, async (index) => {
  await nextTick()
  const container = listRef.value
  if (!container) return
  const options = container.querySelectorAll<HTMLElement>('[role="option"]')
  const active = options[index]
  active?.scrollIntoView?.({ block: 'nearest' })
})
</script>

<template>
  <!-- 斜杠命令与参数候选面板：命令清单来自统一注册表 services/chatCommands，本组件不做任何枚举。
       当前不可用的命令或参数选项恒定灰色禁用展示，点击无效果。 -->
  <div
    ref="listRef"
    role="listbox"
    :aria-label="argumentPanel ? argumentPanel.header : '聊天命令'"
    class="absolute bottom-full left-0 right-0 z-20 mb-2 max-h-64 overflow-y-auto rounded-xl border border-slate-200 bg-white py-1 shadow-lg dark:border-dark-600 dark:bg-dark-800"
    data-testid="ai-chat-command-panel"
  >
    <template v-if="argumentPanel">
      <div class="flex items-center justify-between gap-2 px-3 pb-1 pt-1.5">
        <p class="text-caption font-bold uppercase tracking-wide text-slate-400 dark:text-accent-400">
          {{ argumentPanel.header }}
          <span v-if="argumentPanel.saving" class="ml-1 font-normal normal-case text-primary-600 dark:text-primary-300">
            切换中…
          </span>
        </p>
        <span
          v-if="argumentPanel.currentSummary"
          class="truncate text-caption font-medium text-slate-500 dark:text-accent-300"
          data-testid="ai-chat-command-current"
        >
          {{ argumentPanel.currentSummary }}
        </span>
      </div>
      <p
        v-if="argumentPanel.loading"
        role="status"
        class="px-3 py-2 text-xs text-slate-500 dark:text-accent-300"
        data-testid="ai-chat-command-loading"
      >
        正在读取可选配置…
      </p>
      <div
        v-else-if="argumentPanel.error"
        role="alert"
        class="flex items-center justify-between gap-2 px-3 py-2 text-xs text-rose-600 dark:text-rose-300"
        data-testid="ai-chat-command-error"
      >
        <span class="min-w-0 truncate">{{ argumentPanel.error }}</span>
        <button
          type="button"
          class="shrink-0 font-semibold text-primary-600 hover:underline dark:text-primary-300"
          @click="argumentPanel.retry()"
        >
          重试
        </button>
      </div>
      <p
        v-else-if="!argumentPanel.options.length"
        class="px-3 py-2 text-xs text-slate-500 dark:text-accent-300"
        data-testid="ai-chat-command-empty"
      >
        {{ argumentPanel.emptyMessage }}
      </p>
      <button
        v-for="(option, index) in argumentPanel.options"
        v-else
        :key="option.key"
        type="button"
        role="option"
        :aria-selected="index === activeIndex"
        :aria-disabled="option.enabled ? undefined : 'true'"
        class="flex w-full items-center gap-2 px-3 py-2 text-left transition"
        :class="[
          option.enabled
            ? index === activeIndex
              ? 'bg-primary-50 dark:bg-primary-500/10'
              : 'hover:bg-slate-50 dark:hover:bg-dark-700'
            : 'cursor-not-allowed opacity-45',
        ]"
        :data-testid="`ai-chat-command-option-${option.key}`"
        @click="option.enabled && emit('select', index)"
        @mouseenter="emit('hover', index)"
      >
        <span class="min-w-0 flex-1">
          <span class="flex items-center gap-1.5">
            <span class="truncate text-xs font-semibold text-slate-800 dark:text-white">{{ option.title }}</span>
            <span
              v-if="option.badge && option.badge !== option.title"
              class="shrink-0 rounded-md bg-slate-100 px-1.5 py-0.5 font-mono text-caption font-medium text-primary-600 dark:bg-dark-700 dark:text-primary-300"
            >
              {{ option.badge }}
            </span>
          </span>
          <span class="mt-0.5 block truncate text-caption text-slate-400 dark:text-accent-400">{{ option.description }}</span>
        </span>
        <span
          v-if="option.active"
          class="inline-flex shrink-0 items-center gap-0.5 rounded bg-primary-500/12 px-1.5 py-0.5 text-caption font-semibold text-primary-700 dark:text-primary-300"
          data-testid="ai-chat-command-option-active"
        >
          <PhCheck :size="12" weight="bold" aria-hidden="true" />
          当前
        </span>
      </button>
    </template>

    <template v-else>
      <p class="px-3 pb-1 pt-1.5 text-caption font-bold uppercase tracking-wide text-slate-400 dark:text-accent-400">
        可用命令
      </p>
      <button
        v-for="(entry, index) in entries"
        :key="entry.command.name"
        type="button"
        role="option"
        :aria-selected="index === activeIndex"
        :aria-disabled="entry.enabled ? undefined : 'true'"
        class="flex w-full items-start gap-2 px-3 py-2 text-left transition"
        :class="[
          entry.enabled
            ? index === activeIndex
              ? 'bg-primary-50 dark:bg-primary-500/10'
              : 'hover:bg-slate-50 dark:hover:bg-dark-700'
            : 'cursor-not-allowed opacity-45',
        ]"
        :data-testid="`ai-chat-command-${entry.command.name}`"
        @click="entry.enabled && emit('select', index)"
        @mouseenter="emit('hover', index)"
      >
        <span class="shrink-0 rounded-md bg-slate-100 px-1.5 py-0.5 font-mono text-xs font-bold text-primary-600 dark:bg-dark-700 dark:text-primary-300">
          /{{ entry.command.name }}
        </span>
        <span class="min-w-0 flex-1">
          <span class="flex items-center justify-between gap-2">
            <span class="truncate text-xs font-semibold text-slate-800 dark:text-white">{{ entry.command.title }}</span>
            <span
              v-if="entry.meta"
              class="shrink-0 truncate text-caption font-medium text-slate-500 dark:text-accent-300"
              :data-testid="`ai-chat-command-meta-${entry.command.name}`"
            >
              {{ entry.meta }}
            </span>
          </span>
          <span class="block truncate text-caption text-slate-400 dark:text-accent-400">{{ entry.command.description }}</span>
        </span>
      </button>
    </template>
  </div>
</template>
