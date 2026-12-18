import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as settingsApi from '@/api/workflow/settings'
import { useAccountStore } from '@/stores/account'
import AuthSettingsPanel from '../AuthSettingsPanel.vue'
import { formatDateTime } from '@/utils/format'
import { launchDesktop, receivedDesktopHandoff } from '@/utils/desktopHandoff'
vi.mock('@/utils/desktopHandoff', async importOriginal => ({ ...await importOriginal<object>(), launchDesktop: vi.fn(), acknowledgeDesktopHandoff: vi.fn() }))

const defaultPlatformOptions = [
  {
    key: 'mercadolibre',
    label: 'Mercado Libre',
    sites: [],
  },
]

function mountPanel(aiConfig = {}, platformOptions = defaultPlatformOptions, storeConfig: Record<string, unknown> = {}) {
  return mount(AuthSettingsPanel, {
    props: {
      appConfig: {
        pricing_defaults: {},
        '1688_api': {
          app_key: 'mask...-key',
          app_secret: 'mask...cret',
          access_token: 'mask...oken',
          masked_app_key: 'mask...-key',
          masked_app_secret: 'mask...cret',
          masked_access_token: 'mask...oken',
          status: '已配置',
          base_url: 'https://example.test/1688',
          method: 'alibaba.product.get',
          api_version: '1.0',
          timeout_seconds: '20',
        },
      },
      aiConfig,
      storeConfig,
      storeAuthSummary: {},
      platformOptions,
      mercadolibreChecklist: null,
      lastResult: null,
      authLink: '',
      loading: false,
    },
    global: {
      stubs: {
        AlibabaSettingsPanel: true,
        OrderIntegrationSettings: true,
        teleport: true,
      },
    },
  })
}

const save = async (wrapper: ReturnType<typeof mountPanel>) => {
  await wrapper.findAll('button').find(button => button.text() === '保存 AI 设置')!.trigger('click')
  return wrapper.emitted('saveAi')!.at(-1)![0] as Record<string, unknown>
}

it('仅模型读取显示正在读取模型，其他工作台加载不会误报模型检测', async () => {
  const wrapper = mountPanel()
  await wrapper.setProps({ loading: true })
  expect(wrapper.text()).not.toContain('正在读取模型')
  await wrapper.setProps({ modelsReading: true })
  expect(wrapper.get('[role="status"]').text()).toBe('正在读取模型')
})

it('只在打开模型字段时查询目录，取回列表后由用户选择模型', async () => {
  const list = vi.spyOn(settingsApi, 'testAiModel').mockResolvedValue({
    ok: true, message: '', error: '', errorCode: '', nextAction: '',
    raw: { available_models: [{ id: 'model-b', name: '模型 B' }] },
  })
  try {
    const wrapper = mountPanel({
      providers: [{ id: 'openai', model_discovery: 'openai_models' }],
      ai_models: [{ id: 'demo', model: 'custom', provider_id: 'openai', base_url: 'https://example.test', api_key_configured: true }],
    })
    expect(wrapper.findAll('button').some(button => button.text() === '加载模型列表')).toBe(false)
    await wrapper.get('input[type="password"]').trigger('blur')
    await wrapper.get('input[placeholder="https://api.example.com/v1"]').trigger('blur')
    expect(list).not.toHaveBeenCalled()

    const field = wrapper.get('input[role="combobox"]')
    await field.trigger('click')
    await field.trigger('click')
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(1)
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ id: 'demo', probe_capabilities: false }))
    expect((field.element as HTMLInputElement).value).toBe('custom')
    await wrapper.get('[role="option"]').trigger('click')
    expect((field.element as HTMLInputElement).value).toBe('model-b')
    expect(wrapper.find('[role="listbox"]').exists()).toBe(false)

    list.mockRejectedValueOnce(new Error('模型目录暂不可用'))
    await field.trigger('keydown', { key: 'ArrowDown' })
    await flushPromises()
    expect(wrapper.text()).toContain('模型目录暂不可用')
    await field.setValue('manual-id')
    await field.trigger('blur')
    expect((await save(wrapper)).ai_models).toEqual([expect.objectContaining({ model: 'manual-id' })])
  } finally {
    list.mockRestore()
  }
})

it('同一列表中仅系统模型保护连接与删除，支持下拉切换模型并区分固定项底色，个人模型可以编辑、保存和删除', async () => {
  const list = vi.spyOn(settingsApi, 'testAiModel').mockResolvedValue({
    ok: true,
    message: '',
    error: '',
    errorCode: '',
    nextAction: '',
    raw: { available_models: [
      { id: 'deepseek-flash' },
      { id: 'qwen-image-3.0' },
      { id: 'gpt-6-luna' },
    ] },
  })
  try {
    const wrapper = mountPanel({
      ai_models: [
        { id: 'erp_newapi_text', name: 'dsflash', model: 'deepseek-flash', system_managed: true, provider_id: 'openai' },
        { id: 'erp_newapi_image', name: 'qwenflash', model: 'qwen-image-3.0', system_managed: true, provider_id: 'openai' },
        { id: 'personal', name: '我的模型', model: 'deepseek-flash', provider_id: 'openai' },
      ],
    })
    const button = (label: string) => wrapper.findAll('button').find(b => b.text().includes(label))!
    expect(button('添加模型').element.disabled).toBe(false)
    expect(button('删除当前模型').element.disabled).toBe(true)
    expect(wrapper.get('input[placeholder="当前账号托管密钥"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('input[placeholder="例如 DeepSeek 文本模型"]').attributes('disabled')).toBeUndefined()

    // 固定不可删除的 tab 带 data-pinned 与特殊背景色；个人模型保持纯白底色。
    const pinnedTextTab = button('dsflash')
    const pinnedImageTab = button('qwenflash')
    const personalTab = button('我的模型')
    expect(pinnedTextTab.attributes('data-pinned')).toBe('true')
    expect(pinnedTextTab.classes()).toContain('bg-info-50')
    expect(pinnedImageTab.attributes('data-pinned')).toBe('true')
    expect(pinnedImageTab.classes()).toContain('bg-info-50/80')
    expect(personalTab.attributes('data-pinned')).toBeUndefined()
    expect(personalTab.classes()).toContain('bg-white')
    await flushPromises()
    expect(list).not.toHaveBeenCalled()
    expect(pinnedTextTab.get('span[title]').text()).toBe('dsflash')
    expect(pinnedImageTab.get('span[title]').text()).toBe('qwenflash')
    expect(personalTab.get('span[title]').text()).toBe('我的模型')

    // 系统模型开放下拉拉取与切换模型，但不暴露/发送托管连接凭据。
    const modelField = wrapper.get('input[role="combobox"]')
    expect(modelField.attributes('disabled')).toBeUndefined()
    await modelField.trigger('click')
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(1)
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ id: 'erp_newapi_text', probe_capabilities: false }))
    const sent = list.mock.calls[0][0] as Record<string, unknown>
    expect(sent).not.toHaveProperty('api_key')
    expect(sent).not.toHaveProperty('base_url')
    await wrapper.findAll('[role="option"]').find(o => o.text().includes('gpt-6-luna'))!.trigger('click')
    expect((modelField.element as HTMLInputElement).value).toBe('gpt-6-luna')
    expect(pinnedTextTab.get('span[title]').text()).toBe('dsflash')

    await personalTab.trigger('click')
    expect(button('删除当前模型').element.disabled).toBe(false)
    expect(wrapper.get('input[placeholder="API Key"]').attributes('disabled')).toBeUndefined()
    await button('删除当前模型').trigger('click')
    await button('保存 AI 设置').trigger('click')
    const payload = wrapper.emitted('saveAi')![0][0] as { ai_models: Record<string, unknown>[] }
    expect(payload.ai_models.map(m => m.id)).toEqual(['erp_newapi_text', 'erp_newapi_image'])
    expect(payload.ai_models[0].model).toBe('gpt-6-luna')
    expect(payload.ai_models[0]).not.toHaveProperty('api_key')
    expect(payload.ai_models[0]).not.toHaveProperty('base_url')
  } finally {
    list.mockRestore()
  }
})

