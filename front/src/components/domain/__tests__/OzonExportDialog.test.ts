import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import OzonExportDialog from '../OzonExportDialog.vue'
import { aiFillOzonExport, generateOzonExport, previewOzonExport, type OzonExportPreview } from '@/api/ozonExport'

vi.mock('@/api/ozonExport', () => ({ aiFillOzonExport: vi.fn(), generateOzonExport: vi.fn(), previewOzonExport: vi.fn() }))

const yandexRowPricing: OzonExportPreview['rows'][number]['pricing'] = {
  mode: 'yandex',
  status: 'yandex',
  source_price_cny: '37',
  cost_cny: '',
  cost_source: '',
  domestic_freight_cny: '',
  packaging_cost_cny: '',
  other_cost_cny: '',
  shipping_cny: '',
  ogl_group: '',
  electronic_fee_cny: '',
  return_loss_cny: '',
  commission_percent: '',
  commission_cny: '',
  commission_source: '',
  payment_fee_cny: '',
  other_fee_cny: '',
  total_cost_cny: '',
  profit_cny: '',
  margin_percent: '',
  is_loss: false,
  error: '',
}

const yandexPricingSummary: OzonExportPreview['pricing'] = {
  mode: 'yandex',
  target_margin_percent: '0',
  commission_mode: 'auto',
  commission_percent: '',
  commission_status: 'unused',
  commission_message: '',
  rub_cny_rate: '',
  ogl_tariff_version: '',
  default_payment_fee_percent: '0',
  default_other_fee_percent: '0',
  default_return_rate_percent: '0',
  matched_local_cost: 0,
  missing_local_cost: 0,
  loss_count: 0,
}

const preview: OzonExportPreview = {
  ok: true,
  template: { category: '圣诞装饰品', category_id: '43429543', currency: 'CNY', required_fields: ['货号', '价格'], extra_fields: {}, type_options: [], attributes: [] },
  rows: [{
    listing_id: 'one',
    seller_sku: 'SKU-01',
    version: 'v1',
    title_before: '原名称20×20',
    title_changed: true,
    fields: {
      title: '修正名称25×25',
      price: '37',
      weight_g: '180',
      width_mm: '260',
      height_mm: '20',
      length_mm: '260',
      brand: '诚实',
      model: '圣诞组合',
      barcode: '',
      main_image: 'https://images.example.com/one.jpg',
      variant: 'EE031',
      size_cm: '25',
    },
    field_sources: {},
    errors: [],
    warnings: ['未提供条码，将留空'],
    pricing: yandexRowPricing,
  }],
  summary: { total: 1, ready: 1, missing: 0, barcode_missing: 1, title_changed: 1 },
  pricing: yandexPricingSummary,
  preview_fingerprint: 'preview-v1',
}

const recalculatedPreview: OzonExportPreview = {
  ...preview,
  rows: [{
    ...preview.rows[0],
    fields: { ...preview.rows[0].fields, price: '28.5' },
    pricing: {
      ...yandexRowPricing,
      mode: 'recalculate',
      status: 'calculated',
      source_price_cny: '37',
      cost_cny: '12.00',
      cost_source: 'local',
      domestic_freight_cny: '2.00',
      packaging_cost_cny: '1.00',
      other_cost_cny: '0.00',
      shipping_cny: '7.35',
      ogl_group: 'Extra Small',
      electronic_fee_cny: '1.20',
      return_loss_cny: '0.00',
      commission_percent: '19.00',
      commission_cny: '5.42',
      commission_source: 'manual',
      payment_fee_cny: '0.00',
      other_fee_cny: '0.00',
      total_cost_cny: '23.55',
      profit_cny: '0.01',
      margin_percent: '0.04',
      is_loss: false,
      error: '',
    },
  }],
  pricing: {
    ...yandexPricingSummary,
    mode: 'recalculate',
    target_margin_percent: '0',
    commission_mode: 'manual',
    commission_percent: '19',
    commission_status: 'manual',
    commission_message: '使用手动填写的 Ozon 佣金率 19%',
    rub_cny_rate: '12.5',
    ogl_tariff_version: 'ozon-20260824',
    matched_local_cost: 1,
    missing_local_cost: 0,
    loss_count: 0,
  },
  preview_fingerprint: 'recalc-v1',
}

