import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import AiChatComposer from '../AiChatComposer.vue'
import { useAiChatStore } from '@/stores/aiChat'
import { useAiPageContextStore } from '@/stores/aiPageContext'

const mountedComposers: VueWrapper[] = []

afterEach(() => {
  for (const wrapper of mountedComposers.splice(0)) wrapper.unmount()
  vi.restoreAllMocks()
})

function mountComposer(initialInput = '') {
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useAiChatStore()
  store.input = initialInput
  const wrapper = mount(AiChatComposer, {
    attachTo: document.body,
    global: {
      plugins: [pinia],
    },
    props: {
      modelValue: initialInput,
      busy: false,
      sendDisabledReason: '',
      // 模拟父组件 `@update:input="chatStore.input = $event"` 的双向绑定。
      'onUpdate:modelValue': (value: string) => {
        store.input = value
        void wrapper.setProps({ modelValue: value })
      },
    },
  })
  mountedComposers.push(wrapper)
  return { store, wrapper }
}

async function typeInput(wrapper: VueWrapper, value: string) {
  await wrapper.get('[data-testid="ai-chat-input"]').setValue(value)
}

describe('AiChatComposer 斜杠命令面板', () => {
  afterEach(() => vi.restoreAllMocks())
  beforeEach(() => {
    // pinia 在每个用例内由 mountComposer 重建。
    localStorage.removeItem('ai-chat-read-background')
  })

  it('只在输入框上方展示仍等待的消息，被采用后移除', async () => {
    const { wrapper } = mountComposer()
    const messages = [{ message_id: 'retry', text: '没完成的工作重试' }, { message_id: 'next', text: '补充规格' }]
    await wrapper.setProps({ queuedMessages: messages })
    const queue = () => wrapper.find('[data-testid="ai-chat-queue"]')
    expect(queue().text()).toContain('没完成的工作重试')
    expect(queue().element.compareDocumentPosition(wrapper.get('textarea').element) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    await wrapper.setProps({ queuedMessages: messages.slice(1) })
    expect(queue().text()).toContain('补充规格')
    expect(queue().text()).not.toContain('没完成的工作重试')
    await wrapper.setProps({ queuedMessages: [] })
    expect(queue().exists()).toBe(false)
  })

  it.each([['立即发送', 'send'], ['删除', 'delete']] as const)('排队操作%s只提交所选消息', async (label, action) => {
    const { store, wrapper } = mountComposer()
    const submit = vi.spyOn(store, 'actOnQueue').mockResolvedValue()
    await wrapper.setProps({ conversationId: '当前对话', queuedMessages: [
      { message_id: 'first', text: '进度如何' }, { message_id: 'next', text: '另一条消息' },
    ] })
    const buttons = wrapper.get('[data-testid="ai-chat-queue"]').findAll('button').filter(button => button.text() === label)
    await buttons[1]!.trigger('click')
    expect(submit).toHaveBeenCalledTimes(1)
    expect(submit).toHaveBeenCalledWith('当前对话', 'next', action)
  })

  it('眼睛开关显示背景提示、切换为斜杠眼睛并记住选择，不发送消息', async () => {
    const saved = new Map<string, string>()
    vi.spyOn(localStorage, 'getItem').mockImplementation(key => saved.get(key) ?? null)
    vi.spyOn(localStorage, 'setItem').mockImplementation((key, value) => { saved.set(key, value) })
    const { wrapper } = mountComposer('填写属性')
    const background = useAiPageContextStore()
    background.setSource(Symbol(), { page: 'draft_editor', section: 'category', draft_id: 'draft-a' })
    const button = wrapper.get('[data-testid="ai-chat-background-toggle"]')
    expect(button.attributes('aria-pressed')).toBe('true')
    await wrapper.vm.$nextTick()
    button.element.parentElement!.dispatchEvent(new MouseEvent('mouseenter'))
    await wrapper.vm.$nextTick()
    const hint = document.getElementById(button.attributes('aria-describedby')!)
    expect(hint?.textContent).toContain('当前草稿 ID：draft-a')
    expect(wrapper.findComponent({ name: 'PhEye' }).exists()).toBe(true)
    await button.trigger('click')
    expect(button.attributes('aria-pressed')).toBe('false')
    expect(hint?.textContent).toContain('背景读取已关闭')
    expect(wrapper.findComponent({ name: 'PhEyeSlash' }).exists()).toBe(true)
    expect(localStorage.getItem('ai-chat-read-background')).toBe('off')
    expect(wrapper.emitted('send')).toBeUndefined()
    setActivePinia(createPinia())
    expect(useAiPageContextStore().enabled).toBe(false)
    wrapper.unmount()
  })

  it('按 / 之后的前缀过滤命令，无匹配时关闭面板', async () => {
    const { wrapper } = mountComposer()
    await typeInput(wrapper, '/ne')
    expect(wrapper.find('[data-testid="ai-chat-command-new"]').exists()).toBe(true)

    await typeInput(wrapper, '/x')
    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(false)
  })

  it('非 / 开头的输入不触发面板', async () => {
    const { wrapper } = mountComposer()
    await typeInput(wrapper, '查询草稿')
    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(false)
  })

  it('Enter 选中高亮命令执行：/new 开始新会话并清空输入', async () => {
    const { store, wrapper } = mountComposer()
    await typeInput(wrapper, '/')
    expect(store.activeConversationId).toBeNull()

    await wrapper.get('[data-testid="ai-chat-input"]').trigger('keydown', { key: 'Enter' })

    expect(store.activeConversationId).toMatch(/^conversation_global_chat_[0-9a-f]{32}$/)
    expect(store.input).toBe('')
    await wrapper.setProps({ modelValue: store.input })
    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(false)
  })

  it('Tab 对 /new 预填命令前缀并收起面板，继续输入正文后 Enter 正常发送', async () => {
    const { store, wrapper } = mountComposer()
    await typeInput(wrapper, '/n')
    expect(wrapper.find('[data-testid="ai-chat-command-new"]').exists()).toBe(true)

    await wrapper.get('[data-testid="ai-chat-input"]').trigger('keydown', { key: 'Tab' })
    expect(store.input).toBe('/new ')
    expect(store.activeConversationId).toBeNull()
    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(false)

    await typeInput(wrapper, '/new 帮我查今天订单')
    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(false)
    await wrapper.get('[data-testid="ai-chat-input"]').trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('send')).toHaveLength(1)
  })

  it('附带图片时面板仅启用 /new 且选中先预填前缀，避免未写正文误发出图片', async () => {
    const { store, wrapper } = mountComposer()
    await store.images.add([new File(['image'], '商品.png', { type: 'image/png' })])
    await typeInput(wrapper, '/')
    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="ai-chat-command-new"]').attributes('aria-disabled')).toBeUndefined()
    expect(wrapper.get('[data-testid="ai-chat-command-resume"]').attributes('aria-disabled')).toBe('true')

    await wrapper.get('[data-testid="ai-chat-input"]').trigger('keydown', { key: 'Enter' })
    expect(store.input).toBe('/new ')
    expect(store.activeConversationId).toBeNull()
    expect(wrapper.emitted('send')).toBeUndefined()
    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(false)

    await typeInput(wrapper, '/r')
    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(false)
  })

  it('Escape 关闭面板并保留输入', async () => {
    const { store, wrapper } = mountComposer()
    await typeInput(wrapper, '/')
    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(true)

    await wrapper.get('[data-testid="ai-chat-input"]').trigger('keydown', { key: 'Escape' })

    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(false)
    expect(store.input).toBe('/')
  })

  it('运行中仍可查看恢复对话命令', async () => {
    const { wrapper } = mountComposer('/resume')
    await wrapper.setProps({ busy: true })
    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="ai-chat-command-resume"]').exists()).toBe(true)
  })
})

