import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as aiChatPreferencesApi from '@/api/aiChatPreferences'
import * as settingsApi from '@/api/workflow/settings'
import { useAiChatStore } from '@/stores/aiChat'
import { useAiChatPreferencesStore } from '@/stores/aiChatPreferences'
import { useWorkflowSettingsStore } from '@/stores/workflow/settings'

const models: aiChatPreferencesApi.ChatModelOption[] = [
  {
    id: 'gpt54',
    name: 'GPT 5.4',
    enabled: true,
    provider: 'OpenAI',
    provider_id: 'openai',
    model: 'gpt-5.4',
    connection_type: 'api',
    capabilities: ['chat', 'json', 'tool_calling'],
    api_style: 'openai_responses',
    generation_capabilities: {
      status: 'supported',
      reasoning: {
        status: 'supported',
        modes: ['disabled', 'enabled'],
        efforts: ['minimal', 'low', 'medium', 'high', 'xhigh'],
        supports_budget_tokens: false,
        thinking_always_enabled: false,
      },
    },
  },
  {
    id: 'gpt5',
    name: 'GPT 5',
    enabled: true,
    provider: 'OpenAI',
    provider_id: 'openai',
    model: 'gpt-5',
    connection_type: 'api',
    capabilities: ['chat', 'tool_calling'],
    api_style: 'openai_responses',
    generation_capabilities: {
      status: 'supported',
      reasoning: {
        status: 'supported',
        modes: ['disabled', 'enabled'],
        efforts: ['minimal', 'low', 'medium', 'high', 'xhigh'],
        supports_budget_tokens: false,
        thinking_always_enabled: true,
      },
    },
  },
]

describe('aiChat /model 与 /effort 命令分发', () => {
  let fetchSpy: ReturnType<typeof vi.fn>

  beforeEach(() => {
    setActivePinia(createPinia())
    fetchSpy = vi.fn(() => Promise.reject(new Error('不应触发聊天发送请求')))
    vi.stubGlobal('fetch', fetchSpy)
  })

  afterEach(() => {
    useAiChatStore().disconnectEvents()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('渠道倍率只影响托管模型显示，保留原名匹配和手动调用参数', async () => {
    const managed = { ...models[0], system_managed: true }
    vi.spyOn(aiChatPreferencesApi, 'fetchChatModelSettings').mockResolvedValue({
      models: [managed, models[1]], bindings: {},
    })
    vi.spyOn(settingsApi, 'testAiModel').mockResolvedValue({
      ok: true, message: '', error: '', errorCode: '', nextAction: '',
      raw: { available_models: [{ id: managed.model, channel_names: ['杭州线路'], group_ratio: '1.25' }] },
    })
    const preferences = useAiChatPreferencesStore()
    await preferences.refresh()
    await vi.waitFor(() => expect(preferences.activeModelShortLabel).toBe('杭州线路（1.25×）' + managed.name))
    expect(preferences.filterChatModels(managed.name)[0].id).toBe(managed.id)
    expect(preferences.chatModels[1].displayPrefix).toBeUndefined()
  })

  it('直接输入 /model <名称> 切换模型、同步工作台绑定缓存且不发送聊天请求', async () => {
    vi.spyOn(aiChatPreferencesApi, 'fetchChatModelSettings').mockResolvedValue({
      models,
      bindings: { 'global.chat': { model_id: 'gpt54' } },
    })
    const saveSpy = vi.spyOn(aiChatPreferencesApi, 'saveChatPreferences').mockResolvedValue({
      chat_binding: { model_id: 'gpt5' },
      resolved_model: models[1]!,
      reasoning_reset: true,
      models,
      bindings: { 'global.chat': { model_id: 'gpt5' } },
    })

    const workflowSettings = useWorkflowSettingsStore()
    workflowSettings.aiConfig = {
      ai_models: [],
      ai_use_case_bindings: { 'global.chat': { model_id: 'gpt54' } },
    }

    const chat = useAiChatStore()
    chat.input = '/model gpt-5'
    chat.sendMessage()

    await vi.waitFor(() => {
      expect(saveSpy).toHaveBeenCalledWith({ model_id: 'gpt5' })
      expect(chat.input).toBe('')
    })
    expect(chat.receivedNotice).toContain('GPT 5')
    expect(chat.receivedNotice).toContain('已重置为默认')
    expect(workflowSettings.aiConfig.ai_use_case_bindings).toEqual({
      'global.chat': { model_id: 'gpt5' },
    })
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('直接输入 /effort <级别> 与中文别名切换思考深度；不支持或无效值提示错误并保留输入', async () => {
    vi.spyOn(aiChatPreferencesApi, 'fetchChatModelSettings').mockResolvedValue({
      models,
      bindings: { 'global.chat': { model_id: 'gpt5' } },
    })
    const saveSpy = vi.spyOn(aiChatPreferencesApi, 'saveChatPreferences').mockResolvedValue({
      chat_binding: { model_id: 'gpt5', generation: { reasoning: { mode: 'enabled', effort: 'high' } } },
      resolved_model: models[1]!,
      reasoning_reset: false,
      models,
      bindings: { 'global.chat': { model_id: 'gpt5', generation: { reasoning: { mode: 'enabled', effort: 'high' } } } },
    })

    const chat = useAiChatStore()
    chat.input = '/effort 高'
    chat.sendMessage()
    await vi.waitFor(() => {
      expect(saveSpy).toHaveBeenCalledWith({ effort: 'high' })
      expect(chat.input).toBe('')
    })
    expect(chat.receivedNotice).toContain('高（high）')

    // GPT 5 不支持关闭思考：拦截并不提交，保留输入。
    chat.input = '/effort off'
    chat.sendMessage()
    await vi.waitFor(() => {
      expect(chat.receivedNotice).toContain('不支持关闭思考')
    })
    expect(chat.input).toBe('/effort off')
    expect(saveSpy).toHaveBeenCalledTimes(1)

    // 无效参数拦截并给出可选列表，绝不作为普通消息发送给 AI。
    chat.input = '/effort turbo'
    chat.sendMessage()
    await vi.waitFor(() => {
      expect(chat.receivedNotice).toContain('无效的思考深度')
    })
    expect(chat.input).toBe('/effort turbo')
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('裸 /model 或 /effort 补齐空格展开选择，未匹配模型名不发送聊天请求', async () => {
    vi.spyOn(aiChatPreferencesApi, 'fetchChatModelSettings').mockResolvedValue({
      models,
      bindings: { 'global.chat': { model_id: 'gpt54' } },
    })
    const chat = useAiChatStore()
    chat.input = '/model'
    chat.sendMessage()
    await vi.waitFor(() => expect(chat.input).toBe('/model '))

    chat.input = '/effort'
    chat.sendMessage()
    await vi.waitFor(() => expect(chat.input).toBe('/effort '))

    const prefs = useAiChatPreferencesStore()
    await vi.waitFor(() => expect(prefs.loaded).toBe(true))

    chat.input = '/model nonexistent'
    chat.sendMessage()
    await vi.waitFor(() => expect(chat.receivedNotice).toContain('未找到可用的对话模型'))
    expect(chat.input).toBe('/model nonexistent')
    expect(fetchSpy).not.toHaveBeenCalled()
  })
})