it('按模型 ID 搜索并新增系统模型，保存保留原始 ID，允许删除新增项', async () => {
  const list = vi.spyOn(settingsApi, 'testAiModel').mockResolvedValue({
    ok: true, message: '', error: '', errorCode: '', nextAction: '',
    raw: { available_models: [
      { id: 'deepseek-flash' },
      { id: 'sample' },
    ] },
  })
  try {
    const wrapper = mountPanel({ ai_models: [
      { id: 'erp_newapi_text', name: 'dsflash', model: 'deepseek-flash', system_managed: true, provider_id: 'openai' },
    ] })
    const button = (label: string) => wrapper.findAll('button').find(b => b.text().includes(label))!
    await flushPromises()
    expect(wrapper.get('span[title="dsflash"]').text()).toBe('dsflash')
    await button('添加系统模型').trigger('click')
    await flushPromises()
    const search = wrapper.get('input[placeholder="搜索模型"]')
    await search.setValue('missing')
    expect(wrapper.text()).toContain('没有匹配的可用模型')
    await search.setValue('SAMP')
    expect(button('sample').text()).toBe('sample')
    await button('sample').trigger('click')
    const payload = await save(wrapper)
    const added = (payload.ai_models as Record<string, unknown>[])[1]
    expect(added).toMatchObject({ name: 'sample', model: 'sample', system_managed: true, system_removable: true })
    expect(added.id).toMatch(/^erp_newapi_extra_[0-9a-f]{32}$/)
    expect(added).not.toHaveProperty('api_key')
    expect(added).not.toHaveProperty('base_url')
    expect(wrapper.find('span[title="sample"]').exists()).toBe(true)
    await button('删除当前模型').trigger('click')
    expect(wrapper.find('span[title="sample"]').exists()).toBe(false)
    expect(button('删除当前模型').element.disabled).toBe(true)
  } finally {
    list.mockRestore()
  }
})

it('完整检测先确认费用，保留部分结果，按实测能力推荐未绑定业务并仅重试失败项', async () => {
  const model = { id: 'demo', name: '示例', model: 'sample', provider_id: 'openai', capabilities: [] }
  const config = {
    ai_models: [model],
    ai_use_cases: [
      { id: 'copy.generate', label: '文案生成', required_capabilities: ['chat', 'json'] },
      { id: 'text.translate', label: '翻译', required_capabilities: ['chat', 'json'] },
      { id: 'global.chat', label: '全局 AI', required_capabilities: ['chat', 'tool_calling'] },
    ],
    ai_use_case_bindings: { 'text.translate': { model_id: 'other' } },
  }
  const wrapper = mountPanel(config)
  const button = (label: string) => wrapper.findAll('button').find(b => b.text().includes(label))!
  await button('一键检测全部能力').trigger('click')
  expect(wrapper.text()).toContain('可能按张计费')
  expect(wrapper.emitted('testAi')).toBeUndefined()
  await button('开始检测（7 项）').trigger('click')
  const input = wrapper.emitted('testAi')![0][0] as Record<string, unknown>
  expect(input.probe_capabilities).toEqual(['chat', 'json', 'web_search', 'image_understanding', 'image_generate', 'image_edit', 'tool_calling'])
  const profile = { tested: true }
  await wrapper.setProps({
    aiConfig: { ...config, ai_models: [{ ...model, capabilities: ['chat', 'json'], capability_profiles: { chat: profile, json: profile } }] },
    lastResult: {
      ok: false, error: '', errorCode: '', message: '已通过 2 项', nextAction: '', raw: {
        channel: 'ai_model', test_trigger: 'capability_batch', model_id: 'demo', saved: true,
        capability_results: { chat: { status: 'supported' }, json: { status: 'supported' }, tool_calling: { status: 'inconclusive', error: '请求过于频繁' } },
      },
    },
  })
  expect(wrapper.text()).toContain('请求过于频繁')
  const recommendations = wrapper.get('[data-testid="ai-recommendations"]')
  expect(recommendations.text()).toContain('已绑定其他模型')
  expect(recommendations.text()).toContain('缺少Function Call')
  await button('绑定所选功能并保存').trigger('click')
  expect(wrapper.emitted('saveAi')![0][0]).toMatchObject({
    ai_use_case_bindings: { 'copy.generate': { model_id: 'demo' }, 'text.translate': { model_id: 'other' } },
  })
  await button('重试未通过项').trigger('click')
  await button('开始检测（1 项）').trigger('click')
  expect(wrapper.emitted('testAi')![1][0]).toMatchObject({ probe_capabilities: ['tool_calling'] })
})

beforeEach(() => { setActivePinia(createPinia()) })

