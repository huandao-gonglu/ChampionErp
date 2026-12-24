<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { PhArrowDown } from '@phosphor-icons/vue'
import type { UIMessage } from 'ai'
import type { AiTurnTiming, AiWorkUiMessagesResponse } from '@/types/aiWork'
import AiChatComposer from './AiChatComposer.vue'
import AiMessageList from './AiMessageList.vue'
import ChatPendingActions from './ChatPendingActions.vue'
import ChatPendingDesktop from './ChatPendingDesktop.vue'
import { useAiChatStore } from '@/stores'

const props = withDefaults(defineProps<{
  messages: UIMessage[]
  busy: boolean
  error?: string
  input: string
  /** 当前活动 conversation；切换、首次进入与 history version 变化时探测任务关联。 */
  conversationId?: string
  historyVersion?: number
  /** page：全页居中阅读宽度 + 右贴边滚动条；compact：浮层紧凑全宽。 */
  layout?: 'compact' | 'page'
}>(), {
  error: '',
  conversationId: '',
  historyVersion: 0,
  layout: 'compact',
})

const emit = defineEmits<{
  (event: 'update:input', value: string): void
  (event: 'send'): void
  (event: 'stop'): void
}>()

const scrollRef = ref<HTMLElement | null>(null)
const contentRef = ref<HTMLElement | null>(null)
const followingLatest = ref(true)
const showJumpToLatest = ref(false)
const chatStore = useAiChatStore()
// 同一对话按提问时间排列，后续普通回合仍在即时回复下方。
const turns = computed(() => {
  type Turn = { key: string; messages: UIMessage[]; time: string; active: boolean; reply?: AiWorkUiMessagesResponse }
  if (!chatStore.parallelReplies.length) {
    return [{ key: 'main', messages: props.messages, time: '', active: props.busy || chatStore.isRunning }] as Turn[]
  }
  const result: Turn[] = []
  function append(messages: UIMessage[], active: boolean, reply?: AiWorkUiMessagesResponse) {
    let current: Turn | undefined
    for (const message of messages) {
      if (!current || message.role === 'user') {
        const timing = (message.metadata as { ai_turn?: AiTurnTiming } | undefined)?.ai_turn
        current = { key: (reply?.conversation_id ?? 'main') + message.id, messages: [], reply,
          time: timing?.started_at ?? reply?.created_at ?? '', active: false }
        result.push(current)
      }
      current.messages.push(message)
    }
    if (current) current.active = active
  }
  append(props.messages, props.busy || chatStore.isRunning)
  for (const reply of chatStore.parallelReplies) {
    const live = chatStore.parallelMessages?.[reply.conversation_id]
    append(live ?? reply.messages, !!live || !!reply.run_active, live ? { ...reply, messages: live } : reply)
  }
  return result.sort((a, b) => a.time.localeCompare(b.time))
})
let lastScrollTop = 0
let lastTouchY: number | undefined
let resizeObserver: ResizeObserver | undefined
let scrollScheduled = false
let disposed = false

function updateScrollPosition() {
  const element = scrollRef.value
  if (!element) return true
  // 只容忍像素取整误差，向上查看少量内容也应暂停跟随。
  const atBottom = element.scrollHeight - element.scrollTop - element.clientHeight <= 2
  showJumpToLatest.value = !atBottom
  lastScrollTop = element.scrollTop
  return atBottom
}

function handleScroll() {
  const movingUp = (scrollRef.value?.scrollTop ?? 0) < lastScrollTop - 1
  if (updateScrollPosition()) {
    followingLatest.value = true
  } else if (movingUp) {
    followingLatest.value = false
  }
}

function handleWheel(event: WheelEvent) {
  // 在浏览器实际滚动前暂停，避免同一帧的流式更新抢先拉回底部。
  if (event.deltaY < 0) followingLatest.value = false
}

function handleTouchStart(event: TouchEvent) {
  lastTouchY = event.touches[0]?.clientY
}

function handleTouchMove(event: TouchEvent) {
  const touchY = event.touches[0]?.clientY
  if (touchY !== undefined && lastTouchY !== undefined && touchY > lastTouchY) {
    followingLatest.value = false
  }
  lastTouchY = touchY
}

function handleKeydown(event: KeyboardEvent) {
  if (event.target !== event.currentTarget) return
  if (['ArrowUp', 'PageUp', 'Home'].includes(event.key) || (event.key === ' ' && event.shiftKey)) {
    followingLatest.value = false
  }
}

async function scrollToBottom() {
  if (scrollScheduled || disposed) return
  scrollScheduled = true
  await nextTick()
  scrollScheduled = false
  if (disposed) return
  const element = scrollRef.value
  // 等待渲染期间用户仍可能开始查看历史，执行前必须再次检查。
  if (element && followingLatest.value) {
    element.scrollTop = element.scrollHeight
  }
  updateScrollPosition()
}

function jumpToLatest() {
  followingLatest.value = true
  void scrollToBottom()
}

// 正文高度变化由 ResizeObserver 驱动，不在每个 token 上深遍历工具回执。
watch([() => props.messages.length, () => props.messages.at(-1)?.id, () => props.busy, () => props.error], () => {
  void scrollToBottom()
})

watch(() => props.conversationId, jumpToLatest)

onMounted(() => {
  void scrollToBottom()
  // 图片加载、工具卡片展开和输入框高度变化也会改变滚动边界。
  resizeObserver = new ResizeObserver(() => { void scrollToBottom() })
  watch([scrollRef, contentRef], ([scroll, content], [previousScroll, previousContent]) => {
    if (previousScroll || previousContent) resizeObserver?.disconnect()
    if (scroll) resizeObserver?.observe(scroll)
    if (content) resizeObserver?.observe(content)
  }, { immediate: true, flush: 'post' })
})

