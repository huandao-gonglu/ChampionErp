import { ref, watch, nextTick } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createWorkflowPricingActions } from '@/stores/workflow/actions/pricing'
import type { PricingResult } from '@/types/workflow'
import { priceDraft, restoreDraftPricing, type DraftPricingBatch } from '@/api/workflow/publishing'
import { createDefaultPricingInput, createEmptyDraftDetail, createEmptyProduct } from '@/constants/initialState'

vi.mock('@/api/workflow/publishing', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/workflow/publishing')>()), priceDraft: vi.fn(), restoreDraftPricing: vi.fn(),
}))

function setup() {
  const draft = createEmptyDraftDetail()
  draft.draftId = 'draft-1'
  draft.productId = 'product-1'
  draft.updatedAt = 'version-1'
  draft.title = '未保存的标题'
  draft.skuItems = [{ sku_id: 'sku-1', sku: 'SELL-1', selected: true, stock: '5', overrides: { name: '未保存的名称' },
    pricing: {}, pricing_overrides: {}, attributes_by_target: {}, publications: {} }]
  const input = createDefaultPricingInput()
  input.domesticFreightCny = 20
  input.targets = [{ targetKey: 'ozon:global', platform: 'ozon', site: 'global', listingCurrency: 'CNY', sitesToSell: [],
    paymentFeePercent: 0, otherFeePercent: 0, pricingMode: 'margin', targetMarginPercent: 30,
    markupPercent: 30, shippingQuoteMode: 'auto', shippingCurrency: 'CNY', shippingAmount: 0, manualPrice: null }]
  const runtime = {
    product: ref(createEmptyProduct()), currentDraft: ref(draft), pricingInput: ref(input), pricingResult: ref(null),
    storeConfig: ref({}), loading: ref(false), currentStage: ref(0), addLog: vi.fn(), setError: vi.fn(), applyMutationIndexes: vi.fn(),
  }
  const actions = createWorkflowPricingActions(runtime as unknown as Parameters<typeof createWorkflowPricingActions>[0])
  const response: DraftPricingBatch = { previewId: 'preview-1', items: [], applied: false, errors: [], pricingBySku: { 'sku-1': { applied: false, targets: {} } },
    metrics: { batchId: 'batch', durationMs: 12, ozonDiscoveryMs: 0 } }
  return { runtime, actions, response }
}