describe('AuthSettingsPanel 固定 Gemini Canvas 多账号与桌面交接', () => {
  beforeEach(() => vi.stubGlobal('championDesktop', { localOperations: true }))
  afterEach(() => vi.unstubAllGlobals())
  const fixedCanvas = {
    id: 'gemini_canvas_browser', name: 'Gemini Canvas 修图', connection_type: 'browser',
    browser_provider: 'gemini', browser_mode: 'managed_profile', browser_profile: 'canvas',
    browser_port: '', browser_proxy: '', browser_url: 'https://gemini.google.com/share/example',
    canvas_url: 'https://gemini.google.com/share/example',
    provider: 'Gemini Canvas', model: '', capabilities: ['image_edit'], enabled: true, canvas_managed: true,
  }
  const preset = {
    id: 'gemini_canvas', label: 'Gemini Canvas', description: '通过 Gemini 网页修改图片',
    supported_capabilities: ['image_edit'], model: fixedCanvas,
  }
  const apiModel = { id: 'existing', name: '已有模型', connection_type: 'api', provider_id: 'openai', capabilities: [] }

  it('换电脑需主动重新绑定，保留模型地址并清除原设备引用和能力证明', async () => {
    const wrapper = mountPanel({ ai_models: [{
      ...apiModel, model: 'demo', base_url: 'https://example.test/v1', capabilities: ['chat'],
      api_location: 'desktop', api_connection_id: 'a'.repeat(64), api_device_id: 'b'.repeat(64),
      api_device_current: false, api_key_configured: true,
    }] })
    const key = wrapper.get('input[type="password"]')
    expect(key.attributes('disabled')).toBeDefined()
    await wrapper.findAll('button').find(button => button.text() === '改用这台电脑')!.trigger('click')
    expect(key.attributes('disabled')).toBeUndefined()
    const models = (await save(wrapper)).ai_models as Record<string, unknown>[]
    expect(models[0]).toMatchObject({ base_url: 'https://example.test/v1', api_location: 'desktop', api_key: '', capabilities: [] })
    expect(models[0]).not.toHaveProperty('api_device_id')
    expect(models[0]).not.toHaveProperty('api_connection_id')
    wrapper.unmount()
  })

  it('左侧固定展示 Gemini Canvas（不可删除、不可复制），展示登录账号并支持取消登录与代理配置', async () => {
    const logoutSpy = vi.spyOn(settingsApi, 'logoutCanvasAccount').mockResolvedValue({
      ok: true,
      accounts: [{ id: 'acct_b', profile: 'acct_b', email: 'bob@gmail.com', enabled: true, status: 'signed_in' }],
      canvasStatus: {
        scope: 'desktop', desktop_online: true,
        accounts: [{ id: 'acct_b', profile: 'acct_b', email: 'bob@gmail.com', enabled: true, status: 'signed_in' }],
      },
    })
    const toggleSpy = vi.spyOn(settingsApi, 'toggleCanvasAccount').mockResolvedValue({
      ok: true,
      accounts: [{ id: 'acct_b', profile: 'acct_b', email: 'bob@gmail.com', enabled: false, status: 'signed_in' }],
      canvasStatus: {
        scope: 'desktop', desktop_online: true,
        accounts: [{ id: 'acct_b', profile: 'acct_b', email: 'bob@gmail.com', enabled: false, status: 'signed_in' }],
      },
    })
    try {
      const wrapper = mountPanel({
        ai_models: [apiModel, fixedCanvas],
        canvas_status: {
          scope: 'desktop', desktop_online: true,
          accounts: [
            { id: 'acct_a', profile: 'acct_a', email: 'alice@gmail.com', name: 'Alice', enabled: true, status: 'signed_in' },
            { id: 'acct_b', profile: 'acct_b', email: 'bob@gmail.com', name: 'Bob', enabled: true, status: 'signed_in' },
          ],
        },
        ai_use_cases: [{ id: 'image.translate', label: '图片翻译', required_capabilities: ['image_edit'], desktop_capability: 'image_edit' }],
      })
      expect(wrapper.find('[data-testid="add-web-model"]').exists()).toBe(false)
      const canvasTab = wrapper.get('[data-testid="model-tab-gemini-canvas"]')
      expect(canvasTab.attributes('data-pinned')).toBe('true')
      expect(canvasTab.classes()).toContain('bg-info-50/80')
      expect(canvasTab.text()).toContain('已登录 2 / 2 个账号')
      await canvasTab.trigger('click')
      const btn = (label: string) => wrapper.findAll('button').find(b => b.text() === label)!
      expect(btn('删除当前模型').element.disabled).toBe(true)
      expect(btn('复制当前模型').element.disabled).toBe(true)
      expect(wrapper.get('[data-testid="gemini-canvas-panel"]').text()).toContain('alice@gmail.com')
      expect(wrapper.get('[data-testid="gemini-canvas-panel"]').text()).toContain('bob@gmail.com')
      expect(wrapper.get('[data-testid="canvas-managed-url"]').text()).toBe('https://gemini.google.com/share/example')
      expect(wrapper.find('[data-testid="canvas-open-managed-settings"]').exists()).toBe(false)

      await wrapper.get('[data-testid="canvas-logout-acct_a"]').trigger('click')
      await flushPromises()
      expect(logoutSpy).toHaveBeenCalledWith('acct_a')
      const remainingRows = wrapper.findAll('[data-testid="canvas-account-row"]')
      expect(remainingRows).toHaveLength(1)
      expect(remainingRows[0].text()).toContain('bob@gmail.com')
      expect(remainingRows[0].text()).not.toContain('alice@gmail.com')
      expect(wrapper.get('[data-testid="gemini-canvas-panel"]').text()).toContain('已取消登录并清除本机会话：alice@gmail.com')
      expect(canvasTab.text()).toContain('已登录 1 / 1 个账号')

      await wrapper.get('input[aria-label="启用 bob@gmail.com"]').setValue(false)
      await flushPromises()
      expect(toggleSpy).toHaveBeenCalledWith('acct_b', false)

      await wrapper.get('[data-testid="canvas-image-model-select"]').setValue('gemini-3.1-flash-image-preview')
      await wrapper.get('[data-testid="canvas-thinking-level-select"]').setValue('high')
      await wrapper.get('[data-testid="canvas-browser-proxy"]').setValue('http://127.0.0.1:7890')
      const payload = await save(wrapper)
      const savedCanvas = (payload.ai_models as Record<string, unknown>[]).find(m => m.id === 'gemini_canvas_browser')!
      expect(savedCanvas).toMatchObject({
        canvas_managed: true,
        browser_provider: 'gemini',
        model: 'gemini-3.1-flash-image-preview',
        thinking_level: 'high',
        browser_proxy: 'http://127.0.0.1:7890',
        capabilities: ['image_edit'],
      })
      expect(savedCanvas).not.toHaveProperty('canvas_url')
    } finally {
      logoutSpy.mockRestore()
      toggleSpy.mockRestore()
    }
  })

  it('网页端同样展示固定 Gemini Canvas 与在线桌面账号，点击配置或登录直接唤起桌面端', async () => {
    vi.stubGlobal('championDesktop', undefined)
    vi.mocked(launchDesktop).mockClear()
    const wrapper = mountPanel({
      ai_models: [apiModel, fixedCanvas],
      canvas_status: {
        scope: 'web_delegated', desktop_online: true,
        accounts: [{ id: 'canvas', profile: 'canvas', email: 'web-view@gmail.com', enabled: true, status: 'signed_in' }],
      },
      ai_use_cases: [{ id: 'image.translate', label: '图片翻译', required_capabilities: ['image_edit'], desktop_capability: 'image_edit' }],
    })
    await wrapper.get('[data-testid="model-tab-gemini-canvas"]').trigger('click')
    expect(wrapper.get('[data-testid="canvas-web-handoff-banner"]').text()).toContain('在线桌面已连接')
    expect(wrapper.get('[data-testid="gemini-canvas-panel"]').text()).toContain('web-view@gmail.com')
    expect(launchDesktop).not.toHaveBeenCalled()

    await wrapper.get('[data-testid="canvas-add-account"]').trigger('click')
    expect(launchDesktop).toHaveBeenCalledWith(expect.objectContaining({
      target: '/?tab=auth&auth_section=ai_models',
      state: { modelSettings: { selectedModelId: 'gemini_canvas_browser' } },
    }))
    await wrapper.get('[data-testid="canvas-logout-canvas"]').trigger('click')
    expect(launchDesktop).toHaveBeenCalledTimes(2)
    await wrapper.get('[data-testid="canvas-browser-proxy"]').trigger('click')
    expect(launchDesktop).toHaveBeenCalledTimes(3)
    wrapper.unmount()
  })

  it('存在过期的 Canvas 账号时在授权配置顶部与侧栏醒目提示，点击可直达重新登录', async () => {
    const wrapper = mountPanel({
      ai_models: [apiModel, fixedCanvas],
      canvas_status: {
        scope: 'desktop',
        desktop_online: true,
        accounts: [
          { id: 'acct_ok', profile: 'acct_ok', email: 'alice@gmail.com', enabled: true, status: 'signed_in' },
          { id: 'acct_exp', profile: 'acct_exp', email: 'expired@gmail.com', enabled: true, status: 'login_required' },
        ],
      },
      ai_use_cases: [{ id: 'image.translate', label: '图片翻译', required_capabilities: ['image_edit'], desktop_capability: 'image_edit' }],
    })
    expect(wrapper.get('[data-testid="auth-tab-canvas-expired-badge"]').text()).toContain('1 个待验证')
    expect(wrapper.get('[data-testid="model-tab-gemini-canvas"]').text()).toContain('已登录 1 / 2 · 1 个待验证')
    const topBanner = wrapper.get('[data-testid="auth-canvas-expired-banner"]')
    expect(topBanner.text()).toContain('expired@gmail.com')

    await wrapper.get('[data-testid="auth-canvas-expired-goto"]').trigger('click')
    expect(wrapper.find('[data-testid="auth-canvas-expired-banner"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="canvas-expired-accounts-banner"]').text()).toContain('expired@gmail.com')
    wrapper.unmount()
  })

  it('只有改绑到本机模型时才交接，桌面恢复待保存的绑定', async () => {
    vi.stubGlobal('championDesktop', undefined)
    vi.mocked(launchDesktop).mockClear()
    const config = {
      ai_models: [apiModel, fixedCanvas],
      ai_use_cases: [{ id: 'image.translate', label: '图片翻译', required_capabilities: ['image_edit'], desktop_capability: 'image_edit' }],
    }
    const web = mountPanel(config)
    await web.get('[data-testid="auth-settings-tab-ai_bindings"]').trigger('click')
    const saveButton = web.get('[data-testid="save-ai-bindings"]')
    expect(saveButton.element.closest('header')?.classList.contains('page-header-sticky')).toBe(true)
    const fields = web.get('[data-testid="ai-bindings-section"]').element
    const select = web.findAll('select').find(item => fields.contains(item.element))!
    await select.setValue(fixedCanvas.id)
    await saveButton.trigger('click')
    const context = vi.mocked(launchDesktop).mock.calls[0][0]!
    expect(context.state?.modelSettings?.bindings).toMatchObject({ 'image.translate': { model_id: fixedCanvas.id } })
    expect(web.emitted('saveAi')).toBeUndefined()
    web.unmount()

    vi.stubGlobal('championDesktop', { localOperations: true })
    const desktop = mountPanel(config)
    try {
      receivedDesktopHandoff.value = { requestId: 'binding', target: context.target!, state: context.state! }
      await flushPromises()
      expect(desktop.get('[data-testid="auth-settings-tab-ai_bindings"]').attributes('aria-selected')).toBe('true')
      await desktop.get('[data-testid="save-ai-bindings"]').trigger('click')
      expect(desktop.emitted('saveAi')?.[0][0]).toEqual({ ai_use_case_bindings: context.state?.modelSettings?.bindings })
      expect(launchDesktop).toHaveBeenCalledOnce()
    } finally {
      receivedDesktopHandoff.value = null
      desktop.unmount()
    }
  })

  it('手动切换网页模式必须选择服务商，已保存目录外服务商保持可读取', async () => {
    const wrapper = mountPanel({ ai_models: [apiModel], browser_presets: [preset] })
    await wrapper.get('[data-testid="ai-connection-type"]').setValue('browser')
    await wrapper.findAll('button').find(button => button.text() === '保存 AI 设置')!.trigger('click')
    expect(wrapper.emitted('saveAi')).toBeUndefined()
    expect(wrapper.get('[role="alert"]').text()).toContain('选择服务商')
    await wrapper.get('[data-testid="web-provider-id"]').setValue('gemini')
    const payload = await save(wrapper)
    expect((payload.ai_models as Record<string, unknown>[])[0]).toMatchObject({
      connection_type: 'browser', browser_provider: 'gemini', browser_url: preset.model.browser_url,
      browser_mode: 'managed_profile', browser_profile: 'canvas',
    })
  })

  it('单个模型自动保存回读时保留其他模型未提交的编辑', async () => {
    const wrapper = mountPanel({ ai_models: [apiModel, fixedCanvas], browser_presets: [preset] })
    await wrapper.get('input[placeholder="例如 DeepSeek 文本模型"]').setValue('尚未保存的名称')
    expect(wrapper.emitted('saveAi')).toBeUndefined()
    await wrapper.setProps({ aiConfig: { ai_models: [apiModel, { ...fixedCanvas, timeout_seconds: 240 }], browser_presets: [preset] } })
    expect((wrapper.get('input[placeholder="例如 DeepSeek 文本模型"]').element as HTMLInputElement).value).toBe('尚未保存的名称')
  })
})

