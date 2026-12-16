import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ManagedSettingsPanel from '../ManagedSettingsPanel.vue'
import { fetchOneBoundQuota, restoreOneBoundKey } from '@/api/alibabaAuthorization'
import { fetchManagedSettings, saveManagedSettings, testManagedExchangeRates, type ManagedSettings } from '@/api/managedSettings'

vi.mock('@/api/managedSettings', () => ({
  fetchManagedSettings: vi.fn(),
  saveManagedSettings: vi.fn(),
  testManagedExchangeRates: vi.fn(),
}))
vi.mock('@/api/alibabaAuthorization', () => ({ fetchOneBoundQuota: vi.fn(), restoreOneBoundKey: vi.fn() }))
enableAutoUnmount(afterEach)
const saved: ManagedSettings = {
  ok: true, revision: 'revision-1',
  alibaba_api_application: 'alibaba',
  exchange_rates: { exchange_rate_api_url: 'https://rates.example/api', exchange_rate_timeout_seconds: '10', exchange_rate_cache_ttl_seconds: '3600' },
  alibaba: { app_key: '123', redirect_uri: 'https://erp.example/auth/alibaba/callback', secret_configured: true },
  alibaba_crossborder: { app_key: '', redirect_uri: '', secret_configured: false },
  onebound: { api_key: '', secret_configured: false, initial_grant: 200 },
  crossborderbus_secret_configured: true,
  gemini_canvas_url: 'https://gemini.google.com/share/a3adc37e7008',
}
beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(fetchManagedSettings).mockResolvedValue(structuredClone(saved))
  vi.mocked(saveManagedSettings).mockResolvedValue(structuredClone(saved))
  vi.mocked(testManagedExchangeRates).mockResolvedValue({
    ok: true,
    channel: 'exchange_rate',
    message: '汇率 API 测试成功：USD/CNY 7.21，MXN/USD 18.5。',
    source: 'https://rates.example/api',
  })
  vi.mocked(fetchOneBoundQuota).mockResolvedValue({
    ok: true, configured: false, is_admin: true, active_provider: 'alibaba', authorized: false,
    buyer: null, buyers: [], key: null, entries: [],
  })
})

it('管理员读取仅展示配置状态，未修改时禁用保存；修改非密钥字段后空密钥沿用已有值', async () => {
  const wrapper = mount(ManagedSettingsPanel); await flushPromises()
  expect(wrapper.findAll('input[type="password"]').every(input => (input.element as HTMLInputElement).value === '')).toBe(true)
  expect(wrapper.get('header button[type="submit"]').attributes('disabled')).toBeDefined()
  await wrapper.get('input[max="120"]').setValue('15')
  expect(wrapper.get('header button[type="submit"]').attributes('disabled')).toBeUndefined()
  await wrapper.get('form').trigger('submit'); await flushPromises()
  const payload = vi.mocked(saveManagedSettings).mock.calls[0][0]
  expect(payload).toMatchObject({ revision: 'revision-1', exchange_rates: { ...saved.exchange_rates, exchange_rate_timeout_seconds: 15 } })
  expect(payload.alibaba_crossborder).not.toHaveProperty('app_secret')
  expect(payload.alibaba_crossborder).not.toHaveProperty('secret_configured')
  expect(payload.alibaba).toEqual({ app_key: saved.alibaba.app_key, redirect_uri: saved.alibaba.redirect_uri })
  expect(payload.alibaba_api_application).toBe('alibaba')
  expect(payload.onebound).toEqual({ api_key: '', initial_grant: 200 })
  expect(payload).not.toHaveProperty('crossborderbus_client_secret')
  expect(wrapper.text()).toContain('管理员本人使用的 1688 方案')
  expect(wrapper.text()).toContain('普通用户固定使用万邦')
  expect(wrapper.text()).toContain('共享设置已保存')
})

it('管理员可以选择万邦并保存独立企业凭据', async () => {
  const wrapper = mount(ManagedSettingsPanel, { attachTo: document.body })
  await flushPromises()
  await wrapper.get('select').setValue('onebound')
  const section = wrapper.get('[aria-label="万邦企业配置"]')
  await section.get('input[autocomplete="off"]').setValue('vendor-key')
  await section.get('input[type="password"]').setValue('vendor-secret')
  await section.get('input[type="number"]').setValue('350')
  expect(saveManagedSettings).not.toHaveBeenCalled()
  await wrapper.get('header button[type="submit"]').trigger('click')
  await flushPromises()
  expect(saveManagedSettings).toHaveBeenCalledWith(expect.objectContaining({
    alibaba_api_application: 'onebound', onebound: { api_key: 'vendor-key', api_secret: 'vendor-secret', initial_grant: 350 },
  }))
  expect((section.get('input[type="password"]').element as HTMLInputElement).value).toBe('')
})

