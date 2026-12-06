import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import OrderIntegrationSettings from '../OrderIntegrationSettings.vue'
import { fetchOrderIntegrations, orderCommand } from '@/api/orders'

vi.mock('@/api/orders', () => ({
  fetchOrders: vi.fn(),
  fetchOrderIntegrations: vi.fn(),
  fetchOrderSummary: vi.fn(),
  orderCommand: vi.fn(),
}))

enableAutoUnmount(afterEach)

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.mocked(fetchOrderIntegrations).mockResolvedValue({
    public_url: 'https://erp.example.com',
    platforms: [
      { platform: 'ozon', account_id: 'acc-1', configured: true, callback_url: 'https://erp.example.com/hook/ozon', last_received: '' },
    ],
  })
  vi.mocked(orderCommand).mockResolvedValue({
    ok: true,
    integrations: {
      public_url: 'https://next.example.com',
      platforms: [
        { platform: 'ozon', account_id: 'acc-1', configured: true, callback_url: 'https://next.example.com/hook/ozon', last_received: '' },
      ],
    },
  })
})

describe('OrderIntegrationSettings', () => {
  it('默认折叠时不主动请求；展开后加载，未修改公网地址时禁用保存按钮', async () => {
    const wrapper = mount(OrderIntegrationSettings)
    await flushPromises()
    expect(fetchOrderIntegrations).not.toHaveBeenCalled()
    expect(wrapper.get('button[class*="btn-primary"]').attributes('disabled')).toBeDefined()

    const details = wrapper.get('details')
    ;(details.element as HTMLDetailsElement).open = true
    await details.trigger('toggle')
    await flushPromises()

    expect(fetchOrderIntegrations).toHaveBeenCalledTimes(1)
    expect((wrapper.get('input[type="url"]').element as HTMLInputElement).value).toBe('https://erp.example.com')
    expect(wrapper.get('button[class*="btn-primary"]').attributes('disabled')).toBeDefined()

    await wrapper.get('input[type="url"]').setValue('https://next.example.com')
    expect(wrapper.get('button[class*="btn-primary"]').attributes('disabled')).toBeUndefined()

    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(orderCommand).toHaveBeenCalledWith('configure', { public_url: 'https://next.example.com' })
    expect(wrapper.get('button[class*="btn-primary"]').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('接入地址已保存')

    await wrapper.get('input[type="url"]').setValue('https://third.example.com')
    expect(wrapper.text()).not.toContain('接入地址已保存')
  })
})