describe('AuthSettingsPanel credential lifecycle', () => {
  it('1688 授权按角色展示卡片：普通用户只显示万邦，管理员显示全部三张卡', async () => {
    setActivePinia(createPinia())
    const account = useAccountStore()
    account.user = { id: 'u1', email: 'u@example.com', display_name: '普通用户', role: 'user', status: 'enabled', created_at: 0, updated_at: 0 }
    const userWrapper = mountPanel()
    await userWrapper.get('[data-testid="auth-settings-tab-alibaba"]').trigger('click')
    expect(userWrapper.findAll('alibaba-settings-panel-stub').map(card => card.attributes('provider')))
      .toEqual(['onebound'])
    expect(userWrapper.find('[data-testid="transient-1688-access-token"]').exists()).toBe(false)
    await userWrapper.get('[data-testid="auth-settings-tab-ai_models"]').trigger('click')
    await userWrapper.get('input[placeholder="例如 DeepSeek 文本模型"]').setValue('我的模型')
    const payload = await save(userWrapper)
    expect(payload).not.toHaveProperty('1688_api')
    userWrapper.unmount()

    account.user = { id: 'a1', email: 'a@example.com', display_name: '管理员', role: 'admin', status: 'enabled', created_at: 0, updated_at: 0 }
    const adminWrapper = mountPanel()
    await adminWrapper.get('[data-testid="auth-settings-tab-alibaba"]').trigger('click')
    expect(adminWrapper.findAll('alibaba-settings-panel-stub').map(card => card.attributes('provider')))
      .toEqual(['alibaba', 'alibaba_crossborder', 'onebound'])
    adminWrapper.unmount()
  })

  it('异步配置尚未返回时可渲染空平台状态', async () => {
    const wrapper = mountPanel({}, [])

    expect(wrapper.text()).toContain('平台配置加载中')
    await wrapper.setProps({ platformOptions: defaultPlatformOptions })
    expect(wrapper.text()).toContain('Mercado Libre')
  })

  it('Ozon 授权测试直接提交尚未保存的表单凭据', async () => {
    const wrapper = mountPanel({}, [{ key: 'ozon', label: 'Ozon', sites: [] }])

    await wrapper.get('[data-testid="auth-settings-tab-stores"]').trigger('click')
    await wrapper.get('[data-testid="store-platform-select"]').setValue('ozon')
    await wrapper.get('[data-testid="ozon-client-id"]').setValue('unsaved-client')
    await wrapper.get('[data-testid="ozon-api-key"]').setValue('unsaved-api-key')
    await wrapper.get('[data-testid="test-ozon-auth"]').trigger('click')

    expect(wrapper.emitted('testAuth')?.[0]).toEqual([
      'ozon',
      '',
      {
        ozon: {
          client_id: 'unsaved-client',
          api_key: 'unsaved-api-key',
        },
      },
    ])
  })

  it('Yandex 授权测试提交未保存的 Token 与 Campaign ID', async () => {
    const wrapper = mountPanel({}, [{ key: 'yandex', label: 'Yandex', sites: [] }])

    await wrapper.get('[data-testid="auth-settings-tab-stores"]').trigger('click')
    await wrapper.get('[data-testid="store-platform-select"]').setValue('yandex')
    expect(wrapper.text()).not.toContain('在线授权校验将在接入对应 API 后启用')

    await wrapper.get('[data-testid="yandex-api-token"]').setValue('unsaved-token')
    await wrapper.get('[data-testid="yandex-campaign-id"]').setValue('123456')
    await wrapper.get('[data-testid="test-yandex-auth"]').trigger('click')

    expect(wrapper.emitted('testAuth')?.[0]).toEqual([
      'yandex',
      '',
      {
        yandex: {
          api_token: 'unsaved-token',
          campaign_id: '123456',
        },
      },
    ])
  })

  it('Yandex Campaign ID 输入提示区分 Campaign ID 与 Business ID', async () => {
    const wrapper = mountPanel({}, [{ key: 'yandex', label: 'Yandex', sites: [] }])

    await wrapper.get('[data-testid="auth-settings-tab-stores"]').trigger('click')
    await wrapper.get('[data-testid="store-platform-select"]').setValue('yandex')

    const hint = wrapper.get('[data-testid="yandex-campaign-id-hint"]')
    expect(hint.text()).toContain('请填写 Campaign ID（店铺 ID）')
    expect(hint.text()).toContain('不要填写 Business ID（柜台 ID）')
    expect(hint.text()).toContain('API 和模块')
  })

  it('Yandex 保存授权时一并提交 Campaign ID', async () => {
    const wrapper = mountPanel({}, [{ key: 'yandex', label: 'Yandex', sites: [] }])

    await wrapper.get('[data-testid="auth-settings-tab-stores"]').trigger('click')
    await wrapper.get('[data-testid="store-platform-select"]').setValue('yandex')
    await wrapper.get('[data-testid="yandex-api-token"]').setValue('saved-token')
    await wrapper.get('[data-testid="yandex-campaign-id"]').setValue('654321')

    const saveButton = wrapper.findAll('button').find((button) => button.text() === '保存当前平台授权')
    expect(saveButton).toBeDefined()
    await saveButton!.trigger('click')

    expect(wrapper.emitted('saveStore')?.[0]).toEqual([{
      yandex: { api_token: 'saved-token', campaign_id: '654321' },
    }])
  })

  it('Yandex 回填已保存 Campaign ID 并展示已验证店铺元数据', async () => {
    const wrapper = mountPanel({}, [{ key: 'yandex', label: 'Yandex', sites: [] }], {
      yandex: {
        api_token: 'tok...ken',
        campaign_id: '111',
        business_id: '222',
        business_name: 'Example Business',
        shop_name: 'example-shop.market',
        placement_type: 'FBS',
        api_availability: 'AVAILABLE',
        api_key_name: 'erp-publish-key',
        auth_scopes: ['marketplace:offers', 'marketplace:prices'],
        only_default_price: false,
        stock_update_mode: 'campaign_warehouses',
        warehouse_ids: [9, 7],
        capabilities_verified_at: '2026-08-17T00:00:00Z',
        auth_status: '测试成功',
      },
    })

    await wrapper.get('[data-testid="auth-settings-tab-stores"]').trigger('click')
    await wrapper.get('[data-testid="store-platform-select"]').setValue('yandex')

    expect((wrapper.get('[data-testid="yandex-campaign-id"]').element as HTMLInputElement).value).toBe('111')
    const text = wrapper.text()
    expect(text).toContain('已验证店铺信息')
    expect(text).toContain('222')
    expect(text).toContain('example-shop.market')
    expect(text).toContain('FBS')
    expect(text).toContain('AVAILABLE')
    expect(text).toContain('marketplace:offers、marketplace:prices')
    expect(text).toContain('仓库 9、7')
    expect(text).toContain('Campaign 级价格')
    expect(text).toContain(`验证于 ${formatDateTime('2026-08-17T00:00:00Z')}`)
    expect(text).not.toContain('2026-08-17T00:00:00Z')
  })

})