let wrapper: VueWrapper
beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(previewOzonExport).mockResolvedValue(structuredClone(preview))
  vi.mocked(aiFillOzonExport).mockResolvedValue({ ok: true, model_name: '测试模型', groups_processed: 1, total_filled: 0, rows: [], warnings: [] })
  vi.mocked(generateOzonExport).mockResolvedValue({ ok: true, filename: '导出.xlsx', file_base64: btoa('xlsx bytes') })
  vi.stubGlobal('FileReader', class {
    result = 'data:application/octet-stream;base64,dGVtcGxhdGU='
    onload: (() => void) | null = null
    readAsDataURL() { this.onload?.() }
  })
  wrapper = mount(OzonExportDialog, { props: { open: true, accountId: 'shop', listingIds: ['one'] }, attachTo: document.body, global: { stubs: { Teleport: true } } })
})
afterEach(() => { wrapper.unmount(); document.body.innerHTML = ''; vi.unstubAllGlobals(); vi.restoreAllMocks() })

async function upload() {
  const input = wrapper.get('input[type="file"]')
  Object.defineProperty(input.element, 'files', { configurable: true, value: [new File(['模板'], '圣诞装饰品.xlsx')] })
  await input.trigger('change')
  await flushPromises()
}

async function button(text: string) {
  const target = wrapper.findAll('button').find(b => b.text() === text)
  expect(target, text).toBeDefined()
  await target!.trigger('click')
  await flushPromises()
}

