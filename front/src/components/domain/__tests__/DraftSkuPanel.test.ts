// @vitest-environment jsdom
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { apiClient } from '@/api/client'
import DraftSkuPanel from '@/components/domain/DraftSkuPanel.vue'
import SkuImagePicker from '@/components/domain/SkuImagePicker.vue'
import { createEmptyDraftDetail } from '@/constants/initialState'
import type { ImageAsset, ProductSku } from '@/types/workflow'

enableAutoUnmount(afterEach)

const facts: ProductSku[] = [{
  id: 'red-s', source_sku_id: 'supplier-red-s', name: '红色 S', options: { 颜色: '红', 尺码: 'S' },
  cost_cny: '20', supplier_stock: '500', image_asset_id: '', barcode: '', active: true, source_snapshot: {},
  package_dimensions: { length_cm: '10', width_cm: '12', height_cm: '14', weight_kg: '0.5' },
}, {
  id: 'blue-l', source_sku_id: 'supplier-blue-l', name: '蓝色 L', options: { 颜色: '蓝', 尺码: 'L' },
  cost_cny: '40', supplier_stock: '900', image_asset_id: '', barcode: '', active: false, source_snapshot: {},
  package_dimensions: { length_cm: '20', width_cm: '24', height_cm: '28', weight_kg: '1' },
}]

