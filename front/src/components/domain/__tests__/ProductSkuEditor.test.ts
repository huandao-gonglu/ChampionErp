import { reactive, nextTick } from 'vue'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'
import ProductSkuEditor from '../ProductSkuEditor.vue'
import type { ImageAsset, ProductSku } from '@/types/workflow'

enableAutoUnmount(afterEach)

function setup() {
  const rows = reactive(['a', 'b', 'c'].map((id, i) => ({ id, name: id, cost_cny: String(i + 1), active: true,
    source_sku_id: '', supplier_stock: '9', options: {}, image_asset_id: '', barcode: '',
    package_dimensions: { weight_kg: String(i + 1) }, source_snapshot: {}, battery: false, liquid: false } as ProductSku)))
  return { rows, wrapper: mount(ProductSkuEditor, { props: { modelValue: rows, focusSkuId: 'b' } }) }
}

describe('商品 SKU 批量资料编辑', () => {
  it('本款直径、厚度、深度与包装三边分别编辑', async () => {
    const { rows, wrapper } = setup()
    await wrapper.get('[data-testid="toggle-product-dimensions"]').trigger('click')
    for (const [label, value] of [['直径', '10'], ['厚度', '0.3'], ['深度', '4']]) {
      await wrapper.get(`[aria-label="产品${label} cm"]`).setValue(value)
    }
    expect(rows[0].product_dimensions).toEqual({ diameter_cm: '10', thickness_cm: '0.3', depth_cm: '4' })
    expect(rows[0].package_dimensions).toEqual({ weight_kg: '1' })
    expect(rows[1].product_dimensions).toBeUndefined()
  })

  it('按货号和条码筛选保留完整文档，批量修改只影响命中项', async () => {
    const { rows, wrapper } = setup()
    rows[0].source_sku_id = 'sku-001'
    rows[2].barcode = '22222'
    const input = wrapper.get('[aria-label="查找商品 SKU"]')
    await input.setValue('SKU-001')
    expect(wrapper.find('[aria-label="批量选择 b"]').exists()).toBe(false)
    await wrapper.get('[aria-label="批量选择 a"]').setValue(true)
    await wrapper.get('[aria-label="批量设置值"]').setValue('9')
    await wrapper.findAll('button').find(button => button.text().startsWith('应用到选中'))!.trigger('click')
    await input.setValue('22222')
    expect(wrapper.find('[aria-label="批量选择 c"]').exists()).toBe(true)
    expect(rows.map(row => row.cost_cny)).toEqual(['9', '2', '3'])
  })
  it('定位指定 SKU 后只修改勾选范围，保留其他规格和重量', async () => {
    const { rows, wrapper } = setup()
    expect(wrapper.get<HTMLInputElement>('input[aria-label="批量选择 b"]').element.checked).toBe(true)
    await wrapper.get('input[aria-label="批量选择 a"]').setValue(true)
    await wrapper.get('input[aria-label="批量设置值"]').setValue('14')
    await wrapper.findAll('button').find(item => item.text().startsWith('应用到选中'))!.trigger('click')
    expect(rows.map(row => row.cost_cny)).toEqual(['14', '14', '3'])
    expect(rows.map(row => row.package_dimensions.weight_kg)).toEqual(['1', '2', '3'])
  })

  it('批量设置计算方式和包材，单款刚性容量可独立清除', async () => {
    const { rows, wrapper } = setup()
    for (const [field, value] of [['package_mode', 'independent'], ['packaging_profile', 'soft_bag']]) {
      await wrapper.get('select[aria-label="批量修改字段"]').setValue(field)
      await wrapper.get('select[aria-label="批量设置值"]').setValue(value)
      await wrapper.findAll('button').find(item => item.text().startsWith('应用到选中'))!.trigger('click')
    }
    expect(rows.map(row => row.package_mode)).toEqual([undefined, 'independent', undefined])
    expect(rows.map(row => row.packaging_profile)).toEqual([undefined, 'soft_bag', undefined])
    const capacity = wrapper.get('input[aria-label="刚性容量 mL"]')
    await capacity.setValue('2000')
    expect(rows[1].rigid_capacity_ml).toBe(2000)
    await capacity.setValue('')
    expect(rows[1].rigid_capacity_ml).toBeUndefined()
  })

  it('包装拒绝零值，布尔字段可批量明确设置', async () => {
    const { rows, wrapper } = setup()
    await wrapper.get('select[aria-label="批量修改字段"]').setValue('weight_kg')
    await wrapper.get('input[aria-label="批量设置值"]').setValue('0')
    expect(wrapper.findAll('button').find(item => item.text().startsWith('应用到选中'))!.attributes('disabled')).toBeDefined()
    await wrapper.get('select[aria-label="批量修改字段"]').setValue('battery')
    await wrapper.get('select[aria-label="批量设置值"]').setValue('true')
    await wrapper.findAll('button').find(item => item.text().startsWith('应用到选中'))!.trigger('click')
    expect(rows.map(row => row.battery)).toEqual([false, true, false])
  })
})

