import { computed, onScopeDispose, ref, shallowReactive, shallowRef, nextTick, watch } from 'vue'
import { defineStore } from 'pinia'
import { Chat } from '@ai-sdk/vue'
import { DefaultChatTransport } from 'ai'
import { accountFetch, businessStorageKey } from '@/utils/accountTransport'
import { useChatImages } from '@/composables/useChatImages'
import type { UIMessage } from 'ai'
import { AI_CHAT_RUNS_PATH, cancelChatRun, updateQueuedMessage, conversationEventsUrl, fetchConversationTitle, fetchUiMessages, forkChatConversation, resolveDesktopToolCalls } from '@/api/aiWork'
import { apiClient } from '@/api/client'
import { matchChatCommand } from '@/services/chatCommands'
import type { ChatCommandContext } from '@/services/chatCommands'
import { GLOBAL_CHAT_CONVERSATION_PREFIX, MAX_CHAT_DRAFT_IDS } from '@/types/aiWork'
import type { AiWorkUiMessagesResponse, CodeProgressSnapshot, ContextUsageSnapshot, LiveImageBatchHint, ManualAiAction, PendingToolCall } from '@/types/aiWork'
import { useAiPageContextStore } from './aiPageContext'
import { useAiChatPreferencesStore } from './aiChatPreferences'
import { useAiSkuStrategyStore } from './aiSkuStrategy'
import { useAppStore } from './app'
import type { ChatEffortValue } from '@/api/aiChatPreferences'
import { projectChatMessages } from '@/utils/aiChatMessages'
import { hasLocalOperations } from '@/utils/desktop'
import { desktopLaunch, dismissDesktopLaunch, handoffModelOperation, launchDesktop, retryDesktopLaunch, type DesktopChatState } from '@/utils/desktopHandoff'

export const AI_CHAT_TURN_ALREADY_ACCEPTED = 'AI_CHAT_TURN_ALREADY_ACCEPTED'
export const AI_CHAT_SELECTION_KEY = 'ai-chat-selected-conversation'
export interface AiChatError extends Error { code?: string; status?: number }
function isStreamDisconnectError(cause: unknown): boolean {
  if (!(cause instanceof TypeError)) return false
  const chatError = cause as AiChatError
  return !chatError.status && !chatError.code
}
export function createChatConversationId(): string {
  return GLOBAL_CHAT_CONVERSATION_PREFIX + crypto.randomUUID().replace(/-/g, '')
}
let activeVisibilityCleanup: (() => void) | null = null
function isDocumentHidden(): boolean {
  return typeof document !== 'undefined' && document.hidden
}

