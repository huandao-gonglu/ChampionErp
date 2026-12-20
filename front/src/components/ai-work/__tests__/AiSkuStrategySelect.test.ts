import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as strategyApi from '@/api/aiSkuStrategy'
import * as approvalApi from '@/api/aiApprovalMode'
import AiSkuStrategySelect from '../AiSkuStrategySelect.vue'

vi.mock('@/api/aiSkuStrategy', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/aiSkuStrategy')>()
  return {
    ...actual,
    fetchAiSkuStrategyDefault: vi.fn(),
    saveAiSkuStrategyDefault: vi.fn(),
  }
})

vi.mock('@/api/aiApprovalMode', () => ({
  fetchAiApprovalMode: vi.fn(),
  saveAiApprovalMode: vi.fn(),
}))

describe('AiSkuStrategySelect 经营策略选择器', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.mocked(strategyApi.fetchAiSkuStrategyDefault).mockResolvedValue({
      mode: 'as_is',
      template_version: 'v1',
      custom_note: '',
    })
  })

  it('默认原样上架，菜单标明仅本对话生效，支持四档切换与自定义说明', async () => {
    const wrapper = mount(AiSkuStrategySelect, {
      props: { conversationId: 'conv-a' },
      attachTo: document.body,
    })
    try {
      await vi.waitFor(() => {
        expect(wrapper.get('[data-testid="ai-sku-strategy-trigger"]').text()).toContain('原样上架')
      })

      await wrapper.get('[data-testid="ai-sku-strategy-trigger"]').trigger('click')
      const menu = wrapper.get('[data-testid="ai-sku-strategy-menu"]')
      expect(menu.text()).toContain('仅本对话后续消息生效')
      const items = menu.findAll('[role="menuitemradio"]')
      expect(items.map(item => item.attributes('data-testid'))).toEqual([
        'ai-sku-strategy-as_is',
        'ai-sku-strategy-value_first',
        'ai-sku-strategy-profit_first',
        'ai-sku-strategy-custom',
      ])

      const hintBtn = menu.get('button[aria-label="性价比优先说明"]')
      await hintBtn.trigger('click')
      await vi.waitFor(() => {
        expect(document.body.querySelector('[role="tooltip"]')?.textContent).toContain('平均单件售价最低')
      })

      await wrapper.get('[data-testid="ai-sku-strategy-value_first"]').trigger('click')
      expect(wrapper.get('[data-testid="ai-sku-strategy-trigger"]').text()).toContain('性价比优先')
      expect(wrapper.find('[data-testid="ai-sku-strategy-menu"]').exists()).toBe(false)
      expect(approvalApi.saveAiApprovalMode).not.toHaveBeenCalled()

      // 切换另一对话仍为默认策略，说明按 conversationId 隔离。
      await wrapper.setProps({ conversationId: 'conv-b' })
      expect(wrapper.get('[data-testid="ai-sku-strategy-trigger"]').text()).toContain('原样上架')

      // 切回 conv-a 并进入自定义模式输入说明，按 Esc 关闭菜单。
      await wrapper.setProps({ conversationId: 'conv-a' })
      expect(wrapper.get('[data-testid="ai-sku-strategy-trigger"]').text()).toContain('性价比优先')
      await wrapper.get('[data-testid="ai-sku-strategy-trigger"]').trigger('click')
      await wrapper.get('[data-testid="ai-sku-strategy-custom"]').trigger('click')
      const textarea = wrapper.get('[data-testid="ai-sku-strategy-custom-note"]')
      await textarea.setValue('只做 2～4 件装')
      expect((textarea.element as HTMLTextAreaElement).value).toBe('只做 2～4 件装')
      await wrapper.trigger('keydown.esc')
      expect(wrapper.find('[data-testid="ai-sku-strategy-menu"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('支持显式设为我的默认策略并在一致后禁用按钮', async () => {
    vi.mocked(strategyApi.saveAiSkuStrategyDefault).mockResolvedValue({
      mode: 'profit_first',
      template_version: 'v1',
      custom_note: '',
    })

    const wrapper = mount(AiSkuStrategySelect, {
      props: { conversationId: 'conv-def' },
      attachTo: document.body,
    })
    try {
      await wrapper.get('[data-testid="ai-sku-strategy-trigger"]').trigger('click')
      const saveBtn = wrapper.get('[data-testid="ai-sku-strategy-save-default"]')
      expect(saveBtn.text()).toContain('当前已是默认策略')
      expect(saveBtn.attributes('disabled')).toBeDefined()

      await wrapper.get('[data-testid="ai-sku-strategy-profit_first"]').trigger('click')
      await wrapper.get('[data-testid="ai-sku-strategy-trigger"]').trigger('click')
      const activeSaveBtn = wrapper.get('[data-testid="ai-sku-strategy-save-default"]')
      expect(activeSaveBtn.attributes('disabled')).toBeUndefined()
      await activeSaveBtn.trigger('click')

      await vi.waitFor(() => {
        expect(strategyApi.saveAiSkuStrategyDefault).toHaveBeenCalledWith({
          mode: 'profit_first',
          template_version: 'v1',
          custom_note: '',
        })
        expect(wrapper.get('[data-testid="ai-sku-strategy-save-default"]').text()).toContain('当前已是默认策略')
        expect(wrapper.get('[data-testid="ai-sku-strategy-save-default"]').attributes('disabled')).toBeDefined()
      })
    } finally {
      wrapper.unmount()
    }
  })
})