describe('页面核价使用后端业务入口', () => {
  beforeEach(() => vi.clearAllMocks())

  it('保存并返回后恢复上一轮预览，按当前版本直接应用，不重新计算', async () => {
    const { runtime, actions, response } = setup()
    runtime.currentDraft.value.updatedAt = '保存后的版本'
    response.items = [{ skuId: 'sku-1', result: {
      results: [], previewId: 'preview-1', usdCnyRate: 7, mxnUsdRate: 18, rubCnyRate: 12,
      shippingCostUsd: 0, shippingCostCny: 0, totalCostCny: 0, netRevenueCny: 0,
      profitCny: 0, marginPercent: 0, rubUsdRate: 84, exchangeRateMode: 'live',
      exchangeRateSource: 'test', exchangeRateFetchedAt: '', exchangeRateCached: true,
    } }]
    vi.mocked(restoreDraftPricing).mockResolvedValueOnce(response)
    await actions.restorePricingPreview()
    expect(priceDraft).not.toHaveBeenCalled()
    expect(runtime.pricingResult.value).toMatchObject({ previewId: 'preview-1' })
    expect(runtime.currentDraft.value.skuItems[0]?.pricing.applied).toBe(false)
    vi.mocked(priceDraft).mockResolvedValueOnce({ ...response, applied: true, draft: runtime.currentDraft.value,
      pricingBySku: { 'sku-1': { applied: true, targets: {} } } })
    await actions.applyPrice()
    expect(priceDraft).toHaveBeenCalledTimes(1)
    expect(priceDraft).toHaveBeenLastCalledWith(expect.objectContaining({ updatedAt: '保存后的版本' }),
      expect.anything(), true, 'preview-1')
    expect(runtime.currentDraft.value.skuItems[0]?.pricing.applied).toBe(true)
  })

  it('过期或参数不匹配时不保留可应用凭据，也不自动重算', async () => {
    const { runtime, actions, response } = setup()
    vi.mocked(priceDraft).mockResolvedValueOnce(response)
    await actions.calculatePrice()
    vi.mocked(restoreDraftPricing).mockResolvedValueOnce(null)
    await actions.restorePricingPreview()
    await actions.applyPrice()
    expect(priceDraft).toHaveBeenCalledTimes(1)
    expect(runtime.setError).toHaveBeenLastCalledWith(expect.stringContaining('请先计算核价'))
  })

  it('恢复请求期间切换草稿，不回填旧报价', async () => {
    const { runtime, actions, response } = setup()
    vi.mocked(restoreDraftPricing).mockImplementationOnce(async () => {
      runtime.currentDraft.value.draftId = '另一草稿'
      return response
    })
    await actions.restorePricingPreview()
    expect(runtime.currentDraft.value.skuItems[0]?.pricing).toEqual({})
    expect(runtime.pricingResult.value).toBeNull()
    await actions.applyPrice()
    expect(priceDraft).not.toHaveBeenCalled()
  })

  it('没有在页面读取过 SKU 采购成本也能预览，预览不应用', async () => {
    const { runtime, actions, response } = setup()
    vi.mocked(priceDraft).mockResolvedValue(response)
    await actions.calculatePrice()
    expect(priceDraft).toHaveBeenCalledWith(expect.objectContaining({ draftId: 'draft-1' }),
      expect.objectContaining({ domesticFreightCny: 20 }), false)
    expect(runtime.currentDraft.value.updatedAt).toBe('version-1')
    expect(runtime.currentDraft.value.skuItems[0]?.pricing.applied).toBe(false)
    expect(runtime.loading.value).toBe(false)
  })

  it('应用只合并核价结果，保留其他尚未保存的页面编辑', async () => {
    const { runtime, actions, response } = setup()
    const saved = structuredClone(JSON.parse(JSON.stringify(runtime.currentDraft.value)))
    saved.title = '后端原有标题'
    saved.updatedAt = 'version-2'
    saved.pricing = { common: { domestic_freight_cny: 20 } }
    vi.mocked(priceDraft).mockResolvedValueOnce(response)
    await actions.calculatePrice()
    vi.mocked(priceDraft).mockResolvedValue({ ...response, applied: true, draft: saved,
      pricingBySku: { 'sku-1': { applied: true, targets: { 'ozon:global': { applied_price: { amount: '100', currency: 'CNY' } } } } } })
    await actions.applyPrice()
    expect(runtime.currentDraft.value.title).toBe('未保存的标题')
    expect(runtime.currentDraft.value.skuItems[0]?.overrides.name).toBe('未保存的名称')
    expect(runtime.currentDraft.value.updatedAt).toBe('version-2')
    expect(runtime.currentDraft.value.skuItems[0]?.pricing.applied).toBe(true)
  })

  it('计算过程中更改参数时丢弃旧预览，保留新的输入', async () => {
    const { runtime, actions, response } = setup()
    vi.mocked(priceDraft).mockImplementation(async () => {
      runtime.pricingInput.value.domesticFreightCny = 25
      return response
    })
    await actions.calculatePrice()
    expect(runtime.setError).toHaveBeenLastCalledWith(expect.stringContaining('已改变'))
    expect(runtime.currentDraft.value.skuItems[0]?.pricing).toEqual({})
    expect(runtime.pricingInput.value.domesticFreightCny).toBe(25)
  })

  it('核价摘要显示受影响数量，明细保留在 SKU 结果中', async () => {
    const { runtime, actions, response } = setup()
    vi.mocked(priceDraft).mockResolvedValue({ ...response, errors: [{ sku_id: 'sku-1', message: '缺少包装重量' }] })
    await actions.calculatePrice()
    expect(runtime.setError).toHaveBeenLastCalledWith('1 个 SKU 核价未完成：缺少包装重量。')
    expect(runtime.currentDraft.value.updatedAt).toBe('version-1')
  })

  it('重复的网络错误不拼接 SKU ID 或重复原因', async () => {
    const { runtime, actions, response } = setup()
    const errors = Array.from({ length: 9 }, (_, i) => ({ sku_id: `opaque-${i}`, message: 'yandex 官方佣金查询失败（YANDEX_NETWORK_TIMEOUT）：Yandex 接口请求超时' }))
    vi.mocked(priceDraft).mockResolvedValue({ ...response, errors: [...errors, ...errors] })
    await actions.calculatePrice()
    expect(runtime.setError).toHaveBeenLastCalledWith('9 个 SKU 核价未完成：Yandex 费用查询超时，请稍后重试。')
  })

  it('应用期间新增编辑保留，并使用服务端新版本继续核价', async () => {
    const { runtime, actions, response } = setup()
    const saved = JSON.parse(JSON.stringify(runtime.currentDraft.value))
    saved.updatedAt = 'version-2'
    vi.mocked(priceDraft).mockResolvedValueOnce(response)
    await actions.calculatePrice()
    vi.mocked(priceDraft).mockImplementationOnce(async () => {
      runtime.pricingInput.value.domesticFreightCny = 25
      return { ...response, applied: true, draft: saved }
    })
    await actions.applyPrice()
    expect(runtime.setError).toHaveBeenLastCalledWith(expect.stringContaining('新修改已保留'))
    expect(runtime.currentDraft.value.updatedAt).toBe('version-2')
    expect(runtime.pricingInput.value.domesticFreightCny).toBe(25)
    expect(runtime.currentDraft.value.skuItems[0]?.pricing.applied).toBe(false)
  })

  it('系统归一化费用覆盖触发表单 watcher 后，应用结果仍保持有效', async () => {
    const { runtime, actions, response } = setup()
    const stop = watch(() => JSON.stringify(runtime.currentDraft.value.skuItems.map(row => row.pricing_overrides)), () => {
      for (const row of runtime.currentDraft.value.skuItems) row.pricing.applied = false
    })
    const saved = JSON.parse(JSON.stringify(runtime.currentDraft.value))
    saved.skuItems[0].pricing_overrides = { targets: { 'ozon:global': { shipping_amount: 12 } } }
    vi.mocked(priceDraft).mockResolvedValueOnce(response)
    await actions.calculatePrice()
    vi.mocked(priceDraft).mockResolvedValue({ ...response, applied: true, draft: saved,
      pricingBySku: { 'sku-1': { applied: true, targets: {} } } })
    await actions.applyPrice()
    await nextTick()
    expect(runtime.currentDraft.value.skuItems[0]?.pricing.applied).toBe(true)
    stop()
  })
  it('未计算或参数改变后不提交应用请求，也不自动计算', async () => {
    const { runtime, actions, response } = setup()
    await actions.applyPrice()
    expect(priceDraft).not.toHaveBeenCalled()
    vi.mocked(priceDraft).mockResolvedValue(response)
    await actions.calculatePrice()
    runtime.pricingInput.value.domesticFreightCny = 30
    await actions.applyPrice()
    expect(priceDraft).toHaveBeenCalledTimes(1)
    expect(runtime.setError).toHaveBeenLastCalledWith(expect.stringContaining('请先计算核价'))
  })

  it('应用携带预览标识，重复点击不会再次计算或应用', async () => {
    const { actions, response, runtime } = setup()
    vi.mocked(priceDraft).mockResolvedValueOnce(response)
    await actions.calculatePrice()
    vi.mocked(priceDraft).mockResolvedValueOnce({ ...response, applied: true, draft: runtime.currentDraft.value })
    await actions.applyPrice()
    expect(priceDraft).toHaveBeenLastCalledWith(expect.anything(), expect.anything(), true, 'preview-1')
    await actions.applyPrice()
    expect(priceDraft).toHaveBeenCalledTimes(2)
  })

  it('预览回填发布币种不改写待应用的手动售价和汇率参数', async () => {
    const { runtime, actions, response } = setup()
    runtime.pricingInput.value.exchangeRateMode = 'manual'
    runtime.pricingInput.value.usdCnyRate = 7.123456789
    runtime.pricingInput.value.targets[0]!.manualPrice = { amount: '150', currency: '' }
    response.items = [{ skuId: 'sku-1', result: {
      results: [{ targetKey: 'ozon:global', listingCurrency: 'CNY', currencyFingerprint: 'ready' }],
      usdCnyRate: 7.123457, mxnUsdRate: 18, rubCnyRate: 12,
    } as PricingResult }]
    vi.mocked(priceDraft).mockResolvedValueOnce(response)
    await actions.calculatePrice()
    expect(runtime.pricingInput.value.targets[0]?.listingCurrency).toBe('CNY')
    expect(runtime.pricingInput.value.targets[0]?.manualPrice?.currency).toBe('')
    expect(runtime.pricingInput.value.usdCnyRate).toBe(7.123456789)
    vi.mocked(priceDraft).mockResolvedValueOnce({ ...response, applied: true, draft: runtime.currentDraft.value })
    const outcome = await actions.applyPrice()
    expect(outcome.applied).toBe(true)
    expect(outcome.savedDraft?.draftId).toBe('draft-1')
    expect(priceDraft).toHaveBeenLastCalledWith(expect.anything(), expect.anything(), true, 'preview-1')
  })

  it('核价请求期间切换草稿后报错不再污染新草稿错误状态', async () => {
    const { runtime, actions } = setup()
    vi.mocked(priceDraft).mockImplementationOnce(async () => {
      runtime.currentDraft.value.draftId = 'draft-2'
      throw new Error('部分 SKU 的采购成本或包装资料缺失。')
    })
    await actions.calculatePrice()
    expect(runtime.setError).toHaveBeenCalledTimes(1)
    expect(runtime.setError).toHaveBeenLastCalledWith('')
  })

})
