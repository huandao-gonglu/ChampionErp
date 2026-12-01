import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import SkuImagePicker from '../SkuImagePicker.vue'

let wrapper: VueWrapper | undefined
afterEach(() => { wrapper?.unmount(); wrapper = undefined })

describe('SKU 图片选择弹窗', () => {
  it('不进入模态顶层且低于 AI 气泡层级，拖出内容区不会关闭或修改选图，真正点击遮罩才关闭', async () => {
    const showModal = vi.spyOn(HTMLDialogElement.prototype, 'showModal')
    try {
      wrapper = mount(SkuImagePicker, { props: { modelValue: '原图片' }, global: { stubs: { Teleport: true } } })
      await wrapper.get('button[aria-label="选择SKU 图片"]').trigger('click')
      await flushPromises()
      expect(showModal).not.toHaveBeenCalled()
      const pointer = { button: 0, pointerId: 1, isPrimary: true }
      const dialog = wrapper.get('dialog[open]')
      const backdrop = wrapper.get('[data-testid="workspace-dialog-backdrop"]')
      expect(dialog.attributes('aria-modal')).toBe('false')
      expect(dialog.attributes('style')).toContain('z-index: 60')
      expect(backdrop.attributes('style')).toContain('z-index: 60')

      await dialog.get('h3').trigger('pointerdown', pointer)
      await backdrop.trigger('pointerup', pointer)
      await backdrop.trigger('click')
      expect(wrapper.find('dialog[open]').exists()).toBe(true)
      expect(wrapper.emitted('update:modelValue')).toBeUndefined()

      await backdrop.trigger('pointerdown', pointer)
      await backdrop.trigger('pointerup', pointer)
      await flushPromises()
      expect(wrapper.find('dialog[open]').exists()).toBe(false)
      expect(wrapper.emitted('update:modelValue')).toBeUndefined()
    } finally {
      showModal.mockRestore()
    }
  })
})
