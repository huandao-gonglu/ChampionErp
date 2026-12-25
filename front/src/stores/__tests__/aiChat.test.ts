import { AI_CHAT_SELECTION_KEY } from '@/stores/aiChat'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AiWorkUiMessagesResponse } from '@/types/aiWork'
import { useAiChatStore } from '../aiChat'
import { apiClient } from '@/api/client'
import { useAiPageContextStore } from '../aiPageContext'
import { setOperationAvailability } from '@/utils/desktop'
import * as desktopHandoff from '@/utils/desktopHandoff'

beforeEach(() => localStorage.removeItem(AI_CHAT_SELECTION_KEY))

const encoder = new TextEncoder()

const mocks = vi.hoisted(() => ({
  fetchUiMessages: vi.fn(),
  cancelChatRun: vi.fn(),
  forkChatConversation: vi.fn(),
  resolveDesktopToolCalls: vi.fn(),
}))

vi.mock('@/api/aiWork', () => ({
  AI_CHAT_RUNS_PATH: '/api/v1/ai-chat/runs',
  conversationEventsUrl: (conversationId: string, afterHistoryVersion: number) => (
    `/api/v1/ai-work/conversations/${conversationId}/events`
    + `?after_history_version=${Math.max(0, Math.floor(afterHistoryVersion))}`
  ),
  fetchUiMessages: mocks.fetchUiMessages,
  cancelChatRun: mocks.cancelChatRun,
  forkChatConversation: mocks.forkChatConversation,
  resolveDesktopToolCalls: mocks.resolveDesktopToolCalls,
}))


function encodedChunk(payload: Record<string, unknown> | '[DONE]'): Uint8Array {
  const value = payload === '[DONE]' ? payload : JSON.stringify(payload)
  return encoder.encode(`data: ${value}\n\n`)
}

class FakeEventSource {
  static instances: FakeEventSource[] = []
  static CONNECTING = 0
  static OPEN = 1
  static CLOSED = 2

  readyState = FakeEventSource.OPEN
  onmessage: ((event: MessageEvent) => void) | null = null
  onerror: (() => void) | null = null
  url: string

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  close(): void {
    this.readyState = FakeEventSource.CLOSED
  }

  emit(data: Record<string, unknown>): void {
    this.onmessage?.({ data: JSON.stringify(data) } as MessageEvent)
  }
}

describe('对话分支', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.stubGlobal('EventSource', FakeEventSource)
    mocks.forkChatConversation.mockReset()
  })
  afterEach(() => { useAiChatStore().disconnectEvents(); vi.unstubAllGlobals() })

  it('打开分支不发送模型请求，重复点击只提交一次并保留未发送的输入', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const store = useAiChatStore()
    const source = store.startConversation()
    store.input = '待发送的问题'
    let resolve!: (detail: AiWorkUiMessagesResponse) => void
    mocks.forkChatConversation.mockImplementation(() => new Promise<AiWorkUiMessagesResponse>(done => { resolve = done }))
    const pending = store.forkConversation('reply')
    await store.forkConversation('reply')
    store.sendMessage()
    expect(mocks.forkChatConversation).toHaveBeenCalledTimes(1)
    expect(mocks.forkChatConversation).toHaveBeenCalledWith(source, 'reply')
    expect(fetch).not.toHaveBeenCalled()
    resolve({ ok: true, conversation_id: 'branch', messages: [{ id: 'reply', role: 'assistant', parts: [{ type: 'text', text: '已有回答' }] }],
      history_version: 1, created_at: '', updated_at: '' })
    await pending
    expect(store.activeConversationId).toBe('branch')
    expect(store.messages[0]?.parts).toEqual([{ type: 'text', text: '已有回答' }])
    expect(store.input).toBe('待发送的问题')
    expect(fetch).not.toHaveBeenCalled()
    expect(store.forking).toBe(false)
  })

  it('分支失败保留原对话，迟到的分支响应不抢占新对话', async () => {
    const store = useAiChatStore()
    const source = store.startConversation()
    mocks.forkChatConversation.mockRejectedValueOnce(new Error('分支创建失败'))
    await store.forkConversation('reply')
    expect(store.activeConversationId).toBe(source)
    expect(store.error?.message).toBe('分支创建失败')
    let resolve!: (detail: AiWorkUiMessagesResponse) => void
    mocks.forkChatConversation.mockImplementation(() => new Promise<AiWorkUiMessagesResponse>(done => { resolve = done }))
    const pending = store.forkConversation('reply')
    const newId = store.startConversation()
    resolve({ ok: true, conversation_id: 'branch', messages: [], history_version: 1, created_at: '', updated_at: '' })
    await pending
    expect(store.activeConversationId).toBe(newId)
  })
})