export const useAiChatStore = defineStore('aiChat', () => {
  const selectionKey = businessStorageKey(AI_CHAT_SELECTION_KEY)
  const pageContext = useAiPageContextStore()
  const chatPreferences = useAiChatPreferencesStore()
  const skuStrategy = useAiSkuStrategyStore()
  const activeConversationId = ref<string | null>(null)
  const chat = shallowRef<Chat<UIMessage> | null>(null)
  const input = ref('')
  const images = useChatImages()
  const resumeOpen = ref(false)
  function openResume() { resumeOpen.value = true }
  const floatingOpen = ref(false)
  const restoring = ref(false)
  const restoreError = ref('')
  let restored = false
  let restorePromise: Promise<void> | undefined
  const historyVersion = ref(0)
  const stopping = ref(false)
  const forking = ref(false)
  const localTurnStartedAt = ref('')
  const runActive = ref(false)
  const reconnecting = ref(false)
  const failedBeforeStream = new WeakSet<Error>()
  const failedSend = shallowRef<{ id: string; scope: string; draft: DesktopChatState; error: AiChatError }>()
  const parallelStreams = shallowReactive(new Map<string, Chat<UIMessage>>())
  const parallelInputIds = new WeakMap<Chat<UIMessage>, string>()
  const liveAnswers = shallowReactive(new Map<string, { message: UIMessage; assistantId: string; offset: number }>())
  const latestMessageId = ref<string | null>(null)
  const pendingToolCalls = ref<PendingToolCall[]>([])
  const codeProgress = ref<Record<string, CodeProgressSnapshot>>({})
  const liveImageBatches = ref<Record<string, LiveImageBatchHint[]>>({})
  const contextUsage = ref<ContextUsageSnapshot | null>(null)
  const receivedNotice = ref('')
  const localError = ref<AiChatError>()
  const targetDraftIds = ref<string[]>([])
  const receivedMessages = ref<{ message_id: string; text: string }[]>([])
  const parallelReplies = ref<AiWorkUiMessagesResponse[]>([])
  const queueAction = ref('')
  const parallelActive = computed(() => parallelReplies.value.some(reply => reply.run_active || reply.received_messages?.length || reply.pending_tool_calls?.length))
  const parallelPolling = computed(() => parallelReplies.value.some(reply => reply.run_active || reply.received_messages?.length || reply.pending_tool_calls?.some(call => call.kind === 'external' || call.kind === 'desktop')))
  const hasExternalPending = computed(() => pendingToolCalls.value.some(call => call.kind === 'external' || call.kind === 'desktop'))
  const pendingDesktopGroups = computed(() => {
    const groups: { scope: string; calls: PendingToolCall[] }[] = []
    const mainId = activeConversationId.value
    const mainCalls = pendingToolCalls.value.filter(call => call.kind === 'desktop')
    if (mainId && mainCalls.length) groups.push({ scope: mainId, calls: mainCalls })
    for (const reply of parallelReplies.value) {
      const calls = (reply.pending_tool_calls ?? []).filter(call => call.kind === 'desktop')
      if (calls.length) groups.push({ scope: reply.conversation_id, calls })
    }
    return groups
  })
  const pendingUserActionsCount = computed(() => {
    const count = (calls?: PendingToolCall[]) => (calls ?? []).filter(call => call.kind === 'input' || call.kind === 'approval').length
    return count(pendingToolCalls.value) + parallelReplies.value.reduce((sum, reply) => sum + count(reply.pending_tool_calls), 0)
  })
  const queueRows = computed(() => [
    ...receivedMessages.value.map(row => ({ ...row, conversation_id: activeConversationId.value! })),
    ...parallelReplies.value.flatMap(reply => (reply.received_messages ?? []).map(row => ({ ...row, conversation_id: reply.conversation_id }))),
  ])
  let directRunMessageId: string | null = null
  let eventSource: EventSource | null = null
  let retryTimer: ReturnType<typeof setTimeout> | undefined
  let noticeTimer: ReturnType<typeof setTimeout> | undefined
  let eventsWanted = false
  let pausedWhileHidden = false
  let localVisibilityCleanup: (() => void) | null = null
  let generation = 0
  let stopRequestVersion = 0
  const inputDrafts = new Map<string, DesktopChatState>()
  const pendingInputIds = new Set<string>()
  let inFlightPendingKeys = new Set<string>()
  const pendingSubmissions = new Map<string, Promise<void>>()
  const attemptedDesktopLaunchKeys = new Set<string>()
  let activeDesktopLaunch: { scope: string; callIds: string[]; requestId: string } | null = null
  const pendingKey = (scope: string, callId: string) => JSON.stringify([scope, callId])
  function filterInFlightPending(scope: string, calls?: PendingToolCall[]): PendingToolCall[] {
    return (calls ?? []).filter(call => !inFlightPendingKeys.has(pendingKey(scope, call.tool_call_id)))
  }
  function hasInFlightPending(scope: string): boolean {
    const prefix = `[${JSON.stringify(scope)},`
    for (const key of inFlightPendingKeys) if (key.startsWith(prefix)) return true
    return false
  }
  const status = computed(() => chat.value?.status ?? 'ready')
  const conversationLinkId = computed(() => (
    historyVersion.value > 0 || chat.value?.messages.length ? activeConversationId.value : null
  ))
  const isBusy = computed(() => status.value === 'submitted' || status.value === 'streaming')
  const isRunning = computed(() => isBusy.value || runActive.value)
  function displayMessages(instance: Chat<UIMessage>, previous?: UIMessage[]) {
    const projected = projectChatMessages(instance.messages, chat.value === instance ? localTurnStartedAt.value : '', previous)
    // SDK 续接上一条 assistant 才能匹配开头的工具回执。仅展示时按用户答复拆分新一轮。
    const answer = liveAnswers.get(instance.id)
    const last = projected.at(-1)
    if (!answer || last?.role !== 'assistant' || last.id !== answer.assistantId) return projected
    const tail = last.parts.slice(answer.offset)
    projected.splice(-1, 1, { ...last, parts: last.parts.slice(0, answer.offset) }, answer.message)
    if (tail.length) projected.push({ id: `answer:${answer.message.id}`, role: 'assistant', parts: tail })
    return projected
  }
  const messages = computed<UIMessage[]>(previous => chat.value ? displayMessages(chat.value, previous) : [])
  const parallelMessages = computed<Record<string, UIMessage[]>>(previous => Object.fromEntries(
    Array.from(parallelStreams, ([scope, stream]) => [scope, displayMessages(stream, previous?.[scope])]),
  ))
  const firstLine = computed(() => {
    const opening = chat.value?.messages.find(message => message.role === 'user')
    const text = opening?.parts.filter(part => part.type === 'text').map(part => part.text).join(' ').trim().split(/[\r\n]|(?<=[。！？!?])/, 1)[0].replace(/\s+/g, ' ')
    const chars = Array.from(text || '')
    if (!chars.length) return opening ? '图片对话' : ''
    return chars.slice(0, 24).join('') + (chars.length > 24 ? '…' : '')
  })
  const conversationListVersion = ref(0)
  function applyConversationChange(id: string, action: string, title?: string) {
    if (id === activeConversationId.value) {
      if (action === 'rename' && title) savedTitle.value = { id, title }
      if (action === 'delete') {
        input.value = ''
        startConversation()
      }
    }
    conversationListVersion.value++
  }
  const savedTitle = ref<{ id: string; title: string }>()
  const activeTitle = computed(() => (savedTitle.value?.id === activeConversationId.value && savedTitle.value?.title)
    || firstLine.value || '新对话')
  watch([activeConversationId, firstLine, historyVersion, conversationListVersion], ([id, opening, version], _, cleanup) => {
    if (!id || (!opening && !version)) return
    let active = true
    let timer: ReturnType<typeof setTimeout>
    const until = Date.now() + 120_000
    cleanup(() => { active = false; clearTimeout(timer) })
    async function readTitle(key: string) {
      let retry = false
      try {
        const result = await fetchConversationTitle(key)
        if (!active) return
        if (result.title && (result.title_manual || !(opening && result.title === '新对话'))) savedTitle.value = { id: key, title: result.title }
        retry = result.title_pending || !result.title || (!version && result.title === '新对话')
      } catch { retry = true }
      if (active && retry && Date.now() < until) timer = setTimeout(() => void readTitle(key), 2500)
    }
    void readTitle(id)
  })
  const error = computed(() => failedSend.value?.error ?? localError.value ?? chat.value?.error as AiChatError | undefined)
  const manualAction = computed(() =>
    (chat.value?.messages[0]?.metadata as { manual_ai_action?: ManualAiAction } | undefined)?.manual_ai_action)
  const awaitingAction = computed(() => manualAction.value?.state === 'running' && !historyVersion.value)
  const canSend = computed(() => Boolean(input.value.trim() || images.attachments.value.length) && !images.reading.value
    && !(images.attachments.value.length && images.blocked.value) && !stopping.value && !forking.value
    && !restoring.value && !restoreError.value && !awaitingAction.value)
  const canStop = computed(() => isBusy.value || runActive.value || pendingToolCalls.value.length > 0 || stopping.value)
  const watchingActionJob = computed(() => manualAction.value?.state === 'waiting' && manualAction.value.job?.kind === 'image_preparation')

  // 只记住选择，不复制消息；消息与活动运行始终从服务端恢复。
  function rememberConversation(id: string | null): void {
    try {
      if (id) localStorage.setItem(selectionKey, id)
      else localStorage.removeItem(selectionKey)
    } catch { /* 存储不可用时仍允许当前标签页继续对话。 */ }
  }
  function finishRestore(): void {
    restored = true
    restoring.value = false
    restoreError.value = ''
  }
  function restoreConversation(): Promise<void> {
    if (restored || chat.value) return Promise.resolve()
    if (restoring.value && restorePromise) return restorePromise
    let id: string | null = null
    try { id = localStorage.getItem(selectionKey) } catch { /* 无可恢复选择。 */ }
    if (!id?.startsWith(GLOBAL_CHAT_CONVERSATION_PREFIX)) {
      finishRestore()
      return Promise.resolve()
    }
    const requestGeneration = ++generation
    restoring.value = true
    restoreError.value = ''
    restorePromise = (async () => {
      try {
        const detail = await fetchUiMessages(id)
        if (requestGeneration !== generation) return
        if (!detail?.ok || detail.conversation_id !== id || !Array.isArray(detail.messages)) {
          throw new Error('返回的对话记录不完整或与上次选择不一致')
        }
        openConversation(detail)
      } catch (cause) {
        if (requestGeneration !== generation) return
        if ((cause as AiChatError)?.code === 'CHAT_DELETED') {
          rememberConversation(null)
          finishRestore()
          return
        }
        restoreError.value = `恢复上次对话失败：${cause instanceof Error ? cause.message : String(cause)}`
      } finally {
        if (requestGeneration === generation) restoring.value = false
      }
    })()
    return restorePromise
  }

  function detachVisibilityListeners(): void {
    if (!localVisibilityCleanup) return
    const cleanup = localVisibilityCleanup
    localVisibilityCleanup = null
    if (activeVisibilityCleanup === cleanup) activeVisibilityCleanup = null
    cleanup()
  }
  function attachVisibilityListeners(): void {
    if (localVisibilityCleanup || typeof document === 'undefined') return
    activeVisibilityCleanup?.()
    const handleVisibilityChange = () => {
      const id = activeConversationId.value
      if (!id || !eventsWanted) return
      if (isDocumentHidden()) {
        if (eventSource || retryTimer) {
          clearTransport()
          pausedWhileHidden = true
        }
        return
      }
      if (pausedWhileHidden || (!eventSource && !retryTimer && !isBusy.value)) {
        pausedWhileHidden = false
        void resyncFromServer(id)
      }
    }
    const handlePageHide = () => { clearTransport() }
    document.addEventListener('visibilitychange', handleVisibilityChange)
    if (typeof window !== 'undefined') window.addEventListener('pagehide', handlePageHide)
    const cleanup = () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange)
      if (typeof window !== 'undefined') window.removeEventListener('pagehide', handlePageHide)
    }
    localVisibilityCleanup = cleanup
    activeVisibilityCleanup = cleanup
  }
  function clearTransport(): void {
    eventSource?.close()
    eventSource = null
    if (retryTimer) clearTimeout(retryTimer)
    retryTimer = undefined
  }
  function disconnectEvents(): void {
    eventsWanted = false
    pausedWhileHidden = false
    clearTransport()
    detachVisibilityListeners()
  }
  function scheduleResync(conversationId: string, delayMs: number, attempt = 0, force = false): void {
    if (retryTimer) clearTimeout(retryTimer)
    retryTimer = undefined
    if (activeConversationId.value !== conversationId) return
    eventsWanted = true
    attachVisibilityListeners()
    if (isDocumentHidden()) {
      pausedWhileHidden = true
      return
    }
    retryTimer = setTimeout(() => {
      retryTimer = undefined
      void resyncFromServer(conversationId, attempt, force)
    }, delayMs)
  }
  function clearNoticeTimer(): void {
    if (noticeTimer) {
      clearTimeout(noticeTimer)
      noticeTimer = undefined
    }
  }
  function notifyCommandFeedback(message: string, kind: 'success' | 'error' | 'info' = 'info'): void {
    clearNoticeTimer()
    receivedNotice.value = message
    if (message) {
      try {
        useAppStore().pushToast(message, kind)
      } catch {
        // 测试或无全局 Toast 环境保留输入框上方状态提示。
      }
      noticeTimer = setTimeout(() => {
        noticeTimer = undefined
        if (receivedNotice.value === message) receivedNotice.value = ''
      }, 5000)
    }
  }
  onScopeDispose(() => {
    clearNoticeTimer()
    disconnectEvents()
    detachStreams()
  })
  function connectEvents(conversationId: string, afterVersion = historyVersion.value, afterActive = runActive.value): void {
    if (activeConversationId.value !== conversationId) return
    clearTransport()
    eventsWanted = true
    attachVisibilityListeners()
    if (typeof EventSource === 'undefined') return
    if (isDocumentHidden()) {
      pausedWhileHidden = true
      return
    }
    pausedWhileHidden = false
    const source = new EventSource(conversationEventsUrl(conversationId, afterVersion, afterActive))
    eventSource = source
    source.onmessage = () => {
      if (eventSource !== source) return
      source.close()
      eventSource = null
      void resyncFromServer(conversationId)
    }
    source.onerror = () => {
      source.close()
      if (eventSource !== source) return
      eventSource = null
      if (isDocumentHidden()) {
        pausedWhileHidden = true
        return
      }
      scheduleResync(conversationId, 1000)
    }
  }
  async function resyncFromServer(conversationId: string, attempt = 0, force = false): Promise<void> {
    if (activeConversationId.value !== conversationId) return
    if (!force && !parallelActive.value && isBusy.value && (!receivedMessages.value.length || stopping.value)) {
      if (stopping.value) scheduleResync(conversationId, 500)
      return
    }
    const requestGeneration = ++generation
    try {
      const detail = await fetchUiMessages(conversationId)
      if (requestGeneration !== generation || chat.value?.id !== conversationId) return
      if ((detail.conversation_id && detail.conversation_id !== conversationId) || !Array.isArray(detail.messages)) {
        throw new Error('返回的对话记录不完整或与当前选择不一致')
      }
      if (detail.history_version < historyVersion.value) return
      // 原生流持有正在输出的消息；此时只同步等待列表，不用历史快照覆盖实时正文。
      receivedMessages.value = (detail.received_messages ?? []).filter(row => row.message_id !== directRunMessageId)
      pendingToolCalls.value = filterInFlightPending(conversationId, detail.pending_tool_calls)
      parallelReplies.value = (detail.parallel_replies ?? []).map(reply => ({
        ...reply,
        pending_tool_calls: filterInFlightPending(reply.conversation_id, reply.pending_tool_calls),
        run_active: reply.run_active || hasInFlightPending(reply.conversation_id),
      }))
      // 子任务断流后也保留已显示的正文，直到服务端交付终态或新的待办。
      for (const [scope, stream] of parallelStreams) {
        if (hasInFlightPending(scope) || stream.status === 'submitted' || stream.status === 'streaming') continue
        const reply = parallelReplies.value.find(item => item.conversation_id === scope)
        if (reply?.run_active && !reply.pending_tool_calls?.length && !reply.run_error) continue
        parallelStreams.delete(scope)
        liveAnswers.delete(scope)
      }
      if (!pendingInputIds.size) latestMessageId.value = detail.latest_message_id ?? latestMessageId.value
      if (parallelPolling.value) {
        scheduleResync(conversationId, 1000, 0, true)
      }
      if (isBusy.value) {
        if (receivedMessages.value.length && !parallelPolling.value) {
          connectEvents(conversationId, detail.history_version, !!detail.run_active)
          if (typeof EventSource === 'undefined') scheduleResync(conversationId, 2000)
        }
        return
      }
      runActive.value = (detail.run_active ?? false) || hasInFlightPending(conversationId)
      if (runActive.value && detail.run_status === 'cancelled') stopping.value = true
      if (stopping.value && runActive.value) {
        scheduleResync(conversationId, 2000)
        return
      }
      stopping.value = false
      if (!historyVersion.value && detail.history_version > 0 && manualAction.value) {
        rememberConversation(conversationId)
        conversationListVersion.value++
      }
      // 断流时最新正文仍可能只存在于 SDK。等待当前运行结束，或服务端明确进入待办。
      if (!detail.run_active || pendingToolCalls.value.length || detail.run_error) reconnecting.value = false
      if (!reconnecting.value) {
        liveAnswers.delete(conversationId)
        chat.value.messages = detail.messages
        localTurnStartedAt.value = ''
        codeProgress.value = {}
        liveImageBatches.value = {}
      }
      historyVersion.value = detail.history_version
      const lastStrategyMsg = detail.messages
        .slice()
        .reverse()
        .find(msg => msg.role === 'user' && Boolean((msg.metadata as Record<string, unknown> | undefined)?.sku_strategy))
      if (lastStrategyMsg) {
        skuStrategy.hydrateFromHistory(conversationId, (lastStrategyMsg.metadata as Record<string, unknown>).sku_strategy)
      }
      // POST 没收到响应时，只有本次消息 ID 的接收证据才能消除错误。
      const failed = failedSend.value
      const source = failed?.scope === conversationId ? detail : detail.parallel_replies?.find(row => row.conversation_id === failed?.scope)
      if (failed && source && (source.latest_message_id === failed.id
        || source.received_messages?.some(row => row.message_id === failed.id)
        || source.messages.some(row => (row.metadata as { user_message_id?: string })?.user_message_id === failed.id))) {
        if (sameDraft(failed.draft)) {
          input.value = ''
          images.clear()
        }
        failedSend.value = undefined
        rememberConversation(conversationId)
      }
      if (!failedSend.value && chat.value.error) chat.value.clearError()
      localError.value = detail.run_error ? Object.assign(new Error(detail.run_error.message), { code: detail.run_error.code }) : undefined
      receivedNotice.value = reconnecting.value ? '连接已中断，正在同步后台回复…' : ''
      if (!parallelPolling.value) connectEvents(conversationId, detail.history_version, !!detail.run_active)
      if (!parallelPolling.value && (watchingActionJob.value || hasExternalPending.value || (runActive.value && typeof EventSource === 'undefined'))) scheduleResync(conversationId, 2000)
    } catch (cause) {
      if (requestGeneration !== generation || activeConversationId.value !== conversationId) return
      if ((cause as AiChatError)?.code === 'CHAT_DELETED') {
        applyConversationChange(conversationId, 'delete')
        return
      }
      if (attempt < 3) scheduleResync(conversationId, 500 * 2 ** attempt, attempt + 1)
      else {
        if (stopping.value) {
          stopping.value = false
          receivedNotice.value = '停止请求已发送，暂时无法确认结果，请重试'
        }
        connectEvents(conversationId)
      }
    }
  }
  async function chatFetch(url: RequestInfo | URL, init?: RequestInit): Promise<Response> {
    const response = await accountFetch(url, init)
    if (response.status === 202) {
      const receipt = await response.json()
      const accepted = new Error(receipt.message) as AiChatError
      accepted.code = 'AI_CHAT_INPUT_ACCEPTED'
      throw accepted
    }
    if (response.ok) return response
    const payload = await response.json().catch(() => ({}))
    const failure = new Error(payload.error ?? `HTTP ${response.status}`) as AiChatError
    failure.code = payload.error_code
    failure.status = response.status
    throw failure
  }
  function createChat(conversationId: string, initial: UIMessage[], onFirstStream?: (stream: Chat<UIMessage>) => void): Chat<UIMessage> {
    let streamOpened = false
    let lastError: unknown
    async function transportFetch(url: RequestInfo | URL, init?: RequestInit): Promise<Response> {
      streamOpened = false
      lastError = undefined
      const response = await chatFetch(url, init)
      streamOpened = true
      onFirstStream?.(instance)
      onFirstStream = undefined
      return response
    }
    const instance: Chat<UIMessage> = new Chat<UIMessage>({
      id: conversationId, messages: initial,
      transport: new DefaultChatTransport({
        api: AI_CHAT_RUNS_PATH, credentials: 'same-origin', fetch: transportFetch,
        prepareSendMessagesRequest: async ({ id, messages: all, trigger, body }) => {
          const latest = all.at(-1)
          if (body?.messages) return { body: { id, trigger, ...body } }
          return { body: { id, trigger, queue_if_busy: true, messages: latest ? [latest] : [], ...body } }
        },
      }),
      onData: (part) => {
        if (chat.value !== instance || !part) return
        if (part.type === 'data-context-usage') {
          const payload = part.data as Partial<ContextUsageSnapshot> | undefined
          if (!payload || typeof payload.used_tokens !== 'number') return
          contextUsage.value = {
            used_tokens: Number(payload.used_tokens ?? 0),
            window_tokens: Number(payload.window_tokens ?? 0),
            resolved: Boolean(payload.resolved),
            fraction: Number(payload.fraction ?? 0),
          }
          return
        }
        if (part.type === 'data-image-batch') {
          const payload = part.data as Partial<LiveImageBatchHint> | undefined
          if (!payload || typeof payload.tool_call_id !== 'string' || !payload.tool_call_id || typeof payload.batch_id !== 'string' || !payload.batch_id.trim()) return
          const batchId = payload.batch_id.trim()
          const existing = liveImageBatches.value[payload.tool_call_id] ?? []
          if (existing.some(item => item.batch_id === batchId)) return
          liveImageBatches.value = {
            ...liveImageBatches.value,
            [payload.tool_call_id]: [
              ...existing,
              {
                tool_call_id: payload.tool_call_id,
                batch_id: batchId,
                ...(typeof payload.draft_id === 'string' && payload.draft_id.trim() ? { draft_id: payload.draft_id.trim() } : {}),
              },
            ],
          }
          return
        }
        if (part.type !== 'data-code-progress') return
        const payload = part.data as Partial<CodeProgressSnapshot> | undefined
        if (!payload || typeof payload.tool_call_id !== 'string' || !payload.tool_call_id) return
        codeProgress.value = {
          ...codeProgress.value,
          [payload.tool_call_id]: {
            tool_call_id: payload.tool_call_id,
            tool_name: String(payload.tool_name ?? ''),
            started: Number(payload.started ?? 0),
            completed: Number(payload.completed ?? 0),
            failed: Number(payload.failed ?? 0),
            active: Number(payload.active ?? 0),
            tools: Array.isArray(payload.tools) ? payload.tools : [],
            ...(Array.isArray(payload.fatal_errors) && payload.fatal_errors.length
              ? { fatal_errors: payload.fatal_errors }
              : {}),
          },
        }
      },
      onFinish: ({ message, isDisconnect, isError, isAbort, finishReason }) => {
        const streamError = lastError
        const opened = streamOpened
        streamOpened = false
        lastError = undefined
        const code = (streamError as AiChatError | undefined)?.code
        const accepted = code === 'AI_CHAT_INPUT_ACCEPTED' || code === AI_CHAT_TURN_ALREADY_ACCEPTED
        // 某些代理会直接结束响应，SDK 不会报网络错误，但仍有未闭合的文本或工具输入。
        const incomplete = !isError && !isAbort && !finishReason && message.parts.some(part =>
          'state' in part && (part.state === 'streaming' || part.state === 'input-streaming'))
        const disconnected = opened && (incomplete || isDisconnect || isStreamDisconnectError(streamError))
        if (accepted || disconnected) {
          // 流已建立后断连（如 network error / Load failed）只表示浏览器没收完输出，
          // 后台运行独立继续；立即清除流错误并回落至单次服务端重同步，避免对话框上方闪现或残留报错。
          instance.clearError()
        }
        if (isError && !opened && !accepted && instance.error) {
          failedBeforeStream.add(instance.error)
          return
        }
        if (chat.value !== instance || isAbort || stopping.value) return
        if (disconnected) {
          runActive.value = true
          reconnecting.value = true
          receivedNotice.value = '连接已中断，正在同步后台回复…'
        } else {
          codeProgress.value = {}
          liveImageBatches.value = {}
        }
        // 审批和问答由提交入口在移除在途标记后同步一次。
        if (!hasInFlightPending(conversationId)) void nextTick().then(() => {
          if (chat.value === instance && !stopping.value) return resyncFromServer(conversationId)
        })
      },
      onError: (cause) => {
        lastError = cause
      },
    })
    return instance
  }
  function detachStreams() {
    const previous = chat.value
    chat.value = null
    void previous?.stop()
    for (const stream of parallelStreams.values()) void stream.stop()
    parallelStreams.clear()
    liveAnswers.clear()
    pendingSubmissions.clear()
    inFlightPendingKeys = new Set()
    pendingInputIds.clear()
    failedSend.value = undefined
    reconnecting.value = false
  }
  function startConversation(keepSelection = false): string {
    finishRestore()
    detachStreams()
    images.clear()
    // 未发送的空白对话不在服务端存在；刷新后继续保持空白，不恢复上一段。
    if (!keepSelection) rememberConversation(null)
    localTurnStartedAt.value = ''
    disconnectEvents()
    generation++
    stopRequestVersion++
    const id = createChatConversationId()
    activeConversationId.value = id
    contextUsage.value = null
    historyVersion.value = 0
    pendingToolCalls.value = []
    attemptedDesktopLaunchKeys.clear()
    activeDesktopLaunch = null
    codeProgress.value = {}
    liveImageBatches.value = {}
    receivedMessages.value = []
    parallelReplies.value = []
    queueAction.value = ''
    clearNoticeTimer()
    receivedNotice.value = ''
    targetDraftIds.value = []
    localError.value = undefined
    stopping.value = false
    runActive.value = false
    latestMessageId.value = null
    directRunMessageId = null
    chat.value = createChat(id, [])
    connectEvents(id)
    return id
  }
  function startManualAction(title: string): string {
    const previous = activeConversationId.value
    if (previous && (input.value || images.attachments.value.length)) {
      inputDrafts.set(previous, { text: input.value, attachments: [...images.attachments.value], draftIds: [...targetDraftIds.value] })
    }
    const id = startConversation(true)
    input.value = ''
    floatingOpen.value = true
    latestMessageId.value = id
    runActive.value = true
    chat.value!.messages = [{
      id, role: 'user', parts: [{ type: 'text', text: title }],
      metadata: { manual_ai_action: { title, state: 'running' } satisfies ManualAiAction },
    }]
    if (typeof EventSource === 'undefined') scheduleResync(id, 300)
    return id
  }
  function finishManualAction(id: string, cause?: unknown): void {
    conversationListVersion.value++
    if (id !== activeConversationId.value) return
    if (cause && !historyVersion.value && chat.value?.messages[0]) {
      const message = chat.value.messages[0]
      const title = (message.metadata as { manual_ai_action: ManualAiAction }).manual_ai_action.title
      runActive.value = false
      chat.value.messages = [{
        ...message,
        metadata: { manual_ai_action: {
          title, state: 'unknown', message: cause instanceof Error ? cause.message : '暂时无法确认操作结果。',
        } satisfies ManualAiAction },
      }]
    }
    void resyncFromServer(id)
  }
  async function queueMessage(message: UIMessage, text: string, targetId?: string): Promise<void> {
    const currentId = activeConversationId.value
    if (!currentId) return
    const id = targetId ?? currentId
    const messageId = message.id
    const originalId = latestMessageId.value
    if (id === currentId) latestMessageId.value = messageId
    const requestVersion = stopRequestVersion
    pendingInputIds.add(messageId)
    // 请求到达时上一轮可能刚好结束。202 只更新队列，200 则交给本次请求的 SDK 实例继续显示。
    let opened = false
    const candidate = createChat(id, [], stream => {
      opened = true
      if (requestVersion !== stopRequestVersion || stopping.value) {
        void stream.stop()
        return
      }
      const main = id === currentId
      const previous = main ? chat.value : parallelStreams.get(id)
      const history = previous ? displayMessages(previous) : parallelReplies.value.find(item => item.conversation_id === id)?.messages ?? []
      stream.messages = [...history.filter(row => row.id !== messageId
        && (row.metadata as { user_message_id?: string })?.user_message_id !== messageId), message]
      liveAnswers.delete(id)
      void previous?.stop()
      if (main) {
        generation++
        disconnectEvents()
        directRunMessageId = messageId
        receivedMessages.value = receivedMessages.value.filter(row => row.message_id !== messageId)
        localTurnStartedAt.value = new Date().toISOString()
        reconnecting.value = false
        chat.value = stream
      } else {
        parallelInputIds.set(stream, messageId)
        parallelStreams.set(id, stream)
      }
    })
    try {
      await candidate.sendMessage(message, { body: userMessageBody(id) })
    } finally {
      pendingInputIds.delete(messageId)
    }
    if (requestVersion !== stopRequestVersion || stopping.value) return
    if (opened && id === currentId) return // 主会话由 onFinish 同步。
    if (!opened && candidate.error) {
      if (id === currentId && latestMessageId.value === messageId) latestMessageId.value = originalId
      throw candidate.error
    }
    if (id === currentId && !receivedMessages.value.some(row => row.message_id === messageId)) {
      receivedMessages.value.push({ message_id: messageId, text })
    }
    await resyncFromServer(currentId, 0, true)
  }
  function userMessageBody(id: string) {
    const selectedStrategy = skuStrategy.payloadFor(id)
    return {
      target_draft_ids: [...targetDraftIds.value],
      page_context: pageContext.snapshot(),
      ...(selectedStrategy ? { sku_strategy: selectedStrategy } : {}),
    }
  }
  function sameDraft(draft: DesktopChatState): boolean {
    return input.value === draft.text && !images.reading.value
      && draft.attachments.length === images.attachments.value.length
      && draft.attachments.every((item, i) => item === images.attachments.value[i])
  }
  function submitMessage(rawText: string, options: { startNew?: boolean } = {}): boolean {
    const startNew = options.startNew === true
    if (stopping.value || forking.value) return false
    if (!startNew) {
      if (!restored && !chat.value) void restoreConversation()
      if (restoring.value || restoreError.value || !canSend.value) return false
    } else {
      const hasContent = Boolean(rawText.trim() || images.attachments.value.length)
      if (!hasContent || images.reading.value || (images.attachments.value.length && images.blocked.value)) {
        return false
      }
    }
    const attachments = [...images.attachments.value]
    const files = attachments.map(item => item.part)
    const text = rawText.trim() || '请读取图片上的内容。'
    const handoffConversationId = startNew ? null : conversationLinkId.value
    const handoffDraftIds = startNew ? [] : targetDraftIds.value
    if (handoffModelOperation('global.chat', {
      target: floatingOpen.value ? undefined : '/aiWork' + (handoffConversationId ? `?conversation_id=${encodeURIComponent(handoffConversationId)}` : ''),
      state: { chat: { text: rawText, attachments, conversationId: handoffConversationId, floating: floatingOpen.value, draftIds: handoffDraftIds } },
    })) return false
    if (startNew || !chat.value) startConversation()
    const sendingConversationId = activeConversationId.value
    if (!sendingConversationId || !chat.value) return false
    const activeReply = !isBusy.value && !runActive.value && !pendingToolCalls.value.length
      ? parallelReplies.value.slice().reverse().find(reply => reply.run_active || reply.pending_tool_calls?.length)
      : undefined
    const scope = activeReply?.conversation_id ?? sendingConversationId
    const retry = failedSend.value
    const messageId = retry?.scope === scope && !retry.error.status && sameDraft(retry.draft) ? retry.id : crypto.randomUUID()
    const message: UIMessage = { id: messageId, role: 'user', parts: [...files, { type: 'text', text }] }
    failedSend.value = undefined
    skuStrategy.promoteNewToConversation(sendingConversationId)
    rememberConversation(activeConversationId.value)
    images.clear()
    input.value = ''
    clearNoticeTimer()
    receivedNotice.value = ''
    localError.value = undefined
    const instance = chat.value
    function restoreInput(error: AiChatError) {
      failedSend.value = { id: messageId, scope, draft: { text: rawText, attachments }, error }
      if (chat.value === instance && !input.value && !images.attachments.value.length && !images.reading.value) {
        input.value = rawText
        images.attachments.value = attachments
      }
    }
    if (isBusy.value || runActive.value || pendingToolCalls.value.length || parallelActive.value) {
      void queueMessage(message, text, activeReply?.conversation_id).catch(cause => {
        if (chat.value !== instance) return
        restoreInput(cause)
        void resyncFromServer(sendingConversationId, 0, true)
      })
    } else {
      // 作废发送前发起的历史读取，防止旧快照覆盖新一轮回复或误报排队。
      generation++
      disconnectEvents()
      localTurnStartedAt.value = new Date().toISOString()
      const originalId = latestMessageId.value
      latestMessageId.value = messageId
      void instance.sendMessage(message, { body: userMessageBody(sendingConversationId) }).then(() => {
        if (chat.value !== instance || !instance.error || !failedBeforeStream.has(instance.error)
          || instance.messages.at(-1)?.id !== messageId) return
        instance.messages = instance.messages.slice(0, -1)
        latestMessageId.value = originalId
        localTurnStartedAt.value = ''
        restoreInput(instance.error)
        if (!historyVersion.value && !instance.messages.length) rememberConversation(null)
        void resyncFromServer(sendingConversationId)
      })
    }
    return true
  }
  async function applyModelSwitch(modelId: string): Promise<boolean> {
    const result = await chatPreferences.switchModel(modelId)
    notifyCommandFeedback(result.message, result.ok ? 'success' : 'error')
    return result.ok
  }
  async function applyEffortSwitch(effort: ChatEffortValue): Promise<boolean> {
    const result = await chatPreferences.switchEffort(effort)
    notifyCommandFeedback(result.message, result.ok ? 'success' : 'error')
    return result.ok
  }
  async function executeModelCommand(arg: string): Promise<boolean> {
    const trimmed = arg.trim()
    if (!trimmed) {
      input.value = '/model '
      void chatPreferences.refresh({ force: true, silent: chatPreferences.loaded })
      return false
    }
    if (!chatPreferences.loaded) {
      const ok = await chatPreferences.refresh()
      if (!ok) {
        notifyCommandFeedback(chatPreferences.error || '读取对话模型列表失败，请重试', 'error')
        return false
      }
    }
    const resolution = chatPreferences.resolveModelArg(trimmed)
    if (resolution.status === 'auto') {
      return applyModelSwitch('')
    }
    if (resolution.status === 'matched') {
      return applyModelSwitch(resolution.model.id)
    }
    if (resolution.status === 'ambiguous') {
      const names = resolution.matches.slice(0, 4).map(model => model.name).join('、')
      notifyCommandFeedback(`匹配到多个模型：${names}，请输入更精确的名称或从列表中选择`, 'info')
      return false
    }
    notifyCommandFeedback(`未找到可用的对话模型「${trimmed}」，请输入 /model 查看可选模型`, 'error')
    return false
  }
  async function executeEffortCommand(arg: string): Promise<boolean> {
    const trimmed = arg.trim()
    if (!trimmed) {
      input.value = '/effort '
      void chatPreferences.refresh({ force: true, silent: chatPreferences.loaded })
      return false
    }
    if (!chatPreferences.loaded) {
      const ok = await chatPreferences.refresh()
      if (!ok) {
        notifyCommandFeedback(chatPreferences.error || '读取对话模型配置失败，请重试', 'error')
        return false
      }
    }
    const resolution = chatPreferences.resolveEffortArg(trimmed)
    if (resolution.status === 'matched') {
      return applyEffortSwitch(resolution.option.value)
    }
    if (resolution.status === 'ambiguous') {
      const values = resolution.matches.map(option => option.value).join('、')
      notifyCommandFeedback(`匹配到多个思考深度：${values}，请输入更精确的级别`, 'info')
      return false
    }
    if (resolution.status === 'unsupported') {
      notifyCommandFeedback(resolution.reason, 'error')
      return false
    }
    const enabled = chatPreferences.effortOptions.filter(option => option.enabled)
    if (!enabled.length) {
      notifyCommandFeedback(chatPreferences.effortUnavailableReason || '当前模型暂不支持思考深度设置。', 'error')
      return false
    }
    notifyCommandFeedback(
      `无效的思考深度「${trimmed}」，可选：${enabled.map(option => option.value).join('、')}`,
      'error',
    )
    return false
  }
  function commandContext(): ChatCommandContext {
    return {
      isBusy: canStop.value,
      hasAttachments: images.attachments.value.length > 0,
      openResume,
      startConversation,
      sendInNewConversation: (text: string) => submitMessage(text, { startNew: true }),
      stopStreaming,
      refreshHistory,
      switchModel: executeModelCommand,
      switchEffort: executeEffortCommand,
    }
  }
  function sendMessage(): void {
    if (stopping.value || forking.value) return
    const command = matchChatCommand(input.value)
    if (command && command.command.available(commandContext())) {
      const submittedInput = input.value
      const result = command.command.execute(commandContext(), command.arg)
      if (result instanceof Promise) {
        void result.then((consumed) => {
          if (consumed && input.value === submittedInput) input.value = ''
        })
      } else if (result) {
        input.value = ''
      }
      return
    }
    submitMessage(input.value)
  }
  function stopStreaming(): void {
    const id = activeConversationId.value
    const instance = chat.value
    const messageId = latestMessageId.value ?? instance?.messages.slice().reverse().find(message => message.role === 'user')?.id
    if (!id || !instance || !messageId || stopping.value) return
    stopping.value = true
    runActive.value = true
    localError.value = undefined
    receivedNotice.value = '正在停止…'
    disconnectEvents()
    generation++
    stopRequestVersion++
    // 后端取消独立于浏览器断流；即使发送请求尚未到达，也按消息 ID 阻止启动。
    const cancellation = cancelChatRun(id, messageId)
    void instance.stop()
    void cancellation.then(() => {
      if (chat.value === instance) void resyncFromServer(id)
    }).catch(cause => {
      if (chat.value !== instance) return
      stopping.value = false
      localError.value = cause
      receivedNotice.value = '停止请求失败，请重试'
      reconnecting.value = true
      connectEvents(id)
      scheduleResync(id, 500)
    })
  }
  async function withOptimisticPendingRemoval(scope: string, callId: string, run: () => Promise<void>) {
    const root = activeConversationId.value
    const owner = chat.value
    if (!root) throw new Error('当前对话已关闭')
    const key = pendingKey(scope, callId)
    const pending = inFlightPendingKeys
    const isMain = scope === root
    const removedMain = isMain ? pendingToolCalls.value.find(call => call.tool_call_id === callId) : undefined
    const previousRunActive = runActive.value
    const targetReply = !isMain ? parallelReplies.value.find(reply => reply.conversation_id === scope) : undefined
    const removedParallel = targetReply?.pending_tool_calls?.find(call => call.tool_call_id === callId)
    const previousParallelActive = targetReply?.run_active

    inFlightPendingKeys.add(key)
    if (isMain && removedMain) {
      pendingToolCalls.value = pendingToolCalls.value.filter(call => call.tool_call_id !== callId)
      if (!pendingToolCalls.value.some(call => call.kind === 'approval' || call.kind === 'input')) {
        runActive.value = true
      }
    } else if (targetReply && removedParallel) {
      const remaining = (targetReply.pending_tool_calls ?? []).filter(call => call.tool_call_id !== callId)
      parallelReplies.value = parallelReplies.value.map(reply => reply.conversation_id !== scope ? reply : {
        ...reply,
        pending_tool_calls: remaining,
        run_active: reply.run_active || !remaining.some(call => call.kind === 'approval' || call.kind === 'input'),
      })
    }

    // 同一 SDK 实例一次只能消费一条流。独立任务之间仍可同时提交。
    const previous = pendingSubmissions.get(scope)
    const requestVersion = stopRequestVersion
    const submission = (async () => {
      if (previous) await previous.catch(() => {})
      if (chat.value === owner && requestVersion === stopRequestVersion) await run()
    })()
    pendingSubmissions.set(scope, submission)
    try {
      await submission
    } catch (cause) {
      if (chat.value === owner) {
        if (isMain && removedMain && !pendingToolCalls.value.some(call => call.tool_call_id === callId)) {
          pendingToolCalls.value = [...pendingToolCalls.value, removedMain]
          runActive.value = previousRunActive
        } else if (removedParallel) {
          parallelReplies.value = parallelReplies.value.map(reply => {
            if (reply.conversation_id !== scope) return reply
            const calls = reply.pending_tool_calls ?? []
            if (calls.some(call => call.tool_call_id === callId)) return reply
            return { ...reply, pending_tool_calls: [...calls, removedParallel], run_active: previousParallelActive }
          })
        }
      }
      throw cause
    } finally {
      if (pending === inFlightPendingKeys) {
        if (pendingSubmissions.get(scope) === submission) pendingSubmissions.delete(scope)
        inFlightPendingKeys.delete(key)
        if (!stopping.value) await resyncFromServer(root, 0, true)
      }
    }
  }
  async function submitPending(scope: string, message: UIMessage, answerTo?: string, approvalToken?: string) {
    const main = scope === activeConversationId.value
    const reply = parallelReplies.value.find(item => item.conversation_id === scope)
    const instance = main ? chat.value : createChat(scope, reply?.messages ?? [])
    if (!instance) throw new Error('当前对话已关闭')
    const originalId = latestMessageId.value
    if (!main) parallelStreams.set(scope, instance)
    const last = instance.messages.at(-1)
    if (answerTo && last?.role === 'assistant') {
      liveAnswers.set(scope, {
        message: { ...message, metadata: { ai_turn: { started_at: new Date().toISOString() } } },
        assistantId: last.id, offset: last.parts.length,
      })
    }
    if (main) {
      generation++
      disconnectEvents()
      if (answerTo) latestMessageId.value = message.id
    }
    try {
      // 仅把单项决定发给后端。SDK 保留工具所在的 assistant，直接消费该 POST 的 SSE。
      await instance.sendMessage(undefined, {
        headers: approvalToken ? { 'X-Approval-Token': approvalToken } : undefined,
        body: { messages: [message], answer_to: answerTo },
      })
      if (instance.error && failedBeforeStream.has(instance.error)) {
        const cause = instance.error
        instance.clearError()
        throw cause
      }
    } catch (cause) {
      if (chat.value === instance || parallelStreams.get(scope) === instance) {
        if (main && latestMessageId.value === message.id) latestMessageId.value = originalId
        if (!main) parallelStreams.delete(scope)
        liveAnswers.delete(scope)
      }
      throw cause
    }
  }
  function answerQuestion(scope: string, callId: string, text: string) {
    return withOptimisticPendingRemoval(scope, callId, () => submitPending(
      scope, { id: crypto.randomUUID(), role: 'user', parts: [{ type: 'text', text }] }, callId,
    ))
  }
  async function submitApproval(scope: string, messages: UIMessage[], id: string, approved: boolean, reason?: string) {
    const owner = chat.value
    const requestVersion = stopRequestVersion
    for (const message of messages) {
      const part = message.parts.find(part => 'state' in part && part.state === 'approval-requested' && part.approval.id === id)
      if (!part || !('state' in part) || part.state !== 'approval-requested') continue
      const callId = 'toolCallId' in part ? String(part.toolCallId) : id
      await withOptimisticPendingRemoval(scope, callId, async () => {
        // 只交给 SDK 当前一项，其他待办不随本次决定提交。
        const decision = new Chat<UIMessage>({ id: scope, messages: [{ ...message, parts: [part] }] })
        await decision.addToolApprovalResponse({ id, approved, reason })
        const { data } = await apiClient.get<{ approvalToken: string }>('/api/state?view=settings')
        if (chat.value !== owner || stopping.value || requestVersion !== stopRequestVersion) return
        await submitPending(scope, decision.messages[0], undefined, data.approvalToken)
      })
      return
    }
    throw new Error('这项审批已失效，请查看当前待办。')
  }
  function respondToApproval(id: string, approved: boolean, reason?: string) {
    if (!chat.value) throw new Error('当前对话已关闭')
    return submitApproval(chat.value.id, chat.value.messages, id, approved, reason)
  }
  function openConversation(detail: AiWorkUiMessagesResponse): void {
    detachStreams()
    rememberConversation(detail.conversation_id)
    localTurnStartedAt.value = ''
    images.clear()
    const id = detail.conversation_id
    const storedInput = inputDrafts.get(id)
    if (storedInput) {
      input.value = storedInput.text
      images.attachments.value = storedInput.attachments
      inputDrafts.delete(id)
    }
    // 页面已校验响应并确认仍选中该会话；打开只绑定历史，不提交模型请求。
    generation++
    disconnectEvents()
    stopRequestVersion++
    activeConversationId.value = id
    contextUsage.value = null
    chat.value = createChat(id, detail.messages)
    historyVersion.value = detail.history_version
    runActive.value = detail.run_active ?? false
    stopping.value = Boolean(runActive.value && detail.run_status === 'cancelled')
    latestMessageId.value = detail.latest_message_id ?? null
    pendingToolCalls.value = detail.pending_tool_calls ?? []
    attemptedDesktopLaunchKeys.clear()
    activeDesktopLaunch = null
    codeProgress.value = {}
    liveImageBatches.value = {}
    localError.value = detail.run_error ? Object.assign(new Error(detail.run_error.message), { code: detail.run_error.code }) : undefined
    targetDraftIds.value = storedInput?.draftIds ?? []
    directRunMessageId = null
    receivedMessages.value = detail.received_messages ?? []
    queueAction.value = ''
    parallelReplies.value = detail.parallel_replies ?? []
    receivedNotice.value = ''
    const lastStrategyMsg = detail.messages
      .slice()
      .reverse()
      .find(msg => msg.role === 'user' && Boolean((msg.metadata as Record<string, unknown> | undefined)?.sku_strategy))
    if (lastStrategyMsg) {
      skuStrategy.hydrateFromHistory(id, (lastStrategyMsg.metadata as Record<string, unknown>).sku_strategy)
    }
    finishRestore()
    connectEvents(id)
    if (runActive.value || parallelPolling.value || hasExternalPending.value || watchingActionJob.value) scheduleResync(id, 200)
  }
  function estimatePackageDimensions(
    draftId: string,
    skuIds: string[],
    markets: string[],
    missingWeightIds: string[] = [],
  ): void {
    startConversation()
    targetDraftIds.value = [draftId]
    const sizeSet = [...new Set(skuIds.filter(Boolean))]
    const weightSet = [...new Set(missingWeightIds.filter(Boolean))]
    const marketText = markets.length ? markets.join('、') : '已选市场'
    const sameScope = sizeSet.length > 0 && sizeSet.length === weightSet.length && sizeSet.every(id => weightSet.includes(id))
    const missingDesc = sameScope
      ? `下列 SKU 缺失的尺寸与重量：${sizeSet.join('、')}`
      : [
          sizeSet.length ? `缺失尺寸的 SKU：${sizeSet.join('、')}` : '',
          weightSet.length ? `缺失重量的 SKU：${weightSet.join('、')}` : '',
        ].filter(Boolean).join('；')
    input.value = `请核查草稿 ${draftId} 中${missingDesc}。请先查原图和规格资料，读到明确产品本体尺寸或净重时优先补齐产品本体资料。逐款核实售卖内容和装箱方式，选择包材和计算方式，核对派生值后估算缺失的外包装尺寸与毛重区间。请按已保存的核价设置一次比较${marketText}的物流档位影响，列出产品尺寸、包装区间和建议值供我确认。`
    floatingOpen.value = true
    sendMessage()
  }
  function restoreDesktopInput(state: DesktopChatState): void {
    input.value = state.text
    images.attachments.value = state.attachments
    targetDraftIds.value = state.draftIds || []
    floatingOpen.value = state.floating === true
  }
  function prepareDrafts(ids: string[], goal = '准备所选草稿，复用已有资料，完成可执行的准备工作并按草稿汇报剩余问题。'): void {
    if (!ids.length || ids.length > MAX_CHAT_DRAFT_IDS) return
    startConversation()
    targetDraftIds.value = [...new Set(ids)]
    input.value = `${goal}\n本次仅准备草稿，共 ${targetDraftIds.value.length} 份，包含共用主图和 SKU 套图生成。手动修改过的图片先确认保留或重做，原图保留。`
    floatingOpen.value = true
    sendMessage()
  }
  async function forkConversation(messageId: string): Promise<void> {
    const id = activeConversationId.value
    const instance = chat.value
    if (!id || canStop.value || forking.value) return
    forking.value = true
    localError.value = undefined
    try {
      const detail = await forkChatConversation(id, messageId)
      if (chat.value === instance) {
        openConversation(detail)
      }
    } catch (cause) {
      if (chat.value === instance) localError.value = cause as AiChatError
    } finally { forking.value = false }
  }
  function refreshHistory(): void {
    if (activeConversationId.value) void resyncFromServer(activeConversationId.value)
  }
  async function actOnQueue(id: string, messageId: string, action: 'send' | 'delete') {
    const currentId = activeConversationId.value
    const instance = chat.value
    if (!currentId || queueAction.value) return
    queueAction.value = messageId
    localError.value = undefined
    try {
      await updateQueuedMessage(id, messageId, action)
      if (chat.value === instance) await resyncFromServer(currentId, 0, true)
    } catch (cause) {
      if (chat.value === instance) {
        await resyncFromServer(currentId, 0, true)
        if (chat.value === instance) localError.value = cause as AiChatError
      }
    } finally {
      if (chat.value === instance) queueAction.value = ''
    }
  }
  async function stopParallelReply(reply: AiWorkUiMessagesResponse) {
    const id = activeConversationId.value
    const stream = parallelStreams.get(reply.conversation_id)
    const messageId = liveAnswers.get(reply.conversation_id)?.message.id
      ?? (stream && parallelInputIds.get(stream)) ?? reply.latest_message_id
    if (!id || !messageId) return
    void stream?.stop()
    try {
      await cancelChatRun(reply.conversation_id, messageId)
      await resyncFromServer(id, 0, true)
    } catch (cause) {
      if (activeConversationId.value === id) localError.value = cause as AiChatError
    }
  }
  async function respondToParallelApproval(reply: AiWorkUiMessagesResponse, id: string, approved: boolean) {
    await submitApproval(reply.conversation_id, reply.messages, id, approved)
  }
  async function triggerDesktopLaunchForGroup(scope: string, callIds: string[], force = false): Promise<void> {
    if (!callIds.length) return
    if (hasLocalOperations()) {
      try {
        await resolveDesktopToolCalls(scope, 'bind', callIds)
      } catch {
        // 桌面连接暂不可用时保留等待，由用户重试或后端超时结算。
      }
      if (activeConversationId.value) void resyncFromServer(activeConversationId.value, 0, true)
      return
    }
    if (!force && isDocumentHidden()) return
    const rootId = activeConversationId.value || scope
    activeDesktopLaunch = { scope, callIds: [...callIds], requestId: '' }
    await launchDesktop({
      target: `/aiWork?conversation_id=${encodeURIComponent(rootId)}`,
      state: { desktopTools: { conversation_id: scope, tool_call_ids: [...callIds] } },
    })
    const current = desktopLaunch.value
    if (activeDesktopLaunch?.scope === scope) {
      activeDesktopLaunch = { ...activeDesktopLaunch, requestId: current?.requestId || '' }
    }
    if (current?.status === 'error') {
      await cancelDesktopWait(scope, callIds, current.error || '未能启动桌面端。')
    }
  }
  async function retryDesktopLaunchForPending(scope: string, callIds: string[]): Promise<void> {
    if (!hasLocalOperations() && activeDesktopLaunch?.scope === scope && desktopLaunch.value?.url && desktopLaunch.value.status !== 'error') {
      await retryDesktopLaunch()
      return
    }
    await triggerDesktopLaunchForGroup(scope, callIds, true)
  }
  async function cancelDesktopWait(scope: string, callIds: string[], reason = '未能启动桌面端（已取消等待）。'): Promise<void> {
    const root = activeConversationId.value
    if (activeDesktopLaunch?.scope === scope) {
      activeDesktopLaunch = null
      dismissDesktopLaunch()
    }
    try {
      await resolveDesktopToolCalls(scope, 'fail', callIds, reason)
    } catch (cause) {
      if (activeConversationId.value === root) {
        localError.value = cause instanceof Error ? cause as AiChatError : new Error('取消等待桌面端失败，请重试')
      }
      throw cause
    } finally {
      if (root && activeConversationId.value === root) {
        await resyncFromServer(root, 0, true)
      }
    }
  }
  watch(pendingDesktopGroups, groups => {
    const liveKeys = new Set<string>()
    for (const group of groups) {
      for (const call of group.calls) liveKeys.add(`${group.scope}:${call.tool_call_id}`)
      if (!hasLocalOperations() && isDocumentHidden()) continue
      const unattempted = group.calls.filter(call => !attemptedDesktopLaunchKeys.has(`${group.scope}:${call.tool_call_id}`))
      if (unattempted.length) {
        for (const call of group.calls) attemptedDesktopLaunchKeys.add(`${group.scope}:${call.tool_call_id}`)
        void triggerDesktopLaunchForGroup(group.scope, group.calls.map(call => call.tool_call_id))
      }
    }
    for (const key of Array.from(attemptedDesktopLaunchKeys)) {
      if (!liveKeys.has(key)) attemptedDesktopLaunchKeys.delete(key)
    }
    if (activeDesktopLaunch && !groups.some(group => group.scope === activeDesktopLaunch!.scope)) {
      activeDesktopLaunch = null
    }
  }, { immediate: true })
  watch(() => desktopLaunch.value, current => {
    if (!activeDesktopLaunch || !current || current.status !== 'error') return
    if (activeDesktopLaunch.requestId && current.requestId && current.requestId !== activeDesktopLaunch.requestId) return
    const { scope, callIds } = activeDesktopLaunch
    activeDesktopLaunch = null
    if (pendingDesktopGroups.value.some(group => group.scope === scope)) {
      void cancelDesktopWait(scope, callIds, current.error || '未能启动桌面端。')
    }
  })
  function clearError(): void { failedSend.value = undefined; localError.value = undefined; chat.value?.clearError() }
  return { images, resumeOpen, openResume, activeTitle, conversationListVersion, applyConversationChange, activeConversationId, conversationLinkId, chat, input, floatingOpen, historyVersion, stopping, canStop, status, messages,
    error, isBusy, isRunning, canSend, pendingToolCalls, pendingDesktopGroups, pendingUserActionsCount, codeProgress, liveImageBatches, contextUsage, receivedNotice, receivedMessages, startConversation,
    restoring, restoreError, restoreConversation, actOnQueue, queueAction, queueRows, parallelReplies, parallelMessages, stopParallelReply, respondToParallelApproval,
    sendMessage, stopStreaming, respondToApproval, answerQuestion, retryDesktopLaunchForPending, cancelDesktopWait, clearError, openConversation, connectEvents, disconnectEvents,
    prepareDrafts, estimatePackageDimensions, restoreDesktopInput, refreshHistory, startManualAction, finishManualAction, forking, forkConversation,
    applyModelSwitch, applyEffortSwitch,
    openFloating: () => { floatingOpen.value = true; if (!restoreError.value) void restoreConversation() }, closeFloating: () => { floatingOpen.value = false } }
})