it('管理员可切换应用并分别保存两套凭据', async () => {
  const wrapper = mount(ManagedSettingsPanel); await flushPromises()
  expect(wrapper.get('select').element.value).toBe('alibaba')
  await wrapper.get('select').setValue('alibaba_crossborder')
  const passwords = wrapper.findAll('input[type="password"]')
  await passwords[0].setValue('self-secret')
  await passwords[1].setValue('crossborder-secret')
  await wrapper.get('form').trigger('submit'); await flushPromises()
  expect(saveManagedSettings).toHaveBeenCalledWith(expect.objectContaining({
    alibaba_api_application: 'alibaba_crossborder',
    alibaba: expect.objectContaining({ app_secret: 'self-secret' }),
    alibaba_crossborder: expect.objectContaining({ app_secret: 'crossborder-secret' }),
  }))
  expect(passwords.every(input => (input.element as HTMLInputElement).value === '')).toBe(true)
})

it('顶部保存会提示无效字段，保存失败保留修改并可以重试', async () => {
  vi.mocked(saveManagedSettings).mockRejectedValueOnce(new Error('共享设置保存失败，请重试'))
  const wrapper = mount(ManagedSettingsPanel, { attachTo: document.body })
  const saveButton = wrapper.get('header button[type="submit"]')
  expect(saveButton.element).toHaveProperty('disabled', true)
  await flushPromises()
  const apiUrl = wrapper.get('input[type="url"][required]')
  await apiUrl.setValue('')
  await saveButton.trigger('click')
  expect(saveManagedSettings).not.toHaveBeenCalled()
  expect(wrapper.get('header [role="alert"]').text()).toContain('请检查表单')

  const updatedUrl = 'https://rates.example/latest'
  const updated = { ...saved, revision: 'revision-2', exchange_rates: { ...saved.exchange_rates, exchange_rate_api_url: updatedUrl } }
  vi.mocked(saveManagedSettings).mockResolvedValue(updated)
  await apiUrl.setValue(updatedUrl)
  await saveButton.trigger('click')
  await flushPromises()
  expect(wrapper.get('header [role="alert"]').text()).toBe('共享设置保存失败，请重试')
  expect(apiUrl.element).toHaveProperty('value', updatedUrl)
  await saveButton.trigger('click')
  await flushPromises()
  expect(wrapper.get('header [role="status"]').text()).toBe('共享设置已保存')
  expect(saveManagedSettings).toHaveBeenCalledTimes(2)

  await wrapper.get('select').setValue('alibaba_crossborder')
  expect(wrapper.find('header [role="status"]').exists()).toBe(false)
  await saveButton.trigger('click')
  expect(saveManagedSettings).toHaveBeenLastCalledWith(expect.objectContaining({
    revision: 'revision-2',
    alibaba_api_application: 'alibaba_crossborder',
  }))
  await flushPromises()
})

it('万邦企业 Key 停用时展示恢复按钮，点击后恢复使用', async () => {
  const disabledKey = {
    configured: true, today_snapshot: 10, today_estimated: 10, daily_max: 1000, reserve: 50,
    expires: '2030-01-01', days_until_expiry: 1000, expiring_soon: false, expired: false,
    observed_at: 1700000000, disabled: true, disabled_code: 'ONEBOUND_ACCOUNT_DISABLED',
    disabled_message: '万邦账户余额不足（4016）', disabled_at: 1700000001, exhausted_until: null, initial_grant: 200,
  }
  vi.mocked(fetchOneBoundQuota).mockResolvedValue({
    ok: true, configured: true, is_admin: true, active_provider: 'onebound', authorized: true,
    buyer: null, buyers: [], key: disabledKey, entries: [],
  })
  vi.mocked(restoreOneBoundKey).mockResolvedValue({
    ok: true, restored: true,
    quota: {
      ok: true, configured: true, is_admin: true, active_provider: 'onebound', authorized: true,
      buyer: null, buyers: [], key: { ...disabledKey, disabled: false, disabled_code: '', disabled_message: '' }, entries: [],
    },
  })
  const wrapper = mount(ManagedSettingsPanel)
  await flushPromises()
  expect(wrapper.text()).toContain('万邦账户余额不足（4016）')
  const restoreBtn = wrapper.findAll('button').find(b => b.text().includes('恢复使用'))!
  await restoreBtn.trigger('click')
  await flushPromises()
  expect(restoreOneBoundKey).toHaveBeenCalledTimes(1)
  expect(wrapper.text()).toContain('已恢复万邦企业 Key 使用')
})

it('管理员可修改并恢复默认 Google Gemini Canvas 修图项目地址', async () => {
  const wrapper = mount(ManagedSettingsPanel, { attachTo: document.body })
  await flushPromises()
  const input = wrapper.get('[data-testid="managed-gemini-canvas-url"]')
  expect((input.element as HTMLInputElement).value).toBe('https://gemini.google.com/share/a3adc37e7008')

  const nextUrl = 'https://gemini.google.com/share/new-canvas-999'
  vi.mocked(saveManagedSettings).mockResolvedValueOnce({ ...saved, revision: 'revision-2', gemini_canvas_url: nextUrl })
  await input.setValue(nextUrl)
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(saveManagedSettings).toHaveBeenCalledWith(expect.objectContaining({ gemini_canvas_url: nextUrl }))

  vi.mocked(saveManagedSettings).mockResolvedValueOnce({ ...saved, revision: 'revision-3' })
  await wrapper.get('[data-testid="reset-gemini-canvas-url"]').trigger('click')
  expect((input.element as HTMLInputElement).value).toBe('')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(saveManagedSettings).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'revision-2', gemini_canvas_url: '' }))
  expect((input.element as HTMLInputElement).value).toBe('https://gemini.google.com/share/a3adc37e7008')
})