describe('当前对话待办', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    mocks.fetchUiMessages.mockReset()
    vi.stubGlobal('EventSource', FakeEventSource)
  })
  afterEach(() => { useAiChatStore().disconnectEvents(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

  it.each(['input', 'approval', 'parallel'] as const)('待办 %s 复用工具上下文消费增量，结束后才读取完整历史', async kind => {
    const store = useAiChatStore()
    const id = store.startConversation()
    const approval = kind === 'approval'
    const tool = approval ? 'publish' : 'request_user_input'
    const target: AiWorkUiMessagesResponse = {
      ok: true, conversation_id: kind === 'parallel' ? 'child' : id, history_version: 2,
      created_at: '', updated_at: '', latest_message_id: 'q1',
      messages: [
        { id: 'q1', role: 'user', parts: [{ type: 'text', text: '准备草稿' }] },
        { id: 'pending', role: 'assistant', parts: [{
          type: `tool-${tool}` as const, toolCallId: 'c1', input: {},
          ...(approval ? { state: 'approval-requested' as const, approval: { id: 'c1' } } : { state: 'input-available' as const }),
        }] },
      ],
      pending_tool_calls: [{ kind: approval ? 'approval' : 'input', tool_call_id: 'c1', tool_name: tool, summary: '待处理' }],
    }
    store.openConversation(kind === 'parallel'
      ? { ...target, conversation_id: id, pending_tool_calls: [], messages: [], parallel_replies: [target] }
      : target)
    vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { approvalToken: 'token' } })
    let stream!: ReadableStreamDefaultController<Uint8Array>
    const body = new ReadableStream<Uint8Array>({ start(c) { stream = c } })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body, { headers: { 'x-vercel-ai-ui-message-stream': 'v1' } })))
    store.input = '保留草稿'
    const pending = approval ? store.respondToApproval('c1', true) : store.answerQuestion(target.conversation_id, 'c1', '蓝色')
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1))
    const request = JSON.parse(String(vi.mocked(fetch).mock.calls[0]?.[1]?.body))
    expect(request.messages).toHaveLength(1)
    expect(request.id).toBe(target.conversation_id)
    expect(request.queue_if_busy).toBeUndefined()
    stream.enqueue(encodedChunk({ type: 'start' }))
    stream.enqueue(encodedChunk({ type: 'tool-output-available', toolCallId: 'c1', output: { ok: true } }))
    stream.enqueue(encodedChunk({ type: 'start-step' }))
    stream.enqueue(encodedChunk({ type: 'text-start', id: 'a' }))
    stream.enqueue(encodedChunk({ type: 'text-delta', id: 'a', delta: '已收到' }))
    const visible = () => kind === 'parallel' ? store.parallelMessages.child : store.messages
    await vi.waitFor(() => expect(visible()?.at(-1)?.parts.at(-1)).toMatchObject({ text: '已收到', state: 'streaming' }))
    expect(visible()[1].parts[0]).toMatchObject({ toolCallId: 'c1', state: 'output-available' })
    if (!approval) expect(visible().at(-2)?.parts[0]).toMatchObject({ text: '蓝色' })
    expect(store.input).toBe('保留草稿')
    expect(mocks.fetchUiMessages).not.toHaveBeenCalled()
    mocks.fetchUiMessages.mockResolvedValueOnce({ ...target, conversation_id: id, history_version: 3, pending_tool_calls: [], run_active: false })
    stream.enqueue(encodedChunk({ type: 'text-end', id: 'a' }))
    stream.enqueue(encodedChunk({ type: 'finish' }))
    stream.enqueue(encodedChunk('[DONE]'))
    stream.close()
    await pending
    expect(mocks.fetchUiMessages).toHaveBeenCalledTimes(1)
    expect(store.isRunning).toBe(false)
    expect(store.historyVersion).toBe(3)
    expect(store.parallelMessages).toEqual({})
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('连续回答同一会话中的两个问题，等待上一条接收后再用同一 SDK 发送', async () => {
    const store = useAiChatStore()
    const id = store.startConversation()
    const questions = ['color', 'count'].map(key => ({
      kind: 'input' as const, tool_name: 'request_user_input', tool_call_id: key, summary: key,
    }))
    const detail: AiWorkUiMessagesResponse = {
      ok: true, conversation_id: id, history_version: 2, created_at: '', updated_at: '',
      messages: [{ id: 'ask', role: 'assistant', parts: questions.map(q => ({
        type: 'tool-request_user_input', state: 'input-available' as const, toolCallId: q.tool_call_id, input: {},
      })) }],
      pending_tool_calls: questions,
    }
    store.openConversation(detail)
    let accept!: (reply: Response) => void
    const post = vi.fn().mockImplementationOnce(() => new Promise<Response>(resolve => { accept = resolve }))
      .mockResolvedValueOnce(new Response('{}', { status: 202 }))
    vi.stubGlobal('fetch', post)
    mocks.fetchUiMessages.mockResolvedValue({ ...detail, history_version: 3, pending_tool_calls: [] })
    const first = store.answerQuestion(id, 'color', '蓝色')
    const second = store.answerQuestion(id, 'count', '12')
    expect(store.pendingToolCalls).toEqual([])
    await vi.waitFor(() => expect(post).toHaveBeenCalledOnce())
    accept(new Response('{}', { status: 202 }))
    await Promise.all([first, second])
    expect(post.mock.calls.map(call => JSON.parse(call[1].body).answer_to)).toEqual(['color', 'count'])
    expect(store.isRunning).toBe(false)
    expect(store.error).toBeUndefined()
  })

  it('按来源逐项提交原生审批和问题回复，主输入框保留草稿', async () => {
    const store = useAiChatStore()
    const root = store.startConversation()
    const reply: AiWorkUiMessagesResponse = {
      ok: true, conversation_id: 'parallel', history_version: 2, created_at: '', updated_at: '',
      messages: [{ id: 'pending', role: 'assistant', parts: ['one', 'two'].map(id => ({
        type: 'tool-publish', state: 'approval-requested', toolCallId: id, input: { draft: id }, approval: { id },
      })) }],
    }
    const fetchMock = vi.fn().mockImplementation(async () => new Response('{}', { status: 202 }))
    vi.stubGlobal('fetch', fetchMock)
    vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { approvalToken: 'token' } })
    mocks.fetchUiMessages.mockResolvedValue({ history_version: 2, messages: [], parallel_replies: [reply] })
    store.input = '稍后再发送'
    await store.respondToParallelApproval(reply, 'two', false)
    const approval = fetchMock.mock.calls[0][1]
    expect(approval.headers.get('X-Approval-Token')).toBe('token')
    const submitted = JSON.parse(approval.body)
    expect(submitted.id).toBe('parallel')
    expect(submitted.messages[0].parts).toEqual([{ type: 'tool-publish', state: 'approval-responded',
      toolCallId: 'two', input: { draft: 'two' }, approval: { id: 'two', approved: false } }])
    await store.answerQuestion(root, 'question', '蓝色')
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toMatchObject({
      id: root, answer_to: 'question', messages: [{ role: 'user', parts: [{ type: 'text', text: '蓝色' }] }],
    })
    expect(store.input).toBe('稍后再发送')
    expect(store.activeConversationId).toBe(root)
  })

  it('点击批准后立即移除待办并切换为运行中，在途同步不闪回，失败时自动恢复待办', async () => {
    const store = useAiChatStore()
    const root = store.startConversation()
    store.openConversation({
      ok: true,
      conversation_id: root,
      history_version: 2,
      created_at: '',
      updated_at: '',
      run_active: false,
      messages: [{
        id: 'pending',
        role: 'assistant',
        parts: [{
          type: 'tool-draft_package_estimates_confirm',
          state: 'approval-requested',
          toolCallId: 'est-1',
          input: { draft_id: 'draft-1' },
          approval: { id: 'est-1' },
        }],
      }],
      pending_tool_calls: [{
        tool_call_id: 'est-1',
        tool_name: 'draft_package_estimates_confirm',
        kind: 'approval',
        summary: '确认包装尺寸估算',
      }],
    })

    let resolveToken!: (value: { data: { approvalToken: string } }) => void
    const getSpy = vi.spyOn(apiClient, 'get').mockImplementation(() => new Promise(resolve => { resolveToken = resolve }) as never)
    const fetchMock = vi.fn().mockResolvedValue(new Response('{}', { status: 202 }))
    vi.stubGlobal('fetch', fetchMock)

    const approvalPromise = store.respondToApproval('est-1', true)
    // 请求发出前就应同步隐藏审批待办并切入运行状态，避免用户以为点击无效。
    expect(store.pendingToolCalls).toEqual([])
    expect(store.pendingUserActionsCount).toBe(0)
    expect(store.isRunning).toBe(true)

    // 在途收到旧快照同步时，不能把正在提交的待办重新闪回界面。
    mocks.fetchUiMessages.mockResolvedValueOnce({
      ok: true,
      conversation_id: root,
      history_version: 2,
      created_at: '',
      updated_at: '',
      run_active: false,
      messages: store.messages,
      pending_tool_calls: [{
        tool_call_id: 'est-1',
        tool_name: 'draft_package_estimates_confirm',
        kind: 'approval',
        summary: '确认包装尺寸估算',
      }],
    })
    store.refreshHistory()
    await vi.waitFor(() => expect(mocks.fetchUiMessages).toHaveBeenCalledTimes(1))
    expect(store.pendingToolCalls).toEqual([])
    expect(store.isRunning).toBe(true)

    mocks.fetchUiMessages.mockResolvedValueOnce({
      ok: true,
      conversation_id: root,
      history_version: 3,
      created_at: '',
      updated_at: '',
      run_active: true,
      messages: store.messages,
      pending_tool_calls: [],
    })
    await vi.waitFor(() => expect(getSpy).toHaveBeenCalledWith('/api/state?view=settings'))
    resolveToken({ data: { approvalToken: 'token-fast' } })
    await approvalPromise
    expect(store.pendingToolCalls).toEqual([])
    expect(store.isRunning).toBe(true)

    // 失败场景：乐观移除的待办应在失败后恢复，避免误丢待办。
    store.openConversation({
      ok: true,
      conversation_id: root,
      history_version: 3,
      created_at: '',
      updated_at: '',
      run_active: false,
      messages: [{
        id: 'pending-2',
        role: 'assistant',
        parts: [{
          type: 'tool-draft_package_estimates_confirm',
          state: 'approval-requested',
          toolCallId: 'est-2',
          input: { draft_id: 'draft-2' },
          approval: { id: 'est-2' },
        }],
      }],
      pending_tool_calls: [{
        tool_call_id: 'est-2',
        tool_name: 'draft_package_estimates_confirm',
        kind: 'approval',
        summary: '确认第二个估算',
      }],
    })
    getSpy.mockRejectedValueOnce(new Error('网络断开'))
    mocks.fetchUiMessages.mockRejectedValueOnce(new Error('网络断开'))
    await expect(store.respondToApproval('est-2', true)).rejects.toThrow('网络断开')
    expect(store.pendingToolCalls.map(call => call.tool_call_id)).toEqual(['est-2'])
    expect(store.isRunning).toBe(false)
  })
})