describe('草稿 SKU 选品', () => {
  beforeEach(() => setActivePinia(createPinia()))
  it('新增和库存为空的 SKU 默认填写供应商库存，保留手动库存', async () => {
    const draft = reactive(createEmptyDraftDetail('ozon'))
    draft.draftId = 'draft-stock'
    draft.skuItems = [{ sku_id: 'red-s', sku: 'SELL-RED', selected: true, stock: '', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} }]
    const skus = facts.map(sku => ({ ...sku, active: true }))
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus, loading: false } })
    const stocks = wrapper.findAll<HTMLInputElement>('input[aria-label="可售库存"]')
    expect(stocks.map(input => input.element.value)).toEqual(['500', '900'])
    await stocks[0]!.setValue('12')
    await stocks[1]!.setValue('0')
    await wrapper.setProps({ skus: skus.map(sku => ({ ...sku, supplier_stock: '1000' })) })
    expect(stocks.map(input => input.element.value)).toEqual(['12', '0'])
    expect(facts.map(sku => sku.supplier_stock)).toEqual(['500', '900'])
  })

  it('供应商库存缺失时保持空白，资料补齐后填入零库存', async () => {
    const draft = reactive(createEmptyDraftDetail('ozon'))
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus: [{ ...facts[0]!, supplier_stock: '' }], loading: false } })
    expect(draft.skuItems[0]!.stock).toBe('')
    await wrapper.setProps({ skus: [{ ...facts[0]!, supplier_stock: '0' }] })
    expect(wrapper.get<HTMLInputElement>('input[aria-label="可售库存"]').element.value).toBe('0')
  })

  it('恢复已保存的选品，停用规格不补入草稿', async () => {
    const draft = reactive(createEmptyDraftDetail('ozon'))
    draft.draftId = 'draft-one'
    draft.skuItems = [{ sku_id: 'red-s', sku: 'SELL-RED', selected: true, stock: '0', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} }]
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus: facts, loading: false } })
    expect(draft.skuItems).toHaveLength(1)
    expect(draft.skuItems[0]?.selected).toBe(true)
    expect(wrapper.find('input[aria-label="发布 蓝色 L"]').exists()).toBe(false)
    expect(wrapper.get('input[aria-label="可售库存"]').element).toHaveProperty('value', '0')
    await wrapper.findAll('button').find(button => button.text() === '全选启用规格')!.trigger('click')
    expect(draft.skuItems.map(row => row.selected)).toEqual([true])
    expect(facts[1]?.active).toBe(false)
  })

  it('新增启用规格默认全选，父复选框支持半选且始终跳过停用规格', async () => {
    const draft = reactive(createEmptyDraftDetail('ozon'))
    const skus = [facts[0]!, { ...facts[0]!, id: 'green', name: '绿色 S' }, facts[1]!]
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus, loading: false } })
    const parent = wrapper.get<HTMLInputElement>('input[aria-label="全选启用 SKU"]')
    expect(draft.skuItems.map(row => row.selected)).toEqual([true, true])
    expect(parent.element.checked).toBe(true)
    expect(parent.element.indeterminate).toBe(false)
    expect(wrapper.text()).toContain('已选择 2 / 2')

    await wrapper.get('input[aria-label="发布 红色 S"]').setValue(false)
    expect(parent.element.checked).toBe(false)
    expect(parent.element.indeterminate).toBe(true)
    await parent.setValue(true)
    expect(draft.skuItems.map(row => row.selected)).toEqual([true, true])
    await parent.setValue(false)
    expect(draft.skuItems.every(row => !row.selected)).toBe(true)
    expect(parent.element.indeterminate).toBe(false)

    await wrapper.setProps({ skus: [...skus, { ...facts[0]!, id: 'new', name: '新增规格' }] })
    expect(draft.skuItems.map(row => row.selected)).toEqual([false, false, true])
    expect(parent.element.indeterminate).toBe(true)
    await wrapper.setProps({ loading: true })
    expect(parent.attributes('disabled')).toBeDefined()
  })

  it('只有停用规格时不加入草稿并显示空状态', () => {
    const draft = reactive(createEmptyDraftDetail('ozon'))
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus: [facts[1]!], loading: false } })
    expect(draft.skuItems).toHaveLength(0)
    expect(wrapper.find('table').exists()).toBe(false)
    expect(wrapper.text()).toContain('暂无启用的 SKU')
    expect(wrapper.text()).not.toContain('已停用')
  })

  it('已有停用规格静默隐藏并取消发布，保留历史回执；重新启用后恢复显示但不自动勾选', async () => {
    const draft = reactive(createEmptyDraftDetail('ozon'))
    const publications = { 'ozon:global': { status: 'published', external_id: 'remote-blue' } }
    draft.skuItems = [{ sku_id: 'blue-l', sku: 'SELL-BLUE', selected: true, stock: '12', overrides: {}, attributes_by_target: {}, pricing: {}, publications }]
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus: facts, loading: false } })
    expect(wrapper.find('input[aria-label="发布 蓝色 L"]').exists()).toBe(false)
    expect(draft.skuItems[0]!.selected).toBe(false)
    expect(draft.skuItems[0]!.publications).toEqual(publications)
    await wrapper.setProps({ skus: facts.map(sku => ({ ...sku, active: true })) })
    expect(wrapper.get<HTMLInputElement>('input[aria-label="发布 蓝色 L"]').element.checked).toBe(false)
    expect(draft.skuItems[0]!.stock).toBe('12')
    await wrapper.get('input[aria-label="发布 蓝色 L"]').setValue(true)
    await wrapper.setProps({ skus: facts })
    expect(wrapper.find('input[aria-label="发布 蓝色 L"]').exists()).toBe(false)
    expect(draft.skuItems[0]!.selected).toBe(false)
    expect(draft.skuItems[0]!.publications).toEqual(publications)
  })

  it('草稿只读显示成本并定位商品 SKU 编辑', async () => {
    const draft = reactive(createEmptyDraftDetail('ozon'))
    draft.draftId = 'draft-two'
    draft.skuItems = [{ sku_id: 'red-s', sku: 'SELL-RED', selected: true, stock: '1', overrides: {}, attributes_by_target: {}, pricing: { applied: true }, publications: {} }]
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus: facts.slice(0, 1), loading: false } })
    await wrapper.findAll('button').find(button => button.text() === '属性 / 详情')!.trigger('click')
    await wrapper.findAll('button').find(button => button.text().includes('去商品修改'))!.trigger('click')
    expect(wrapper.emitted('editProduct')).toEqual([['red-s']])
    expect(draft.skuItems[0]?.overrides).toEqual({})
    expect(draft.skuItems[0]?.pricing.applied).toBe(true)
    expect(facts[0]?.cost_cny).toBe('20')
  })

  it('从图片池换图与恢复默认图都不改商品事实或已应用核价', async () => {
    const draft = reactive(createEmptyDraftDetail('ozon'))
    draft.draftId = 'draft-images'
    draft.skuItems = [{ sku_id: 'red-s', sku: 'SELL-RED', selected: true, stock: '1', overrides: {}, attributes_by_target: {}, pricing: { applied: true }, publications: {} }]
    const skus = [{ ...facts[0]!, image_asset_id: 'original' }]
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus, loading: false } })
    await wrapper.findAll('button').find(button => button.text() === '属性 / 详情')!.trigger('click')
    const picker = wrapper.getComponent(SkuImagePicker)
    picker.vm.$emit('update:modelValue', 'translated')
    await wrapper.vm.$nextTick()
    expect(draft.skuItems[0]!.overrides.image_asset_id).toBe('translated')
    expect(draft.skuItems[0]!.pricing.applied).toBe(true)
    expect(skus[0]!.image_asset_id).toBe('original')
    picker.vm.$emit('inherit')
    await wrapper.vm.$nextTick()
    expect(draft.skuItems[0]!.overrides).not.toHaveProperty('image_asset_id')
    expect(picker.props('modelValue')).toBe('original')
    expect(draft.skuItems[0]!.pricing.applied).toBe(true)
  })

  it('原地新增组合 SKU 不清空已有 SKU 的已应用核价，仅修改已有 SKU 费用覆盖时失效', async () => {
    const draft = reactive(createEmptyDraftDetail('yandex'))
    draft.draftId = 'draft-bundle'
    draft.skuItems = [{ sku_id: 'red-s', sku: 'SELL-RED', selected: true, stock: '10', overrides: {}, pricing_overrides: {}, attributes_by_target: {}, pricing: { applied: true }, publications: {} }]
    const skus: ProductSku[] = [facts[0]!]
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus, loading: false } })

    const bundleSku: ProductSku = {
      ...facts[0]!,
      id: 'bundle-1',
      name: '红色 2件装',
      cost_cny: '40',
      bundle_components: [{ sku_id: 'red-s', quantity: 2 }],
    }
    draft.skuItems.push({ sku_id: 'bundle-1', sku: 'SELL-BUNDLE', selected: true, stock: '5', overrides: {}, pricing_overrides: {}, attributes_by_target: {}, pricing: { applied: false }, publications: {} })
    await wrapper.setProps({ skus: [...skus, bundleSku] })
    expect(draft.skuItems[0]!.pricing.applied).toBe(true)
    expect(draft.skuItems[1]!.pricing.applied).toBe(false)

    draft.skuItems[0]!.pricing_overrides = { common: { domestic_freight_cny: '8' } }
    await wrapper.vm.$nextTick()
    expect(draft.skuItems[0]!.pricing.applied).toBe(false)
  })

  it('未展开详情也显示 SKU 缩略图，支持草稿换图、公共图占位与恢复默认图', async () => {
    const images = [
      { id: 'orig', thumbUrl: '/thumb/orig.webp', previewUrl: '/preview/orig.jpg', originalUrl: '/orig.jpg', url: '/orig.jpg' },
      { id: 'custom', thumbUrl: '/thumb/custom.webp', previewUrl: '/preview/custom.jpg', url: '/custom.jpg' },
    ] as ImageAsset[]
    const draft = reactive(createEmptyDraftDetail('yandex'))
    draft.draftId = 'draft-thumb'
    draft.skuItems = [
      { sku_id: 'red-s', sku: 'SELL-RED', selected: true, stock: '5', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
      { sku_id: 'blue-l', sku: 'SELL-BLUE', selected: true, stock: '3', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
    ]
    const skus: ProductSku[] = [
      { ...facts[0]!, image_asset_id: 'orig', active: true },
      { ...facts[1]!, image_asset_id: '', active: true },
    ]
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus, images, loading: false } })

    expect(wrapper.get('#draft-sku-red-s img').attributes('src')).toBe('/thumb/orig.webp')
    expect(wrapper.get('#draft-sku-blue-l').text()).toContain('未设置图片')

    await wrapper.get('#draft-sku-red-s').findAll('button').find(button => button.text() === '属性 / 详情')!.trigger('click')
    const picker = wrapper.getComponent(SkuImagePicker)
    picker.vm.$emit('update:modelValue', 'custom')
    await wrapper.vm.$nextTick()
    expect(wrapper.get('#draft-sku-red-s img').attributes('src')).toBe('/thumb/custom.webp')

    picker.vm.$emit('update:modelValue', '')
    await wrapper.vm.$nextTick()
    expect(wrapper.find('#draft-sku-red-s img').exists()).toBe(false)
    expect(wrapper.get('#draft-sku-red-s').text()).toContain('公共图')

    picker.vm.$emit('inherit')
    await wrapper.vm.$nextTick()
    expect(wrapper.get('#draft-sku-red-s img').attributes('src')).toBe('/thumb/orig.webp')
  })

  it('缩略图缺失或回退后仍加载失败显示图片不可用，素材更新后恢复', async () => {
    const images = [
      { id: 'img-a', thumbUrl: '/thumb/a.webp', fallbackThumbUrl: '/fallback/a.jpg', previewUrl: '/a.jpg', url: '/a.jpg' },
    ] as ImageAsset[]
    const draft = reactive(createEmptyDraftDetail('yandex'))
    draft.draftId = 'draft-thumb-fallback'
    draft.skuItems = [
      { sku_id: 'red-s', sku: 'SELL-RED', selected: true, stock: '5', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
      { sku_id: 'blue-l', sku: 'SELL-BLUE', selected: true, stock: '3', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
    ]
    const skus: ProductSku[] = [
      { ...facts[0]!, image_asset_id: 'missing', active: true },
      { ...facts[1]!, image_asset_id: 'img-a', active: true },
    ]
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus, images, loading: false } })

    expect(wrapper.get('#draft-sku-red-s').text()).toContain('图片不可用')

    const img = wrapper.get('#draft-sku-blue-l img')
    expect(img.attributes('src')).toBe('/thumb/a.webp')
    await img.trigger('error')
    expect(img.element.getAttribute('src')).toBe('/fallback/a.jpg')
    expect(wrapper.find('#draft-sku-blue-l img').exists()).toBe(true)

    await img.trigger('error')
    expect(wrapper.find('#draft-sku-blue-l img').exists()).toBe(false)
    expect(wrapper.get('#draft-sku-blue-l').text()).toContain('图片不可用')

    await wrapper.setProps({
      images: [{ id: 'img-a', thumbUrl: '/thumb/a-v2.webp', previewUrl: '/a-v2.jpg', url: '/a-v2.jpg' }] as ImageAsset[],
    })
    expect(wrapper.get('#draft-sku-blue-l img').attributes('src')).toBe('/thumb/a-v2.webp')
  })

  it('点击缩略图预览原图，内部按下外部松开不关闭，正常遮罩点击关闭', async () => {
    const images = [
      { id: 'orig', thumbUrl: '/thumb/orig.webp', previewUrl: '/preview/orig.jpg', originalUrl: '/orig.jpg', url: '/orig.jpg' },
    ] as ImageAsset[]
    const draft = reactive(createEmptyDraftDetail('yandex'))
    draft.draftId = 'draft-thumb-preview'
    draft.skuItems = [
      { sku_id: 'red-s', sku: 'SELL-RED', selected: true, stock: '5', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
    ]
    const wrapper = mount(DraftSkuPanel, {
      props: { draft, skus: [{ ...facts[0]!, image_asset_id: 'orig' }], images, loading: false },
      global: { stubs: { Teleport: true } },
    })

    await wrapper.get('button[aria-label="预览 红色 S 的图片"]').trigger('click')
    await flushPromises()
    const dialog = wrapper.get('dialog')
    expect((dialog.element as HTMLDialogElement).open).toBe(true)
    const previewImg = dialog.get('img')
    expect(previewImg.attributes('src')).toBe('/orig.jpg')

    const pointer = { button: 0, pointerId: 1, isPrimary: true }
    await previewImg.trigger('pointerdown', pointer)
    await dialog.trigger('pointerup', pointer)
    expect((dialog.element as HTMLDialogElement).open).toBe(true)

    await dialog.trigger('pointerdown', pointer)
    await dialog.trigger('pointerup', pointer)
    await flushPromises()
    expect(wrapper.findComponent({ name: 'WorkspaceDialog' }).props('open')).toBe(false)
    expect((wrapper.get('dialog').element as HTMLDialogElement).open).toBe(false)
  })

  it('支持按规格、编码、条码、组合子件及空格多词搜索，无匹配可清空，切换草稿重置', async () => {
    const draft = reactive(createEmptyDraftDetail('yandex'))
    draft.draftId = 'draft-search-a'
    const skus: ProductSku[] = [
      { ...facts[0]!, id: 'cn-digital', name: '国标 数显款 +150袋', options: { 插头: '国标', 款式: '数显' }, barcode: '690001', active: true },
      { ...facts[0]!, id: 'eu-digital', name: '欧规 数显款 +150袋', options: { 插头: '欧规', 款式: '数显' }, barcode: '690002', active: true },
      { ...facts[0]!, id: 'eu-touch', name: '欧规 触摸款 +50袋', options: { 插头: '欧规', 款式: '触摸' }, barcode: '690003', active: true },
      {
        ...facts[0]!,
        id: 'bundle-eu',
        name: '双机套装',
        options: {},
        bundle_components: [{ sku_id: 'eu-touch', quantity: 2 }],
        active: true,
      },
    ]
    draft.skuItems = [
      { sku_id: 'cn-digital', sku: 'SKU-CN01', selected: true, stock: '10', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
      { sku_id: 'eu-digital', sku: 'SKU-EU02', selected: false, stock: '10', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
      { sku_id: 'eu-touch', sku: 'SKU-EU03', selected: false, stock: '10', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
      { sku_id: 'bundle-eu', sku: 'SKU-BND4', selected: false, stock: '5', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
    ]
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus, loading: false } })
    const search = wrapper.get<HTMLInputElement>('input[aria-label="搜索 SKU"]')

    // 空格多词搜索（AND 匹配）
    await search.setValue('欧规 数显')
    expect(wrapper.text()).toContain('匹配 1 / 4')
    expect(wrapper.find('#draft-sku-eu-digital').exists()).toBe(true)
    expect(wrapper.find('#draft-sku-cn-digital').exists()).toBe(false)
    expect(wrapper.find('#draft-sku-eu-touch').exists()).toBe(false)

    // 卖家编码（忽略大小写）
    await search.setValue('sku-cn01')
    expect(wrapper.find('#draft-sku-cn-digital').exists()).toBe(true)
    expect(wrapper.find('#draft-sku-eu-digital').exists()).toBe(false)

    // 条码
    await search.setValue('690003')
    expect(wrapper.find('#draft-sku-eu-touch').exists()).toBe(true)
    expect(wrapper.find('#draft-sku-cn-digital').exists()).toBe(false)

    // 组合子件名可命中组合 SKU
    await search.setValue('触摸款')
    expect(wrapper.find('#draft-sku-eu-touch').exists()).toBe(true)
    expect(wrapper.find('#draft-sku-bundle-eu').exists()).toBe(true)
    expect(wrapper.find('#draft-sku-eu-digital').exists()).toBe(false)

    // 无匹配空状态与清空按钮
    await search.setValue('不存在的规格')
    expect(wrapper.find('table').exists()).toBe(false)
    expect(wrapper.text()).toContain('没有匹配的 SKU')
    await wrapper.findAll('button').find(button => button.text() === '清空搜索')!.trigger('click')
    expect(search.element.value).toBe('')
    expect(wrapper.findAll('tbody tr')).toHaveLength(4)

    // 输入框右侧清空按钮与 Esc
    await search.setValue('国标')
    await wrapper.get('button[aria-label="清空 SKU 搜索"]').trigger('click')
    expect(search.element.value).toBe('')
    await search.setValue('国标')
    await search.trigger('keydown.esc')
    expect(search.element.value).toBe('')

    // 切换草稿清空搜索词
    await search.setValue('欧规')
    draft.draftId = 'draft-search-b'
    await wrapper.vm.$nextTick()
    expect(search.element.value).toBe('')
  })

  it('搜索过滤时表头全选仅作用于当前匹配 SKU，保留未匹配项勾选状态', async () => {
    const draft = reactive(createEmptyDraftDetail('yandex'))
    draft.draftId = 'draft-search-select'
    const skus: ProductSku[] = [
      { ...facts[0]!, id: 'cn-1', name: '国标 款A', active: true },
      { ...facts[0]!, id: 'eu-1', name: '欧规 款B', active: true },
      { ...facts[0]!, id: 'eu-2', name: '欧规 款C', active: true },
    ]
    draft.skuItems = [
      { sku_id: 'cn-1', sku: 'SKU-CN1', selected: true, stock: '10', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
      { sku_id: 'eu-1', sku: 'SKU-EU1', selected: false, stock: '10', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
      { sku_id: 'eu-2', sku: 'SKU-EU2', selected: false, stock: '10', overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} },
    ]
    const wrapper = mount(DraftSkuPanel, { props: { draft, skus, loading: false } })
    await wrapper.get('input[aria-label="搜索 SKU"]').setValue('欧规')

    const headerCheckbox = wrapper.get<HTMLInputElement>('input[aria-label="全选当前匹配 SKU"]')
    expect(headerCheckbox.element.checked).toBe(false)
    expect(headerCheckbox.element.indeterminate).toBe(false)
    expect(wrapper.text()).toContain('已选择 1 / 3')

    await headerCheckbox.setValue(true)
    expect(draft.skuItems.map(row => row.selected)).toEqual([true, true, true])
    expect(wrapper.text()).toContain('已选择 3 / 3')

    await headerCheckbox.setValue(false)
    expect(draft.skuItems.map(row => row.selected)).toEqual([true, false, false])
    expect(wrapper.text()).toContain('已选择 1 / 3')
  })

  it('其他草稿创建的组合 SKU 自动补行时默认不勾选，并展示 AI 组合试算记录及过期状态', async () => {
    const getSpy = vi.spyOn(apiClient, 'get').mockResolvedValue({
      data: {
        has_simulation: true,
        simulation_id: 'sim-1',
        stale: true,
        stale_reasons: ['草稿已更新'],
        target_keys: ['yandex:global'],
        candidates: [
          {
            candidate_id: 'sp-6',
            name: '海绵 6 件装',
            total_units: 6,
            comparable_units: 6,
            comparable_unit_label: '件',
            available_stock: 80,
            cost_cny: 12,
            package_source: 'temp_estimate',
            package_basis: '6 块叠放',
            feasible: true,
            excluded_reason: '',
            quotes: [
              {
                target_key: 'yandex:global',
                feasible: true,
                excluded_reason: '',
                currency: 'CNY',
                total_price: 54,
                unit_price: 9,
                order_profit_cny: 19,
                unit_profit_cny: 3.17,
                margin_percent: 35.19,
                shipping_cost_cny: 23,
                shipping_route: 'standard',
                crosses_tier: false,
              },
            ],
          },
        ],
      },
    } as never)
    try {
      const draft = reactive(createEmptyDraftDetail('yandex'))
      draft.draftId = 'draft-bundle-isolation'
      const skus: ProductSku[] = [
        { ...facts[0]!, id: 'single-1', name: '单件', active: true },
        {
          ...facts[0]!,
          id: 'bundle-1',
          name: '组合2件装',
          active: true,
          bundle_components: [{ sku_id: 'single-1', quantity: 2 }],
        },
      ]
      const wrapper = mount(DraftSkuPanel, { props: { draft, skus, loading: false } })
      const byId = Object.fromEntries(draft.skuItems.map(row => [row.sku_id, row.selected]))
      expect(byId['single-1']).toBe(true)
      expect(byId['bundle-1']).toBe(false)

      await flushPromises()
      expect(wrapper.find('[data-testid="bundle-simulation-panel"]').exists()).toBe(true)
      expect(wrapper.get('[data-testid="bundle-simulation-stale-badge"]').text()).toContain('记录已过期')
      await wrapper.get('[data-testid="bundle-simulation-toggle"]').trigger('click')
      expect(wrapper.text()).toContain('海绵 6 件装')
      expect(wrapper.text()).toContain('临时估算')
      const panelSource = readFileSync(resolve(__dirname, '../DraftSkuPanel.vue'), 'utf-8')
      expect(panelSource).not.toContain('apiClient')
    } finally {
      getSpy.mockRestore()
    }
  })
})