it('运行中输入框和发送按钮仍可提交，停止按钮单独触发停止', async () => {
  const { wrapper } = mountComposer('补充资料')
  await wrapper.setProps({ busy: true })
  expect(wrapper.get('[data-testid="ai-chat-input"]').attributes('disabled')).toBeUndefined()
  expect(wrapper.get('[data-testid="ai-chat-send"]').isVisible()).toBe(true)
  expect(wrapper.get('[data-testid="ai-chat-send"]').attributes('disabled')).toBeUndefined()
  expect(wrapper.get('[data-testid="ai-chat-stop"]').text()).toBe('停止')
  await wrapper.get('[data-testid="ai-chat-composer"]').trigger('submit')
  expect(wrapper.emitted('send')).toHaveLength(1)
  await wrapper.get('[data-testid="ai-chat-stop"]').trigger('click')
  expect(wrapper.emitted('stop')).toHaveLength(1)
})

describe('双击 Esc 停止', () => {
  it('第一次显示 Esc，第二次触发停止，长按重复事件不算第二次', async () => {
    const { wrapper } = mountComposer('补充资料')
    await wrapper.setProps({ busy: true })
    const input = wrapper.get('[data-testid="ai-chat-input"]')
    const stop = wrapper.get('[data-testid="ai-chat-stop"]')
    await input.trigger('keydown', { key: 'Escape' })
    expect(stop.text()).toBe('Esc')
    expect(stop.attributes('aria-label')).toBe('再次按 Esc 停止当前操作')
    expect(wrapper.emitted('stop')).toBeUndefined()
    await input.trigger('keydown', { key: 'Escape', repeat: true })
    expect(wrapper.emitted('stop')).toBeUndefined()
    await input.trigger('keydown', { key: 'Escape' })
    expect(wrapper.emitted('stop')).toHaveLength(1)
    expect(stop.text()).toBe('停止')
    expect(wrapper.emitted('send')).toBeUndefined()
  })

  it('焦点切到另一个控件再回来时，需要重新按两次', async () => {
    const { wrapper } = mountComposer()
    await wrapper.setProps({ busy: true })
    const input = wrapper.get<HTMLTextAreaElement>('[data-testid="ai-chat-input"]')
    input.element.focus()
    await input.trigger('keydown', { key: 'Escape' })
    wrapper.get<HTMLButtonElement>('[data-testid="ai-chat-background-toggle"]').element.focus()
    await wrapper.vm.$nextTick()
    expect(wrapper.get('[data-testid="ai-chat-stop"]').text()).toBe('停止')
    input.element.focus()
    await input.trigger('keydown', { key: 'Escape' })
    expect(wrapper.emitted('stop')).toBeUndefined()
    await input.trigger('keydown', { key: 'Escape' })
    expect(wrapper.emitted('stop')).toHaveLength(1)
  })

  it.each(['window-blur', 'visibility', 'other-key', 'conversation', 'finished'])('%s 会取消等待第二次 Esc', async (change) => {
    const { wrapper } = mountComposer()
    await wrapper.setProps({ busy: true, conversationId: 'first' })
    const input = wrapper.get('[data-testid="ai-chat-input"]')
    await input.trigger('keydown', { key: 'Escape' })
    if (change === 'window-blur') window.dispatchEvent(new Event('blur'))
    if (change === 'visibility') document.dispatchEvent(new Event('visibilitychange'))
    if (change === 'other-key') await input.trigger('keydown', { key: 'a' })
    if (change === 'conversation') await wrapper.setProps({ conversationId: 'second' })
    if (change === 'finished') {
      await wrapper.setProps({ busy: false })
      await wrapper.setProps({ busy: true })
    }
    await wrapper.vm.$nextTick()
    expect(wrapper.get('[data-testid="ai-chat-stop"]').text()).toBe('停止')
    await input.trigger('keydown', { key: 'Escape' })
    expect(wrapper.emitted('stop')).toBeUndefined()
  })

  it('Esc 不冒泡收起浮层；空闲时仍可由外层处理，正在停止时不重复触发', async () => {
    const { wrapper } = mountComposer()
    const parentEscape = vi.fn()
    const container = wrapper.element.parentElement!
    container.addEventListener('keydown', parentEscape)
    try {
      await wrapper.setProps({ busy: true })
      const input = wrapper.get('[data-testid="ai-chat-input"]')
      await input.trigger('keydown', { key: 'Escape' })
      await input.trigger('keydown', { key: 'Escape' })
      expect(parentEscape).not.toHaveBeenCalled()
      await wrapper.setProps({ stopping: true })
      await input.trigger('keydown', { key: 'Escape' })
      await input.trigger('keydown', { key: 'Escape' })
      expect(wrapper.emitted('stop')).toHaveLength(1)
      expect(wrapper.get('[data-testid="ai-chat-stop"]').text()).toBe('正在停止…')
      await wrapper.setProps({ busy: false, stopping: false })
      await input.trigger('keydown', { key: 'Escape' })
      expect(parentEscape).toHaveBeenCalledTimes(1)
    } finally {
      container.removeEventListener('keydown', parentEscape)
    }
  })
})