describe('停止操作', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    mocks.cancelChatRun.mockReset()
    mocks.fetchUiMessages.mockReset()
  })
  afterEach(() => {
    useAiChatStore().disconnectEvents()
    vi.unstubAllGlobals()
  })

  it('立即中断浏览器流，独立取消后端；保留部分输出直到原生历史提交', async () => {
    let controller!: ReadableStreamDefaultController<Uint8Array>
    let requestSignal: AbortSignal | null | undefined
    let confirm!: () => void
    mocks.cancelChatRun.mockImplementation(() => new Promise<void>(resolve => { confirm = resolve }))
    const fetchMock = vi.fn(async (_url, init: RequestInit) => {
      requestSignal = init.signal
      const stream = new ReadableStream<Uint8Array>({ start(value) { controller = value } })
      init.signal?.addEventListener('abort', () => controller.error(new DOMException('已停止', 'AbortError')))
      return new Response(stream, { headers: { 'x-vercel-ai-ui-message-stream': 'v1' } })
    })
    vi.stubGlobal('fetch', fetchMock)
    const store = useAiChatStore()
    store.input = '开始查询'
    store.sendMessage()
    await vi.waitFor(() => expect(controller).toBeDefined())
    controller.enqueue(encodedChunk({ type: 'start', messageId: 'assistant' }))
    controller.enqueue(encodedChunk({ type: 'text-start', id: 'text' }))
    controller.enqueue(encodedChunk({ type: 'text-delta', id: 'text', delta: '部分输出' }))
    await vi.waitFor(() => expect(store.status).toBe('streaming'))
    const userId = store.messages[0]!.id
    const partial = store.messages
    store.stopStreaming()
    store.stopStreaming()
    expect(store.stopping).toBe(true)
    expect(mocks.cancelChatRun).toHaveBeenCalledTimes(1)
    expect(mocks.cancelChatRun).toHaveBeenCalledWith(store.activeConversationId, userId)
    await vi.waitFor(() => expect(requestSignal?.aborted).toBe(true))
    expect(store.messages[1]?.parts).toEqual(partial[1]?.parts)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(mocks.fetchUiMessages).not.toHaveBeenCalled()
    mocks.fetchUiMessages
      .mockResolvedValueOnce({ history_version: 0, messages: [], run_active: true })
      .mockResolvedValue({ history_version: 1, messages: partial, run_active: false, run_status: 'cancelled' })
    confirm()
    await vi.waitFor(() => expect(mocks.fetchUiMessages).toHaveBeenCalledTimes(1))
    expect(store.stopping).toBe(true)
    expect(store.messages).toEqual(partial)
    await vi.waitFor(() => expect(store.stopping).toBe(false), { timeout: 3000 })
    expect(store.receivedNotice).toBe('')
    expect(store.error).toBeUndefined()
  })

  it('等待后台工具也能停止，失败后可以重试，旧会话响应不会影响新会话', async () => {
    const store = useAiChatStore()
    const id = store.startConversation()
    const detail: AiWorkUiMessagesResponse = { ok: true, conversation_id: id, created_at: '', updated_at: '', history_version: 1, messages: [], latest_message_id: 'user-1', pending_tool_calls: [
      { tool_call_id: 'job', tool_name: 'prepare', kind: 'external', summary: '' },
    ] }
    mocks.fetchUiMessages.mockResolvedValue(detail)
    store.openConversation(detail)
    expect(store.canStop).toBe(true)
    mocks.cancelChatRun.mockRejectedValueOnce(new Error('网络不可用'))
    store.stopStreaming()
    await vi.waitFor(() => expect(store.error?.message).toBe('网络不可用'))
    expect(store.stopping).toBe(false)
    expect(store.canStop).toBe(true)
    let confirm!: () => void
    mocks.cancelChatRun.mockImplementation(() => new Promise<void>(resolve => { confirm = resolve }))
    store.stopStreaming()
    expect(mocks.cancelChatRun).toHaveBeenCalledTimes(2)
    store.startConversation()
    confirm()
    await Promise.resolve()
    expect(store.stopping).toBe(false)
    expect(store.receivedNotice).toBe('')
    expect(store.messages).toEqual([])
  })
})