describe('商品 SKU 图片展示', () => {
  const images = [
    { id: '图一', previewUrl: '/preview/one.jpg', url: '/one.jpg' },
    { id: '图二', previewUrl: '', url: '/two.jpg' },
  ] as ImageAsset[]

  it('未展开详情也按 SKU 显示图片，修改选图后立即更新且不影响其他规格', async () => {
    const { rows, wrapper } = setup()
    rows[0].image_asset_id = '图一'
    rows[1].image_asset_id = '图二'
    await wrapper.setProps({ images })
    expect(wrapper.get('#product-sku-a img').attributes('src')).toBe('/preview/one.jpg')
    expect(wrapper.get('#product-sku-b img').attributes('src')).toBe('/two.jpg')
    expect(wrapper.get('#product-sku-c').text()).toContain('未设置图片')
    await wrapper.get('button[aria-label="编辑 a 详情"]').trigger('click')
    await wrapper.get('button[aria-label="选择a 的图片"]').trigger('click')
    await flushPromises()
    const choose = document.body.querySelector<HTMLButtonElement>('button[aria-label="使用图片 图二"]')!
    choose.click()
    await nextTick()
    expect(rows[0].image_asset_id).toBe('图二')
    expect(wrapper.get('#product-sku-a img').attributes('src')).toBe('/two.jpg')
    expect(rows[1].image_asset_id).toBe('图二')
    expect(wrapper.emitted('update:modelValue')).toBeUndefined()
  })

  it('只展示本款原图的识别结果，更换关联或内容后立即隐藏，表单值不变', async () => {
    const { rows, wrapper } = setup()
    rows[0].image_asset_id = '图一'
    const original = JSON.stringify(rows)
    const ocrRows = new Map([['a', {
      sku_id: 'a', asset_id: '图一', status: 'ready' as const, sha256: 'abc', image_url: '',
      match_text: '重量约820克', candidates: { weight_kg: 0.82, diameter_cm: 16 }, lines: [{ text: '重量约820克', score: .96, poly: [] }],
    }]])
    await wrapper.setProps({ images, ocrRows })
    await wrapper.get('button[aria-label="编辑 a 详情"]').trigger('click')
    expect(wrapper.text()).toContain('重量约820克')
    expect(wrapper.text()).toContain('0.82 kg')
    expect(wrapper.text()).toContain('产品直径 16 cm')
    expect(JSON.stringify(rows)).toBe(original)
    await wrapper.setProps({ images: [{ ...images[0], contentSha256: 'def' }, images[1]] })
    expect(wrapper.text()).not.toContain('重量约820克')
    rows[0].image_asset_id = '图二'
    await wrapper.setProps({ images })
    expect(wrapper.text()).not.toContain('重量约820克')
  })

  it('缺失关联和加载失败显示提示，素材更新后显示新图', async () => {
    const { rows, wrapper } = setup()
    rows[0].image_asset_id = '不存在'
    rows[1].image_asset_id = '图二'
    await wrapper.setProps({ images })
    expect(wrapper.get('#product-sku-a').text()).toContain('图片不可用')
    await wrapper.get('#product-sku-b img').trigger('error')
    expect(wrapper.get('#product-sku-b').text()).toContain('图片不可用')
    await wrapper.setProps({ images: [{ ...images[1], url: '/new.jpg' }] })
    expect(wrapper.get('#product-sku-b img').attributes('src')).toBe('/new.jpg')
  })

  it('只读时仍可放大查看，预览内拖出不关闭，遮罩点击正常关闭且不修改资料', async () => {
    const rows = [{ id: 'a', name: '规格甲', image_asset_id: '图一', options: {}, package_dimensions: {} }] as ProductSku[]
    const wrapper = mount(ProductSkuEditor, { props: { modelValue: rows, images, disabled: true }, global: { stubs: { Teleport: true } } })
    const before = JSON.stringify(rows)
    await wrapper.get('button[aria-label="预览 规格甲 的图片"]').trigger('click')
    await flushPromises()
    const dialog = wrapper.get('dialog')
    expect((dialog.element as HTMLDialogElement).open).toBe(true)
    const image = dialog.get('img')
    expect(image.attributes('src')).toBe('/preview/one.jpg')
    const pointer = { button: 0, pointerId: 1, isPrimary: true }
    await image.trigger('pointerdown', pointer)
    await dialog.trigger('pointerup', pointer)
    expect((dialog.element as HTMLDialogElement).open).toBe(true)
    await dialog.trigger('pointerdown', pointer)
    await dialog.trigger('pointerup', pointer)
    await flushPromises()
    expect(wrapper.findComponent({ name: 'WorkspaceDialog' }).props('open')).toBe(false)
    expect((wrapper.get('dialog').element as HTMLDialogElement).open).toBe(false)
    expect(JSON.stringify(rows)).toBe(before)
  })
})