onBeforeUnmount(() => { disposed = true; resizeObserver?.disconnect() })
</script>

<template>
  <section
    class="flex h-full w-full flex-col overflow-hidden"
    :class="layout === 'page' ? '' : 'mx-auto max-w-5xl'"
    data-testid="ai-chat-panel"
  >
    <p v-if="chatStore.restoring" role="status" class="p-6 text-center text-sm text-slate-500" data-testid="ai-chat-restoring">
      正在恢复上次对话…
    </p>
    <div v-else-if="chatStore.restoreError" role="alert" class="p-6 text-sm" data-testid="ai-chat-restore-error">
      <p>{{ chatStore.restoreError }}</p>
      <button type="button" class="mt-3 font-bold text-primary-600 dark:text-primary-300" @click="chatStore.restoreConversation()">重试</button>
    </div>
    <template v-else>
      <div class="relative min-h-0 flex-1">
        <div
          ref="scrollRef"
          class="h-full overflow-y-auto"
          tabindex="0"
          aria-label="对话消息"
          data-testid="ai-chat-scroll"
          @scroll="handleScroll"
          @wheel.passive="handleWheel"
          @touchstart.passive="handleTouchStart"
          @touchmove.passive="handleTouchMove"
          @keydown="handleKeydown"
        >
          <div
            ref="contentRef"
            class="space-y-4 pb-5"
            :class="layout === 'page' ? 'w-full px-6 pt-4' : ''"
          >
            <!-- 空状态 -->
            <div
              v-if="!messages.length"
              class="rounded-2xl border border-dashed border-primary-300 bg-primary-50/60 px-6 py-10 text-center dark:border-primary-500/40 dark:bg-primary-500/10"
              data-testid="ai-chat-empty"
            >
              <div class="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-primary-600 text-xl text-white shadow-lg shadow-primary-500/20">
                ✦
              </div>
              <h3 class="mt-4 text-base font-black">一切尽在掌握中</h3>
              <p class="mx-auto mt-2 max-w-xl text-sm leading-6 text-slate-500 dark:text-accent-300">
                查询商品和订单、准备草稿，或处理日常业务。
              </p>
              <p class="mx-auto mt-2 max-w-xl text-xs leading-5 text-slate-500 dark:text-accent-300">
                包装尺寸估算 · 计费重量测算 · 运费择优 · 商品套图生成
              </p>
            </div>

            <!-- 消息气泡 -->
            <section v-for="turn in turns" v-show="turn.messages.length" :key="turn.key">
              <AiMessageList
                :messages="turn.messages" :pending-tool-calls="turn.reply?.pending_tool_calls ?? chatStore.pendingToolCalls"
                :code-progress="turn.reply ? undefined : chatStore.codeProgress"
                :live-image-batches="turn.reply ? undefined : chatStore.liveImageBatches"
                :active="turn.active" :allow-branch="!turn.reply && !chatStore.canStop && !chatStore.forking" @branch="chatStore.forkConversation"
              />
              <template v-if="turn.reply && turn.messages.at(-1)?.id === turn.reply.messages.at(-1)?.id">
                <p v-if="turn.reply.run_error" role="alert" class="text-sm text-rose-600">{{ turn.reply.run_error.message }}</p>
                <button
                  v-if="turn.reply.run_active || turn.reply.pending_tool_calls?.length" type="button" class="btn btn-outline"
                  @click="chatStore.stopParallelReply(turn.reply)"
                >
                  停止此任务
                </button>
              </template>
            </section>

            <!-- 错误提示 -->
            <p
              v-if="error"
              role="alert"
              class="rounded-xl bg-rose-50 p-4 text-sm text-rose-700 ring-1 ring-rose-200 dark:bg-rose-500/10 dark:text-rose-200 dark:ring-rose-500/30"
              data-testid="ai-chat-error"
            >
              {{ error }}
            </p>
          </div>
        </div>
        <button
          v-if="showJumpToLatest"
          type="button"
          class="absolute bottom-3 left-1/2 z-10 flex h-9 w-9 -translate-x-1/2 items-center justify-center rounded-full border border-slate-300 bg-white text-slate-700 shadow-md transition-colors hover:bg-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-500 dark:border-dark-600 dark:bg-dark-800 dark:text-accent-100 dark:hover:bg-dark-700"
          aria-label="跳转到最新消息"
          title="跳转到最新消息"
          data-testid="ai-chat-jump-to-latest"
          @click="jumpToLatest"
        >
          <PhArrowDown :size="20" aria-hidden="true" />
        </button>
      </div>

      <ChatPendingDesktop
        :class="layout === 'page' ? 'mx-6' : ''"
      />

      <ChatPendingActions
        :key="conversationId"
        :class="layout === 'page' ? 'mx-6' : ''"
      />

      <div :class="layout === 'page' ? 'w-full shrink-0 px-6 pb-3' : 'shrink-0'">
        <!-- 输入框 -->
        <AiChatComposer
          :model-value="input"
          :busy="busy || chatStore.canStop"
          :stopping="chatStore.stopping"
          :queued-messages="chatStore.queueRows"
          :status-notice="chatStore.receivedNotice"
          :conversation-id="conversationId"
          :borderless="layout === 'page'"
          @update:model-value="emit('update:input', $event)"
          @send="emit('send')"
          @stop="emit('stop')"
        />
      </div>
    </template>
  </section>
</template>
