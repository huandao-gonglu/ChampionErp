import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useAiChatStore } from '@/stores'
import { AI_CHAT_SELECTION_KEY } from '@/stores/aiChat'
import AiChatPanel from '@/components/ai-work/AiChatPanel.vue'
import AiWorkFloatingButton from '../AiWorkFloatingButton.vue'

enableAutoUnmount(afterEach)

function dispatchPointer(type: string, clientX: number, clientY: number, pointerId = 1) {
  window.dispatchEvent(Object.assign(new MouseEvent(type, { clientX, clientY, cancelable: true }), {
    pointerId, isPrimary: true,
  }))
}

const mocks = vi.hoisted(() => ({
  fetchUiMessages: vi.fn(),
}))

vi.mock('@/api/aiWork', () => ({
  AI_CHAT_RUNS_PATH: '/api/v1/ai-chat/runs',
  conversationEventsUrl: (conversationId: string, afterHistoryVersion: number) => (
    `/api/v1/ai-work/conversations/${conversationId}/events`
    + `?after_history_version=${Math.max(0, Math.floor(afterHistoryVersion))}`
  ),
  fetchUiMessages: mocks.fetchUiMessages,
}))

const NoopView = defineComponent({ render: () => null })

function createTestRouter(): Router {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'WorkflowHome', component: NoopView },
      { path: '/aiWork', name: 'AiWork', component: NoopView },
    ],
  })
}

async function mountFloatingButton() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = createTestRouter()
  await router.push('/')
  await router.isReady()
  const wrapper = mount(AiWorkFloatingButton, {
    attachTo: document.body,
    global: { plugins: [pinia, router] },
  })
  return { wrapper, store: useAiChatStore(), router }
}