describe('产品本体尺寸与发货包装语义及确认实测', () => {
  it('切换显示产品本体尺寸、修改包材及计算方式、展示估算状态并触发确认为实测事件', async () => {
    const rows = reactive<ProductSku[]>([
      {
        id: 'sku-est',
        source_sku_id: 'single',
        name: '标准款',
        options: {},
        cost_cny: '20',
        supplier_stock: '50',
        image_asset_id: '',
        barcode: '',
        product_dimensions: { length_cm: '18', width_cm: '12', height_cm: '8', weight_kg: '0.2' },
        product_dimension_sources: {
          length_cm: { kind: 'group', source_sku_id: 'sku-blue', asset_id: 'blue', value: 18, basis: '同规格蓝款' },
          weight_kg: { kind: 'image', source_sku_id: 'sku-red', asset_id: 'red', value: 0.2, basis: '本款标注' },
        },
        packaging_profile: 'carton',
        package_dimensions: { length_cm: '20', width_cm: '14', height_cm: '10', weight_kg: '0.3' },
        package_estimates: {
          length_cm: { low: 19, suggested: 20, high: 22, basis: '普通纸箱规则派生', origin: 'derived' },
          weight_kg: { low: 0.25, suggested: 0.3, high: 0.4, basis: '1688 件重尺申报', origin: 'supplier' },
        },
        battery: false,
        liquid: false,
        active: true,
        source_snapshot: {},
      },
    ])
    const wrapper = mount(ProductSkuEditor, { props: { modelValue: rows } })
    expect(wrapper.get('[data-testid="pkg-state-sku-est-length_cm"]').text()).toContain('规则派生')
    expect(wrapper.get('[data-testid="pkg-state-sku-est-width_cm"]').text()).toContain('实测')
    expect(wrapper.get('[data-testid="pkg-state-sku-est-weight_kg"]').text()).toContain('供应商申报')

    // 切换显示产品本体尺寸并修改
    expect(wrapper.find('input[aria-label="产品长 cm"]').exists()).toBe(false)
    await wrapper.get('[data-testid="toggle-product-dimensions"]').trigger('click')
    const prodLen = wrapper.get('input[aria-label="产品长 cm"]')
    expect(wrapper.text()).toContain('同组推断')
    expect(wrapper.text()).toContain('本款原图')
    await prodLen.setValue('21')
    expect(wrapper.text()).not.toContain('同组推断')
    expect(wrapper.text()).toContain('本款原图')
    expect(rows[0].product_dimensions?.length_cm).toBe('21')

    // 修改包材及计算方式
    await wrapper.get('select[aria-label="包材模板"]').setValue('fragile')
    expect(rows[0].packaging_profile).toBe('fragile')
    const mode = wrapper.get('select[aria-label="包装计算方式"]')
    await mode.setValue('manual')
    expect(wrapper.get('select[aria-label="包材模板"]').attributes('disabled')).toBeDefined()
    await mode.setValue('independent')
    expect(rows[0].package_mode).toBe('independent')
    expect(rows[0].packaging_profile).toBe('fragile')

    // 点击单字段「确认为实测」与「整行实测」
    await wrapper.get('[data-testid="confirm-measured-sku-est-length_cm"]').trigger('click')
    await wrapper.get('[data-testid="confirm-row-measured-sku-est"]').trigger('click')
    const emitted = wrapper.emitted('confirmMeasured')
    expect(emitted).toEqual([
      [{ skuIds: ['sku-est'], fields: ['length_cm'] }],
      [{ skuIds: ['sku-est'], fields: ['length_cm', 'weight_kg'] }],
    ])
  })
})