describe('Ozon 模板导出弹窗', () => {
  it('上传、检查、生成与下载贯通，并明确生成不代表已上架', async () => {
    await upload()
    expect(previewOzonExport).toHaveBeenCalledWith(expect.objectContaining({ account_id: 'shop', listing_ids: ['one'], template_base64: 'dGVtcGxhdGU=' }))
    expect(wrapper.text()).toContain('圣诞装饰品')
    await button('下一步：检查商品')
    expect(wrapper.get('[data-testid="ozon-export-row"]').text()).toContain('260×260×20')
    expect(wrapper.text()).not.toContain('试传')
    await button('查看修正')
    expect(wrapper.text()).toContain('原名称20×20')
    const titleDialog = wrapper.findAll('dialog').find(d => d.text().includes('查看标题修正'))!
    await titleDialog.get('header button').trigger('click')
    await flushPromises()
    await wrapper.get('[aria-label="查找导出预览"]').setValue('不匹配的规格')
    expect(wrapper.find('[data-testid="ozon-export-row"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('预览显示 0 条 · 导出范围 1 个 SKU')
    await button('生成 1 个 SKU 文件')
    expect(generateOzonExport).toHaveBeenCalledWith(expect.objectContaining({ listing_ids: ['one'], preview_fingerprint: 'preview-v1' }))
    expect(wrapper.text()).toContain('文件生成完成不代表商品已在 Ozon 上架')
    const create = vi.fn().mockReturnValue('blob:download')
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: create })
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() })
    const anchorClick = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    await button('下载 XLSX 文件')
    expect(create.mock.calls[0][0]).toBeInstanceOf(Blob)
    expect(anchorClick).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('已开始下载')
  })

  it('编辑只传当前导出覆盖值，重新检查后的版本用于生成', async () => {
    await upload()
    await button('下一步：检查商品')
    await button('编辑')
    expect(wrapper.text()).toContain('仅修改本次导出')
    await wrapper.get('input[aria-label="价格 CNY"]').setValue('39.50')
    vi.mocked(previewOzonExport).mockResolvedValue({ ...preview, preview_fingerprint: 'edited-v2' })
    await button('保存并检查')
    expect(previewOzonExport).toHaveBeenLastCalledWith(expect.objectContaining({ overrides: { one: expect.objectContaining({ price: '39.50' }) } }))
    await button('生成 1 个 SKU 文件')
    expect(generateOzonExport).toHaveBeenCalledWith(expect.objectContaining({ preview_fingerprint: 'edited-v2' }))
  })

  it('缺少必填资料时阻止生成，错误模板可重新选择', async () => {
    vi.mocked(previewOzonExport).mockRejectedValueOnce(new Error('请上传空白类目模板'))
    await upload()
    expect(wrapper.get('[role="alert"]').text()).toContain('空白类目模板')
    expect(wrapper.findAll('button').find(b => b.text() === '下一步：检查商品')!.attributes('disabled')).toBeDefined()
    vi.mocked(previewOzonExport).mockResolvedValue({ ...preview, rows: [{ ...preview.rows[0], errors: ['缺少价格'] }], summary: { ...preview.summary, ready: 0, missing: 1 } })
    await upload()
    await button('下一步：检查商品')
    expect(wrapper.get('[data-testid="ozon-export-row"]').text()).toContain('缺少价格')
    expect(wrapper.findAll('button').find(b => b.text() === '生成 1 个 SKU 文件')!.attributes('disabled')).toBeDefined()
    expect(generateOzonExport).not.toHaveBeenCalled()
  })

  it('新类目可按模板补充必填属性并选择商品类型', async () => {
    vi.mocked(previewOzonExport).mockResolvedValue({
      ...preview,
      template: { ...preview.template, category: '餐具', extra_fields: { AT: '材料', type: '类型' }, type_options: ['汤勺', '餐叉'] },
    })
    await upload()
    await button('下一步：检查商品')
    await button('编辑')
    await wrapper.get('input[aria-label="材料"]').setValue('钢')
    await wrapper.get('select[aria-label="类型"]').setValue('餐叉')
    await button('保存并检查')
    expect(previewOzonExport).toHaveBeenLastCalledWith(expect.objectContaining({
      overrides: { one: { template_fields: { AT: '钢', type: '餐叉' } } },
    }))
  })

  it('店铺切换后丢弃迟到的旧模板检查结果', async () => {
    let finish!: (result: OzonExportPreview) => void
    vi.mocked(previewOzonExport).mockReturnValue(new Promise(resolve => { finish = resolve }))
    await upload()
    await wrapper.setProps({ accountId: 'other-shop' })
    finish(preview)
    await flushPromises()
    expect(wrapper.findAll('button').find(b => b.text() === '下一步：检查商品')!.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).not.toContain('圣诞装饰品.xlsx')
  })

  it('支持切换按 Ozon 成本重算利润、快捷预设冲单及抽屉补填采购成本', async () => {
    await upload()
    await button('下一步：检查商品')

    vi.mocked(previewOzonExport).mockResolvedValue(structuredClone(recalculatedPreview))
    await wrapper.get('[data-testid="ozon-pricing-mode-recalculate"]').trigger('click')
    await flushPromises()

    expect(previewOzonExport).toHaveBeenLastCalledWith(expect.objectContaining({
      pricing: expect.objectContaining({ mode: 'recalculate', target_margin_percent: '0' }),
    }))
    const rowText = wrapper.get('[data-testid="ozon-export-row"]').text()
    expect(rowText).toContain('¥28.5')
    expect(rowText).toContain('原 Yandex ¥37')
    expect(rowText).toContain('OGL ¥7.35（Extra Small）')
    expect(rowText).toContain('+¥0.01')

    await wrapper.get('[data-testid="ozon-pricing-commission-input"]').setValue('19')
    await button('-5% 冲单')
    expect(previewOzonExport).toHaveBeenLastCalledWith(expect.objectContaining({
      pricing: expect.objectContaining({ mode: 'recalculate', target_margin_percent: '-5', commission_percent: '19' }),
    }))

    // 抽屉内只补填采购成本时，不误覆盖手动售价。
    await button('编辑')
    await wrapper.get('input[aria-label="采购成本 CNY"]').setValue('10.50')
    await button('保存并检查')
    expect(previewOzonExport).toHaveBeenLastCalledWith(expect.objectContaining({
      overrides: { one: { cost_cny: '10.50' } },
      pricing: expect.objectContaining({ mode: 'recalculate', target_margin_percent: '-5', commission_percent: '19' }),
    }))

    // 抽屉内手工覆写价格后，可通过「恢复自动重算价」清除手动价格覆盖。
    await button('编辑')
    await wrapper.get('input[aria-label="价格 CNY"]').setValue('22.00')
    await button('保存并检查')
    expect(previewOzonExport).toHaveBeenLastCalledWith(expect.objectContaining({
      overrides: { one: { cost_cny: '10.50', price: '22.00' } },
    }))
    await button('编辑')
    await button('恢复自动重算价')
    expect(previewOzonExport).toHaveBeenLastCalledWith(expect.objectContaining({
      overrides: { one: { cost_cny: '10.50' } },
    }))
    await button('取消')

    await button('生成 1 个 SKU 文件')
    expect(generateOzonExport).toHaveBeenCalledWith(expect.objectContaining({
      preview_fingerprint: 'recalc-v1',
      pricing: expect.objectContaining({ mode: 'recalculate', target_margin_percent: '-5', commission_percent: '19' }),
    }))
  })

  it('主流程以原地二级页呈现并支持返回在线商品；行内编辑抽屉保持非模态并遵守遮罩手势', async () => {
    const showModal = vi.spyOn(HTMLDialogElement.prototype, 'showModal')
    try {
      await flushPromises()
      expect(showModal).not.toHaveBeenCalled()
      expect(wrapper.find('[data-testid="ozon-export-workspace"]').exists()).toBe(true)
      expect(wrapper.find('dialog[open]').exists()).toBe(false)
      await wrapper.get('[data-testid="ozon-export-back"]').trigger('click')
      expect(wrapper.emitted('close')).toHaveLength(1)

      await upload()
      await button('下一步：检查商品')
      await button('编辑')
      expect(showModal).not.toHaveBeenCalled()
      const editDialog = wrapper.get('dialog[open]')
      const backdrop = wrapper.get('[data-testid="workspace-dialog-backdrop"]')
      const pointer = { isPrimary: true, button: 0, pointerId: 1 }
      expect(editDialog.attributes('data-variant')).toBe('drawer')
      expect(editDialog.attributes('aria-modal')).toBe('false')
      await editDialog.get('input').trigger('pointerdown', pointer)
      await backdrop.trigger('pointerup', pointer)
      expect(wrapper.find('dialog[open]').exists()).toBe(true)
      await backdrop.trigger('pointerdown', pointer)
      await backdrop.trigger('pointerup', pointer)
      await flushPromises()
      expect(wrapper.find('dialog[open]').exists()).toBe(false)
    } finally {
      showModal.mockRestore()
    }
  })

  it('支持一键 AI 补全剩余模板属性并在编辑抽屉中查看与修改选填特征', async () => {
    const richPreview: OzonExportPreview = {
      ...structuredClone(preview),
      template: {
        category: '水果和蔬菜切片机',
        category_id: '17035002',
        currency: 'CNY',
        required_fields: ['货号', '最高价格，CNY', '品牌', '类型'],
        extra_fields: {},
        type_options: [],
        attributes: [
          {
            column: 'AD',
            attr_id: '4191',
            name: '简介',
            value_type: 'multiline',
            required: false,
            is_collection: false,
            max_value_count: 0,
            options: [],
            options_total: 0,
            ai_fillable: false,
            description: '商品描述',
          },
          {
            column: 'AB',
            attr_id: '23333',
            name: '厨房工具的类型',
            value_type: 'String',
            required: false,
            is_collection: false,
            max_value_count: 1,
            options: ['切丝护手器', '刨丝碗', '去核器'],
            options_total: 3,
            ai_fillable: true,
            description: '从列表中选择',
          },
          {
            column: 'AM',
            attr_id: '6383',
            name: '材料',
            value_type: 'String',
            required: false,
            is_collection: true,
            max_value_count: 0,
            options: ['不锈钢', 'ABS塑料'],
            options_total: 2,
            ai_fillable: true,
            description: '材料',
          },
        ],
      },
      rows: [{
        ...structuredClone(preview.rows[0]),
        fields: {
          ...preview.rows[0].fields,
          AD: 'Многофункциональная овощерезка',
          AB: '',
          AM: '',
        },
        field_sources: { AD: 'rule' },
      }],
    }
    const filledPreview: OzonExportPreview = {
      ...structuredClone(richPreview),
      rows: [{
        ...structuredClone(richPreview.rows[0]),
        fields: {
          ...richPreview.rows[0].fields,
          AB: '刨丝碗',
          AM: '不锈钢;ABS塑料',
        },
        field_sources: { AD: 'rule', AB: 'override', AM: 'override' },
      }],
      preview_fingerprint: 'preview-ai-filled',
    }
    vi.mocked(previewOzonExport)
      .mockResolvedValueOnce(richPreview)
      .mockResolvedValueOnce(filledPreview)
      .mockResolvedValueOnce(filledPreview)
    vi.mocked(aiFillOzonExport).mockResolvedValueOnce({
      ok: true,
      model_name: 'deepseek-flash',
      groups_processed: 1,
      total_filled: 2,
      rows: [{ listing_id: 'one', seller_sku: 'SKU-01', template_fields: { AB: '刨丝碗', AM: '不锈钢;ABS塑料' }, filled_count: 2, skipped_invalid: [] }],
      warnings: [],
    })

    await upload()
    await button('下一步：检查商品')
    expect(wrapper.get('[data-testid="ozon-export-row"]').text()).toContain('属性 1/3')

    await wrapper.get('[data-testid="ozon-ai-fill-button"]').trigger('click')
    await flushPromises()
    expect(aiFillOzonExport).toHaveBeenCalledTimes(1)
    expect(previewOzonExport).toHaveBeenLastCalledWith(expect.objectContaining({
      overrides: { one: { template_fields: { AB: '刨丝碗', AM: '不锈钢;ABS塑料' } } },
    }))
    expect(wrapper.get('[data-testid="ozon-export-attributes-bar"]').text()).toContain('deepseek-flash')
    expect(wrapper.get('[data-testid="ozon-export-row"]').text()).toContain('属性 3/3')

    await button('编辑')
    await wrapper.get('select[aria-label="厨房工具的类型"]').setValue('去核器')
    await button('保存并检查')
    expect(previewOzonExport).toHaveBeenLastCalledWith(expect.objectContaining({
      overrides: { one: { template_fields: { AB: '去核器', AM: '不锈钢;ABS塑料' } } },
    }))
  })
})