describe('输入法组合输入', () => {
  it('组合期间 Enter 只交给输入法，结束后再次 Enter 才发送', async () => {
    const { wrapper } = mountComposer('pinyin')
    const input = wrapper.get('[data-testid="ai-chat-input"]')
    await input.trigger('compositionstart')
    const enter = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })
    input.element.dispatchEvent(enter)
    await wrapper.vm.$nextTick()
    expect(enter.defaultPrevented).toBe(false)
    expect(wrapper.emitted('send')).toBeUndefined()
    await wrapper.get('[data-testid="ai-chat-composer"]').trigger('submit')
    expect(wrapper.emitted('send')).toBeUndefined()
    await input.trigger('compositionend')
    await input.setValue('拼音')
    await input.trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('send')).toHaveLength(1)
  })

  it.each([
    { isComposing: true },
    { isComposing: false, keyCode: 229 },
  ])('识别输入法键盘标记 %j，包括 compositionend 先于 Enter 的情况', async (flags) => {
    const { wrapper } = mountComposer('pinyin')
    const input = wrapper.get('[data-testid="ai-chat-input"]')
    await input.trigger('compositionstart')
    await input.trigger('compositionend')
    await input.trigger('keydown', { key: 'Enter', ...flags })
    expect(wrapper.emitted('send')).toBeUndefined()
    await input.trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('send')).toHaveLength(1)
  })

  it('输入法期间不选择斜杠命令，也不把候选框 Esc 当作停止', async () => {
    const { store, wrapper } = mountComposer('/')
    const input = wrapper.get('[data-testid="ai-chat-input"]')
    await input.trigger('compositionstart')
    await input.trigger('keydown', { key: 'Enter' })
    await input.trigger('keydown', { key: 'Tab' })
    expect(store.activeConversationId).toBeNull()
    await wrapper.setProps({ busy: true })
    await input.trigger('keydown', { key: 'Escape' })
    await input.trigger('keydown', { key: 'Escape' })
    expect(wrapper.get('[data-testid="ai-chat-stop"]').text()).toBe('停止')
    expect(wrapper.emitted('stop')).toBeUndefined()
    await input.trigger('compositionend')
    // 结束输入法后的第一次 Esc 先关闭命令面板，下一次才进入停止确认。
    await input.trigger('keydown', { key: 'Escape' })
    expect(wrapper.find('[data-testid="ai-chat-command-panel"]').exists()).toBe(false)
    expect(wrapper.emitted('stop')).toBeUndefined()
    await input.trigger('keydown', { key: 'Escape' })
    expect(wrapper.get('[data-testid="ai-chat-stop"]').text()).toBe('Esc')
    // 开始新的组合输入也会取消之前的 Esc 等待。
    await input.trigger('compositionstart')
    expect(wrapper.get('[data-testid="ai-chat-stop"]').text()).toBe('停止')
  })

  it('普通 Enter 发送，Shift + Enter 保留换行行为', async () => {
    const { wrapper } = mountComposer('消息')
    const input = wrapper.get('[data-testid="ai-chat-input"]')
    const newline = new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true, bubbles: true, cancelable: true })
    input.element.dispatchEvent(newline)
    expect(newline.defaultPrevented).toBe(false)
    expect(wrapper.emitted('send')).toBeUndefined()
    await input.trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('send')).toHaveLength(1)
  })
})

describe('对话图片', () => {
  it('加号打开选择器，粘贴的多张图片可以预览、移除并单独发送', async () => {
    const { wrapper, store } = mountComposer()
    const picker = wrapper.get('input[type=file]')
    const choose = vi.spyOn(picker.element as HTMLInputElement, 'click')
    await wrapper.get('[data-testid=ai-chat-add-file]').trigger('click')
    expect(choose).toHaveBeenCalledOnce()
    const file = new File(['image'], '商品.png', { type: 'image/png' })
    Object.defineProperty(picker.element, 'files', { value: [file] })
    await picker.trigger('change')
    await vi.waitFor(() => expect(store.images.attachments).toHaveLength(1))
    await wrapper.get('textarea').trigger('paste', { clipboardData: { files: [file] } })
    await vi.waitFor(() => expect(store.images.attachments).toHaveLength(2))
    await wrapper.get('[aria-label="移除第 1 张图片"]').trigger('click')
    expect(store.images.attachments).toHaveLength(1)
    await wrapper.get('form').trigger('submit')
    expect(wrapper.emitted('send')).toHaveLength(1)
    store.startConversation()
    expect(store.images.attachments).toHaveLength(0)
  })
})
