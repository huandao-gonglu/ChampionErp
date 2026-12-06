import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'
import BundleSkuDialog from '../BundleSkuDialog.vue'
import type { ProductSku } from '@/types/workflow'

function makeSku(overrides: Partial<ProductSku>): ProductSku {
  return {
    id: 'sku-a',
    source_sku_id: '1001',
    name: '红色',
    options: { 颜色: '红' },
    cost_cny: '12.5',
    supplier_stock: '10',
    image_asset_id: '',
    barcode: '',
    package_dimensions: { length_cm: '10', width_cm: '8', height_cm: '4', weight_kg: '0.2' },
    battery: false,
    liquid: false,
    active: true,
    source_snapshot: {},
    ...overrides,
  }
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('BundleSkuDialog', () => {
  const skus: ProductSku[] = [
    makeSku({ id: 'a', name: '红色', cost_cny: '12.5', supplier_stock: '10', package_dimensions: { length_cm: '10', width_cm: '8', height_cm: '4', weight_kg: '0.2' }, battery: true }),
    makeSku({ id: 'b', name: '蓝色', cost_cny: '15', supplier_stock: '7', package_dimensions: { length_cm: '12', width_cm: '8', height_cm: '5', weight_kg: '0.35' }, liquid: true }),
    makeSku({ id: 'existing-bundle', name: '已有套装', bundle_components: [{ sku_id: 'a', quantity: 2 }] }),
  ]

  it('过滤嵌套组合 SKU，总件数不足 2 禁止提交，选满后实时派生采购价/重量/库存与敏感属性', async () => {
    const wrapper = mount(BundleSkuDialog, {
      attachTo: document.body,
      props: { open: true, skus },
    })
    try {
      const body = new DOMWrapper(document.body)
      expect(body.text()).toContain('红色')
      expect(body.text()).toContain('蓝色')
      expect(body.text()).not.toContain('已有套装')

      const submitBtn = () => body.findAll('button').find(b => b.text().includes('创建组合 SKU'))!
      expect(submitBtn().attributes('disabled')).toBeDefined()

      await body.get('[aria-label="选择子 SKU 红色"]').setValue(true)
      expect(submitBtn().attributes('disabled')).toBeDefined()

      await body.get('[aria-label="选择子 SKU 蓝色"]').setValue(true)
      await body.get('[aria-label="蓝色 数量"]').setValue('2')
      expect(submitBtn().attributes('disabled')).toBeUndefined()

      expect(body.text()).toContain('¥42.5')
      expect(body.text()).toContain('0.9 kg')
      expect(body.text()).toContain('参考库存 3')
      expect(body.text()).toContain('含电池')
      expect(body.text()).toContain('含液体')

      // 未手动修改前，勾选子件与调整数量会自动派生默认组合名
      const nameInput = body.get('input[type="text"]')
      expect((nameInput.element as HTMLInputElement).value).toBe('红色 + 蓝色×2')

      await submitBtn().trigger('click')
      await flushPromises()

      const emitted = wrapper.emitted('submit')
      expect(emitted).toHaveLength(1)
      expect(emitted![0]![0]).toMatchObject({
        sku_id: '',
        name: '红色 + 蓝色×2',
        bundle_components: [
          { sku_id: 'a', quantity: 1 },
          { sku_id: 'b', quantity: 2 },
        ],
        weight_override: false,
        active: true,
        selected: true,
      })
    } finally {
      wrapper.unmount()
    }
  })

  it('手动改名后停止随数量联动，点击「重置为自动名称」恢复自动派生与联动', async () => {
    const wrapper = mount(BundleSkuDialog, {
      attachTo: document.body,
      props: { open: true, skus },
    })
    try {
      const body = new DOMWrapper(document.body)
      const nameInput = () => body.get('input[type="text"]')
      const resetBtn = () => body.findAll('button').find(b => b.text() === '重置为自动名称')!

      await body.get('[aria-label="选择子 SKU 红色"]').setValue(true)
      await body.get('[aria-label="红色 数量"]').setValue('3')
      expect((nameInput().element as HTMLInputElement).value).toBe('红色×3')
      expect(resetBtn().attributes('disabled')).toBeDefined()

      await body.get('[aria-label="选择子 SKU 蓝色"]').setValue(true)
      await body.get('[aria-label="蓝色 数量"]').setValue('3')
      expect((nameInput().element as HTMLInputElement).value).toBe('红色×3 + 蓝色×3')

      // 手动修改为内部简称后，调整数量不再覆盖
      await nameInput().setValue('红蓝特惠简称')
      expect(resetBtn().attributes('disabled')).toBeUndefined()
      await body.get('[aria-label="蓝色 数量"]').setValue('4')
      expect((nameInput().element as HTMLInputElement).value).toBe('红蓝特惠简称')

      // 点击重置后恢复最新自动派生名，并重新开启联动
      await resetBtn().trigger('click')
      expect((nameInput().element as HTMLInputElement).value).toBe('红色×3 + 蓝色×4')
      await body.get('[aria-label="蓝色 数量"]').setValue('5')
      expect((nameInput().element as HTMLInputElement).value).toBe('红色×3 + 蓝色×5')
    } finally {
      wrapper.unmount()
    }
  })

  it('编辑已有自定义名称的组合 SKU 时保留原名称，可一键重置为自动名称', async () => {
    const editing = makeSku({
      id: 'bundle-typo',
      name: '误敲名称',
      bundle_components: [
        { sku_id: 'a', quantity: 2 },
        { sku_id: 'b', quantity: 2 },
      ],
    })
    const wrapper = mount(BundleSkuDialog, {
      attachTo: document.body,
      props: { open: true, skus: [...skus, editing], editingSku: editing },
    })
    try {
      const body = new DOMWrapper(document.body)
      const nameInput = body.get('input[type="text"]')
      expect((nameInput.element as HTMLInputElement).value).toBe('误敲名称')

      const resetBtn = body.findAll('button').find(b => b.text() === '重置为自动名称')!
      expect(resetBtn.attributes('disabled')).toBeUndefined()
      await resetBtn.trigger('click')
      expect((nameInput.element as HTMLInputElement).value).toBe('红色×2 + 蓝色×2')
    } finally {
      wrapper.unmount()
    }
  })

  it('已发布锁定状态下禁止修改子 SKU 构成与数量', () => {
    const editing = makeSku({
      id: 'bundle-1',
      name: '红蓝双支装',
      bundle_components: [
        { sku_id: 'a', quantity: 1 },
        { sku_id: 'b', quantity: 1 },
      ],
    })
    const wrapper = mount(BundleSkuDialog, {
      attachTo: document.body,
      props: { open: true, skus: [...skus, editing], editingSku: editing, locked: true },
    })
    try {
      const body = new DOMWrapper(document.body)
      expect(body.text()).toContain('子 SKU 构成已锁定不可修改')
      expect(body.get('[aria-label="选择子 SKU 红色"]').attributes('disabled')).toBeDefined()
      expect(body.get('[aria-label="红色 数量"]').attributes('disabled')).toBeDefined()
    } finally {
      wrapper.unmount()
    }
  })

  it('弹窗遮罩交互：内部按下外部松开不关闭，正常遮罩点击关闭', async () => {
    const wrapper = mount(BundleSkuDialog, {
      attachTo: document.body,
      props: { open: true, skus },
    })
    try {
      const body = new DOMWrapper(document.body)
      const dialog = body.get('dialog')
      await body.get('input[type="text"]').trigger('pointerdown', { button: 0, pointerId: 1, isPrimary: true })
      await dialog.trigger('pointerup', { button: 0, pointerId: 1, isPrimary: true })
      expect(wrapper.emitted('close')).toBeUndefined()

      await dialog.trigger('pointerdown', { button: 0, pointerId: 2, isPrimary: true })
      await dialog.trigger('pointerup', { button: 0, pointerId: 2, isPrimary: true })
      expect(wrapper.emitted('close')).toHaveLength(1)
    } finally {
      wrapper.unmount()
    }
  })
})
