<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { PhArrowLineDown, PhPushPin } from '@phosphor-icons/vue'
import AiChatPanel from '@/components/ai-work/AiChatPanel.vue'
import { workflowNavItems } from '@/constants/navigation'
import { useFloatingDrag } from '@/composables/useFloatingDrag'
import type { ResizeEdge } from '@/utils/floatingPanelPosition'
import { useAiChatStore } from '@/stores'

const props = defineProps<{ sidebarWidth?: number }>()
const route = useRoute()
const chatStore = useAiChatStore()
const floatingElement = ref<HTMLElement | null>(null)
const floatingDrag = useFloatingDrag(floatingElement, computed(() => route.name === 'WorkflowHome' ? props.sidebarWidth || 0 : 0))
const { dockWidth, dockTarget, dragging, resizing, overDock, snap, snapped } = floatingDrag
const pointerWithin = ref(false)
const focusWithin = ref(false)
const isPinned = ref(false)
const tucked = computed(() => snapped.value && !chatStore.floatingOpen && !dragging.value)
const tuckedTransform = computed(() => {
  if (!tucked.value) return undefined
  const { x, y } = snap.value
  // 圆形在角落会同时被两条边裁剪，留出更大的可点击区域。
  const visible = x && y ? 22 : 16
  const offset = (side?: string) => !side ? '0' : side === 'left' || side === 'top'
    ? `calc(${visible}px - 100%)` : `calc(100% - ${visible}px)`
  return `translate(${offset(x)}, ${offset(y)})`
})
const resizeHandles: Record<ResizeEdge, string> = {
  n: 'inset-x-3 -top-1 h-2 cursor-ns-resize',
  s: 'inset-x-3 -bottom-1 h-2 cursor-ns-resize',
  w: 'inset-y-3 -left-1 w-2 cursor-ew-resize',
  e: 'inset-y-3 -right-1 w-2 cursor-ew-resize',
  nw: '-left-1 -top-1 size-4 cursor-nwse-resize',
  ne: '-right-1 -top-1 size-4 cursor-nesw-resize',
  sw: '-bottom-1 -left-1 size-4 cursor-nesw-resize',
  se: '-bottom-1 -right-1 size-4 cursor-nwse-resize',
}

// AiWork 页面内置完整对话区域，浮动入口只在其他页面显示。
const shouldRender = computed(() => route.name !== 'AiWork')

const panelError = computed(() => chatStore.error?.message || '')
const pendingBadgeCount = computed(() => chatStore.pendingUserActionsCount)
const pendingBadgeText = computed(() => (
  pendingBadgeCount.value > 99 ? '99+' : pendingBadgeCount.value > 0 ? String(pendingBadgeCount.value) : ''
))
const badgePosition = computed(() => {
  if (!tucked.value) return [snap.value.x === 'right' ? 'right-0' : '-right-1', snap.value.y === 'top' ? 'top-0' : '-top-1']
  // 半隐藏时把待办数留在可见的一侧。
  return [snap.value.x === 'right' ? '-left-2' : '-right-2', snap.value.y === 'top' ? '-bottom-2' : '-top-2']
})
const toggleAriaLabel = computed(() => (
  pendingBadgeCount.value > 0 ? `打开 AI 助手（${pendingBadgeCount.value} 条待处理）` : '打开 AI 助手'
))
const toggleTitle = computed(() => (
  pendingBadgeCount.value > 0
    ? `有 ${pendingBadgeCount.value} 条待回复或待确认，点击打开 AI 助手`
    : '点击打开 AI 助手，拖拽调整位置'
))

const workspaceReturnQuery = computed(() => {
  if (route.name !== 'WorkflowHome') return {}
  const tab = String(Array.isArray(route.query.tab) ? route.query.tab[0] || '' : route.query.tab || '')
  return workflowNavItems.some((item) => item.key === tab) && tab !== 'dashboard'
    ? { workspace_tab: tab }
    : {}
})

const aiWorkRoute = computed(() => {
  return {
    name: 'AiWork',
    query: {
      ...workspaceReturnQuery.value,
      ...(chatStore.conversationLinkId
        ? { conversation_id: chatStore.conversationLinkId }
        : {}),
    },
  }
})

function handleMouseEnter(): void {
  pointerWithin.value = true
  if (!dragging.value) chatStore.openFloating()
}

// 切换窗口会接管焦点和指针，选择完成后仍要回到原聊天面板。
function closeIfOutside(): void {
  if (dragging.value || resizing.value) return
  if (!pointerWithin.value && !focusWithin.value && !isPinned.value && !chatStore.resumeOpen)
    chatStore.closeFloating()
}

function handleMouseLeave(): void {
  pointerWithin.value = false
  closeIfOutside()
}

