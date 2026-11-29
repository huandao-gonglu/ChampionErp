import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '@/api/aiApprovalMode'
import AiApprovalModeSelect from '../AiApprovalModeSelect.vue'

vi.mock('@/api/aiApprovalMode', () => ({
  fetchAiApprovalMode: vi.fn(),
  saveAiApprovalMode: vi.fn(),
}))

describe('AiApprovalModeSelect 三档审批选择器', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('展示询问审批、自动审批与完全授权三档，解释文字收进 WorkspaceHint，并支持切换至自动审批', async () => {
    vi.mocked(api.fetchAiApprovalMode).mockResolvedValue('ask')
    vi.mocked(api.saveAiApprovalMode).mockResolvedValue('auto')

    const wrapper = mount(AiApprovalModeSelect, { attachTo: document.body })
    try {
      await vi.waitFor(() => {
        expect(wrapper.get('[data-testid="ai-approval-mode-trigger"]').text()).toContain('询问审批')
      })

      await wrapper.get('[data-testid="ai-approval-mode-trigger"]').trigger('click')
      const menu = wrapper.get('[data-testid="ai-approval-mode-menu"]')
      const items = menu.findAll('[role="menuitemradio"]')
      expect(items).toHaveLength(3)
      expect(items.map(item => item.attributes('data-testid'))).toEqual([
        'ai-approval-mode-ask',
        'ai-approval-mode-auto',
        'ai-approval-mode-full',
      ])
      expect(menu.text()).not.toContain('适用于所有对话')
      expect(menu.text()).not.toContain('尺寸估算、偏好更新')

      const autoHintButton = menu.get('button[aria-label="自动审批说明"]')
      await autoHintButton.trigger('click')
      await vi.waitFor(() => {
        const tooltip = document.body.querySelector('[role="tooltip"]')
        expect(tooltip?.textContent).toContain('尺寸估算、偏好更新')
      })
      expect(api.saveAiApprovalMode).not.toHaveBeenCalled()

      await wrapper.get('[data-testid="ai-approval-mode-auto"]').trigger('click')
      await vi.waitFor(() => {
        expect(api.saveAiApprovalMode).toHaveBeenCalledWith('auto')
        expect(wrapper.get('[data-testid="ai-approval-mode-trigger"]').text()).toContain('自动审批')
        expect(wrapper.find('[data-testid="ai-approval-mode-menu"]').exists()).toBe(false)
      })
    } finally {
      wrapper.unmount()
    }
  })

  it('已知当前模式时，后台聚焦刷新挂起不会改写按钮文案为读取中，也不阻塞切换模式', async () => {
    let resolveBackground: ((value: api.AiToolApprovalMode) => void) | undefined
    vi.mocked(api.fetchAiApprovalMode)
      .mockResolvedValueOnce('full')
      .mockImplementationOnce(() => new Promise((resolve) => { resolveBackground = resolve }))
    vi.mocked(api.saveAiApprovalMode).mockResolvedValue('auto')

    const wrapper = mount(AiApprovalModeSelect, { attachTo: document.body })
    try {
      await vi.waitFor(() => {
        expect(wrapper.get('[data-testid="ai-approval-mode-trigger"]').text()).toContain('完全授权')
      })

      window.dispatchEvent(new Event('focus'))
      await wrapper.vm.$nextTick()
      expect(wrapper.get('[data-testid="ai-approval-mode-trigger"]').text()).toContain('完全授权')
      expect(wrapper.get('[data-testid="ai-approval-mode-trigger"]').text()).not.toContain('读取')

      await wrapper.get('[data-testid="ai-approval-mode-trigger"]').trigger('click')
      const autoBtn = wrapper.get('[data-testid="ai-approval-mode-auto"]')
      expect(autoBtn.attributes('disabled')).toBeUndefined()
      await autoBtn.trigger('click')
      await vi.waitFor(() => {
        expect(api.saveAiApprovalMode).toHaveBeenCalledWith('auto')
        expect(wrapper.get('[data-testid="ai-approval-mode-trigger"]').text()).toContain('自动审批')
      })

      // 迟到的旧 refresh 返回不得覆盖刚刚保存的新模式。
      resolveBackground?.('full')
      await Promise.resolve()
      await wrapper.vm.$nextTick()
      expect(wrapper.get('[data-testid="ai-approval-mode-trigger"]').text()).toContain('自动审批')
    } finally {
      wrapper.unmount()
    }
  })
})