describe('商品 SKU 删除与保护提示', () => {
  it('支持单行删除未发布 SKU，确认后同步清理展开与勾选，且遮罩手势遵守按下与松开约束', async () => {
    const rows = reactive<ProductSku[]>([
      {
        id: 'sku-source', source_sku_id: '1688-1', name: '红色 S', options: {}, cost_cny: '10',
        supplier_stock: '20', image_asset_id: '', barcode: '', package_dimensions: {},
        battery: false, liquid: false, active: true, source_snapshot: {},
      },
      {
        id: 'sku-pub', source_sku_id: '1688-2', name: '蓝色 M', options: {}, cost_cny: '12',
        supplier_stock: '15', image_asset_id: '', barcode: '', package_dimensions: {},
        battery: false, liquid: false, active: true, source_snapshot: {},
      },
    ])
    const wrapper = mount(ProductSkuEditor, {
      props: { modelValue: rows, publishedSkuIds: ['sku-pub'], focusSkuId: 'sku-source' },
      global: { stubs: { Teleport: true } },
    })

    // 已发布 SKU 的单行删除按钮禁用
    expect(wrapper.get('[data-testid="delete-sku-sku-pub"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="delete-sku-sku-source"]').attributes('disabled')).toBeUndefined()

    // 打开删除确认弹窗，测试内部按下、遮罩外部松开不关闭，正常遮罩点击关闭
    await wrapper.get('[data-testid="delete-sku-sku-source"]').trigger('click')
    await flushPromises()
    const deleteDialog = wrapper.get('[data-testid="sku-delete-dialog"]')
    expect((deleteDialog.element as HTMLDialogElement).open).toBe(true)
    expect(deleteDialog.text()).toContain('红色 S')

    const pointer = { button: 0, pointerId: 1, isPrimary: true }
    await deleteDialog.get('[data-workspace-dialog-body]').trigger('pointerdown', pointer)
    await deleteDialog.trigger('pointerup', pointer)
    expect((deleteDialog.element as HTMLDialogElement).open).toBe(true)

    await deleteDialog.trigger('pointerdown', pointer)
    await deleteDialog.trigger('pointerup', pointer)
    await flushPromises()
    await nextTick()
    const deleteDialogCmp = wrapper.findAllComponents({ name: 'WorkspaceDialog' }).find(c => c.props('title') === '确认删除 SKU')!
    expect(deleteDialogCmp.emitted('close')).toHaveLength(1)
    expect(deleteDialogCmp.props('open')).toBe(false)
    expect((wrapper.get('[data-testid="sku-delete-dialog"]').element as HTMLDialogElement).open).toBe(false)
    expect(rows).toHaveLength(2)

    // 重新打开并确认删除
    await wrapper.get('[data-testid="delete-sku-sku-source"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="confirm-delete-skus"]').trigger('click')
    await flushPromises()
    expect(rows.map(item => item.id)).toEqual(['sku-pub'])
  })

  it('批量删除跳过已发布 SKU，并能拦截及一键连带删除引用中的组合 SKU', async () => {
    const rows = reactive<ProductSku[]>([
      {
        id: 'child-1', source_sku_id: '1688-1', name: '基础款 A', options: {}, cost_cny: '10',
        supplier_stock: '20', image_asset_id: '', barcode: '', package_dimensions: {},
        battery: false, liquid: false, active: true, source_snapshot: {},
      },
      {
        id: 'bundle-1', source_sku_id: '', name: '基础款 A 两件装', options: {}, cost_cny: '20',
        supplier_stock: '10', image_asset_id: '', barcode: '', package_dimensions: {},
        battery: false, liquid: false, active: true, source_snapshot: {},
        bundle_components: [{ sku_id: 'child-1', quantity: 2 }],
      },
      {
        id: 'pub-1', source_sku_id: '1688-3', name: '已发布款', options: {}, cost_cny: '15',
        supplier_stock: '5', image_asset_id: '', barcode: '', package_dimensions: {},
        battery: false, liquid: false, active: true, source_snapshot: {},
      },
    ])
    const wrapper = mount(ProductSkuEditor, {
      props: { modelValue: rows, publishedSkuIds: ['pub-1'] },
      global: { stubs: { Teleport: true } },
    })

    // 勾选子 SKU + 已发布 SKU 点击批量删除
    await wrapper.get('input[aria-label="批量选择 基础款 A"]').setValue(true)
    await wrapper.get('input[aria-label="批量选择 已发布款"]').setValue(true)
    await wrapper.get('[data-testid="batch-delete-skus"]').trigger('click')
    await flushPromises()

    // 弹窗提示跳过已发布款，同时因组合引用阻断确认删除
    expect(wrapper.text()).toContain('以下 1 个 SKU 已有平台发布或待确认记录')
    expect(wrapper.text()).toContain('基础款 A 两件装')
    expect(wrapper.get('[data-testid="confirm-delete-skus"]').attributes('disabled')).toBeDefined()

    // 点击「一并删除对应组合 SKU」后解除阻断并确认删除
    await wrapper.get('[data-testid="include-blocking-bundles"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="confirm-delete-skus"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="confirm-delete-skus"]').trigger('click')
    await flushPromises()
    expect(rows.map(item => item.id)).toEqual(['pub-1'])
  })
})