function handleFocusIn(): void {
  focusWithin.value = true
  chatStore.openFloating()
}

function handleFocusOut(event: FocusEvent): void {
  const nextTarget = event.relatedTarget as Node | null
  if (nextTarget && floatingElement.value?.contains(nextTarget)) return
  focusWithin.value = false
  closeIfOutside()
}

function togglePinned(): void {
  isPinned.value = !isPinned.value
}

function startDrag(event: PointerEvent) {
  if (!event.isPrimary || event.button !== 0) return
  const reveal = tucked.value && event.pointerType === 'touch'
  floatingDrag.start(event, undefined, reveal)
  if (reveal) {
    event.preventDefault()
    chatStore.openFloating()
  }
}

watch(() => chatStore.floatingOpen, open => {
  if (!open) floatingDrag.clearPanelPosition()
})
watch(dragging, active => {
  if (!active && !isPinned.value && !focusWithin.value && !chatStore.resumeOpen && (snapped.value || dockWidth.value)) {
    chatStore.closeFloating()
  }
}, { flush: 'sync' })

watch(shouldRender, (visible) => {
  if (!visible) chatStore.closeFloating()
})

onMounted(() => {
  // 恢复上次会话以便后台提问/审批到达时直接在聊天图标上展示红点角标，无需先悬停打开。
  if (shouldRender.value) void chatStore.restoreConversation()
})

onBeforeUnmount(() => {
  chatStore.closeFloating()
})
</script>