describe('AiWorkFloatingButton', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.fetchUiMessages.mockReset()
    localStorage.removeItem(AI_CHAT_SELECTION_KEY)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it.each([208, 64])('侧栏宽 %i 时从停靠按钮拖出，再拖回左下角恢复按钮且不跳转', async sidebarWidth => {
    const { wrapper, router } = await mountFloatingButton()
    await wrapper.setProps({ sidebarWidth })
    const link = wrapper.get('[data-testid="ai-work-floating-toggle"]')
    const floating = wrapper.get('[data-testid="ai-work-floating"]')
    const style = (floating.element as HTMLElement).style
    const start = { isPrimary: true, button: 0, pointerId: 1, clientX: sidebarWidth / 2, clientY: innerHeight - 32 }
    await link.trigger('pointerdown', start)
    dispatchPointer('pointermove', 500, 320)
    dispatchPointer('pointerup', 500, 320)
    await wrapper.vm.$nextTick()
    expect(style.left).toBe('')
    expect(link.classes()).toContain('rounded-full')
    await link.trigger('pointerdown', { ...start, clientX: 500, clientY: 320 })
    dispatchPointer('pointermove', 24, innerHeight - 20)
    await wrapper.vm.$nextTick()
    expect(wrapper.get('[data-testid="ai-work-dock-target"]').attributes('data-active')).toBe('true')
    dispatchPointer('pointerup', 24, innerHeight - 20, 2)
    await wrapper.vm.$nextTick()
    expect(style.left).toBe('')
    dispatchPointer('pointerup', 24, innerHeight - 20)
    link.element.dispatchEvent(new MouseEvent('click', { detail: 1, bubbles: true, cancelable: true }))
    await flushPromises()
    expect(style.left).toBe('12px')
    expect(style.bottom).toBe('12px')
    expect(style.width).toBe(`${sidebarWidth - 24}px`)
    expect(link.text()).toBe(sidebarWidth === 64 ? '' : 'AI 助手')
    expect(link.classes()).toContain('rounded-lg')
    expect(floating.attributes('data-tucked')).toBe('false')
    expect(wrapper.find('[data-testid="ai-work-dock-target"]').exists()).toBe(false)
    expect(router.currentRoute.value.name).toBe('WorkflowHome')
  })

  it.each([
    [0, 0], [0, 0.5], [0, 1], [0.5, 0], [0.5, 1], [1, 0], [1, 0.5], [1, 1],
  ])('无侧栏时拖到边缘或角落 (%s, %s) 自动半隐藏，悬停和键盘均可展开', async (x, y) => {
    const { wrapper, store } = await mountFloatingButton()
    const floating = wrapper.get('[data-testid="ai-work-floating"]')
    const link = wrapper.get('[data-testid="ai-work-floating-toggle"]')
    const toggleStyle = (link.element as HTMLElement).style
    await floating.trigger('mouseenter')
    await link.trigger('pointerdown', { isPrimary: true, button: 0, pointerId: 1, clientX: innerWidth - 48, clientY: innerHeight - 48 })
    dispatchPointer('pointermove', innerWidth * x, innerHeight * y)
    dispatchPointer('pointerup', innerWidth * x, innerHeight * y)
    await wrapper.vm.$nextTick()
    expect(store.floatingOpen).toBe(false)
    expect(floating.attributes('data-tucked')).toBe('true')
    const transform = toggleStyle.transform
    expect(transform).toContain(x === 0.5 || y === 0.5 ? '16px' : '22px')
    await floating.trigger('mouseenter')
    expect(toggleStyle.transform).toBe('')
    expect(store.floatingOpen).toBe(true)
    await floating.trigger('mouseleave')
    expect(toggleStyle.transform).toBe(transform)
    await link.trigger('focusin')
    expect(toggleStyle.transform).toBe('')
    await link.trigger('focusout', { relatedTarget: document.body })
    expect(toggleStyle.transform).toBe(transform)
    await link.trigger('pointerdown', { isPrimary: true, button: 0, pointerId: 1, clientX: innerWidth * x, clientY: innerHeight * y })
    dispatchPointer('pointermove', 440, 350)
    dispatchPointer('pointerup', 440, 350)
    await wrapper.vm.$nextTick()
    expect(floating.attributes('data-tucked')).toBe('false')
    expect(toggleStyle.transform).toBe('')
  })

  it('窄屏左下角只贴边，轻触半隐藏气泡展开而不跳转', async () => {
    vi.stubGlobal('innerWidth', 390)
    const { wrapper, store, router } = await mountFloatingButton()
    await wrapper.setProps({ sidebarWidth: 208 })
    const floating = wrapper.get('[data-testid="ai-work-floating"]')
    const link = wrapper.get('[data-testid="ai-work-floating-toggle"]')
    const touch = { isPrimary: true, button: 0, pointerId: 1, pointerType: 'touch' }
    await link.trigger('pointerdown', { ...touch, clientX: innerWidth - 48, clientY: innerHeight - 48 })
    dispatchPointer('pointermove', 5, innerHeight - 5)
    dispatchPointer('pointerup', 5, innerHeight - 5)
    await wrapper.vm.$nextTick()
    expect(floating.attributes('data-tucked')).toBe('true')
    await link.trigger('pointerdown', { ...touch, clientX: 8, clientY: innerHeight - 8 })
    dispatchPointer('pointerup', 8, innerHeight - 8)
    link.element.dispatchEvent(new MouseEvent('click', { detail: 1, bubbles: true, cancelable: true }))
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('WorkflowHome')
    expect(store.floatingOpen).toBe(true)
  })

  it('侧栏按钮外的左下角可以半隐藏，待办角标留在视口内，拖回按钮位置仍能停靠', async () => {
    const { wrapper, store } = await mountFloatingButton()
    await wrapper.setProps({ sidebarWidth: 208 })
    const floating = wrapper.get('[data-testid="ai-work-floating"]')
    const link = wrapper.get('[data-testid="ai-work-floating-toggle"]')
    const start = { isPrimary: true, pointerId: 1, button: 0, clientX: 100, clientY: innerHeight - 32 }
    await link.trigger('pointerdown', start)
    dispatchPointer('pointermove', 4, innerHeight - 4)
    await wrapper.vm.$nextTick()
    expect(wrapper.get('[data-testid="ai-work-dock-target"]').attributes('data-active')).toBe('false')
    dispatchPointer('pointerup', 4, innerHeight - 4)
    store.pendingToolCalls = [{ tool_call_id: 'q', kind: 'input', tool_name: 'request_user_input', summary: '确认颜色' }]
    await wrapper.vm.$nextTick()
    expect(floating.attributes('data-tucked')).toBe('true')
    expect(wrapper.get('[data-testid="ai-work-floating-badge"]').classes()).toEqual(expect.arrayContaining(['-top-2', '-right-2']))
    await floating.trigger('mouseenter')
    await link.trigger('pointerdown', { ...start, clientX: 24 })
    dispatchPointer('pointermove', 90, innerHeight - 32)
    dispatchPointer('pointerup', 90, innerHeight - 32)
    await wrapper.vm.$nextTick()
    expect(link.text()).toContain('AI 助手')
    expect(floating.attributes('data-tucked')).toBe('false')
  })

  it('拖动边框及角落时不会收起或移动气泡，重新打开和刷新保留尺寸，双击恢复默认', async () => {
    const saved = new Map<string, string>()
    vi.spyOn(localStorage, 'getItem').mockImplementation(key => saved.get(key) ?? null)
    vi.spyOn(localStorage, 'setItem').mockImplementation((key, value) => { saved.set(key, value) })
    vi.spyOn(localStorage, 'removeItem').mockImplementation(key => { saved.delete(key) })
    const { wrapper, store } = await mountFloatingButton()
    await wrapper.setProps({ sidebarWidth: 208 })
    const floating = wrapper.get('[data-testid="ai-work-floating"]')
    const placement = () => (wrapper.get('[data-testid="ai-work-floating-placement"]').element as HTMLElement).style
    const position = floating.attributes('style')
    await floating.trigger('mouseenter')
    expect(wrapper.findAll('[data-resize-edge]')).toHaveLength(8)
    expect(placement().width).toBe('400px')
    expect(placement().height).toBe('572px')
    await wrapper.get('[data-resize-edge="ne"]').trigger('pointerdown', {
      isPrimary: true, pointerId: 1, button: 0, clientX: 420, clientY: 144,
    })
    await floating.trigger('mouseleave')
    await floating.trigger('focusout', { relatedTarget: document.body })
    dispatchPointer('pointermove', 540, 84)
    await wrapper.vm.$nextTick()
    expect(store.floatingOpen).toBe(true)
    expect(placement().width).toBe('520px')
    expect(placement().height).toBe('632px')
    expect(floating.attributes('style')).toBe(position)
    dispatchPointer('pointerup', 540, 84)
    await floating.trigger('mouseleave')
    await floating.trigger('mouseenter')
    expect(placement().width).toBe('520px')
    expect(placement().height).toBe('632px')
    wrapper.unmount()
    const next = await mountFloatingButton()
    const nextFloating = next.wrapper.get('[data-testid="ai-work-floating"]')
    await nextFloating.trigger('mouseenter')
    const style = (next.wrapper.get('[data-testid="ai-work-floating-placement"]').element as HTMLElement).style
    expect(style.width).toBe('520px')
    vi.stubGlobal('innerWidth', 390)
    window.dispatchEvent(new Event('resize'))
    await next.wrapper.vm.$nextTick()
    expect(style.width).toBe('350px')
    vi.unstubAllGlobals()
    window.dispatchEvent(new Event('resize'))
    await next.wrapper.vm.$nextTick()
    expect(style.width).toBe('520px')
    await next.wrapper.get('[data-resize-edge="w"]').trigger('dblclick')
    expect(style.width).toBe('400px')
    expect(style.height).toBe('572px')
    expect(saved.has('ai-floating-panel-size')).toBe(false)
  })

  it('非主指针不调整大小，取消或窗口失焦时撤销手势并移除监听', async () => {
    const { wrapper } = await mountFloatingButton()
    await wrapper.get('[data-testid="ai-work-floating"]').trigger('mouseenter')
    const edge = wrapper.get('[data-resize-edge="w"]')
    const style = (wrapper.get('[data-testid="ai-work-floating-placement"]').element as HTMLElement).style
    const start = { pointerId: 1, button: 0, clientX: 520, clientY: 400 }
    await edge.trigger('pointerdown', { ...start, isPrimary: false })
    dispatchPointer('pointermove', 310, 400)
    await wrapper.vm.$nextTick()
    expect(style.width).toBe('400px')
    for (const event of ['pointercancel', 'blur']) {
      await edge.trigger('pointerdown', { ...start, isPrimary: true })
      dispatchPointer('pointermove', 400, 400)
      await wrapper.vm.$nextTick()
      expect(style.width).toBe('520px')
      if (event === 'blur') window.dispatchEvent(new Event('blur'))
      else dispatchPointer(event, 400, 400)
      dispatchPointer('pointermove', 310, 400)
      await wrapper.vm.$nextTick()
      expect(style.width).toBe('400px')
    }
  })

  it('工作区助手随侧栏收展，收起后保留可访问名称', async () => {
    const { wrapper } = await mountFloatingButton()
    await wrapper.setProps({ sidebarWidth: 208 })
    const toggle = wrapper.get('[data-testid="ai-work-floating-toggle"]')
    expect(toggle.text()).toContain('AI 助手')
    await wrapper.setProps({ sidebarWidth: 64 })
    expect(toggle.text()).not.toContain('AI 助手')
    expect(toggle.attributes('aria-label')).toContain('AI 助手')
  })

  it('恢复失败显示重试，成功后继续原会话；只有新对话按钮清空选择', async () => {
    const id = `conversation_global_chat_${'ab'.repeat(16)}`
    const saved = new Map([[AI_CHAT_SELECTION_KEY, id]])
    const get = vi.spyOn(localStorage, 'getItem').mockImplementation(key => saved.get(key) ?? null)
    const set = vi.spyOn(localStorage, 'setItem').mockImplementation((key, value) => { saved.set(key, value) })
    const remove = vi.spyOn(localStorage, 'removeItem').mockImplementation(key => { saved.delete(key) })
    mocks.fetchUiMessages.mockRejectedValueOnce(new Error('网络中断')).mockResolvedValue({
      ok: true, conversation_id: id, history_version: 1,
      messages: [{ id: 'old', role: 'user', parts: [{ type: 'text', text: '之前的问题' }] }],
    })
    try {
      const { wrapper, store } = await mountFloatingButton()
      await wrapper.get('[data-testid="ai-work-floating"]').trigger('mouseenter')
      await flushPromises()
      expect(wrapper.get('[data-testid="ai-chat-restore-error"]').text()).toContain('网络中断')
      expect(wrapper.find('[data-testid="ai-chat-input"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="ai-chat-empty"]').exists()).toBe(false)
      await wrapper.get('[data-testid="ai-chat-restore-error"] button').trigger('click')
      await flushPromises()
      expect(store.activeConversationId).toBe(id)
      expect(wrapper.get('[data-testid="ai-chat-panel"]').text()).toContain('之前的问题')
      await wrapper.get('[data-testid="ai-work-new-chat"]').trigger('click')
      expect(store.activeConversationId).not.toBe(id)
      expect(saved.has(AI_CHAT_SELECTION_KEY)).toBe(false)
      expect(wrapper.find('[data-testid="ai-chat-empty"]').exists()).toBe(true)
      store.disconnectEvents()
    } finally { get.mockRestore(); set.mockRestore(); remove.mockRestore() }
  })

  it('拖拽气泡移动位置并阻止本次跳转，下一次普通点击仍能进入 AIWork', async () => {
    const { wrapper, router } = await mountFloatingButton()
    const link = wrapper.get('[data-testid="ai-work-floating-toggle"]')
    const floating = wrapper.get('[data-testid="ai-work-floating"]')
    await link.trigger('pointerdown', { isPrimary: true, button: 0, pointerId: 1, clientX: 200, clientY: 200 })
    dispatchPointer('pointermove', 100, 150)
    dispatchPointer('pointerup', 100, 150)
    link.element.dispatchEvent(new MouseEvent('click', { detail: 1, bubbles: true, cancelable: true }))
    await flushPromises()
    expect((floating.element as HTMLElement).style.right).toBe('120px')
    expect((floating.element as HTMLElement).style.bottom).toBe('70px')
    expect(router.currentRoute.value.name).toBe('WorkflowHome')

    await link.trigger('pointerdown', { isPrimary: true, button: 0, pointerId: 2, clientX: 100, clientY: 150 })
    dispatchPointer('pointermove', 102, 151, 2)
    dispatchPointer('pointerup', 102, 151, 2)
    link.element.dispatchEvent(new MouseEvent('click', { detail: 1, bubbles: true, cancelable: true }))
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('AiWork')
  })

  it('展开的面板不限制气泡拖拽，拖动时隐藏面板，取消后停止移动并恢复展示', async () => {
    const { wrapper } = await mountFloatingButton()
    const link = wrapper.get('[data-testid="ai-work-floating-toggle"]')
    const floating = wrapper.get('[data-testid="ai-work-floating"]')
    await floating.trigger('mouseenter')
    const rect = vi.spyOn(floating.element, 'getBoundingClientRect').mockReturnValue({ width: 56, height: 56 } as DOMRect)
    const placement = wrapper.get('[data-testid="ai-work-floating-placement"]')
    const panel = wrapper.get('[data-testid="ai-work-floating-panel"]')
    vi.spyOn(panel.element, 'getBoundingClientRect').mockReturnValue({ width: 400, height: 560 } as DOMRect)
    try {
      await link.trigger('pointerdown', { isPrimary: true, button: 0, pointerId: 1, clientX: 200, clientY: 200 })
      dispatchPointer('pointermove', -5000, -5000)
      await wrapper.vm.$nextTick()
      const style = (floating.element as HTMLElement).style
      expect(style.right).toBe(`${window.innerWidth - 76}px`)
      expect(style.bottom).toBe(`${window.innerHeight - 76}px`)
      expect(placement.isVisible()).toBe(false)
      expect(link.attributes('aria-expanded')).toBe('false')
      dispatchPointer('pointermove', 5000, 5000)
      await wrapper.vm.$nextTick()
      expect(style.right).toBe('20px')
      expect(style.bottom).toBe('20px')
      dispatchPointer('pointercancel', 5000, 5000)
      dispatchPointer('pointermove', 100, 100)
      await wrapper.vm.$nextTick()
      expect(style.right).toBe('20px')
      expect(style.bottom).toBe('20px')
      expect(placement.isVisible()).toBe(true)
      expect(link.attributes('aria-expanded')).toBe('true')
    } finally { rect.mockRestore() }
  })

  it('气泡拖到左上方后向下展开，重复悬停不改变气泡位置', async () => {
    const { wrapper } = await mountFloatingButton()
    const floating = wrapper.get('[data-testid="ai-work-floating"]')
    const link = wrapper.get('[data-testid="ai-work-floating-toggle"]')
    await link.trigger('pointerdown', { isPrimary: true, button: 0, pointerId: 1, clientX: 200, clientY: 200 })
    dispatchPointer('pointermove', -5000, -5000)
    dispatchPointer('pointerup', -5000, -5000)
    await wrapper.vm.$nextTick()
    const position = floating.attributes('style')
    await floating.trigger('mouseenter')
    expect(wrapper.get('[data-testid="ai-work-floating-placement"]').attributes('data-side')).toBe('bottom')
    expect(floating.attributes('style')).toBe(position)
    await floating.trigger('mouseleave')
    await floating.trigger('mouseenter')
    expect(floating.attributes('style')).toBe(position)
  })

  it('默认渲染 SPA 链接，指向 /aiWork 且不携带 target/rel', async () => {
    const { wrapper } = await mountFloatingButton()

    const link = wrapper.get('[data-testid="ai-work-floating-toggle"]')
    expect(link.element.tagName).toBe('A')
    expect(link.attributes('href')).toBe('/aiWork')
    expect(link.attributes('target')).toBeUndefined()
    expect(link.attributes('rel')).toBeUndefined()
    expect(link.attributes('aria-label')).toBe('打开 AI 助手')
    expect(wrapper.find('[target="_blank"]').exists()).toBe(false)
    expect(wrapper.find('[role="region"]').exists()).toBe(false)
    expect(link.find('path').attributes('d')).toBe(
      'M7.5 17.5 4 20v-4.3A7.5 7.5 0 0 1 2.5 11C2.5 6.9 6.5 3.5 11.5 3.5S20.5 6.9 20.5 11s-4 7.5-9 7.5c-1.45 0-2.8-.28-4-.78Z',
    )
  })

  it('鼠标悬停时自动显示活动对话，移出后自动收起', async () => {
    const { wrapper, store } = await mountFloatingButton()
    const floating = wrapper.get('[data-testid="ai-work-floating"]')

    await floating.trigger('mouseenter')

    expect(store.floatingOpen).toBe(true)
    const panel = wrapper.get('[role="region"]')
    expect(panel.attributes('aria-label')).toBe('AI 助手')
    expect(panel.find('[data-testid="ai-chat-panel"]').exists()).toBe(true)
    expect(panel.find('[data-testid="ai-chat-input"]').exists()).toBe(true)

    await floating.trigger('mouseleave')
    expect(store.floatingOpen).toBe(false)
    expect(wrapper.find('[role="region"]').exists()).toBe(false)
  })

  it('/resume 打开期间转移焦点和鼠标保留聊天，关闭后恢复自动收起', async () => {
    const { wrapper, store } = await mountFloatingButton()
    const floating = wrapper.get('[data-testid="ai-work-floating"]')
    await floating.trigger('mouseenter')
    await floating.trigger('focusin')
    store.input = '/resume'
    store.sendMessage()
    await floating.trigger('mouseleave')
    await floating.trigger('focusout', { relatedTarget: document.body })
    expect(store.resumeOpen).toBe(true)
    expect(wrapper.find('[data-testid="ai-work-floating-panel"]').exists()).toBe(true)

    store.resumeOpen = false
    await floating.trigger('mouseenter')
    await floating.trigger('mouseleave')
    expect(store.floatingOpen).toBe(false)
  })

  it('图钉位于关闭按钮左侧，钉住后鼠标和焦点移出都不收起', async () => {
    const { wrapper, store } = await mountFloatingButton()
    const floating = wrapper.get('[data-testid="ai-work-floating"]')
    await floating.trigger('mouseenter')

    const panel = wrapper.get('[data-testid="ai-work-floating-panel"]')
    const headerButtons = panel.get('header').findAll('button')
    expect(headerButtons.map((button) => button.attributes('data-testid'))).toEqual([
      'ai-work-new-chat',
      'ai-work-floating-pin',
      'ai-work-floating-close',
    ])

    const pin = wrapper.get('[data-testid="ai-work-floating-pin"]')
    expect(pin.attributes('aria-pressed')).toBe('false')
    await pin.trigger('click')
    expect(pin.attributes('aria-pressed')).toBe('true')

    await floating.trigger('mouseleave')
    await floating.trigger('focusout', { relatedTarget: document.body })
    expect(store.floatingOpen).toBe(true)
    expect(wrapper.find('[data-testid="ai-work-floating-panel"]').exists()).toBe(true)

    await pin.trigger('click')
    expect(pin.attributes('aria-pressed')).toBe('false')
    await floating.trigger('mouseleave')
    expect(store.floatingOpen).toBe(false)
  })

  it('输入与发送都经过共享 store，不产生本地第二份状态', async () => {
    const { wrapper, store } = await mountFloatingButton()
    const sendSpy = vi.spyOn(store, 'sendMessage').mockImplementation(() => {})

    await wrapper.get('[data-testid="ai-work-floating"]').trigger('mouseenter')
    await wrapper.get('[data-testid="ai-chat-input"]').setValue('帮我看看草稿')
    expect(store.input).toBe('帮我看看草稿')

    await wrapper.get('[data-testid="ai-chat-composer"]').trigger('submit')
    expect(sendSpy).toHaveBeenCalledTimes(1)
  })

  it('浮层面板把 conversation id 传给 AiChatPanel 并保留可用输入框', async () => {
    const { wrapper, store } = await mountFloatingButton()
    const conversationId = store.startConversation()
    await wrapper.get('[data-testid="ai-work-floating"]').trigger('mouseenter')

    const panel = wrapper.findComponent(AiChatPanel)
    expect(panel.exists()).toBe(true)
    expect(panel.props('conversationId')).toBe(conversationId)

    expect(wrapper.find('[data-testid="ai-chat-input"]').attributes('disabled')).toBeUndefined()

    wrapper.unmount()
  })

  it('关闭按钮收起面板', async () => {
    const { wrapper, store } = await mountFloatingButton()

    await wrapper.get('[data-testid="ai-work-floating"]').trigger('mouseenter')
    expect(wrapper.find('[role="region"]').exists()).toBe(true)

    await wrapper.get('[data-testid="ai-work-floating-pin"]').trigger('click')
    await wrapper.get('[data-testid="ai-work-floating-close"]').trigger('click')
    expect(store.floatingOpen).toBe(false)
    expect(wrapper.find('[role="region"]').exists()).toBe(false)
  })

  it('已有消息的气泡链接携带 conversation query，且不再是新标签页链接', async () => {
    const { wrapper, store } = await mountFloatingButton()
    const conversationId = store.startConversation()
    store.chat!.messages = [{ id: 'user', role: 'user', parts: [{ type: 'text', text: '原问题' }] }]

    await wrapper.vm.$nextTick()
    const link = wrapper.get('[data-testid="ai-work-floating-toggle"]')

    expect(link.attributes('href')).toBe(`/aiWork?conversation_id=${conversationId}`)
    expect(link.attributes('target')).toBeUndefined()
    expect(link.attributes('rel')).toBeUndefined()
  })

  it('普通点击在当前标签页 SPA 导航，不清空 store 也不停止流', async () => {
    const { wrapper, store, router } = await mountFloatingButton()
    const conversationId = store.startConversation()
    store.chat!.messages = [{ id: 'user', role: 'user', parts: [{ type: 'text', text: '原问题' }] }]
    store.input = '帮我看看草稿'
    const stopSpy = vi.spyOn(store, 'stopStreaming')
    const newConversationSpy = vi.spyOn(store, 'startConversation')

    await wrapper.vm.$nextTick()
    await wrapper.get('[data-testid="ai-work-floating"]').trigger('mouseenter')
    expect(store.floatingOpen).toBe(true)

    await wrapper.get('[data-testid="ai-work-floating-toggle"]').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.name).toBe('AiWork')
    expect(router.currentRoute.value.path).toBe('/aiWork')
    expect(router.currentRoute.value.query.conversation_id).toBe(conversationId)

    // 导航只收起面板并隐藏浮动入口，不能重建/清空活动 Chat。
    expect(store.floatingOpen).toBe(false)
    expect(wrapper.find('[data-testid="ai-work-floating"]').exists()).toBe(false)
    expect(store.input).toBe('帮我看看草稿')
    expect(store.activeConversationId).toBe(conversationId)
    expect(store.chat).not.toBeNull()
    expect(store.chat?.id).toBe(conversationId)
    expect(stopSpy).not.toHaveBeenCalled()
    expect(newConversationSpy).not.toHaveBeenCalled()
  })

  it('没有活动 conversation 时点击进入不带 query 的 /aiWork', async () => {
    const { wrapper, router } = await mountFloatingButton()

    await wrapper.get('[data-testid="ai-work-floating-toggle"]').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/aiWork')
    expect(router.currentRoute.value.query.conversation_id).toBeUndefined()
  })

  it('在 AI Work 页面隐藏入口', async () => {
    const { wrapper, router } = await mountFloatingButton()

    await router.push('/aiWork')
    await wrapper.vm.$nextTick()

    expect(wrapper.find('[data-testid="ai-work-floating"]').exists()).toBe(false)
  })

  it('手动操作自动打开普通对话，完成后仍可在同一浮窗追问', async () => {
    const { wrapper, store } = await mountFloatingButton()
    const previous = store.startConversation()
    store.input = '原对话尚未发送的输入'
    const id = store.startManualAction('AI 匹配类目')
    await wrapper.vm.$nextTick()
    expect(id).not.toBe(previous)
    expect(wrapper.get('[data-testid="manual-ai-action"]').text()).toContain('处理中')
    expect(wrapper.get('[data-testid="ai-work-floating-toggle"]').attributes('href')).toBe('/aiWork?conversation_id=' + id)
    expect(store.input).toBe('')
    const opened = {
      ok: true, conversation_id: id, history_version: 2, created_at: '', updated_at: '',
      messages: [{
        id, role: 'user' as const, parts: [{ type: 'text' as const, text: 'AI 匹配类目' }],
        metadata: { manual_ai_action: { title: 'AI 匹配类目', state: 'needs_input', message: '请选择候选类目' } },
      }],
    }
    mocks.fetchUiMessages.mockResolvedValue(opened)
    store.finishManualAction(id)
    await flushPromises()
    expect(wrapper.get('[data-testid="manual-ai-action"]').text()).toContain('请选择候选类目')
    expect(wrapper.find('[data-testid="ai-chat-input"]').exists()).toBe(true)
    store.input = '为什么选这类？'
    expect(store.canSend).toBe(true)
    store.openConversation({ ...opened, conversation_id: previous, messages: [] })
    expect(store.input).toBe('原对话尚未发送的输入')
    store.closeFloating()
  })

  it('有待回复问答或审批时在聊天图标右上角展示红色数字角标，已处理后自动消失', async () => {
    const { wrapper, store } = await mountFloatingButton()
    const toggle = wrapper.get('[data-testid="ai-work-floating-toggle"]')
    expect(wrapper.find('[data-testid="ai-work-floating-badge"]').exists()).toBe(false)

    // 仅后台运行中的 external 任务不触发红点数字角标。
    store.pendingToolCalls = [{ tool_call_id: 'job-1', tool_name: 'draft_images_prepare', kind: 'external', summary: '' }]
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="ai-work-floating-badge"]').exists()).toBe(false)

    // 出现 1 条问答时展示红色数字 1。
    store.pendingToolCalls = [{
      tool_call_id: 'ask-1',
      tool_name: 'request_user_input',
      kind: 'input',
      summary: '',
      title: '确认包装尺寸',
      question: '请提供包装尺寸',
    }]
    await wrapper.vm.$nextTick()
    const badge = wrapper.get('[data-testid="ai-work-floating-badge"]')
    expect(badge.text()).toBe('1')
    expect(badge.classes()).toContain('bg-rose-700')
    expect(toggle.attributes('aria-label')).toBe('打开 AI 助手（1 条待处理）')

    // 并行回复也有待确认项时累计数量。
    store.parallelReplies = [{
      ok: true,
      conversation_id: 'parallel-1',
      history_version: 1,
      messages: [],
      created_at: '',
      updated_at: '',
      pending_tool_calls: [
        { tool_call_id: 'ask-2', tool_name: 'request_user_input', kind: 'input', summary: '', title: '确认库存', question: '库存多少？' },
        { tool_call_id: 'app-1', tool_name: 'product_publish_request', kind: 'approval', summary: '确认发布' },
      ],
    }]
    await wrapper.vm.$nextTick()
    expect(wrapper.get('[data-testid="ai-work-floating-badge"]').text()).toBe('3')

    // 回复完成后角标消失。
    store.pendingToolCalls = []
    store.parallelReplies = []
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="ai-work-floating-badge"]').exists()).toBe(false)
    expect(toggle.attributes('aria-label')).toBe('打开 AI 助手')
  })

  it('页面加载恢复上次会话后，无需悬停即可直接在聊天图标展示未答问答红点角标', async () => {
    const id = `conversation_global_chat_${'cd'.repeat(16)}`
    const saved = new Map([[AI_CHAT_SELECTION_KEY, id]])
    const get = vi.spyOn(localStorage, 'getItem').mockImplementation(key => saved.get(key) ?? null)
    const set = vi.spyOn(localStorage, 'setItem').mockImplementation((key, value) => { saved.set(key, value) })
    mocks.fetchUiMessages.mockResolvedValue({
      ok: true,
      conversation_id: id,
      history_version: 5,
      run_active: false,
      messages: [],
      pending_tool_calls: [{
        tool_call_id: 'ask-restored',
        tool_name: 'request_user_input',
        kind: 'input',
        summary: '',
        title: '确认规格',
        question: '请确认规格',
      }],
    })
    try {
      const { wrapper, store } = await mountFloatingButton()
      await flushPromises()
      expect(wrapper.get('[data-testid="ai-work-floating-badge"]').text()).toBe('1')
      store.disconnectEvents()
    } finally {
      get.mockRestore()
      set.mockRestore()
    }
  })
})