describe('AuthSettingsPanel AI 功能绑定高级设置', () => {
  const qwenConfig = {
    ai_models: [
      {
        id: 'qwen_translation',
        name: 'Qwen 翻译',
        connection_type: 'api',
        provider: '阿里云百炼 / Qwen',
        provider_id: 'alibaba',
        api_style: 'openai_responses',
        model: 'qwen3.7-plus',
        capabilities: ['chat', 'json'],
        enabled: true,
        generation_capabilities: {
          status: 'supported',
          provider_id: 'alibaba',
          api_style: 'openai_responses',
          temperature: { status: 'supported' },
          max_output_tokens: { status: 'supported' },
          reasoning: {
            status: 'supported',
            modes: ['disabled', 'enabled'],
            efforts: ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'],
            supports_budget_tokens: false,
            note: 'Responses 使用 reasoning.effort。',
          },
        },
      },
    ],
    ai_use_cases: [
      {
        id: 'text.translate',
        label: '翻译',
        required_capabilities: ['chat', 'json'],
      },
    ],
    ai_use_case_bindings: {
      'text.translate': { model_id: 'qwen_translation' },
    },
    ai_use_case_prompts: {
      'text.translate': { path: 'config/prompts/text_translate.json' },
    },
    providers: [
      { id: 'openai', label: 'OpenAI（官方 / 兼容协议）', provider_family: 'openai', default_base_url: 'https://api.openai.com/v1', default_api_style: 'openai_compatible', supported_api_styles: ['openai_compatible', 'openai_responses'], model_discovery: 'openai_models' },
      { id: 'anthropic', label: 'Anthropic（Claude）', provider_family: 'anthropic', default_base_url: 'https://api.anthropic.com', default_api_style: 'anthropic_messages', supported_api_styles: ['anthropic_messages'], model_discovery: 'anthropic_models' },
      { id: 'google', label: 'Google Gemini', provider_family: 'google', default_base_url: 'https://generativelanguage.googleapis.com', default_api_style: 'google_gemini', supported_api_styles: ['google_gemini'], model_discovery: 'google_models' },
      { id: 'alibaba', label: '阿里云百炼 / Qwen', provider_family: 'alibaba', supported_api_styles: ['openai_compatible', 'openai_responses'], model_discovery: 'openai_models' },
      { id: 'omlx', label: 'oMLX（本地模型）', provider_family: 'omlx', default_base_url: 'http://127.0.0.1:8000/v1', default_api_style: 'openai_compatible', supported_api_styles: ['openai_compatible', 'openai_responses'], model_discovery: 'openai_models' },
    ],
  }

  it('旧 oMLX 沿用服务器，新建默认我的电脑，手选位置后切换服务商不覆盖', async () => {
    const wrapper = mountPanel({ ...qwenConfig, ai_models: [{ id: 'existing', connection_type: 'api', provider_id: 'omlx' }] })
    const location = () => wrapper.get<HTMLSelectElement>('[data-testid="ai-api-location"]')
    expect(location().element.value).toBe('server')
    await wrapper.findAll('button').find(button => button.text() === '添加模型')!.trigger('click')
    const provider = wrapper.get('[data-testid="ai-provider-id"]')
    await provider.setValue('omlx')
    expect(location().element.value).toBe('desktop')
    expect(wrapper.get('input[placeholder="https://api.example.com/v1"]').element).toHaveProperty('value', 'http://127.0.0.1:8000/v1')
    await location().setValue('server')
    await provider.setValue('openai')
    await location().setValue('desktop')
    expect(wrapper.text()).toContain('桌面端配置')
    expect(wrapper.get('input[type="password"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('将服务商预设与 API 协议作为两个独立维度展示', () => {
    const wrapper = mountPanel(qwenConfig)

    expect(wrapper.text()).toContain('服务商')
    expect(wrapper.text()).toContain('API 协议')
    expect(wrapper.text()).not.toContain('自定义服务')
    expect(wrapper.get('[data-testid="ai-provider-id"]').findAll('option').map((item) => item.text())).toEqual([
      '请选择服务商',
      'OpenAI（官方 / 兼容协议）',
      'Anthropic（Claude）',
      'Google Gemini',
      '阿里云百炼 / Qwen',
      'oMLX（本地模型）',
    ])
    expect(wrapper.get('[data-testid="ai-api-style"]').findAll('option').map((item) => item.text())).toEqual([
      'Chat Completions',
      'Responses',
    ])
  })

  it('保存统一生成配置，不在前端拼接厂商字段', async () => {
    const wrapper = mountPanel(qwenConfig)
    await wrapper.get('[data-testid="auth-settings-tab-ai_bindings"]').trigger('click')

    await wrapper.get('[data-testid="generation-temperature-text.translate"]').setValue('0')
    await wrapper.get('[data-testid="generation-max-output-text.translate"]').setValue('3000')
    await wrapper.get('[data-testid="generation-reasoning-mode-text.translate"]').setValue('disabled')
    await wrapper.get('[data-testid="save-ai-bindings"]').trigger('click')

    const payload = wrapper.emitted('saveAi')?.[0]?.[0] as Record<string, unknown>
    const bindings = payload.ai_use_case_bindings as Record<string, Record<string, unknown>>
    expect(bindings['text.translate']).toEqual({
      model_id: 'qwen_translation',
      timeout_override_seconds: '',
      generation: {
        temperature: '0',
        max_output_tokens: '3000',
        reasoning: { mode: 'disabled' },
      },
    })
    expect(JSON.stringify(bindings)).not.toContain('enable_thinking')
    expect(JSON.stringify(bindings)).not.toContain('reasoning_effort')
  })

  it('模型配置只提交 provider_id，不再提交 provider_family', async () => {
    const wrapper = mountPanel(qwenConfig)
    await wrapper.get('[data-testid="ai-provider-id"]').setValue('openai')
    const saveButton = wrapper.findAll('button').find((button) => button.text() === '保存 AI 设置')
    expect(saveButton).toBeDefined()
    await saveButton!.trigger('click')

    const payload = wrapper.emitted('saveAi')?.[0]?.[0] as Record<string, unknown>
    const models = payload.ai_models as Array<Record<string, unknown>>
    expect(models[0].provider_id).toBe('openai')
    expect(models[0]).not.toHaveProperty('provider_family')
  })

  it('缺少 provider_id 的旧配置不会被强制归类到现有服务商', () => {
    const legacyConfig = JSON.parse(JSON.stringify(qwenConfig))
    legacyConfig.ai_models[0].provider = 'OpenAI-Compatible'
    delete legacyConfig.ai_models[0].provider_id
    legacyConfig.ai_models[0].base_url = 'https://proxy.example.invalid/v1'

    const wrapper = mountPanel(legacyConfig)

    expect((wrapper.get('[data-testid="ai-provider-id"]').element as HTMLSelectElement).value).toBe('')
    expect(wrapper.text()).toContain('未选择服务商')
    expect(wrapper.get('[data-testid="ai-provider-id"]').findAll('option').map((item) => item.text())).not.toContain('自定义服务')
  })

  it.each([
    ['chat', '文本', '简单问候'],
    ['json', 'JSON 模式', '返回一个 JSON 对象'],
    ['web_search', '联网搜索', '成都此刻的天气'],
    ['tool_calling', 'Function Call', '调用测试工具'],
    ['image_understanding', '图片理解', '两张测试图片'],
    ['image_generate', '图像生成', '蓝色方块'],
    ['image_edit', '图像编辑', '红色改为蓝色'],
  ])('%s 测试展示固定说明，只提交能力选择', async (capability, label, description) => {
    const wrapper = mountPanel({
      ...qwenConfig,
      ai_models: [{ ...qwenConfig.ai_models[0], capabilities: [] }],
    })
    const toggle = wrapper.findAll('label').find(item => item.text().trim() === label)!.get('input')
    await toggle.setValue(true)

    const dialog = wrapper.get('[data-testid="capability-probe-dialog"]')
    expect(dialog.get('[data-testid="capability-probe-description"]').text()).toContain(description)
    expect(dialog.find('textarea, input, [contenteditable="true"]').exists()).toBe(false)
    expect(wrapper.emitted('testAi')).toBeUndefined()

    await dialog.findAll('button').find(button => button.text() === '确定测试')!.trigger('click')
    const payload = wrapper.emitted('testAi')!.at(-1)![0] as Record<string, unknown>
    expect(payload).toMatchObject({
      probe_only_capability: capability,
      probe_capabilities: true,
      test_trigger: 'capability_checkbox',
      capabilities: [],
    })
    expect(payload).not.toHaveProperty('probe_messages')
    expect(payload).not.toHaveProperty('probe_image_prompt')
    expect(wrapper.get('[data-testid="capability-probe-dialog"]').findAll('button').map(button => [button.text(), button.attributes('disabled') !== undefined])).toEqual([
      ['关闭', true],
      ['取消', true],
      ['测试中', true],
    ])
    wrapper.unmount()
  })

  it('能力测试弹窗不进入模态顶层并沿用遮罩手势：内部拖出不关闭，正常遮罩点击关闭', async () => {
    const showModal = vi.spyOn(HTMLDialogElement.prototype, 'showModal')
    const wrapper = mountPanel({
      ...qwenConfig,
      ai_models: [{ ...qwenConfig.ai_models[0], capabilities: [] }],
    })
    try {
      const toggle = wrapper.findAll('label').find(item => item.text().trim() === '文本')!.get('input')
      await toggle.setValue(true)
      expect(showModal).not.toHaveBeenCalled()
      const dialog = wrapper.get('[data-testid="capability-probe-dialog"]')
      const backdrop = wrapper.get('[data-testid="workspace-dialog-backdrop"]')
      const pointer = { isPrimary: true, button: 0, pointerId: 1 }
      expect(dialog.attributes('aria-modal')).toBe('false')

      await dialog.get('[data-testid="capability-probe-description"]').trigger('pointerdown', pointer)
      await backdrop.trigger('pointerup', pointer)
      expect(wrapper.find('[data-testid="workspace-dialog-backdrop"]').exists()).toBe(true)

      await backdrop.trigger('pointerdown', pointer)
      await backdrop.trigger('pointerup', pointer)
      expect(wrapper.find('[data-testid="workspace-dialog-backdrop"]').exists()).toBe(false)
    } finally {
      showModal.mockRestore()
      wrapper.unmount()
    }
  })

  it('全量检测需明确确认，内部拖到遮罩保留弹窗，正常遮罩单击关闭', async () => {
    const wrapper = mountPanel(qwenConfig)
    const buttons = wrapper.findAll('button')
    expect(buttons.some(button => button.text() === '快速检测')).toBe(false)
    await buttons.find(button => button.text() === '一键检测全部能力')!.trigger('click')
    const dialog = wrapper.get('[data-testid="batch-probe-dialog"]')
    expect(dialog.text()).toContain('开始检测（7 项）')
    const backdrop = wrapper.get('[data-testid="workspace-dialog-backdrop"]')
    const pointer = { isPrimary: true, button: 0, pointerId: 1 }
    await dialog.get('p').trigger('pointerdown', pointer)
    await backdrop.trigger('pointerup', pointer)
    expect(wrapper.find('[data-testid="workspace-dialog-backdrop"]').exists()).toBe(true)
    await backdrop.trigger('pointerdown', pointer)
    await backdrop.trigger('pointerup', pointer)
    expect(wrapper.find('[data-testid="workspace-dialog-backdrop"]').exists()).toBe(false)
    expect(wrapper.emitted('testAi')).toBeUndefined()
    wrapper.unmount()
  })

  it('图片理解通过双图测试后才可用于套图规划', async () => {
    const wrapper = mountPanel({
      ...qwenConfig,
      ai_use_cases: [{ id: 'image.plan', label: '套图规划', required_capabilities: ['chat', 'json', 'image_understanding'] }],
      ai_use_case_prompts: { 'image.plan': { path: 'config/prompts/image_set_plan.json' } },
    })
    const toggle = wrapper.findAll('label').find(label => label.text().trim() === '图片理解')!.get('input')
    const select = wrapper.get('[data-testid="binding-model-image.plan"]')
    expect(select.find('option[value="qwen_translation"]').exists()).toBe(false)
    await toggle.setValue(true)
    expect(wrapper.text()).toContain('两张测试图片')
    await wrapper.findAll('button').find(button => button.text() === '确定测试')!.trigger('click')
    expect(wrapper.emitted('testAi')?.at(-1)?.[0]).toMatchObject({
      probe_only_capability: 'image_understanding', capabilities: ['chat', 'json'],
    })
    await wrapper.setProps({ lastResult: {
      ok: true, message: '', error: '', errorCode: '', nextAction: '',
      raw: {
        channel: 'ai_model', model_id: 'qwen_translation', test_trigger: 'capability_checkbox',
        supported_capabilities: ['image_understanding'],
        capability_results: { image_understanding: { ok: true, capability_profile: { tested: true, version: 2 } } },
      },
    } })
    expect(select.find('option[value="qwen_translation"]').exists()).toBe(true)
    expect((await save(wrapper)).ai_models).toEqual([expect.objectContaining({
      capability_profiles: { image_understanding: expect.objectContaining({ tested: true }) },
    })])
  })

  it('能力探测不会在请求前伪造待测 capability', async () => {
    const wrapper = mountPanel(qwenConfig)
    const functionCallLabel = wrapper
      .findAll('label')
      .find((label) => label.text().includes('Function Call'))
    expect(functionCallLabel).toBeDefined()

    await functionCallLabel!.get('input[type="checkbox"]').setValue(true)
    const confirm = wrapper
      .findAll('button')
      .find((button) => button.text() === '确定测试')
    expect(confirm).toBeDefined()
    await confirm!.trigger('click')

    const events = wrapper.emitted('testAi') || []
    const payload = events.at(-1)?.[0] as Record<string, unknown>
    expect(payload.probe_only_capability).toBe('tool_calling')
    expect(payload.probe_capabilities).toBe(true)
    expect(payload.capabilities).toEqual(['chat', 'json'])
  })

  it('切换为 Anthropic 或 Google Gemini 时自动匹配原生协议并开放 Thinking', async () => {
    const wrapper = mountPanel(qwenConfig)

    await wrapper.get('[data-testid="ai-provider-id"]').setValue('anthropic')
    expect(wrapper.get('[data-testid="ai-api-style"]').findAll('option').map((item) => item.text())).toEqual([
      'Anthropic Messages',
    ])
    expect((wrapper.get('[data-testid="ai-api-style"]').element as HTMLSelectElement).value).toBe('anthropic_messages')
    expect(wrapper.get('[data-testid="ai-model-thinking"]').attributes('disabled')).toBeUndefined()

    await wrapper.get('[data-testid="ai-provider-id"]').setValue('google')
    expect(wrapper.get('[data-testid="ai-api-style"]').findAll('option').map((item) => item.text())).toEqual([
      'Google Gemini',
    ])
    expect((wrapper.get('[data-testid="ai-api-style"]').element as HTMLSelectElement).value).toBe('google_gemini')
    expect(wrapper.get('[data-testid="ai-model-thinking"]').attributes('disabled')).toBeUndefined()
  })

  it('API 协议收进折叠高级配置，OpenAI 兼容默认走 Chat Completions 并按型号自动切 Responses', async () => {
    const wrapper = mountPanel(qwenConfig)
    const advanced = wrapper.get<HTMLDetailsElement>('[data-testid="ai-model-advanced"]')
    expect(advanced.element.open).toBe(false)
    expect(advanced.find('[data-testid="ai-api-style"]').exists()).toBe(true)

    const addButton = wrapper.findAll('button').find((button) => button.text().includes('添加模型'))
    expect(addButton).toBeDefined()
    await addButton!.trigger('click')
    const apiStyleSelect = () => wrapper.get('[data-testid="ai-api-style"]').element as HTMLSelectElement
    expect(apiStyleSelect().value).toBe('openai_compatible')

    const modelInput = wrapper.get('input[placeholder*="输入模型 ID"]')
    await modelInput.setValue('gpt-5')
    await modelInput.trigger('input')
    expect(apiStyleSelect().value).toBe('openai_responses')

    const baseUrlInput = wrapper.get('input[placeholder="https://api.example.com/v1"]')
    await baseUrlInput.setValue('https://v2.pincc.ai/v1')
    await modelInput.setValue('deepseek-flash')
    await modelInput.trigger('input')
    expect(apiStyleSelect().value).toBe('openai_compatible')

    await modelInput.setValue('gpt-5.2-codex')
    await modelInput.trigger('input')
    expect(apiStyleSelect().value).toBe('openai_responses')
  })

  it('已保存的 DeepSeek 旧配置继续展示并开放 Thinking 勾选框与推理参数', async () => {
    const deepseekConfig = JSON.parse(JSON.stringify(qwenConfig))
    deepseekConfig.ai_models[0].provider_id = 'deepseek'
    deepseekConfig.ai_models[0].api_style = 'openai_compatible'
    delete deepseekConfig.ai_models[0].generation_capabilities
    const wrapper = mountPanel(deepseekConfig)

    expect(wrapper.get('[data-testid="ai-provider-id"]').findAll('option').map((item) => item.text())).toContain('DeepSeek（已保存配置）')
    await wrapper.get('[data-testid="auth-settings-tab-ai_bindings"]').trigger('click')
    expect(wrapper.get('[data-testid="generation-reasoning-mode-text.translate"]').attributes('disabled')).toBeUndefined()

    await wrapper.get('[data-testid="auth-settings-tab-ai_models"]').trigger('click')
    const thinkingToggle = wrapper.get('[data-testid="ai-model-thinking"]')
    expect(thinkingToggle.attributes('disabled')).toBeUndefined()
    await thinkingToggle.setValue(true)
    const saved = await save(wrapper)
    expect((saved.ai_models as Array<Record<string, unknown>>)[0].thinking_enabled).toBe(true)
  })

  it('未选择服务商时禁用 Thinking 勾选框和功能绑定推理参数', async () => {
    const unknownConfig = JSON.parse(JSON.stringify(qwenConfig))
    unknownConfig.ai_models[0].provider_id = ''
    delete unknownConfig.ai_models[0].generation_capabilities
    const wrapper = mountPanel(unknownConfig)

    expect(wrapper.get('[data-testid="ai-model-thinking"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="auth-settings-tab-ai_bindings"]').trigger('click')
    expect(wrapper.get('[data-testid="generation-reasoning-mode-text.translate"]').attributes('disabled')).toBeDefined()
  })

  it('继承模式下可直接选择推理强度，并自动切换为开启', async () => {
    const wrapper = mountPanel(qwenConfig)
    await wrapper.get('[data-testid="auth-settings-tab-ai_bindings"]').trigger('click')
    const effort = wrapper.get('[data-testid="generation-reasoning-effort-text.translate"]')

    expect(effort.attributes('disabled')).toBeUndefined()
    await effort.setValue('low')
    await wrapper.get('[data-testid="save-ai-bindings"]').trigger('click')

    const payload = wrapper.emitted('saveAi')?.[0]?.[0] as Record<string, unknown>
    const bindings = payload.ai_use_case_bindings as Record<string, Record<string, unknown>>
    expect(bindings['text.translate'].generation).toEqual({
      reasoning: { mode: 'enabled', effort: 'low' },
    })
  })

  it('功能绑定收敛为 2 个主槽位与折叠高级覆盖，支持跟随默认通用模型与一键恢复', async () => {
    const simplifiedConfig = {
      ...qwenConfig,
      ai_models: [
        {
          id: 'main_ds',
          name: 'pniccDeepSeek',
          connection_type: 'api',
          provider: 'OpenAI（官方 / 兼容协议）',
          provider_id: 'openai',
          api_style: 'openai_compatible',
          base_url: 'https://v2.pincc.ai/v1',
          model: 'deepseek-chat',
          capabilities: ['chat', 'json', 'tool_calling'],
          enabled: true,
        },
        {
          id: 'vision_model',
          name: '识图专用模型',
          connection_type: 'api',
          provider: 'OpenAI（官方 / 兼容协议）',
          provider_id: 'openai',
          api_style: 'openai_compatible',
          base_url: 'https://api.openai.com/v1',
          model: 'gpt-4o',
          capabilities: ['chat', 'json', 'tool_calling', 'image_understanding'],
          enabled: true,
        },
        {
          id: 'gemini_canvas_browser',
          name: 'Gemini Canvas 修图',
          connection_type: 'browser',
          provider: 'Gemini Canvas',
          browser_provider: 'gemini',
          capabilities: ['image_edit'],
          canvas_managed: true,
          enabled: true,
        },
      ],
      ai_use_cases: [
        { id: 'global.chat', label: '全局 AI', required_capabilities: ['chat', 'tool_calling'] },
        { id: 'image.translate', label: '图片翻译/重绘', desktop_capability: 'image_edit', required_capabilities: ['image_edit'] },
        { id: 'category.product_match', label: '商品类目候选匹配', required_capabilities: ['chat', 'json', 'tool_calling'] },
        { id: 'copy.generate', label: '商品 AI 文案', required_capabilities: ['chat', 'json'] },
        { id: 'text.translate', label: '翻译', required_capabilities: ['chat', 'json'] },
      ],
      ai_use_case_bindings: {
        'global.chat': { model_id: 'main_ds' },
        'category.product_match': { model_id: 'vision_model' },
      },
    }

    const wrapper = mountPanel(simplifiedConfig)
    await wrapper.get('[data-testid="auth-settings-tab-ai_bindings"]').trigger('click')

    const primary = wrapper.get('[data-testid="ai-bindings-primary"]')
    expect(primary.findAll('[data-testid^="primary-binding-card-"]')).toHaveLength(2)
    expect(primary.text()).toContain('默认通用模型')
    expect(primary.text()).toContain('图片翻译/重绘模型')

    const advanced = wrapper.get<HTMLDetailsElement>('[data-testid="ai-bindings-advanced"]')
    expect(advanced.element.open).toBe(false)
    expect(wrapper.get('[data-testid="ai-bindings-advanced-summary"]').text()).toContain('已单独覆盖 1 项模型')

    // 子功能默认选项为“跟随默认通用模型（pniccDeepSeek）”
    const copySelect = wrapper.get('[data-testid="binding-model-copy.generate"]')
    expect(copySelect.find('option[value=""]').text()).toBe('跟随默认通用模型（pniccDeepSeek）')

    // 点击“全部恢复跟随默认”清除旧的 category.product_match 单独绑定并保存
    await wrapper.get('[data-testid="reset-all-model-overrides"]').trigger('click')
    expect(wrapper.get('[data-testid="ai-bindings-advanced-summary"]').text()).toContain('均跟随默认通用模型')
    await wrapper.get('[data-testid="save-ai-bindings"]').trigger('click')
    const payload = wrapper.emitted('saveAi')?.[0]?.[0] as Record<string, unknown>
    expect(payload.ai_use_case_bindings).toEqual({
      'global.chat': { model_id: 'main_ds', timeout_override_seconds: '' },
    })
  })

  it('不展示环境变量输入框；换 Key 不清能力与模型，改模型清能力并自动解绑失效功能', async () => {
    const config = {
      ...qwenConfig,
      ai_models: [
        {
          id: 'main_model',
          name: 'deepseepTokenShop',
          connection_type: 'api',
          provider: 'OpenAI（官方 / 兼容协议）',
          provider_id: 'openai',
          api_style: 'openai_compatible',
          base_url: 'https://api.example.invalid/v1',
          api_key_configured: true,
          model: 'deepseek-chat',
          capabilities: ['chat', 'tool_calling'],
          capability_profiles: {
            chat: { tested: true, version: 2 },
            tool_calling: { tested: true, version: 2 },
          },
          enabled: true,
        },
      ],
      ai_use_cases: [
        { id: 'global.chat', label: '全局 AI', required_capabilities: ['chat', 'tool_calling'] },
      ],
      ai_use_case_bindings: {
        'global.chat': { model_id: 'main_model' },
      },
    }

    const wrapper = mountPanel(config)
    expect(wrapper.text()).not.toContain('Base URL 环境变量')
    expect(wrapper.text()).not.toContain('API Key 环境变量')

    // 更换 API Key 不清空 model 和已测能力，也不解绑
    const keyInput = wrapper.get('input[type="password"]')
    await keyInput.setValue('sk-rotated-key')
    await keyInput.trigger('input')
    expect((wrapper.get('input[role="combobox"]').element as HTMLInputElement).value).toBe('deepseek-chat')
    let saved = await save(wrapper)
    expect((saved.ai_models as Array<Record<string, unknown>>)[0].capabilities).toEqual(['chat', 'tool_calling'])
    expect(saved.ai_use_case_bindings).toEqual({
      'global.chat': { model_id: 'main_model', timeout_override_seconds: '' },
    })

    // 切换 API 协议不清空 model，但清空已测能力并自动解绑失效的 global.chat
    await wrapper.get('[data-testid="ai-api-style"]').setValue('openai_responses')
    expect((wrapper.get('input[role="combobox"]').element as HTMLInputElement).value).toBe('deepseek-chat')
    saved = await save(wrapper)
    expect((saved.ai_models as Array<Record<string, unknown>>)[0].capabilities).toEqual([])
    expect(saved.ai_use_case_bindings).toEqual({})
  })

  it('整体页面保存按钮统一位于吸顶 PageHeader 右上角，未修改时禁用，订单通知接入收归店铺授权页签', async () => {
    const wrapper = mountPanel(qwenConfig)
    const pageHeader = () => wrapper.get('header.page-header-sticky')
    const contentCard = () => wrapper.findAll('section')[0]!

    expect(wrapper.find('[data-testid="auth-settings-tab-research"]').exists()).toBe(false)
    expect(pageHeader().get('button.page-save-btn').text()).toBe('保存 AI 设置')
    expect(pageHeader().get('button.page-save-btn').attributes('disabled')).toBeDefined()
    expect(contentCard().findAll('button').some(b => b.text() === '保存 AI 设置')).toBe(false)
    expect(wrapper.find('order-integration-settings-stub').exists()).toBe(false)

    await wrapper.get('input[placeholder="例如 DeepSeek 文本模型"]').setValue('新名称')
    expect(pageHeader().get('button.page-save-btn').attributes('disabled')).toBeUndefined()

    await wrapper.get('[data-testid="auth-settings-tab-ai_bindings"]').trigger('click')
    expect(pageHeader().get('[data-testid="save-ai-bindings"]').text()).toBe('保存功能绑定')
    expect(pageHeader().get('[data-testid="save-ai-bindings"]').attributes('disabled')).toBeDefined()
    expect(contentCard().find('[data-testid="save-ai-bindings"]').exists()).toBe(false)
    expect(wrapper.find('order-integration-settings-stub').exists()).toBe(false)

    await wrapper.get('[data-testid="auth-settings-tab-stores"]').trigger('click')
    expect(pageHeader().get('button.page-save-btn').text()).toBe('保存当前平台授权')
    expect(pageHeader().get('button.page-save-btn').attributes('disabled')).toBeDefined()
    expect(contentCard().findAll('button').some(b => b.text() === '保存当前平台授权')).toBe(false)
    expect(wrapper.find('order-integration-settings-stub').exists()).toBe(true)

    await wrapper.get('[data-testid="auth-settings-tab-alibaba"]').trigger('click')
    expect(pageHeader().find('button.page-save-btn').exists()).toBe(false)
    expect(wrapper.find('order-integration-settings-stub').exists()).toBe(false)
  })

  it('功能绑定、AI 模型和店铺授权保存时在吸顶顶栏展示保存中、已保存与后端错误，且键顺序不变时不误判脏态', async () => {
    const config = {
      ...qwenConfig,
      ai_use_cases: [
        { id: 'global.chat', label: '全局对话', required_capabilities: ['chat'] },
        { id: 'copy.generate', label: '文案生成', required_capabilities: ['chat'] },
      ],
      ai_models: [
        { id: 'model_a', name: '模型 A', connection_type: 'api', provider_id: 'openai', model: 'gpt-4o', capabilities: ['chat'], api_key_configured: true },
        { id: 'model_b', name: '模型 B', connection_type: 'api', provider_id: 'openai', model: 'gpt-4o-mini', capabilities: ['chat'], api_key_configured: true },
      ],
      ai_use_case_bindings: {
        'global.chat': { model_id: 'model_a', timeout_override_seconds: '' },
        'copy.generate': { model_id: 'model_b', timeout_override_seconds: '' },
      },
    }
    const wrapper = mountPanel(config)
    const pageHeader = () => wrapper.get('header.page-header-sticky')
    const bindingsBtn = () => pageHeader().get('[data-testid="save-ai-bindings"]')

    await wrapper.get('[data-testid="auth-settings-tab-ai_bindings"]').trigger('click')
    expect(bindingsBtn().attributes('disabled')).toBeDefined()
    expect(bindingsBtn().attributes('title')).toBe('当前没有未保存的修改')

    // 清空再恢复同一项绑定不应因为对象键顺序改变误判为未保存修改
    await wrapper.get('[data-testid="binding-model-global.chat"]').setValue('')
    expect(bindingsBtn().attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="binding-model-global.chat"]').setValue('model_a')
    expect(bindingsBtn().attributes('disabled')).toBeDefined()

    // 正常保存功能绑定：保存中显示 spinner + aria-busy，完成后顶栏明确展示「功能绑定已保存」
    await wrapper.get('[data-testid="binding-model-global.chat"]').setValue('model_b')
    expect(bindingsBtn().attributes('disabled')).toBeUndefined()
    await bindingsBtn().trigger('click')
    expect(wrapper.emitted('saveAi')!.at(-1)![0]).toEqual({
      ai_use_case_bindings: {
        'copy.generate': { model_id: 'model_b', timeout_override_seconds: '' },
        'global.chat': { model_id: 'model_b', timeout_override_seconds: '' },
      },
    })
    await wrapper.setProps({ modelsSaving: true })
    expect(bindingsBtn().text()).toBe('保存中…')
    expect(bindingsBtn().attributes('aria-busy')).toBe('true')

    const nextAiConfig = {
      ...config,
      ai_use_case_bindings: {
        'global.chat': { model_id: 'model_b', timeout_override_seconds: '' },
        'copy.generate': { model_id: 'model_b', timeout_override_seconds: '' },
      },
    }
    await wrapper.setProps({ aiConfig: nextAiConfig, appConfig: nextAiConfig, modelsSaving: false })
    expect(bindingsBtn().text()).toBe('保存功能绑定')
    expect(bindingsBtn().attributes('disabled')).toBeDefined()
    expect(bindingsBtn().attributes('aria-busy')).toBeUndefined()
    expect(pageHeader().get('[data-testid="page-save-feedback"]').attributes('role')).toBe('status')
    expect(pageHeader().get('[data-testid="page-save-feedback"]').text()).toBe('功能绑定已保存')

    // 再次编辑后自动清除“已保存”反馈；若后端返回错误，顶栏与内容区同步展示错误
    await wrapper.get('[data-testid="binding-model-global.chat"]').setValue('model_a')
    expect(pageHeader().find('[data-testid="page-save-feedback"]').exists()).toBe(false)
    await bindingsBtn().trigger('click')
    await wrapper.setProps({ modelsSaving: true })
    await wrapper.setProps({ modelsSaving: false, error: '设置已由其他操作更新，请刷新后重试。' })
    expect(pageHeader().get('[data-testid="page-save-feedback"]').attributes('role')).toBe('alert')
    expect(pageHeader().get('[data-testid="page-save-feedback"]').text()).toBe('设置已由其他操作更新，请刷新后重试。')
    expect(wrapper.get('[data-testid="ai-bindings-section"]').text()).toContain('设置已由其他操作更新，请刷新后重试。')

    // 切换到店铺授权：独立 storeSaving 状态与保存成功反馈
    await wrapper.setProps({ error: '' })
    await wrapper.get('[data-testid="auth-settings-tab-stores"]').trigger('click')
    const storeBtn = () => pageHeader().get('button.page-save-btn')
    expect(storeBtn().attributes('disabled')).toBeDefined()
    await wrapper.get('input[placeholder="App ID"]').setValue('ml-app-1')
    expect(storeBtn().attributes('disabled')).toBeUndefined()
    await storeBtn().trigger('click')
    await wrapper.setProps({ storeSaving: true })
    expect(storeBtn().text()).toBe('保存中…')
    expect(storeBtn().attributes('aria-busy')).toBe('true')
    await wrapper.setProps({
      storeConfig: { mercadolibre: { app_id: 'ml-app-1', redirect_uri: 'https://example.com/callback' } },
      storeSaving: false,
    })
    expect(storeBtn().text()).toBe('保存当前平台授权')
    expect(storeBtn().attributes('disabled')).toBeDefined()
    expect(pageHeader().get('[data-testid="page-save-feedback"]').text()).toBe('平台授权已保存')
  })
})
