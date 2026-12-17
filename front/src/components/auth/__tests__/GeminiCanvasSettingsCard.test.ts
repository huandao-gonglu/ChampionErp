import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as settingsApi from '@/api/workflow/settings'
import GeminiCanvasSettingsCard from '../GeminiCanvasSettingsCard.vue'
import { formatDateTime } from '@/utils/format'

enableAutoUnmount(afterEach)

describe('GeminiCanvasSettingsCard', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.useFakeTimers()
  })
  afterEach(() => { vi.clearAllTimers(); vi.useRealTimers() })

  const pollingProps = {
    model: { id: 'canvas', canvas_managed: true },
    canvasStatus: { scope: 'desktop', desktop_online: true, accounts: [
      { id: 'a', profile: 'a', email: 'a@example.com', enabled: true, status: 'signed_in' as const, busy: false },
    ] },
    isBoundToImageTranslate: true, desktopShell: true, localOperations: true, desktopReason: '', locked: false,
  }

  it('自动刷新账号占用，失败或桌面繁忙返回空列表时保留原列表，恢复后清除提示，卸载停止刷新', async () => {
    const status = { ...pollingProps.canvasStatus, accounts: [{ ...pollingProps.canvasStatus.accounts[0], busy: true }] }
    const fetch = vi.spyOn(settingsApi, 'fetchCanvasAccountsStatus').mockResolvedValue(status)
    const wrapper = mount(GeminiCanvasSettingsCard, { props: pollingProps })
    await vi.advanceTimersByTimeAsync(5000)
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('accountsUpdated')?.[0]?.[0]).toEqual(status)
    await wrapper.setProps({ canvasStatus: status })
    expect(wrapper.text()).toContain('使用中')
    // 桌面繁忙超时回落 desktop_online=false 且空列表时不得清空已有账号。
    fetch.mockResolvedValueOnce({ scope: 'desktop', desktop_online: false, accounts: [] })
    await vi.advanceTimersByTimeAsync(5000)
    expect(wrapper.emitted('accountsUpdated')).toHaveLength(1)
    expect(wrapper.text()).toContain('状态暂未更新')
    expect(wrapper.text()).toContain('a@example.com')
    fetch.mockRejectedValueOnce(new Error('暂时断网'))
    await vi.advanceTimersByTimeAsync(5000)
    expect(wrapper.text()).toContain('状态暂未更新')
    expect(wrapper.text()).toContain('a@example.com')
    await vi.advanceTimersByTimeAsync(5000)
    expect(wrapper.text()).not.toContain('状态暂未更新')
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(10000)
    expect(fetch).toHaveBeenCalledTimes(4)
  })

  it('后台查询不重叠，登录操作的最新回执不会被迟到的旧查询覆盖', async () => {
    let resolveOld!: (value: Awaited<ReturnType<typeof settingsApi.fetchCanvasAccountsStatus>>) => void
    const fetch = vi.spyOn(settingsApi, 'fetchCanvasAccountsStatus').mockReturnValue(new Promise(resolve => { resolveOld = resolve }))
    const status = { ...pollingProps.canvasStatus, accounts: [...pollingProps.canvasStatus.accounts,
      { id: 'b', profile: 'b', email: 'b@example.com', enabled: true, status: 'signed_in' as const, busy: false },
    ] }
    vi.spyOn(settingsApi, 'loginCanvasAccount').mockResolvedValue({ ok: true, accounts: status.accounts, canvasStatus: status })
    const wrapper = mount(GeminiCanvasSettingsCard, { props: pollingProps })
    await vi.advanceTimersByTimeAsync(15000)
    expect(fetch).toHaveBeenCalledTimes(1)
    await wrapper.get('[data-testid="canvas-add-account"]').trigger('click')
    await flushPromises()
    resolveOld(pollingProps.canvasStatus)
    await flushPromises()
    expect(wrapper.emitted('accountsUpdated')).toEqual([[status]])
  })

  it('页面隐藏暂停刷新，回到页面立即获取状态', async () => {
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
    const fetch = vi.spyOn(settingsApi, 'fetchCanvasAccountsStatus').mockResolvedValue(pollingProps.canvasStatus)
    const wrapper = mount(GeminiCanvasSettingsCard, { props: pollingProps })
    visibility.mockReturnValue('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(15000)
    expect(fetch).not.toHaveBeenCalled()
    visibility.mockReturnValue('visible')
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(fetch).toHaveBeenCalledTimes(1)
    await wrapper.setProps({ active: false })
    await vi.advanceTimersByTimeAsync(15000)
    expect(fetch).toHaveBeenCalledTimes(1)
    await wrapper.setProps({ active: true })
    await flushPromises()
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('登录请求遇到网关 524 超时时自动回读账号状态，桌面已完成登录则显示成功且不清空列表', async () => {
    vi.spyOn(settingsApi, 'loginCanvasAccount').mockResolvedValueOnce({
      ok: false,
      accounts: [],
      canvasStatus: undefined,
      gatewayError: true,
      error: '等待登录响应超时（HTTP 524），若已在弹出窗口完成登录，请稍候或刷新查看账号状态。',
    })
    vi.spyOn(settingsApi, 'fetchCanvasAccountsStatus').mockResolvedValueOnce({
      scope: 'desktop',
      desktop_online: true,
      accounts: [
        {
          id: 'acct_1',
          profile: 'acct_1',
          email: 'gongluhuandao@gmail.com',
          name: 'gonglu huandao',
          enabled: true,
          status: 'signed_in',
        },
      ],
    })

    const wrapper = mount(GeminiCanvasSettingsCard, {
      props: {
        model: { id: 'gemini_canvas_fixed', name: 'Gemini Canvas 修图', connection_type: 'browser', canvas_managed: true },
        canvasStatus: { scope: 'desktop', desktop_online: true, accounts: [] },
        isBoundToImageTranslate: true,
        desktopShell: true,
        localOperations: true,
        desktopReason: '',
        locked: false,
      },
    })

    const addButton = wrapper.findAll('button').find(btn => btn.text().includes('添加 Google 账号'))!
    await addButton.trigger('click')
    await flushPromises()

    expect(settingsApi.fetchCanvasAccountsStatus).toHaveBeenCalledTimes(1)
    const emitted = wrapper.emitted('accountsUpdated')
    expect(emitted).toHaveLength(1)
    expect(emitted![0][0]).toMatchObject({
      scope: 'desktop',
      desktop_online: true,
      accounts: [expect.objectContaining({ email: 'gongluhuandao@gmail.com', status: 'signed_in' })],
    })
    expect(wrapper.text()).toContain('已登录：gongluhuandao@gmail.com')
    expect(wrapper.text()).not.toContain('添加 Google 账号失败')
  })

  it('登录请求遇到网关错误且回读失败时不清空已有账号列表', async () => {
    vi.spyOn(settingsApi, 'loginCanvasAccount').mockResolvedValueOnce({
      ok: false,
      accounts: [],
      canvasStatus: undefined,
      gatewayError: true,
      error: '等待登录响应超时（HTTP 524）',
    })
    vi.spyOn(settingsApi, 'fetchCanvasAccountsStatus').mockRejectedValueOnce(new Error('network down'))

    const existing = {
      scope: 'desktop',
      desktop_online: true,
      accounts: [{ id: 'acct_existing', profile: 'acct_existing', email: 'keep@gmail.com', enabled: true, status: 'signed_in' as const }],
    }
    const wrapper = mount(GeminiCanvasSettingsCard, {
      props: {
        model: { id: 'gemini_canvas_fixed', name: 'Gemini Canvas 修图', connection_type: 'browser', canvas_managed: true },
        canvasStatus: existing,
        isBoundToImageTranslate: true,
        desktopShell: true,
        localOperations: true,
        desktopReason: '',
        locked: false,
      },
    })

    const addButton = wrapper.findAll('button').find(btn => btn.text().includes('添加 Google 账号'))!
    await addButton.trigger('click')
    await flushPromises()

    expect(wrapper.emitted('accountsUpdated')).toBeUndefined()
    expect(wrapper.text()).toContain('HTTP 524')
    expect(wrapper.text()).toContain('keep@gmail.com')
  })

  it('将账号最近核验的 ISO 时间格式化为本地时间展示', () => {
    const iso = '2026-11-30T13:35:00Z'
    const wrapper = mount(GeminiCanvasSettingsCard, {
      props: {
        model: { id: 'gemini_canvas_fixed', name: 'Gemini Canvas 修图', connection_type: 'browser', canvas_managed: true },
        canvasStatus: {
          scope: 'desktop',
          desktop_online: true,
          accounts: [
            {
              id: 'acct_time',
              profile: 'acct_time',
              email: 'time@gmail.com',
              enabled: true,
              status: 'signed_in',
              last_checked_at: iso,
            },
          ],
        },
        isBoundToImageTranslate: true,
        desktopShell: true,
        localOperations: true,
        desktopReason: '',
        locked: false,
      },
    })

    expect(wrapper.text()).toContain(`最近核验 ${formatDateTime(iso)}`)
    expect(wrapper.text()).not.toContain(iso)
  })

  it('支持选择预设图片模型、自定义模型与思考深度，不支持思考深度的模型自动禁用并清空旧值', async () => {
    const wrapper = mount(GeminiCanvasSettingsCard, {
      props: {
        model: {
          id: 'gemini_canvas_browser',
          name: 'Gemini Canvas 修图',
          connection_type: 'browser',
          canvas_managed: true,
          model: 'gemini-3.1-flash-image-preview',
          thinking_level: 'high',
        },
        canvasStatus: { scope: 'desktop', desktop_online: true, accounts: [] },
        isBoundToImageTranslate: true,
        desktopShell: true,
        localOperations: true,
        desktopReason: '',
        locked: false,
      },
    })

    const modelSelect = wrapper.get('[data-testid="canvas-image-model-select"]')
    const thinkingSelect = wrapper.get('[data-testid="canvas-thinking-level-select"]')
    expect((modelSelect.element as HTMLSelectElement).value).toBe('gemini-3.1-flash-image-preview')
    expect((thinkingSelect.element as HTMLSelectElement).value).toBe('high')
    expect((thinkingSelect.element as HTMLSelectElement).disabled).toBe(false)
    expect(wrapper.find('[data-testid="canvas-image-model-custom"]').exists()).toBe(false)

    // 切换思考深度。
    await thinkingSelect.setValue('minimal')
    expect(wrapper.emitted('updateField')?.[0]).toEqual(['thinking_level', 'minimal'])

    // 切换到自定义模型名并输入不支持思考深度调节的模型：自动清空旧 thinking_level 并禁用下拉。
    await modelSelect.setValue('__custom__')
    const customInput = wrapper.get('[data-testid="canvas-image-model-custom"]')
    await customInput.setValue('gemini-3-pro-image-preview')
    expect(wrapper.emitted('updateField')).toContainEqual(['model', 'gemini-3-pro-image-preview'])
    expect(wrapper.emitted('updateField')).toContainEqual(['thinking_level', ''])

    await wrapper.setProps({
      model: {
        ...wrapper.props('model'),
        model: 'gemini-3-pro-image-preview',
        thinking_level: '',
      },
    })
    expect((wrapper.get('[data-testid="canvas-thinking-level-select"]').element as HTMLSelectElement).disabled).toBe(true)
    expect(wrapper.get('[data-testid="canvas-thinking-level-hint"]').text()).toContain('内置深度思考')

    // 输入支持思考深度调节的自定义模型名后恢复可用。
    await customInput.setValue('gemini-3.5-flash-image-preview')
    expect(wrapper.emitted('updateField')).toContainEqual(['model', 'gemini-3.5-flash-image-preview'])
  })

  it('网页端视图点击模型或思考深度选择时唤起桌面端且不修改配置', async () => {
    const wrapper = mount(GeminiCanvasSettingsCard, {
      props: {
        model: {
          id: 'gemini_canvas_browser',
          name: 'Gemini Canvas 修图',
          connection_type: 'browser',
          canvas_managed: true,
        },
        canvasStatus: { scope: 'web_delegated', desktop_online: true, accounts: [] },
        isBoundToImageTranslate: true,
        desktopShell: false,
        localOperations: false,
        desktopReason: '',
        locked: false,
      },
    })

    await wrapper.get('[data-testid="canvas-image-model-select"]').trigger('mousedown')
    await wrapper.get('[data-testid="canvas-thinking-level-select"]').trigger('mousedown')
    expect(wrapper.emitted('handoffDesktop')).toHaveLength(2)
    expect(wrapper.emitted('updateField')).toBeUndefined()
  })

  it('醒目提示已过期的 Google 账号名单，支持一键重新登录与手动刷新状态', async () => {
    const loginSpy = vi.spyOn(settingsApi, 'loginCanvasAccount').mockResolvedValueOnce({
      ok: true,
      account: { id: 'acct_exp', profile: 'acct_exp', email: 'huandaogonglu@gmail.com', enabled: true, status: 'signed_in' },
      accounts: [
        { id: 'acct_ok', profile: 'acct_ok', email: 'freefall405@gmail.com', enabled: true, status: 'signed_in' },
        { id: 'acct_exp', profile: 'acct_exp', email: 'huandaogonglu@gmail.com', enabled: true, status: 'signed_in' },
      ],
      canvasStatus: {
        scope: 'desktop',
        desktop_online: true,
        accounts: [
          { id: 'acct_ok', profile: 'acct_ok', email: 'freefall405@gmail.com', enabled: true, status: 'signed_in' },
          { id: 'acct_exp', profile: 'acct_exp', email: 'huandaogonglu@gmail.com', enabled: true, status: 'signed_in' },
        ],
      },
    })
    const fetchSpy = vi.spyOn(settingsApi, 'fetchCanvasAccountsStatus').mockResolvedValueOnce({
      scope: 'desktop',
      desktop_online: true,
      accounts: [
        { id: 'acct_ok', profile: 'acct_ok', email: 'freefall405@gmail.com', enabled: true, status: 'signed_in' },
        { id: 'acct_exp', profile: 'acct_exp', email: 'huandaogonglu@gmail.com', enabled: true, status: 'login_required' },
      ],
    })

    const wrapper = mount(GeminiCanvasSettingsCard, {
      props: {
        model: { id: 'gemini_canvas_browser', name: 'Gemini Canvas 修图', connection_type: 'browser', canvas_managed: true },
        canvasStatus: {
          scope: 'desktop',
          desktop_online: true,
          accounts: [
            { id: 'acct_ok', profile: 'acct_ok', email: 'freefall405@gmail.com', enabled: true, status: 'signed_in' },
            {
              id: 'acct_exp',
              profile: 'acct_exp',
              email: 'huandaogonglu@gmail.com',
              enabled: true,
              status: 'login_required',
              last_error: '当前 Google 账号未登录或登录已过期，请重新登录。',
            },
          ],
        },
        isBoundToImageTranslate: true,
        desktopShell: true,
        localOperations: true,
        desktopReason: '',
        locked: false,
      },
    })

    const banner = wrapper.get('[data-testid="canvas-expired-accounts-banner"]')
    expect(banner.text()).toContain('1 个 Google 账号需登录或验证')
    expect(banner.text()).toContain('huandaogonglu@gmail.com')
    expect(wrapper.text()).toContain('单账号 2 路、最高 8 路')
    expect(wrapper.text()).toContain('约可并行 2 路')
    expect(wrapper.get('[data-testid="canvas-relogin-acct_exp"]').classes()).toContain('btn-primary')

    await wrapper.get('[data-testid="canvas-refresh-accounts"]').trigger('click')
    await flushPromises()
    expect(fetchSpy).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('huandaogonglu@gmail.com 需登录或验证')

    await wrapper.get('[data-testid="canvas-banner-relogin-acct_exp"]').trigger('click')
    await flushPromises()
    expect(loginSpy).toHaveBeenCalledWith(expect.objectContaining({
      profile: 'acct_exp',
      forceLogin: true,
    }))
  })

  it('受限账号展示受限横幅与标签，已登录账号携带检查异常时展示最近检查原因', () => {
    const wrapper = mount(GeminiCanvasSettingsCard, {
      props: {
        model: { id: 'gemini_canvas_browser', name: 'Gemini Canvas 修图', connection_type: 'browser', canvas_managed: true },
        canvasStatus: {
          scope: 'desktop',
          desktop_online: true,
          accounts: [
            {
              id: 'acct_ok',
              profile: 'acct_ok',
              email: 'ok@gmail.com',
              enabled: true,
              status: 'signed_in',
              last_error: '未检测到 Canvas 应用预览。',
            },
            {
              id: 'acct_res',
              profile: 'acct_res',
              email: 'restricted@gmail.com',
              enabled: true,
              status: 'restricted',
              last_error: '当前 Google 账号被 Google 限制访问 Gemini。',
            },
          ],
        },
        isBoundToImageTranslate: true,
        desktopShell: true,
        localOperations: true,
        desktopReason: '',
        locked: false,
      },
    })

    const banner = wrapper.get('[data-testid="canvas-restricted-accounts-banner"]')
    expect(banner.text()).toContain('1 个 Google 账号被 Google 限制访问 Gemini')
    expect(banner.text()).toContain('restricted@gmail.com')
    expect(wrapper.text()).toContain('受 Google 限制')
    expect(wrapper.get('[data-testid="canvas-account-last-error"]').text()).toContain('最近检查异常：未检测到 Canvas 应用预览。')
    expect(wrapper.text()).toContain('约可并行 0 路')
    expect(wrapper.find('[data-testid="canvas-expired-accounts-banner"]').exists()).toBe(false)
  })

  it('空闲释放预览后仍计入可用账号，提示修图时自动启动', () => {
    const status = pollingProps.canvasStatus
    const wrapper = mount(GeminiCanvasSettingsCard, { props: {
      ...pollingProps,
      canvasStatus: { ...status, accounts: [{ ...status.accounts[0], preview_cached: false }] },
    } })
    expect(wrapper.get('[data-testid="canvas-account-row"]').text()).toContain('已登录')
    expect(wrapper.get('[data-testid="canvas-channel-status"]').text()).toContain('修图时自动加载')
    expect(wrapper.text()).toContain('约可并行 2 路')
    expect(wrapper.find('[data-testid="canvas-expired-accounts-banner"]').exists()).toBe(false)
  })

  it('已登录时区分通道故障和登录验证，仅主动打开预览时请求交互', async () => {
    const status = pollingProps.canvasStatus
    const login = vi.spyOn(settingsApi, 'loginCanvasAccount').mockResolvedValue({
      ok: true, accounts: status.accounts, canvasStatus: status,
    })
    const wrapper = mount(GeminiCanvasSettingsCard, { props: {
      ...pollingProps,
      canvasStatus: { ...status, accounts: [{ ...status.accounts[0], last_error: '未检测到 Canvas 应用预览。' }] },
    } })
    expect(wrapper.get('[data-testid="canvas-account-row"]').text()).toContain('已登录')
    expect(wrapper.get('[data-testid="canvas-channel-status"]').text()).toBe('修图通道异常')
    expect(wrapper.find('[data-testid="canvas-relogin-a"]').exists()).toBe(false)
    await wrapper.get('[data-testid="canvas-check-a"]').trigger('click')
    await flushPromises()
    expect(login).toHaveBeenCalledWith(expect.objectContaining({ profile: 'a', checkOnly: true, forceLogin: false }))
    await wrapper.get('[data-testid="canvas-preview-a"]').trigger('click')
    await flushPromises()
    expect(login).toHaveBeenLastCalledWith(expect.objectContaining({ profile: 'a', checkOnly: false, forceLogin: false }))
    await wrapper.setProps({ canvasStatus: status })
    expect(wrapper.get('[data-testid="canvas-channel-status"]').text()).toBe('修图通道正常')
    expect(wrapper.text()).toContain('约可并行 2 路')
    expect(wrapper.find('[data-testid="canvas-preview-a"]').exists()).toBe(false)
  })

  it('网关超时后原有的已登录记录不能冒充通道恢复成功', async () => {
    vi.spyOn(settingsApi, 'loginCanvasAccount').mockResolvedValue({
      ok: false, accounts: [], gatewayError: true, error: '等待检查超时',
    })
    vi.spyOn(settingsApi, 'fetchCanvasAccountsStatus').mockResolvedValue(pollingProps.canvasStatus)
    const wrapper = mount(GeminiCanvasSettingsCard, { props: pollingProps })
    await wrapper.get('[data-testid="canvas-relogin-a"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('等待检查超时')
  })

  it('支持配置并发上限并联动概览中的预计并行路数', async () => {
    const wrapper = mount(GeminiCanvasSettingsCard, {
      props: {
        model: {
          id: 'gemini_canvas_browser',
          name: 'Gemini Canvas 修图',
          connection_type: 'browser',
          canvas_managed: true,
          max_concurrency: '3',
        },
        canvasStatus: {
          scope: 'desktop',
          desktop_online: true,
          accounts: [
            { id: 'acct_1', profile: 'acct_1', email: 'a@gmail.com', enabled: true, status: 'signed_in' },
            { id: 'acct_2', profile: 'acct_2', email: 'b@gmail.com', enabled: true, status: 'signed_in' },
            { id: 'acct_3', profile: 'acct_3', email: 'c@gmail.com', enabled: true, status: 'signed_in' },
          ],
        },
        isBoundToImageTranslate: true,
        desktopShell: true,
        localOperations: true,
        desktopReason: '',
        locked: false,
      },
    })

    // 3 个正常账号原本可并行 6 路，设置上限 3 后显示约可并行 3 路。
    expect(wrapper.text()).toContain('约可并行 3 路')
    const select = wrapper.get('[data-testid="canvas-max-concurrency-select"]')
    expect((select.element as HTMLSelectElement).value).toBe('3')

    await select.setValue('4')
    expect(wrapper.emitted('updateField')?.[0]).toEqual(['max_concurrency', '4'])

    await select.setValue('')
    expect(wrapper.emitted('updateField')?.[1]).toEqual(['max_concurrency', ''])
  })
})