describe('AiChatStore 实时流', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    mocks.fetchUiMessages.mockReset()
    localStorage.removeItem('ai-chat-read-background')
    FakeEventSource.instances = []
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('SDK 连续追加空白时旧回执保持同一引用，活动文本仍完整更新', async () => {
    let controller!: ReadableStreamDefaultController<Uint8Array>
    vi.stubGlobal('EventSource', FakeEventSource)
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new ReadableStream<Uint8Array>({
      start(value) { controller = value },
    }), { headers: { 'x-vercel-ai-ui-message-stream': 'v1' } })))
    const store = useAiChatStore()
    store.openConversation({ ok: true, conversation_id: 'conversation_global_chat_test',
      created_at: '', updated_at: '', history_version: 1, messages: [{ id: 'old', role: 'assistant', parts: [
        { type: 'tool-read', toolCallId: 'old-call', state: 'output-available', input: {}, output: { payload: 'x'.repeat(70000) } },
      ] }] })
    const old = store.messages[0]!
    store.input = '执行'
    store.sendMessage()
    await vi.waitFor(() => expect(controller).toBeDefined())
    controller.enqueue(encodedChunk({ type: 'start', messageId: 'live' }))
    controller.enqueue(encodedChunk({ type: 'text-start', id: 't' }))
    controller.enqueue(encodedChunk({ type: 'text-delta', id: 't', delta: '我先处理。' }))
    await vi.waitFor(() => expect(store.messages.at(-1)?.parts[0]).toMatchObject({ text: '我先处理。' }))
    const initialText = store.messages.at(-1)!.parts[0]
    for (let i = 0; i < 4090; i++) controller.enqueue(encodedChunk({ type: 'text-delta', id: 't', delta: ' \n' }))
    await vi.waitFor(() => expect(store.messages.at(-1)?.parts[0]).toMatchObject({ text: '我先处理。' + ' \n'.repeat(4090) }))
    expect(store.messages[0]).toBe(old)
    expect(initialText).toMatchObject({ text: '我先处理。' })
    controller.enqueue(encodedChunk({ type: 'error', errorText: '生成中断' }))
    controller.close()
    await vi.waitFor(() => expect(store.error?.message).toBe('生成中断'))
    expect(store.messages[0]).toBe(old)
    store.disconnectEvents()
  })

  it.each([
    { page: 'draft_editor' as const, draft_id: 'draft-a', section: 'category' as const },
    { page: 'drafts' as const, selected_draft_ids: ['draft-a', 'draft-b'] },
  ])('发送时保留页面快照并把多次 delta 合并到同一 assistant 气泡：%j', async (context) => {
    let controller: ReadableStreamDefaultController<Uint8Array> | undefined
    let requestBody: Record<string, unknown> | undefined
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      requestBody = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
      const stream = new ReadableStream<Uint8Array>({
        start(value) {
          controller = value
        },
      })
      return new Response(stream, {
        status: 200,
        headers: {
          'Content-Type': 'text/event-stream',
          'x-vercel-ai-ui-message-stream': 'v1',
        },
      })
    })
    vi.stubGlobal('fetch', fetchMock)

    const store = useAiChatStore()
    const background = useAiPageContextStore()
    const owner = Symbol()
    background.setSource(owner, context)
    store.input = '查询草稿'
    store.sendMessage()
    background.setSource(owner, { page: 'product_editor', product_id: 'product-b' })

    await vi.waitFor(() => {
      expect(controller).toBeDefined()
      expect(store.messages).toHaveLength(1)
      expect(store.status).toBe('submitted')
    })

    expect(requestBody?.trigger).toBe('submit-message')
    expect(requestBody?.id).toBe(store.activeConversationId)
    expect(requestBody?.messages).toHaveLength(1)
    expect(requestBody?.page_context).toEqual(context)
    expect((requestBody?.messages as Array<{ role: string }>)[0]?.role).toBe('user')

    controller!.enqueue(encodedChunk({ type: 'start', messageId: 'assistant-1' }))
    controller!.enqueue(encodedChunk({ type: 'start-step' }))
    controller!.enqueue(encodedChunk({ type: 'text-start', id: 'text-1' }))
    controller!.enqueue(encodedChunk({ type: 'text-delta', id: 'text-1', delta: '第一段' }))

    await vi.waitFor(() => {
      expect(store.status).toBe('streaming')
      expect(store.messages).toHaveLength(2)
      expect(store.messages[1]?.parts).toEqual([
        { type: 'step-start' },
        { type: 'text', text: '第一段', state: 'streaming' },
      ])
    })
    const assistantMessageId = store.messages[1]?.id

    controller!.enqueue(encodedChunk({ type: 'text-delta', id: 'text-1', delta: '第二段' }))
    controller!.enqueue(encodedChunk({ type: 'text-end', id: 'text-1' }))
    controller!.enqueue(encodedChunk({ type: 'finish-step' }))
    controller!.enqueue(encodedChunk({ type: 'finish', finishReason: 'stop' }))
    // 本回合结束后不做本地版本猜测：以服务端已提交历史对齐游标
    // （服务端版本为 3，若本地猜测 +1 则只会到 1）。
    mocks.fetchUiMessages.mockResolvedValue({
      ok: true,
      conversation_id: store.activeConversationId,
      history_version: 3,
      created_at: '',
      updated_at: '',
      messages: [
        { id: 'user-1', role: 'user', parts: [{ type: 'text', text: '查询草稿' }] },
        {
          id: 'assistant-1',
          role: 'assistant',
          parts: [
            { type: 'step-start' },
            { type: 'text', text: '第一段第二段', state: 'done' },
          ],
        },
      ],
    })
    controller!.enqueue(encodedChunk('[DONE]'))
    controller!.close()

    await vi.waitFor(() => {
      expect(store.status).toBe('ready')
      expect(store.historyVersion).toBe(3)
    })
    expect(mocks.fetchUiMessages).toHaveBeenCalledWith(store.activeConversationId)
    expect(store.messages).toHaveLength(2)
    expect(store.messages[1]?.id).toBe(assistantMessageId)
    expect(store.messages[1]?.parts).toEqual([
      { type: 'step-start' },
      { type: 'text', text: '第一段第二段', state: 'done' },
    ])
  })

  it('输入 /new 会切换到新的空白全局对话且不发送请求', () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const store = useAiChatStore()
    const previousConversationId = store.startConversation()

    store.input = '  /new  '
    store.sendMessage()

    expect(store.activeConversationId).toMatch(/^conversation_global_chat_[0-9a-f]{32}$/)
    expect(store.activeConversationId).not.toBe(previousConversationId)
    expect(store.chat?.id).toBe(store.activeConversationId)
    expect(store.messages).toEqual([])
    expect(store.input).toBe('')
    expect(fetchMock).not.toHaveBeenCalled()
  })
})