it('万邦企业 Key 到期时也展示到期告警与恢复按钮，点击后清除过期提示', async () => {
  const expiredKey = {
    configured: true, today_snapshot: 23, today_estimated: 23, daily_max: 200, reserve: 50,
    expires: '2026-11-30', days_until_expiry: -6, expiring_soon: false, expired: true,
    observed_at: 1700000000, disabled: false, disabled_code: '',
    disabled_message: '', disabled_at: null, exhausted_until: null, initial_grant: 200,
  }
  vi.mocked(fetchOneBoundQuota).mockResolvedValue({
    ok: true, configured: true, is_admin: true, active_provider: 'onebound', authorized: true,
    buyer: null, buyers: [], key: expiredKey, entries: [],
  })
  vi.mocked(restoreOneBoundKey).mockResolvedValue({
    ok: true, restored: true,
    quota: {
      ok: true, configured: true, is_admin: true, active_provider: 'onebound', authorized: true,
      buyer: null, buyers: [], key: { ...expiredKey, expires: '', days_until_expiry: null, expired: false }, entries: [],
    },
  })
  const wrapper = mount(ManagedSettingsPanel)
  await flushPromises()
  const alert = wrapper.get('[data-testid="onebound-key-alert"]')
  expect(alert.text()).toContain('2026-11-30')
  await alert.get('button').trigger('click')
  await flushPromises()
  expect(restoreOneBoundKey).toHaveBeenCalledTimes(1)
  expect(wrapper.find('[data-testid="onebound-key-alert"]').exists()).toBe(false)
  expect(wrapper.text()).toContain('已恢复万邦企业 Key 使用')
})

it('汇率 API「测试连接」直接测试当前输入框填写的地址与超时，并在未保存时提示保存', async () => {
  const wrapper = mount(ManagedSettingsPanel)
  await flushPromises()
  expect(wrapper.text()).not.toContain('测试已保存配置')
  const testButton = () => wrapper.findAll('button').find(b => b.text().includes('测试连接') || b.text().includes('测试中'))!
  expect(testButton().text()).toBe('测试连接')

  // 未修改直接测试：不带未保存提示
  await testButton().trigger('click')
  await flushPromises()
  expect(testManagedExchangeRates).toHaveBeenLastCalledWith({
    exchange_rate_api_url: 'https://rates.example/api',
    exchange_rate_timeout_seconds: 10,
  })
  expect(wrapper.get('header [role="status"]').text()).toBe('汇率 API 测试成功：USD/CNY 7.21，MXN/USD 18.5。')

  // 修改地址和超时后未保存即测试：发送当前输入框的值，并提示需要点击顶部保存
  const nextUrl = 'https://open.er-api.com/v6/latest/USD'
  await wrapper.get('input[type="url"][required]').setValue(nextUrl)
  await wrapper.get('input[max="120"]').setValue('15')
  await testButton().trigger('click')
  await flushPromises()
  expect(saveManagedSettings).not.toHaveBeenCalled()
  expect(testManagedExchangeRates).toHaveBeenLastCalledWith({
    exchange_rate_api_url: nextUrl,
    exchange_rate_timeout_seconds: 15,
  })
  expect(wrapper.get('header [role="status"]').text()).toContain('汇率 API 测试成功')
  expect(wrapper.get('header [role="status"]').text()).toContain('尚未保存')

  // 输入非法地址或越界超时时本地拦截，不发请求
  const callsBeforeInvalid = vi.mocked(testManagedExchangeRates).mock.calls.length
  await wrapper.get('input[type="url"][required]').setValue('not-a-url')
  await testButton().trigger('click')
  expect(testManagedExchangeRates).toHaveBeenCalledTimes(callsBeforeInvalid)
  expect(wrapper.get('header [role="alert"]').text()).toContain('请填写有效的汇率 API 地址')

  await wrapper.get('input[type="url"][required]').setValue(nextUrl)
  await wrapper.get('input[max="120"]').setValue('200')
  await testButton().trigger('click')
  expect(testManagedExchangeRates).toHaveBeenCalledTimes(callsBeforeInvalid)
  expect(wrapper.get('header [role="alert"]').text()).toContain('1–120')

  // 远端探测报错时原样展示错误
  await wrapper.get('input[max="120"]').setValue('10')
  vi.mocked(testManagedExchangeRates).mockRejectedValueOnce(new Error('实时汇率获取失败：timed out'))
  await testButton().trigger('click')
  await flushPromises()
  expect(wrapper.get('header [role="alert"]').text()).toBe('实时汇率获取失败：timed out')
})