<template>
  <div
    v-if="shouldRender"
    ref="floatingElement"
    data-testid="ai-work-floating"
    class="fixed z-[70] size-14"
    :class="{ 'pointer-events-none': tucked }"
    :data-tucked="tucked"
    :style="floatingDrag.style.value"
    @mouseenter="handleMouseEnter"
    @mouseleave="handleMouseLeave"
    @focusin="handleFocusIn"
    @focusout="handleFocusOut"
    @keydown.esc="chatStore.closeFloating()"
  >
    <div
      v-if="dragging && dockTarget"
      aria-hidden="true"
      data-testid="ai-work-dock-target"
      :data-active="overDock"
      class="pointer-events-none fixed bottom-3 left-3 flex h-10 items-center justify-center gap-1 rounded-lg border border-dashed text-xs font-bold"
      :class="overDock
        ? 'border-primary-600 bg-primary-100 text-primary-800 dark:bg-primary-900 dark:text-primary-200'
        : 'border-primary-400 bg-white/90 text-primary-700 dark:bg-dark-800 dark:text-primary-300'"
      :style="{ width: dockTarget + 'px' }"
    >
      <PhArrowLineDown :size="18" />
      <span v-if="dockTarget > 40">{{ overDock ? '松开停靠' : '拖到这里停靠' }}</span>
    </div>
    <div
      v-if="chatStore.floatingOpen"
      v-show="!dragging"
      class="absolute"
      data-testid="ai-work-floating-placement"
      :data-side="floatingDrag.panel.value.side"
      :style="floatingDrag.panel.value.style"
    >
      <div class="relative size-full" :class="{ 'select-none': resizing }">
        <section
          id="ai-work-floating-panel"
          role="region"
          aria-label="AI 助手"
          data-testid="ai-work-floating-panel"
          class="flex h-full w-full min-h-0 flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white text-slate-900 dark:border-dark-700 dark:bg-dark-900 dark:text-white"
        >
          <header class="flex shrink-0 items-center justify-between gap-3 border-b border-slate-200 px-4 py-3 dark:border-dark-700">
            <div class="min-w-0">
              <p class="text-xs font-black uppercase tracking-[0.14em] text-primary-600 dark:text-primary-300">
                AI 助手
              </p>
              <p class="mt-0.5 truncate text-caption text-slate-500 dark:text-accent-300">
                {{ chatStore.restoring ? '正在恢复上次对话…' : chatStore.restoreError ? '上次对话暂时无法读取' : chatStore.activeTitle }}
              </p>
            </div>
            <div class="flex shrink-0 items-center">
              <button
                type="button" class="mr-2 text-xs font-bold text-primary-600 dark:text-primary-300"
                data-testid="ai-work-new-chat" @click="chatStore.startConversation(); chatStore.input = ''"
              >
                新对话
              </button>
              <button
                type="button"
                class="flex size-8 items-center justify-center rounded-full transition hover:bg-slate-100 dark:hover:bg-dark-800"
                :class="isPinned
                  ? 'bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-300'
                  : 'text-slate-400 hover:text-slate-700 dark:hover:text-white'"
                :aria-label="isPinned ? '取消钉住浮动对话' : '钉住浮动对话'"
                :aria-pressed="isPinned"
                :title="isPinned ? '取消钉住' : '钉住'"
                data-testid="ai-work-floating-pin"
                @click="togglePinned"
              >
                <PhPushPin :size="17" :weight="isPinned ? 'fill' : 'regular'" />
              </button>
              <button
                type="button"
                class="flex size-8 items-center justify-center rounded-full text-lg text-slate-400 transition hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-dark-800 dark:hover:text-white"
                aria-label="收起浮动对话"
                data-testid="ai-work-floating-close"
                @click="chatStore.closeFloating()"
              >
                ×
              </button>
            </div>
          </header>

          <div class="min-h-0 flex-1 overflow-y-auto px-4 py-3">
            <AiChatPanel
              :messages="chatStore.messages"
              :busy="chatStore.isBusy"
              :error="panelError"
              :input="chatStore.input"
              :conversation-id="chatStore.chat?.id ?? ''"
              :history-version="chatStore.historyVersion"
              @update:input="chatStore.input = $event"
              @send="chatStore.sendMessage()"
              @stop="chatStore.stopStreaming()"
            />
          </div>
        </section>
        <span
          v-for="(handleClass, edge) in resizeHandles"
          :key="edge"
          class="absolute z-10 touch-none select-none"
          :class="handleClass"
          :data-resize-edge="edge"
          title="拖动调整大小，双击恢复默认尺寸"
          aria-hidden="true"
          @pointerdown.stop="floatingDrag.start($event, edge)"
          @lostpointercapture="floatingDrag.cancel"
          @dblclick.stop.prevent="floatingDrag.resetSize"
        >
          <svg
            v-if="edge === floatingDrag.panel.value.grip"
            viewBox="0 0 12 12"
            class="pointer-events-none absolute size-3 text-slate-400 dark:text-accent-500"
            :class="{
              'left-2 top-2 rotate-180': edge === 'nw',
              'right-2 top-2 -rotate-90': edge === 'ne',
              'bottom-2 left-2 rotate-90': edge === 'sw',
              'bottom-2 right-2': edge === 'se',
            }"
          >
            <path d="M2 10 10 2m-3 8 3-3" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
          </svg>
        </span>
      </div>
    </div>

    <RouterLink
      :to="aiWorkRoute"
      :aria-label="toggleAriaLabel"
      :aria-expanded="chatStore.floatingOpen && !dragging"
      aria-controls="ai-work-floating-panel"
      :title="toggleTitle"
      data-testid="ai-work-floating-toggle"
      class="pointer-events-auto relative flex size-full shrink-0 touch-none select-none items-center justify-center gap-2 border focus-visible:ring-4 focus-visible:ring-primary-300"
      :style="{ transform: tuckedTransform }"
      :class="[
        dragging ? 'cursor-grabbing' : 'cursor-grab motion-safe:transition-[transform,background-color]',
        dockWidth ? 'rounded-lg border-primary-200 bg-primary-50 text-primary-800 hover:bg-primary-100 dark:border-primary-500/30 dark:bg-primary-500/10 dark:text-primary-300 dark:hover:bg-primary-500/20' : 'rounded-full border-white/60 bg-primary-600 text-white shadow-xl hover:bg-primary-700 dark:border-primary-300/20',
      ]"
      @pointerdown="startDrag"
      @lostpointercapture="floatingDrag.cancel"
      @click.capture="floatingDrag.handleClick"
      @dragstart.prevent
    >
      <span
        v-if="pendingBadgeText"
        data-testid="ai-work-floating-badge"
        class="absolute flex h-5 min-w-5 items-center justify-center rounded-full bg-rose-700 px-1 text-caption font-bold leading-none text-white shadow-sm ring-2 ring-white dark:ring-dark-900"
        :class="badgePosition"
        aria-hidden="true"
      >
        {{ pendingBadgeText }}
      </span>
      <svg
        aria-hidden="true"
        viewBox="0 0 24 24"
        fill="none"
        :class="dockWidth ? 'size-5' : 'size-7'"
        stroke="currentColor"
        stroke-width="1.8"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <path d="M7.5 17.5 4 20v-4.3A7.5 7.5 0 0 1 2.5 11C2.5 6.9 6.5 3.5 11.5 3.5S20.5 6.9 20.5 11s-4 7.5-9 7.5c-1.45 0-2.8-.28-4-.78Z" />
        <path d="M8 10.75h7" />
        <path d="M8 13.75h4.5" />
        <path d="M18.5 17.5v3" />
        <path d="M17 19h3" />
      </svg>
      <span v-if="dockWidth > 40" class="text-sm font-semibold">AI 助手</span>
    </RouterLink>
  </div>
</template>