describe('原生等待与批量入口', () => {
  beforeEach(() => { localStorage.removeItem('ai-chat-read-background'); setActivePinia(createPinia()); mocks.fetchUiMessages.mockReset() })
  afterEach(() => { useAiChatStore().disconnectEvents(); vi.unstubAllGlobals() })
  it('1000 个长草稿 ID 只随目标清单发送，超限不发起对话', async () => {
    const store = useAiChatStore()
    const ids = Array.from({ length: 1000 }, (_, i) => `draft_${String(i).padStart(32, '0')}`)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 202 })))
    mocks.fetchUiMessages.mockResolvedValue({ history_version: 1, messages: [] })
    store.prepareDrafts([...ids, 'extra'])
    expect(store.chat).toBeNull()
    store.prepareDrafts(ids)
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledOnce())
    const request = JSON.parse(String(vi.mocked(fetch).mock.calls[0]?.[1]?.body))
    expect(request.target_draft_ids).toEqual(ids)
    expect(request.messages[0].parts[0].text).toContain('1000 份')
    expect(request.messages[0].parts[0].text).not.toContain(ids[0])
  })
  it('草稿批量入口只发送去重后的所选 ID，并显示后台接收状态', async () => {
    let request: { id: string; target_draft_ids: string[]; messages: { id: string; parts: { text: string }[] }[] } | undefined
    vi.stubGlobal('fetch', vi.fn(async (_url, init) => {
      request = JSON.parse(init.body)
      mocks.fetchUiMessages.mockResolvedValue({ history_version: 0, messages: [], pending_tool_calls: [], received_messages: [{ message_id: request!.messages[0].id, status: 'received', text: request!.messages[0].parts[0].text }] })
      return new Response(JSON.stringify({ conversation_id: request!.id, message: '已收到，等待当前操作结束后应用' }), { status: 202 })
    }))
    const store = useAiChatStore()
    store.prepareDrafts(['draft-a', 'draft-b', 'draft-a'])
    await vi.waitFor(() => expect(request).toBeDefined())
    expect(request!.target_draft_ids).toEqual(['draft-a', 'draft-b'])
    expect(request!.messages[0].parts[0].text).toContain('本次仅准备草稿')
    expect(request!.messages[0].parts[0].text).toContain('包含共用主图和 SKU 套图生成')
    expect(request!.messages[0].parts[0].text).toContain('手动修改过的图片先确认保留或重做')
    await vi.waitFor(() => expect(store.receivedMessages[0]?.text).toContain('本次仅准备草稿'))
    expect(store.floatingOpen).toBe(true)
  })
  it.each([false, true])('纯图片输入保留原生附件和读图请求（排队 %s）', async queued => {
    const store = useAiChatStore()
    if (queued) {
      store.startConversation()
      store.pendingToolCalls = [{ tool_call_id: 'busy', tool_name: 'prepare', kind: 'external', summary: '' }]
    }
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async () => queued
      ? new Response('{}', { status: 202 })
      : new Response('data: [DONE]\n\n', { headers: { 'x-vercel-ai-ui-message-stream': 'v1' } }))
    vi.stubGlobal('fetch', fetchMock)
    mocks.fetchUiMessages.mockResolvedValue({ history_version: 1, messages: [], received_messages: [] })
    await store.images.add([new File(['image'], '型号.png', { type: 'image/png' })])
    expect(store.canSend).toBe(true)
    store.sendMessage()
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce())
    const submitted = JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body)).messages[0]
    expect(submitted.parts).toEqual(expect.arrayContaining([
      { type: 'text', text: '请读取图片上的内容。' },
      { type: 'file', mediaType: 'image/png', filename: '型号.png', url: 'data:image/png;base64,aW1hZ2U=' },
    ]))
    expect(store.images.attachments).toHaveLength(0)
    await vi.waitFor(() => expect(store.isBusy).toBe(false))
  })

  it('/new 后接正文立即新开对话并发送首条消息，不排队到旧会话且不二次解析斜杠命令', async () => {
    const requests: Array<Record<string, unknown>> = []
    vi.stubGlobal('EventSource', FakeEventSource)
    vi.stubGlobal('fetch', vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      requests.push(JSON.parse(String(init?.body || '{}')) as Record<string, unknown>)
      return new Response('data: [DONE]\n\n', { headers: { 'x-vercel-ai-ui-message-stream': 'v1' } })
    }))
    const store = useAiChatStore()
    const oldId = store.startConversation()
    store.restoreDesktopInput({ text: '', attachments: [], draftIds: ['draft-old'] })
    store.pendingToolCalls = [{ tool_call_id: 'busy', tool_name: 'prepare', kind: 'external', summary: '' }]

    store.input = '/new 帮我查今天订单'
    store.sendMessage()
    await vi.waitFor(() => expect(requests).toHaveLength(1))
    const newId = store.activeConversationId
    expect(newId).toMatch(/^conversation_global_chat_[0-9a-f]{32}$/)
    expect(newId).not.toBe(oldId)
    expect(store.input).toBe('')
    expect(requests[0]?.id).toBe(newId)
    expect(requests[0]?.target_draft_ids).toEqual([])
    expect((requests[0]?.messages as Array<{ parts: Array<{ text: string }> }>)[0]?.parts[0]?.text).toBe('帮我查今天订单')
    await vi.waitFor(() => expect(store.isBusy).toBe(false))

    store.input = '/new /resume'
    store.sendMessage()
    await vi.waitFor(() => expect(requests).toHaveLength(2))
    expect(store.resumeOpen).toBe(false)
    expect(store.activeConversationId).not.toBe(newId)
    expect((requests[1]?.messages as Array<{ parts: Array<{ text: string }> }>)[0]?.parts[0]?.text).toBe('/resume')
    await vi.waitFor(() => expect(store.isBusy).toBe(false))
  })

  it('附带图片发送 /new 正文或裸 /new 时保留图片发往新对话；图片受阻或桌面交接时不清空输入', async () => {
    const requests: Array<Record<string, unknown>> = []
    vi.stubGlobal('EventSource', FakeEventSource)
    vi.stubGlobal('fetch', vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      requests.push(JSON.parse(String(init?.body || '{}')) as Record<string, unknown>)
      return new Response('data: [DONE]\n\n', { headers: { 'x-vercel-ai-ui-message-stream': 'v1' } })
    }))
    const store = useAiChatStore()
    const firstId = store.startConversation()

    await store.images.add([new File(['image'], '标签.png', { type: 'image/png' })])
    store.input = '/new 识别这张图里的型号'
    store.sendMessage()
    await vi.waitFor(() => expect(requests).toHaveLength(1))
    const secondId = store.activeConversationId
    expect(secondId).not.toBe(firstId)
    expect(store.images.attachments).toHaveLength(0)
    expect((requests[0]?.messages as Array<{ parts: unknown[] }>)[0]?.parts).toEqual(expect.arrayContaining([
      { type: 'text', text: '识别这张图里的型号' },
      { type: 'file', mediaType: 'image/png', filename: '标签.png', url: 'data:image/png;base64,aW1hZ2U=' },
    ]))
    await vi.waitFor(() => expect(store.isBusy).toBe(false))

    await store.images.add([new File(['image'], '仅图.png', { type: 'image/png' })])
    store.input = '/new'
    store.sendMessage()
    await vi.waitFor(() => expect(requests).toHaveLength(2))
    const thirdId = store.activeConversationId
    expect(thirdId).not.toBe(secondId)
    expect((requests[1]?.messages as Array<{ parts: unknown[] }>)[0]?.parts).toEqual(expect.arrayContaining([
      { type: 'text', text: '请读取图片上的内容。' },
      { type: 'file', mediaType: 'image/png', filename: '仅图.png', url: 'data:image/png;base64,aW1hZ2U=' },
    ]))
    await vi.waitFor(() => expect(store.isBusy).toBe(false))

    await store.images.add([new File(['image'], '受阻.png', { type: 'image/png' })])
    setOperationAvailability({
      delegated_use_cases: [], desktop_use_cases: [], desktop_reason: '',
      blocked_use_cases: { 'global.chat.images': '当前模型不支持图片' },
    })
    store.input = '/new 看下受阻图片'
    store.sendMessage()
    expect(store.activeConversationId).toBe(thirdId)
    expect(store.input).toBe('/new 看下受阻图片')
    expect(store.images.attachments).toHaveLength(1)
    expect(requests).toHaveLength(2)
    store.images.clear()
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: [], desktop_reason: '', blocked_use_cases: {} })

    const handoff = vi.spyOn(desktopHandoff, 'handoffModelOperation').mockReturnValueOnce(true)
    store.restoreDesktopInput({ text: '/new 交给桌面处理', attachments: [], draftIds: ['draft-old'] })
    store.sendMessage()
    expect(handoff).toHaveBeenCalledWith('global.chat', expect.objectContaining({
      target: '/aiWork',
      state: {
        chat: expect.objectContaining({
          text: '交给桌面处理',
          conversationId: null,
          draftIds: [],
        }),
      },
    }))
    expect(store.activeConversationId).toBe(thirdId)
    expect(store.input).toBe('/new 交给桌面处理')
    handoff.mockRestore()
  })

  it('等待工具时追加输入直接进入同一会话收件箱', async () => {
    const store = useAiChatStore()
    const id = store.startConversation()
    store.pendingToolCalls = [{ tool_call_id: 'external', tool_name: 'prepare', kind: 'external', summary: '' }]
    const fetchMock = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      expect(url).toContain('/runs'); expect(init?.method).toBe('POST')
      const message = JSON.parse(String(init?.body)).messages[0]
      mocks.fetchUiMessages.mockResolvedValue({ history_version: 0, messages: [],
        pending_tool_calls: store.pendingToolCalls,
        received_messages: [{ message_id: message.id, status: 'received', text: message.parts[0].text }] })
      return new Response(JSON.stringify({ message: '已收到' }), { status: 202 })
    })
    vi.stubGlobal('fetch', fetchMock)
    const background = useAiPageContextStore()
    background.setSource(Symbol(), { page: 'draft_editor', draft_id: 'draft-a' })
    store.input = '只处理 draft-a'
    store.sendMessage()
    await vi.waitFor(() => expect(store.receivedMessages).toHaveLength(1))
    expect(JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body)).id).toBe(id)
    expect(JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body)).page_context.draft_id).toBe('draft-a')
    expect(store.receivedMessages[0].text).toBe('只处理 draft-a')
    expect(store.error).toBeUndefined()
    background.toggle()
    store.input = '继续'
    store.sendMessage()
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    expect(JSON.parse(String(fetchMock.mock.calls[1]?.[1]?.body))).not.toHaveProperty('page_context')
  })
  it('重试直接开流时丢弃迟到的排队快照；追加输入被采用后立即移除且保留实时回复', async () => {
    vi.stubGlobal('EventSource', FakeEventSource)
    const store = useAiChatStore()
    const id = store.startConversation()
    let stale!: (value: unknown) => void
    mocks.fetchUiMessages.mockImplementationOnce(() => new Promise(resolve => { stale = resolve }))
    store.refreshHistory()
    let controller!: ReadableStreamDefaultController<Uint8Array>
    const stream = new ReadableStream<Uint8Array>({ start(c) { controller = c } })
    const fetchMock = vi.fn().mockResolvedValueOnce(new Response(stream, { headers: { 'x-vercel-ai-ui-message-stream': 'v1' } }))
      .mockImplementationOnce(async (_, init) => {
        const message = JSON.parse(init.body).messages[0]
        mocks.fetchUiMessages.mockResolvedValue({ history_version: 3, messages: [], run_active: true,
          received_messages: [{ message_id: message.id, status: 'received', text: message.parts[0].text }] })
        return new Response('{}', { status: 202 })
      })
    vi.stubGlobal('fetch', fetchMock)
    store.input = '没完成的工作重试'
    store.sendMessage()
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    controller.enqueue(encodedChunk({ type: 'start', messageId: 'live' }))
    controller.enqueue(encodedChunk({ type: 'text-start', id: 't' }))
    controller.enqueue(encodedChunk({ type: 'text-delta', id: 't', delta: '正在执行' }))
    await vi.waitFor(() => expect(store.status).toBe('streaming'))
    stale({ history_version: 2, messages: [], received_messages: [{ message_id: store.messages[0].id, text: '没完成的工作重试' }] })
    await Promise.resolve()
    expect(store.receivedMessages).toEqual([])

    store.input = '只处理当前草稿'
    store.sendMessage()
    await vi.waitFor(() => expect(FakeEventSource.instances.at(-1)?.url).toContain('after_history_version=3'))
    expect(store.receivedMessages.map(row => row.text)).toEqual(['只处理当前草稿'])
    mocks.fetchUiMessages.mockResolvedValue({ history_version: 4, messages: [], received_messages: [] })
    FakeEventSource.instances.at(-1)!.emit({ type: 'resync_required', history_version: 4 })
    await vi.waitFor(() => expect(store.receivedMessages).toEqual([]))
    expect(store.messages.at(-1)?.parts[0]).toMatchObject({ text: '正在执行' })
    expect(store.status).toBe('streaming')
    expect(store.activeConversationId).toBe(id)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    controller.enqueue(encodedChunk('[DONE]'))
    controller.close()
    await vi.waitFor(() => expect(store.isBusy).toBe(false))
  })

  it('打开对话只绑定已读取历史，旧会话的订阅回调不能断开当前订阅', () => {
    vi.stubGlobal('EventSource', FakeEventSource)
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const store = useAiChatStore()
    const first = store.startConversation()
    store.openConversation({ ok: true, conversation_id: 'second', created_at: '', updated_at: '', history_version: 3, messages: [] })
    const current = FakeEventSource.instances.at(-1)!
    store.connectEvents(first)
    expect(current.readyState).toBe(FakeEventSource.OPEN)
    expect(store.activeConversationId).toBe('second')
    expect(store.historyVersion).toBe(3)
    expect(fetchMock).not.toHaveBeenCalled()
    expect(mocks.fetchUiMessages).not.toHaveBeenCalled()
  })
  it('同步和重新打开失败对话都保留具体原因，新回合成功后清除旧错误', async () => {
    vi.stubGlobal('EventSource', FakeEventSource)
    const store = useAiChatStore()
    const id = store.startConversation()
    const runError = {
      code: 'AI_PROVIDER_PAYMENT_REQUIRED',
      message: 'AI Provider 余额不足或计费配置不可用。HTTP 402: Insufficient Balance (code=invalid_request_error)',
    }
    const detail: AiWorkUiMessagesResponse = {
      ok: true, conversation_id: id, created_at: '', updated_at: '',
      history_version: 1, messages: [], run_status: 'failed', run_active: false,
      run_error: runError,
    }
    const initial: AiWorkUiMessagesResponse = { ...detail, history_version: 0, run_status: 'claimed', run_error: null }
    store.openConversation(initial)
    mocks.fetchUiMessages.mockResolvedValue(detail)
    FakeEventSource.instances.at(-1)!.emit({ type: 'resync_required', history_version: 1 })
    await vi.waitFor(() => expect(store.error?.message).toBe(runError.message))
    expect(store.error?.code).toBe(runError.code)
    store.openConversation(detail)
    expect(store.error?.message).toBe(runError.message)
    mocks.fetchUiMessages.mockResolvedValue({ ...detail, history_version: 2, run_status: 'completed', run_error: null })
    FakeEventSource.instances.at(-1)!.emit({ type: 'resync_required', history_version: 2 })
    await vi.waitFor(() => expect(store.error).toBeUndefined())
  })

  it('标签页切入后台时释放 EventSource，回到前台时自动重同步并恢复订阅', async () => {
    vi.stubGlobal('EventSource', FakeEventSource)
    let hidden = false
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
    try {
      const store = useAiChatStore()
      const id = store.startConversation()
      const initialCount = FakeEventSource.instances.length
      const firstSource = FakeEventSource.instances.at(-1)!
      expect(firstSource.readyState).toBe(FakeEventSource.OPEN)

      // 切到后台：立即关闭 SSE，避免占满浏览器连接池。
      hidden = true
      document.dispatchEvent(new Event('visibilitychange'))
      expect(firstSource.readyState).toBe(FakeEventSource.CLOSED)

      // 后台期间显式调用 connectEvents 也不会立刻新建连接。
      store.connectEvents(id)
      expect(FakeEventSource.instances.length).toBe(initialCount)

      // 回到前台：先拉取最新历史再恢复 EventSource。
      mocks.fetchUiMessages.mockResolvedValue({
        ok: true, conversation_id: id, created_at: '', updated_at: '',
        history_version: 5, messages: [],
      })
      hidden = false
      document.dispatchEvent(new Event('visibilitychange'))
      await vi.waitFor(() => expect(FakeEventSource.instances.length).toBe(initialCount + 1))
      expect(FakeEventSource.instances.at(-1)?.url).toContain('after_history_version=5')
      expect(FakeEventSource.instances.at(-1)?.readyState).toBe(FakeEventSource.OPEN)
      store.disconnectEvents()
    } finally {
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => false })
    }
  })

  it('网页端收到 waiting_desktop 工具调用时自动合并唤起一次桌面端，唤起失败时立即回报给后端', async () => {
    const launchSpy = vi.spyOn(desktopHandoff, 'launchDesktop').mockImplementation(async () => {
      desktopHandoff.desktopLaunch.value = { requestId: 'req-1', url: 'champion-erp://continue', status: 'waiting' }
    })
    mocks.resolveDesktopToolCalls.mockResolvedValue({ ok: true, conversation_id: 'conv-desk', failed: 2 })
    mocks.fetchUiMessages.mockResolvedValue({
      ok: true, conversation_id: 'conv-desk', created_at: '', updated_at: '',
      history_version: 2, messages: [], pending_tool_calls: [],
    })
    try {
      const store = useAiChatStore()
      store.openConversation({
        ok: true, conversation_id: 'conv-desk', created_at: '', updated_at: '',
        history_version: 1, messages: [],
        pending_tool_calls: [
          { tool_call_id: 'img-1', tool_name: 'draft_images_prepare', kind: 'desktop', summary: '准备草稿套图 · 草稿 a' },
          { tool_call_id: 'img-2', tool_name: 'draft_images_prepare', kind: 'desktop', summary: '准备草稿套图 · 草稿 b' },
        ],
      })
      await vi.waitFor(() => expect(launchSpy).toHaveBeenCalledTimes(1))
      expect(launchSpy).toHaveBeenCalledWith({
        target: '/aiWork?conversation_id=conv-desk',
        state: { desktopTools: { conversation_id: 'conv-desk', tool_call_ids: ['img-1', 'img-2'] } },
      })
      // 模拟桌面端启动失败/超时：前端自动回报失败以便回传 AI。
      desktopHandoff.desktopLaunch.value = { requestId: 'req-1', url: '', status: 'error', error: '无法打开桌面端' }
      await vi.waitFor(() => expect(mocks.resolveDesktopToolCalls).toHaveBeenCalledWith(
        'conv-desk', 'fail', ['img-1', 'img-2'], '无法打开桌面端',
      ))
      store.disconnectEvents()
    } finally {
      launchSpy.mockRestore()
      desktopHandoff.dismissDesktopLaunch()
    }
  })

  it('桌面端收到 waiting_desktop 调用时直接绑定当前桌面连接而不唤起深链', async () => {
    vi.stubGlobal('championDesktop', { localOperations: true })
    const launchSpy = vi.spyOn(desktopHandoff, 'launchDesktop')
    mocks.resolveDesktopToolCalls.mockResolvedValue({ ok: true, conversation_id: 'conv-local', bound: 1 })
    mocks.fetchUiMessages.mockResolvedValue({
      ok: true, conversation_id: 'conv-local', created_at: '', updated_at: '',
      history_version: 2, messages: [], pending_tool_calls: [],
    })
    try {
      const store = useAiChatStore()
      store.openConversation({
        ok: true, conversation_id: 'conv-local', created_at: '', updated_at: '',
        history_version: 1, messages: [],
        pending_tool_calls: [
          { tool_call_id: 'col-1', tool_name: 'collect_1688', kind: 'desktop', summary: '采集 1688 商品' },
        ],
      })
      await vi.waitFor(() => expect(mocks.resolveDesktopToolCalls).toHaveBeenCalledWith(
        'conv-local', 'bind', ['col-1'],
      ))
      expect(launchSpy).not.toHaveBeenCalled()
      store.disconnectEvents()
    } finally {
      launchSpy.mockRestore()
      vi.unstubAllGlobals()
    }
  })
})

