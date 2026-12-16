import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { reactive } from 'vue'
import { routeLocationKey } from 'vue-router'
import { useAppStore } from '@/stores/app'
import { useAccountStore } from '@/stores/account'
import SystemSettingsPanel from '../SystemSettingsPanel.vue'
import AppSidebar from '@/components/layout/AppSidebar.vue'
import { workflowNavItems } from '@/constants/navigation'
import { fetchSystemSettings, saveSystemSettings } from '@/api/systemSettings'
import { fetchUserAgents, saveUserAgents } from '@/api/userAgents'
vi.mock('@/api/userAgents', () => ({ fetchUserAgents: vi.fn(), saveUserAgents: vi.fn() }))
import { fetchYandexWarehouses } from '@/api/yandexWarehouses'
import { fetchForbiddenCategories } from '@/api/forbiddenCategories'
import { fetchManagedSettings, saveManagedSettings } from '@/api/managedSettings'
import { fetchOneBoundQuota } from '@/api/alibabaAuthorization'
import { loadImageHosting } from '@/api/imageHosting'
import { loadVideoBgmLibrary, uploadBuiltinVideoBgm, removeBuiltinVideoBgm } from '@/api/productVideos'
vi.mock('@/api/productVideos', () => ({
  loadVideoBgmLibrary: vi.fn(),
  uploadBuiltinVideoBgm: vi.fn(),
  removeBuiltinVideoBgm: vi.fn(),
}))
vi.mock('@/api/forbiddenCategories', () => ({ fetchForbiddenCategories: vi.fn(), importForbiddenCategories: vi.fn() }))
vi.mock('@/api/yandexWarehouses', () => ({ fetchYandexWarehouses: vi.fn(), saveYandexWarehouses: vi.fn() }))
vi.mock('@/api/systemSettings', () => ({ fetchSystemSettings: vi.fn(), saveSystemSettings: vi.fn() }))
vi.mock('@/api/managedSettings', () => ({ fetchManagedSettings: vi.fn(), saveManagedSettings: vi.fn(), testManagedExchangeRates: vi.fn() }))
vi.mock('@/api/alibabaAuthorization', () => ({ fetchOneBoundQuota: vi.fn(), restoreOneBoundKey: vi.fn() }))
vi.mock('@/api/imageHosting', () => ({
  loadImageHosting: vi.fn(), saveImageHosting: vi.fn(), testImageHosting: vi.fn(),
  setImageHostingDefault: vi.fn(), deleteImageHosting: vi.fn(),
}))
enableAutoUnmount(afterEach)
beforeEach(() => {
  setActivePinia(createPinia())
  useAppStore().setTheme('light')
  vi.clearAllMocks()
  vi.mocked(fetchUserAgents).mockResolvedValue({ content: '<!-- 交流偏好 -->', revision: 'a'.repeat(64) })
  vi.mocked(saveUserAgents).mockImplementation(async (content) => ({ content, revision: 'b'.repeat(64) }))
  vi.mocked(fetchForbiddenCategories).mockResolvedValue({ platform: 'yandex', filename: '', imported_at: '', categories: [] })
  const watermark = { text: '', image_data_url: '', opacity: 25, size_percent: 30, density: 5, color: '#737373' }
  vi.mocked(fetchSystemSettings).mockResolvedValue({ orders_auto_sync_interval_hours: 5, watermark, wechat_forward_types: [] })
  vi.mocked(saveSystemSettings).mockResolvedValue({ orders_auto_sync_interval_hours: 12, watermark, wechat_forward_types: [] })
  vi.mocked(fetchYandexWarehouses).mockResolvedValue({ ok: true, account: { business_id: '', campaign_id: '', placement_type: '', stock_update_mode: '' }, revision: 0, bindings: [], binding_warnings: [], modes: [], warehouses: [], routes: [], carriers: [], checked_at: '', error: '' })
  vi.mocked(fetchManagedSettings).mockResolvedValue({
    ok: true, revision: 'rev-1', alibaba_api_application: 'alibaba',
    exchange_rates: { exchange_rate_api_url: 'https://rates.example/api', exchange_rate_timeout_seconds: '10', exchange_rate_cache_ttl_seconds: '3600' },
    alibaba: { app_key: '', redirect_uri: '', secret_configured: false },
    alibaba_crossborder: { app_key: '', redirect_uri: '', secret_configured: false },
    onebound: { api_key: '', secret_configured: false, initial_grant: 200 },
    crossborderbus_secret_configured: false,
    gemini_canvas_url: 'https://gemini.google.com/share/a3adc37e7008',
  })
  vi.mocked(fetchOneBoundQuota).mockResolvedValue({
    ok: true, configured: false, is_admin: true, active_provider: 'alibaba', authorized: false,
    buyer: null, buyers: [], key: null, entries: [],
  })
  vi.mocked(loadImageHosting).mockResolvedValue({ default_profile_id: '', profiles: [] })
  vi.mocked(loadVideoBgmLibrary).mockResolvedValue({
    builtin: [{ id: 'builtin:warm_epiano', name: '温暖电钢琴', source: 'builtin', removable: false, duration: 24, size_bytes: 380000, created_at: '' }],
    history: [],
    items: [{ id: 'builtin:warm_epiano', name: '温暖电钢琴', source: 'builtin', removable: false, duration: 24, size_bytes: 380000, created_at: '' }],
  })
  vi.mocked(uploadBuiltinVideoBgm).mockResolvedValue({
    bgm_id: 'shared:' + 'a'.repeat(64),
    item: { id: 'shared:' + 'a'.repeat(64), name: '企业配乐', source: 'builtin', removable: true, duration: 15, size_bytes: 200000, created_at: '2026-12-15T00:00:00Z' },
    builtin: [
      { id: 'shared:' + 'a'.repeat(64), name: '企业配乐', source: 'builtin', removable: true, duration: 15, size_bytes: 200000, created_at: '2026-12-15T00:00:00Z' },
      { id: 'builtin:warm_epiano', name: '温暖电钢琴', source: 'builtin', removable: false, duration: 24, size_bytes: 380000, created_at: '' },
    ],
    history: [],
    items: [],
  })
  vi.mocked(removeBuiltinVideoBgm).mockResolvedValue({
    builtin: [{ id: 'builtin:warm_epiano', name: '温暖电钢琴', source: 'builtin', removable: false, duration: 24, size_bytes: 380000, created_at: '' }],
    history: [],
    items: [],
  })
})
afterEach(() => {
  useAppStore().setTheme('light')
  vi.useRealTimers()
})
const global = { stubs: { teleport: true } }
describe('系统设置入口与同步间隔', () => {
  it('管理员配置分区在页签、窄屏菜单和当前分区入口均使用黄色文字', async () => {
    useAccountStore().user = { id: 'a1', email: 'admin@example.com', display_name: '管理员', role: 'admin', status: 'enabled', created_at: 0, updated_at: 0 }
    const wrapper = mount(SystemSettingsPanel, { global })
    await flushPromises()
    const labels = ['禁售类目', '国际物流运费表', '企业共享配置']
    const yellowLabels = (selector: string) => wrapper.findAll(`${selector} > .admin-settings-tab-label`).map(label => label.text())

    expect(yellowLabels('[role="tab"]')).toEqual(labels)
    await wrapper.get('button[aria-label="选择分区 · 通用设置"]').trigger('click')
    expect(yellowLabels('[role="dialog"] button')).toEqual(labels)
    await wrapper.findAll('[role="dialog"] button').find(button => button.text().startsWith('企业共享配置'))!.trigger('click')
    await flushPromises()
    expect(yellowLabels('[aria-selected="true"]')).toEqual(['企业共享配置'])
    expect(yellowLabels('button[aria-label="选择分区 · 企业共享配置"]')).toEqual(['企业共享配置'])
  })

  it('窄屏分区可按说明搜索，切换后与宽屏页签共用选中状态', async () => {
    const wrapper = mount(SystemSettingsPanel, { global })
    await flushPromises()
    await wrapper.get('button[aria-label="选择分区 · 通用设置"]').trigger('click')
    const menu = wrapper.get('[role="dialog"][aria-label="选择分区 · 通用设置"]')
    await menu.get('input').setValue('长期偏好')
    expect(menu.findAll('button')).toHaveLength(1)
    await menu.get('button').trigger('click')
    await flushPromises()
    expect(wrapper.get('#system-settings-tab-user_agents').attributes('aria-selected')).toBe('true')
    expect(wrapper.get('button[aria-label="选择分区 · AI 自定义指令"]').attributes('aria-expanded')).toBe('false')
    expect(saveSystemSettings).not.toHaveBeenCalled()
  })

  it('临时分区链接关闭后恢复主动选择的页签', async () => {
    const route = reactive({ query: { settings_section: '' } })
    const wrapper = mount(SystemSettingsPanel, { global: { ...global, provide: { [routeLocationKey as symbol]: route } } })
    await flushPromises()
    await wrapper.get('#system-settings-tab-about').trigger('click')
    route.query.settings_section = 'user_agents'
    await flushPromises()
    expect(wrapper.get('#system-settings-tab-user_agents').attributes('aria-selected')).toBe('true')
    route.query.settings_section = ''
    await flushPromises()
    expect(wrapper.get('#system-settings-tab-about').attributes('aria-selected')).toBe('true')
    wrapper.unmount()
  })

  it('用户自定义指令支持独立深链，进入后才读取', async () => {
    const route = reactive({ query: { settings_section: 'general' } })
    const wrapper = mount(SystemSettingsPanel, { global: { ...global, provide: { [routeLocationKey as symbol]: route } } })
    await flushPromises()
    expect(fetchUserAgents).not.toHaveBeenCalled()
    route.query.settings_section = 'user_agents'
    await flushPromises()
    expect(wrapper.get('#system-settings-tab-user_agents').attributes('aria-selected')).toBe('true')
    expect((wrapper.get('textarea#user-agents-content').element as HTMLTextAreaElement).value).toContain('交流偏好')
    expect(fetchUserAgents).toHaveBeenCalledTimes(1)
  })
  it('禁售类目支持深链，进入后才读取名单', async () => {
    const route = reactive({ query: { settings_section: 'general' } })
    const wrapper = mount(SystemSettingsPanel, { global: { ...global, provide: { [routeLocationKey as symbol]: route } } })
    await flushPromises()
    expect(fetchForbiddenCategories).not.toHaveBeenCalled()
    route.query.settings_section = 'forbidden_categories'
    await flushPromises()
    expect(wrapper.get('#system-settings-tab-forbidden_categories').attributes('aria-selected')).toBe('true')
    expect(wrapper.get('#system-settings-panel-forbidden_categories').text()).toContain('Yandex 禁售类目')
    expect(fetchForbiddenCategories).toHaveBeenCalledTimes(1)
  })
  it('Yandex 发布仓库有独立深链入口，进入后才读取关联配置', async () => {
    const route = reactive({ query: { settings_section: 'general' } })
    const wrapper = mount(SystemSettingsPanel, { global: { ...global, provide: { [routeLocationKey as symbol]: route } } })
    await flushPromises()
    expect(fetchYandexWarehouses).not.toHaveBeenCalled()
    route.query.settings_section = 'yandex_warehouses'
    await flushPromises()
    expect(wrapper.get('#system-settings-tab-yandex_warehouses').attributes('aria-selected')).toBe('true')
    expect(wrapper.get('#system-settings-panel-yandex_warehouses').text()).toContain('设置仓库运输模式')
    expect(fetchYandexWarehouses).toHaveBeenCalledWith(false)
  })
  it.each([false, true])('侧栏收起=%s 时底部入口仍可导航', async collapsed => {
    const wrapper = mount(AppSidebar, {
      props: { items: workflowNavItems, activeKey: 'orders', collapsed },
    })
    expect(wrapper.classes('workspace-sidebar--collapsed')).toBe(collapsed)
    const toggle = wrapper.get(`[aria-label="${collapsed ? '展开导航' : '收起导航'}"]`)
    expect(toggle.attributes('aria-expanded')).toBe(String(!collapsed))
    await toggle.trigger('click')
    expect(wrapper.emitted('toggleCollapse')).toHaveLength(1)
    expect(fetchSystemSettings).not.toHaveBeenCalled()
    await wrapper.get('[aria-label="系统设置"]').trigger('click'); await flushPromises()
    expect(wrapper.emitted('navigate')).toEqual([['systemSettings']])
    expect(wrapper.find('dialog').exists()).toBe(false)
    expect(wrapper.find('select').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('浅色模式')
    expect(wrapper.text()).not.toContain('深色模式')
    await wrapper.setProps({ activeKey: 'systemSettings' })
    expect(wrapper.get('[aria-label="系统设置"]').attributes('aria-current')).toBe('page')
  })
  it('颜色立即生效并保存，系统配置读取失败也可调整', async () => {
    vi.mocked(fetchSystemSettings).mockRejectedValue(new Error('系统设置读取失败'))
    const persist = vi.spyOn(window.localStorage, 'setItem')
    const wrapper = mount(SystemSettingsPanel, { global }); await flushPromises()
    await wrapper.get('#settings-color-mode').setValue('dark')
    expect(document.documentElement.classList.contains('dark')).toBe(true)
    expect(persist).toHaveBeenCalledWith('theme', 'dark')
    await wrapper.get('#settings-color-mode').setValue('light')
    expect(document.documentElement.classList.contains('dark')).toBe(false)
    expect(persist).toHaveBeenCalledWith('theme', 'light')
    expect(wrapper.find('#settings-ui-language').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('界面语言')
    expect(saveSystemSettings).not.toHaveBeenCalled()
    wrapper.unmount()
    const reopened = mount(SystemSettingsPanel, { global }); await flushPromises()
    expect(reopened.get('#settings-color-mode').element).toHaveProperty('value', 'light')
    persist.mockRestore()
  })
  it('默认展示通用设置，不挂载已退役的中断与恢复及同步策略页签', async () => {
    const wrapper = mount(SystemSettingsPanel, { global }); await flushPromises()
    expect(wrapper.text()).not.toContain('物流设置')
    expect(wrapper.text()).not.toContain('中断与恢复')
    expect(wrapper.text()).not.toContain('同步与重试策略')
    expect(wrapper.find('#system-settings-tab-interruptions').exists()).toBe(false)
    expect(wrapper.find('#system-settings-tab-sync_policies').exists()).toBe(false)
    expect(wrapper.get('#system-settings-tab-general').attributes('aria-selected')).toBe('true')
  })
  it('关于支持深链打开，读取设置失败也能查看公司与协议', async () => {
    vi.mocked(fetchSystemSettings).mockRejectedValue(new Error('后端离线'))
    const route = reactive({ query: { settings_section: 'about' } })
    const wrapper = mount(SystemSettingsPanel, { global: { ...global, provide: { [routeLocationKey as symbol]: route } } })
    await flushPromises()
    expect(wrapper.get('#system-settings-tab-about').attributes('aria-selected')).toBe('true')
    expect(wrapper.get('#system-settings-panel-about').text()).toContain('成都环岛公鹿科技有限公司')
    await wrapper.get('[data-testid="view-agreement"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="legal-document-workspace"]').text()).toContain('软件许可与服务协议')
    await wrapper.get('[data-testid="legal-document-back"]').trigger('click')
    await wrapper.get('[data-testid="view-privacy"]').trigger('click')
    expect(wrapper.get('[data-testid="legal-document-workspace"]').text()).toContain('隐私政策')
    route.query.settings_section = 'general'
    await flushPromises()
    expect(wrapper.find('[data-testid="legal-document-workspace"]').exists()).toBe(false)
    expect(wrapper.get('#system-settings-tab-general').attributes('aria-selected')).toBe('true')
  })
  it('保存有效间隔，低于 5 小时不可提交，失败保留输入', async () => {
    const wrapper = mount(SystemSettingsPanel, { global }); await flushPromises()
    await wrapper.get('#orders-auto-sync-hours').setValue(4)
    await wrapper.get('form').trigger('submit'); expect(saveSystemSettings).not.toHaveBeenCalled()
    await wrapper.get('#orders-auto-sync-hours').setValue(12)
    await wrapper.get('form').trigger('submit'); await flushPromises()
    expect(saveSystemSettings).toHaveBeenCalledWith({ orders_auto_sync_interval_hours: 12 })
    expect(wrapper.text()).toContain('设置已保存')
    vi.mocked(saveSystemSettings).mockRejectedValueOnce(new Error('保存失败'))
    await wrapper.get('#orders-auto-sync-hours').setValue(24); await wrapper.get('form').trigger('submit'); await flushPromises()
    expect(wrapper.text()).toContain('保存失败')
    expect(wrapper.get('#orders-auto-sync-hours').element).toHaveProperty('value', '24')
  })
  it('企业共享配置包含图片托管，仅管理员可见并按需加载', async () => {
    const account = useAccountStore()
    account.user = { id: 'u1', email: 'user@example.com', display_name: '普通用户', role: 'user', status: 'enabled', created_at: 0, updated_at: 0 }
    const userRoute = reactive({ query: { settings_section: 'managed' } })
    const userWrapper = mount(SystemSettingsPanel, { global: { ...global, provide: { [routeLocationKey as symbol]: userRoute } } })
    await flushPromises()
    expect(userWrapper.find('#system-settings-tab-managed').exists()).toBe(false)
    expect(userWrapper.get('#system-settings-tab-general').attributes('aria-selected')).toBe('true')
    expect(loadImageHosting).not.toHaveBeenCalled()
    userWrapper.unmount()

    account.user = { id: 'a1', email: 'admin@example.com', display_name: '管理员', role: 'admin', status: 'enabled', created_at: 0, updated_at: 0 }
    const adminRoute = reactive({ query: { settings_section: 'general' } })
    const adminWrapper = mount(SystemSettingsPanel, { global: { ...global, provide: { [routeLocationKey as symbol]: adminRoute } } })
    await flushPromises()
    expect(adminWrapper.find('#system-settings-tab-managed').exists()).toBe(true)
    expect(adminWrapper.find('#system-settings-panel-general .admin-settings-card').exists()).toBe(false)
    expect(loadImageHosting).not.toHaveBeenCalled()
    adminRoute.query.settings_section = 'managed'
    await flushPromises()
    expect(adminWrapper.get('#system-settings-tab-managed').attributes('aria-selected')).toBe('true')
    const managed = adminWrapper.get('#system-settings-panel-managed')
    expect(managed.text()).toContain('企业共享配置')
    expect(managed.text()).toContain('图片托管（管理员共享）')
    for (const card of managed.findAll('fieldset > section, :scope > section')) {
      expect(card.classes(), card.get('h3, h4').text()).toContain('admin-settings-card')
    }
    expect(managed.find('.admin-settings-card .admin-settings-card').exists()).toBe(false)
    expect(loadImageHosting).toHaveBeenCalledTimes(1)
  })

  it('所有可编辑设置页签的保存按钮统一位于吸顶 PageHeader 右上角且不重复渲染', async () => {
    const account = useAccountStore()
    account.user = { id: 'a1', email: 'admin@example.com', display_name: '管理员', role: 'admin', status: 'enabled', created_at: 0, updated_at: 0 }
    vi.mocked(fetchYandexWarehouses).mockResolvedValue({
      ok: true,
      account: { business_id: '222', campaign_id: '111', placement_type: 'FBS', stock_update_mode: 'business' },
      revision: 0, bindings: [], binding_warnings: [],
      modes: [{ carrier: 'GUOO_GTA', value: 'Economy', transport: '陆运' }],
      warehouses: [{ id: 31, name: 'GUOO 远端仓' }],
      routes: [], carriers: [{ value: 'GUOO_GTA', label: 'GUOO' }], checked_at: '', error: '',
    })
    const route = reactive({ query: { settings_section: 'general' } })
    const wrapper = mount(SystemSettingsPanel, {
      attachTo: document.body,
      global: { ...global, provide: { [routeLocationKey as symbol]: route } },
    })
    await flushPromises()
    const header = () => wrapper.get('header.page-header-sticky')
    const panel = (key: string) => wrapper.get(`#system-settings-panel-${key}`)

    expect(header().get('button.page-save-btn').text()).toBe('保存设置')
    expect(panel('general').findAll('button[type="submit"]')).toHaveLength(0)
    await wrapper.get('#orders-auto-sync-hours').setValue(12)
    await header().get('button.page-save-btn').trigger('click')
    await flushPromises()
    expect(saveSystemSettings).toHaveBeenCalledWith({ orders_auto_sync_interval_hours: 12 })

    route.query.settings_section = 'user_agents'
    await flushPromises()
    expect(header().get('button.page-save-btn').text()).toBe('保存自定义指令')
    expect(panel('user_agents').findAll('button[type="submit"]')).toHaveLength(0)

    route.query.settings_section = 'watermark'
    await flushPromises()
    expect(header().get('button.page-save-btn').text()).toBe('保存水印设置')
    expect(panel('watermark').findAll('button[type="submit"]')).toHaveLength(0)

    route.query.settings_section = 'managed'
    await flushPromises()
    expect(header().get('button.page-save-btn').text()).toBe('保存共享设置')
    expect(panel('managed').findAll('button').some(b => b.text() === '保存共享设置')).toBe(false)

    route.query.settings_section = 'yandex_warehouses'
    await flushPromises()
    expect(header().get('button.page-save-btn').text()).toBe('保存发布仓库配置')
    expect(panel('yandex_warehouses').findAll('button[type="submit"]')).toHaveLength(0)

    route.query.settings_section = 'about'
    await flushPromises()
    expect(header().find('button.page-save-btn').exists()).toBe(false)
  })

  it('企业共享配置通过吸顶保存按钮提交时，在顶栏实时展示保存中、已保存与错误反馈', async () => {
    const account = useAccountStore()
    account.user = { id: 'a1', email: 'admin@example.com', display_name: '管理员', role: 'admin', status: 'enabled', created_at: 0, updated_at: 0 }
    let resolveSave!: (value: Awaited<ReturnType<typeof saveManagedSettings>>) => void
    vi.mocked(saveManagedSettings).mockImplementationOnce(() => new Promise(resolve => { resolveSave = resolve }))
    const route = reactive({ query: { settings_section: 'managed' } })
    const wrapper = mount(SystemSettingsPanel, {
      attachTo: document.body,
      global: { ...global, provide: { [routeLocationKey as symbol]: route } },
    })
    await flushPromises()
    const header = () => wrapper.get('header.page-header-sticky')
    const saveBtn = () => header().get('button.page-save-btn')
    expect(saveBtn().attributes('disabled')).toBeDefined()

    const oneboundSection = wrapper.get('[aria-label="万邦企业配置"]')
    await oneboundSection.get('input[autocomplete="off"]').setValue('new-vendor-key')
    expect(saveBtn().attributes('disabled')).toBeUndefined()

    await saveBtn().trigger('click')
    await flushPromises()
    expect(saveBtn().text()).toBe('保存中…')
    expect(saveBtn().attributes('aria-busy')).toBe('true')

    resolveSave({
      ok: true,
      revision: 'rev-2',
      alibaba_api_application: 'onebound',
      exchange_rates: { exchange_rate_api_url: 'https://rates.example/api', exchange_rate_timeout_seconds: '10', exchange_rate_cache_ttl_seconds: '3600' },
      alibaba: { app_key: '', redirect_uri: '', secret_configured: false },
      alibaba_crossborder: { app_key: '', redirect_uri: '', secret_configured: false },
      onebound: { api_key: 'new-vendor-key', secret_configured: true, initial_grant: 200 },
      crossborderbus_secret_configured: false,
      gemini_canvas_url: 'https://gemini.google.com/share/a3adc37e7008',
    })
    await flushPromises()
    expect(saveBtn().text()).toBe('保存共享设置')
    expect(saveBtn().attributes('disabled')).toBeDefined()
    expect(saveBtn().attributes('title')).toBe('当前没有未保存的修改')
    expect(header().get('[data-testid="page-save-feedback"]').text()).toBe('共享设置已保存')

    vi.mocked(saveManagedSettings).mockRejectedValueOnce(new Error('万邦 API Key 和 Secret 须填写完整'))
    await oneboundSection.get('input[autocomplete="off"]').setValue('another-key')
    await saveBtn().trigger('click')
    await flushPromises()
    expect(header().get('[data-testid="page-save-feedback"]').attributes('role')).toBe('alert')
    expect(header().get('[data-testid="page-save-feedback"]').text()).toBe('万邦 API Key 和 Secret 须填写完整')
    expect(saveBtn().attributes('disabled')).toBeUndefined()
  })

  it('自定义指令子面板通过吸顶保存按钮提交后在顶栏展示已保存反馈与悬停说明', async () => {
    const route = reactive({ query: { settings_section: 'user_agents' } })
    const wrapper = mount(SystemSettingsPanel, {
      attachTo: document.body,
      global: { ...global, provide: { [routeLocationKey as symbol]: route } },
    })
    await flushPromises()
    const header = () => wrapper.get('header.page-header-sticky')
    const saveBtn = () => header().get('button.page-save-btn')
    expect(saveBtn().attributes('disabled')).toBeDefined()
    expect(saveBtn().attributes('title')).toBe('当前没有未保存的修改')

    await wrapper.get('#user-agents-content').setValue('# 自定义规则\n简洁回复')
    expect(saveBtn().attributes('disabled')).toBeUndefined()
    await saveBtn().trigger('click')
    await flushPromises()
    expect(saveUserAgents).toHaveBeenCalledWith('# 自定义规则\n简洁回复', 'a'.repeat(64))
    expect(saveBtn().attributes('disabled')).toBeDefined()
    expect(header().get('[data-testid="page-save-feedback"]').text()).toContain('已保存')
  })

  it('管理员在企业共享配置页可上传与删除系统内置视频背景音乐，普通用户无此入口', async () => {
    const account = useAccountStore()
    account.user = { id: 'u1', email: 'u@example.com', display_name: '普通', role: 'user', status: 'enabled', created_at: 0, updated_at: 0 }
    const route = reactive({ query: { settings_section: 'managed' } })
    const userWrapper = mount(SystemSettingsPanel, {
      global: { ...global, provide: { [routeLocationKey as symbol]: route } },
    })
    await flushPromises()
    expect(userWrapper.find('[data-testid="admin-video-bgm-panel"]').exists()).toBe(false)

    account.user = { id: 'a1', email: 'admin@example.com', display_name: '管理员', role: 'admin', status: 'enabled', created_at: 0, updated_at: 0 }
    const adminWrapper = mount(SystemSettingsPanel, {
      global: { ...global, provide: { [routeLocationKey as symbol]: route } },
    })
    await flushPromises()
    const bgmPanel = adminWrapper.get('[data-testid="admin-video-bgm-panel"]')
    expect(bgmPanel.text()).toContain('温暖电钢琴')
    expect(bgmPanel.find('button[aria-label="删除系统音源 温暖电钢琴"]').exists()).toBe(false)

    const fileInput = bgmPanel.get('input[type=file]')
    const file = new File([new Uint8Array(64)], '企业配乐.mp3', { type: 'audio/mpeg' })
    Object.defineProperty(fileInput.element, 'files', { value: [file], configurable: true })
    await fileInput.trigger('change')
    await flushPromises()
    expect(uploadBuiltinVideoBgm).toHaveBeenCalledWith(file)
    expect(bgmPanel.text()).toContain('企业配乐')

    await bgmPanel.get('button[aria-label="删除系统音源 企业配乐"]').trigger('click')
    await flushPromises()
    expect(removeBuiltinVideoBgm).toHaveBeenCalledWith('shared:' + 'a'.repeat(64))

    // 支持一次多选批量上传，且单首失败不影响后续文件入库
    expect(fileInput.attributes('multiple')).toBeDefined()
    const batch1 = new File([new Uint8Array(64)], '轻快1.mp3', { type: 'audio/mpeg' })
    const batchBad = new File([new Uint8Array(16)], '坏文件.mp3', { type: 'audio/mpeg' })
    const batch2 = new File([new Uint8Array(64)], '轻快2.mp3', { type: 'audio/mpeg' })
    const item1 = { id: 'shared:' + '1'.repeat(64), name: '轻快1', source: 'builtin' as const, removable: true, duration: 20, size_bytes: 120, created_at: '2026-12-15T00:00:00Z' }
    const item2 = { id: 'shared:' + '2'.repeat(64), name: '轻快2', source: 'builtin' as const, removable: true, duration: 25, size_bytes: 140, created_at: '2026-12-15T00:00:01Z' }
    vi.mocked(uploadBuiltinVideoBgm)
      .mockResolvedValueOnce({ bgm_id: item1.id, item: item1, builtin: [item1], history: [], items: [item1] })
      .mockRejectedValueOnce(new Error('音频格式无效'))
      .mockResolvedValueOnce({ bgm_id: item2.id, item: item2, builtin: [item2, item1], history: [], items: [item2, item1] })
    Object.defineProperty(fileInput.element, 'files', { value: [batch1, batchBad, batch2], configurable: true })
    await fileInput.trigger('change')
    await flushPromises()
    expect(bgmPanel.text()).toContain('已批量添加 2 首系统音源')
    expect(bgmPanel.get('[role="alert"]').text()).toContain('坏文件.mp3：音频格式无效')
    expect(bgmPanel.text()).toContain('轻快1')
    expect(bgmPanel.text()).toContain('轻快2')
  })
})