describe('包装尺寸与重量估算指令', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.stubGlobal('EventSource', FakeEventSource)
  })
  afterEach(() => {
    useAiChatStore().disconnectEvents()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('优先要求补齐产品本体尺寸与净重，并按缺失范围拼装一次试算指令', async () => {
    const sent: string[] = []
    mocks.fetchUiMessages.mockResolvedValue({ history_version: 0, messages: [], pending_tool_calls: [], received_messages: [] })
    vi.stubGlobal('fetch', vi.fn(async (_url, init) => {
      const payload = JSON.parse(String(init.body))
      sent.push(payload.messages[0].parts[0].text as string)
      return new Response(JSON.stringify({ conversation_id: payload.id, message: 'ok' }), { status: 202 })
    }))
    const store = useAiChatStore()

    store.estimatePackageDimensions('d-1', ['sku-a', 'sku-b'], ['yandex:global'], ['sku-a', 'sku-b'])
    await vi.waitFor(() => expect(sent).toHaveLength(1))
    expect(sent[0]).toContain('下列 SKU 缺失的尺寸与重量：sku-a、sku-b')
    expect(sent[0]).toContain('优先补齐产品本体资料')
    expect(sent[0]).toContain('一次比较yandex:global的物流档位影响')

    store.estimatePackageDimensions('d-2', ['sku-a'], ['yandex:global'], ['sku-b'])
    await vi.waitFor(() => expect(sent).toHaveLength(2))
    expect(sent[1]).toContain('缺失尺寸的 SKU：sku-a；缺失重量的 SKU：sku-b')

    store.estimatePackageDimensions('d-3', ['sku-a'], ['mercadolibre:cbt'])
    await vi.waitFor(() => expect(sent).toHaveLength(3))
    expect(sent[2]).toContain('缺失尺寸的 SKU：sku-a')
    expect(sent[2]).not.toContain('缺失重量的 SKU')
  })

  it('发送与排队消息附带经营策略，answerQuestion 不覆盖原任务策略，openConversation 从历史回显策略', async () => {
    const bodies: Record<string, unknown>[] = []
    mocks.fetchUiMessages.mockResolvedValue({ history_version: 0, messages: [], pending_tool_calls: [], received_messages: [] })
    vi.stubGlobal('fetch', vi.fn(async (_url, init) => {
      bodies.push(JSON.parse(String(init.body)))
      return new Response(JSON.stringify({ message: 'ok' }), { status: 202 })
    }))
    const { useAiSkuStrategyStore } = await import('@/stores/aiSkuStrategy')
    const strategyStore = useAiSkuStrategyStore()
    const store = useAiChatStore()

    const convId = store.startConversation()
    strategyStore.setSelection(convId, { mode: 'value_first' })
    store.input = '整理这批 SKU'
    store.sendMessage()
    await vi.waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0]?.sku_strategy).toEqual({
      mode: 'value_first',
      template_version: 'v3',
      custom_note: '',
    })

    store.openConversation({
      ok: true,
      conversation_id: convId,
      history_version: 1,
      run_active: true,
      messages: [],
      pending_tool_calls: [],
      received_messages: [],
    } as never)
    strategyStore.setSelection(convId, { mode: 'profit_first' })
    store.input = '补充说明'
    store.sendMessage()
    await vi.waitFor(() => expect(bodies).toHaveLength(2))
    expect(bodies[1]?.sku_strategy).toEqual({
      mode: 'profit_first',
      template_version: 'v3',
      custom_note: '',
    })

    await store.answerQuestion(convId, 'q-1', '最多 6 件')
    expect(bodies[2]).not.toHaveProperty('sku_strategy')
    expect(bodies[2]?.answer_to).toBe('q-1')

    const historyConvId = 'conversation_global_chat_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
    store.openConversation({
      ok: true,
      conversation_id: historyConvId,
      history_version: 2,
      run_active: false,
      messages: [{
        id: 'm1',
        role: 'user',
        parts: [{ type: 'text', text: '历史消息' }],
        metadata: { sku_strategy: { mode: 'custom', template_version: 'v1', custom_note: '只做两件装' } },
      }],
      pending_tool_calls: [],
      received_messages: [],
    } as never)
    expect(strategyStore.selectionFor(historyConvId)).toEqual({
      mode: 'custom',
      template_version: 'v1',
      custom_note: '只做两件装',
    })
  })

  it('未手动选择经营策略时省略 sku_strategy 由服务端补默认值；显式选择 as_is 时携带', async () => {
    const bodies: Record<string, unknown>[] = []
    mocks.fetchUiMessages.mockResolvedValue({ history_version: 0, messages: [], pending_tool_calls: [], received_messages: [] })
    vi.stubGlobal('fetch', vi.fn(async (_url, init) => {
      bodies.push(JSON.parse(String(init.body)))
      return new Response(JSON.stringify({ message: 'ok' }), { status: 202 })
    }))
    const { useAiSkuStrategyStore } = await import('@/stores/aiSkuStrategy')
    const strategyStore = useAiSkuStrategyStore()
    const store = useAiChatStore()

    const freshId = store.startConversation()
    store.input = '默认策略直接发送'
    store.sendMessage()
    await vi.waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0]).not.toHaveProperty('sku_strategy')

    strategyStore.setSelection(freshId, { mode: 'as_is' })
    store.input = '显式选原样上架'
    store.sendMessage()
    await vi.waitFor(() => expect(bodies).toHaveLength(2))
    expect(bodies[1]?.sku_strategy).toEqual({
      mode: 'as_is',
      template_version: 'v3',
      custom_note: '',
    })
  })
})
