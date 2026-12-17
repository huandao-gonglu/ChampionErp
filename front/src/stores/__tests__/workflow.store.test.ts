import { useListSessionsStore } from '@/stores/listSessions'
import { useSkuOcrStore } from '@/stores/skuOcr'
import { setActivePinia, createPinia } from 'pinia'
import { mount, flushPromises } from '@vue/test-utils'
import DraftCategoryWorkspace from '@/views/workflow/DraftCategoryWorkspace.vue'
import DraftPublishPrecheckWorkspace from '@/views/workflow/DraftPublishPrecheckWorkspace.vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createEmptyDraftDetail, createEmptyDraftProductContext, createEmptyProduct } from '@/constants/initialState'
import { useWorkflowStore } from '@/stores/workflow'
import * as catalogApi from '@/api/workflow/catalog'
import type { AppStateResponse, DraftMutationResponse, ProductMutationResponse } from '@/api/workflow/normalizers'
import * as publishingApi from '@/api/workflow/publishing'
import * as settingsApi from '@/api/workflow/settings'
import * as stateApi from '@/api/workflow/state'
import * as translationApi from '@/api/workflow/translation'
import { applyPricingTemplate, pricingTemplateParameters } from '@/types/pricing'
import { withAiConversation } from '@/services/withAiConversation'
import type { AuthResult, DraftDetail, DraftIndexItem, Product, ProductIndexItem } from '@/types/workflow'
import { normalizeDeleteDraftsResult, normalizeDraftIndexItem } from '@/api/workflow/normalizers/responses'

vi.mock('@/api/workflow/state', () => ({
  fetchState: vi.fn(),
}))

vi.mock('@/api/workflow/catalog', () => ({
  saveProduct: vi.fn(),
  collectProduct: vi.fn(),
  saveCollectSettings: vi.fn(),
  uploadImages: vi.fn(),
  generateCopy: vi.fn(),
  imageEdit: vi.fn(),
  imageTranslate: vi.fn(),
  loadProduct: vi.fn(),
  generateImagePrompts: vi.fn(),
  fetchProductsIndex: vi.fn(),
  fetchDraftsIndex: vi.fn(),
  inspectCollectionVerification: vi.fn(),
  deleteProducts: vi.fn(),
  imagePoolAction: vi.fn(),
  generateCopyBatch: vi.fn(),
  resumeCollection: vi.fn(),
  collectBatch: vi.fn(),
  claimProducts: vi.fn(),
  loadDraft: vi.fn(),
  duplicateProduct: vi.fn(),
  duplicateProducts: vi.fn(),
  duplicateDraft: vi.fn(),
  duplicateDrafts: vi.fn(),
  saveDraft: vi.fn(),
  deleteDraft: vi.fn(),
}))

vi.mock('@/api/workflow/publishing', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/workflow/publishing')>()),
  priceDraft: vi.fn(),
  publishPrecheck: vi.fn(),
  enqueuePublish: vi.fn(),
  fetchCategoryAttrs: vi.fn(),
  matchCategories: vi.fn(),
  searchCategories: vi.fn(),
  runCategoryPrecheck: vi.fn(),
}))

vi.mock('@/api/workflow/translation', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/workflow/translation')>()),
  translateText: vi.fn(),
  translateTextSilent: vi.fn(async () => ({ translations: {}, source: 'cache', degraded: false })),
}))

vi.mock('@/api/workflow/settings', () => ({
  assignUpc: vi.fn(),
  testStoreAuth: vi.fn(),
  testAiModel: vi.fn(),
  saveStoreSettings: vi.fn(),
  saveStoreCurrency: vi.fn(),
  saveAiConfig: vi.fn(),
  openAuthLink: vi.fn(),
  fetchAiConfig: vi.fn(),
  fetchMercadoLibreAuthChecklist: vi.fn(),
  refreshMercadoLibreToken: vi.fn(),
  runMercadoLibreRealAuthTest: vi.fn(),
  buildMercadoLibreAuthLink: vi.fn(),
  exchangeMercadoLibreCode: vi.fn(),
  clearStoreAuth: vi.fn(),
  testApiConfig: vi.fn(),
}))

vi.mock('@/services/withAiConversation', () => ({
  withAiConversation: vi.fn(async (
    _title: string,
    operation: (id: string) => Promise<unknown>,
  ) => (
    operation('conversation-store-test')
  )),
}))

const workflowApi = {
  ...catalogApi,
  ...publishingApi,
  ...settingsApi,
  ...stateApi,
  ...translationApi,
}

function collectedProduct(): Product {
  const product = createEmptyProduct()
  product.productId = 'real-product-1'
  product.name = 'Collected product'
  product.source.title = 'Collected product'
  product.source.sourceUrl = 'https://detail.1688.com/offer/real.html'
  product.source.sourcePlatform = '1688'
  product.source.price = '30'
  product.source.currency = 'CNY'
  product.source.imagePool = [
    {
      id: 'img_1',
      url: 'https://example.com/1.jpg',
      path: '',
      previewUrl: 'https://example.com/1.jpg',
      origin: '1688',
      usage: 'main',
      platforms: ['mercadolibre'],
      isMain: true,
      selected: true,
      status: 'ready',
      width: 1200,
      height: 1200,
    },
  ]
  return product
}

function mutation(product: Product): ProductMutationResponse {
  return { ok: true, product, imagePool: product.source.imagePool, productsIndex: [] }
}

function ensurePricingSku(store: ReturnType<typeof useWorkflowStore>) {
  if (store.currentDraft.skuItems.length) return
  store.currentDraftProductContext.skuItems = [{ id: 'sku-test', source_sku_id: '', name: '测试规格', options: {}, cost_cny: String(store.pricingInput.purchaseCostCny), supplier_stock: '', image_asset_id: '', barcode: '', active: true, source_snapshot: {}, package_dimensions: {length_cm: String(store.pricingInput.lengthCm), width_cm: String(store.pricingInput.widthCm), height_cm: String(store.pricingInput.heightCm), weight_kg: String(store.pricingInput.weightKg)} }]
  store.currentDraft.skuItems = [{sku_id: 'sku-test', sku: 'TEST-SKU', stock: '5', selected: true, overrides: {}, attributes_by_target: {}, pricing: {}, publications: {}}]
}

function draftMutation(draft: DraftDetail, draftsIndex: DraftIndexItem[] = []): DraftMutationResponse {
  return {
    ok: true,
    draft,
    productContext: createEmptyDraftProductContext(),
    productsIndex: [],
    draftsIndex,
    raw: {},
  }
}

function multiMarketCategoryDraft() {
  const draft = createEmptyDraftDetail('yandex')
  draft.draftId = 'draft-multi-category'
  draft.site = 'global'
  draft.targetSites = [
    { platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'RUB', categoryId: 'yandex-old', attributes: { material: '棉' } },
    { platform: 'ozon', site: 'global', language: 'ru-RU', listingCurrency: 'RUB', categoryId: 'ozon-old', descriptionCategoryId: 'ozon-parent', attributes: { material: '冰丝' } },
  ]
  draft.categoryId = 'yandex-old'
  draft.attributes = { material: '棉' }
  return draft
}

describe('workflow store live API flow', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.spyOn(useSkuOcrStore(), 'enqueue').mockImplementation(() => {})
    Object.defineProperty(window, 'localStorage', {
      configurable: true,
      value: {
        getItem: vi.fn(() => null),
        setItem: vi.fn(),
        removeItem: vi.fn(),
        clear: vi.fn(),
      },
    })
    vi.clearAllMocks()
    vi.mocked(translationApi.translateTextSilent).mockResolvedValue({
      translations: {},
      source: 'cache',
      degraded: false,
    })
  })

  it('进入授权页合并并发读取，一分钟内重用配置，过期后重新读取', async () => {
    const store = useWorkflowStore()
    const fetch = vi.mocked(settingsApi.fetchAiConfig)
    fetch.mockResolvedValue({ raw: { ai_models: [], ai_use_cases: [] } })
    const now = vi.spyOn(Date, 'now').mockReturnValue(120000)
    try {
      await Promise.all([store.hydrateTab('auth'), store.hydrateTab('auth')])
      await store.hydrateTab('auth')
      expect(fetch).toHaveBeenCalledTimes(1)
      now.mockReturnValue(180001)
      await store.hydrateTab('auth')
      expect(fetch).toHaveBeenCalledTimes(2)
    } finally { now.mockRestore() }
  })

  it('三个目标市场完整展开，用统一按钮全部预检，失败可单独重试', async () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    store.currentDraft.targetSites.push({ platform: 'mercadolibre', site: 'CBT', language: 'en-US', listingCurrency: 'USD' })
    store.activePublishTargetKey = 'yandex:global'
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draft) => draftMutation(JSON.parse(JSON.stringify(draft))))
    vi.mocked(workflowApi.publishPrecheck).mockImplementation(async (draft, target) => ({
      draft: JSON.parse(JSON.stringify(draft)),
      precheck: { ok: target.platform === 'ozon', errors: target.platform === 'ozon' ? [] : ['缺少 Yandex 类目'], warnings: [], errorItems: target.platform === 'ozon' ? [] : [{ code: 'CATEGORY_MISSING', field: 'category_id', severity: 'error', message: '缺少 Yandex 类目', nextAction: '选择类目' }], warningItems: [], checkedAt: '2026-09-05' },
      ...(target.platform === 'ozon' ? {
        preview: {
          platform: target.platform, site: target.site, target: {}, status: 'ready',
          path: '/tmp/ozon-preview.json', payload: {}, warning: '',
          validationDigest: 'ozon-ready-digest', summary: {}, warnings: [],
        },
      } : {}),
      platformResults: {},
    }))
    const wrapper = mount(DraftPublishPrecheckWorkspace)
    const panels = wrapper.findAll('[data-testid="publish-target-editor"]')
    expect(panels).toHaveLength(3)
    expect(panels.map((panel) => panel.attributes('aria-label'))).toEqual(['yandex 发布预检', 'ozon 发布预检', 'mercadolibre 发布预检'])
    expect(panels.every((panel) => panel.text().includes('预检结果'))).toBe(true)
    expect(panels[0].find('[data-testid="draft-warranty-fields"]').exists()).toBe(false)
    expect(panels[0].find('[data-testid="yandex-warranty-fields"]').exists()).toBe(true)
    expect(panels[1].find('[data-testid="draft-warranty-fields"]').exists()).toBe(false)
    expect(panels[2].find('[data-testid="draft-warranty-fields"]').exists()).toBe(true)
    expect(store.currentDraft.saleTerms).toEqual([{ id: 'WARRANTY_TYPE', value_id: '6150835', value_name: 'Sin garantía' }])
    expect(panels.every((panel) => panel.findAll('button').length === 0)).toBe(true)
    expect(panels[0].element.parentElement?.classList.contains('xl:grid-cols-2')).toBe(true)

    await wrapper.get('[data-testid="publish-batch-actions"]').findAll('button').find((button) => button.text() === '发布预检')!.trigger('click')
    await flushPromises()
    expect(workflowApi.saveDraft).toHaveBeenCalledOnce()
    expect(workflowApi.publishPrecheck).toHaveBeenCalledTimes(2)
    expect(store.selectedPublishTarget.platform).toBe('yandex')
    expect(panels[1].text()).toContain('预检通过，等待确认发布。')
    expect(panels[0].text()).toContain('缺少 Yandex 类目')
    expect(panels[2].findAll('button')).toHaveLength(1)
    expect(store.publishBatch.ready.map((editor) => editor.key)).toEqual(['ozon:global'])

    await panels[0].findAll('button').find((button) => button.text() === '重试该市场预检')!.trigger('click')
    await flushPromises()
    expect(workflowApi.publishPrecheck).toHaveBeenCalledTimes(3)
    expect(workflowApi.publishPrecheck).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ platform: 'yandex' }))
    expect(panels[1].findAll('button')).toHaveLength(0)
    wrapper.unmount()
  })

  it('统一预检后一次确认批量入队，部分失败继续处理，重试不重复提交成功市场', async () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    const passed = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-09-06' }
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draft) => draftMutation(JSON.parse(JSON.stringify(draft))))
    vi.mocked(workflowApi.publishPrecheck).mockImplementation(async (draft, target) => ({
      draft: JSON.parse(JSON.stringify(draft)),
      precheck: passed,
      preview: {
        platform: target.platform, site: target.site, target: {}, status: 'ready',
        path: '/tmp/preview.json', payload: {}, warning: '',
        validationDigest: `${target.platform}-batch-digest`, summary: {}, warnings: [],
      },
      platformResults: {},
    }))
    vi.mocked(workflowApi.enqueuePublish).mockImplementation(async (_draft, target) => {
      if (target.platform === 'yandex') throw new Error('Yandex 暂不可用')
      return { jobId: 'job-batch-ozon', platforms: ['ozon'], status: 'queued', createdAt: '2026-09-06' }
    })
    vi.mocked(workflowApi.fetchDraftsIndex).mockResolvedValue([])
    await Promise.all([store.publishBatch.precheckAll(), store.publishBatch.precheckAll()])
    expect(workflowApi.saveDraft).toHaveBeenCalledOnce()
    expect(workflowApi.publishPrecheck).toHaveBeenCalledTimes(2)
    expect(store.publishBatch.ready).toHaveLength(2)
    expect(workflowApi.enqueuePublish).not.toHaveBeenCalled()
    const wrapper = mount(DraftPublishPrecheckWorkspace)
    expect(wrapper.get('[data-testid="publish-batch-actions"]').text()).toContain('本次确认将提交：yandex · global、ozon · global')
    vi.mocked(workflowApi.saveDraft).mockClear()

    await wrapper.get('[data-testid="publish-batch-actions"]').findAll('button').find((button) => button.text() === '确认发布已就绪市场（2）')!.trigger('click')
    await flushPromises()
    expect(workflowApi.enqueuePublish).toHaveBeenCalledTimes(2)
    expect(workflowApi.enqueuePublish).toHaveBeenNthCalledWith(1, expect.anything(), expect.objectContaining({ platform: 'yandex' }), 'yandex-batch-digest')
    expect(workflowApi.enqueuePublish).toHaveBeenNthCalledWith(2, expect.anything(), expect.objectContaining({ platform: 'ozon' }), 'ozon-batch-digest')
    expect(workflowApi.saveDraft).not.toHaveBeenCalled()
    expect(store.publishBatch.queuedCount).toBe(1)
    expect(store.targetEditors[0].state.publishFailure?.message).toBe('Yandex 暂不可用')
    expect(store.targetEditors[1].state.queuedPublishJobId).toBe('job-batch-ozon')
    await store.publishBatch.enqueueAll()
    expect(workflowApi.enqueuePublish).toHaveBeenCalledTimes(2)

    await store.publishBatch.retry(store.targetEditors[0])
    expect(workflowApi.publishPrecheck).toHaveBeenCalledTimes(3)
    expect(workflowApi.enqueuePublish).toHaveBeenCalledTimes(2)
    vi.mocked(workflowApi.enqueuePublish).mockResolvedValue({ jobId: 'job-batch-yandex', platforms: ['yandex'], status: 'queued', createdAt: '2026-09-06' })
    await store.publishBatch.enqueueAll()
    expect(workflowApi.enqueuePublish).toHaveBeenCalledTimes(3)
    expect(workflowApi.enqueuePublish).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ platform: 'yandex' }), 'yandex-batch-digest')
    expect(store.publishBatch.queuedCount).toBe(2)
    wrapper.unmount()
  })

  it('入队排除业务阻断、分市场阻断、缺失或错配指纹', async () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    const [yandex, ozon] = store.targetEditors
    const passed = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-09-06' }
    yandex.state.precheck = { ...passed, marketChecks: [{ siteId: 'MLA', logisticType: 'remote', ok: true, status: 'blocked', errors: [], warnings: [] }] }
    ozon.state.precheck = { ...passed }
    const digestPreview = { platform: 'ozon' as const, site: 'global', targetKey: 'yandex:global', status: 'ready', path: '', payload: {}, warning: '', validationDigest: 'ozon-ready', summary: null, warnings: [] }
    yandex.state.payloadPreview = { ...digestPreview, targetKey: 'yandex:global' }
    ozon.state.payloadPreview = { ...digestPreview, targetKey: 'yandex:global' }
    expect(store.publishBatch.ready).toHaveLength(0)
    await store.publishBatch.enqueueAll()
    expect(workflowApi.enqueuePublish).not.toHaveBeenCalled()
    yandex.state.precheck = null
    ozon.state.payloadPreview = null
    expect(store.publishBatch.ready).toHaveLength(0)
  })

  it('入队成功后列表刷新失败仍记录成功，避免再次提交', async () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    store.draftsIndex = [normalizeDraftIndexItem({ draft_id: store.currentDraft.draftId, status: 'ready_to_publish' })]
    const ozon = store.targetEditors[1]
    ozon.state.precheck = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-09-06' }
    ozon.state.payloadPreview = { platform: 'ozon', site: 'global', targetKey: 'ozon:global', status: 'ready', path: '', payload: {}, warning: '', validationDigest: 'accepted-digest', summary: null, warnings: [] }
    vi.mocked(workflowApi.enqueuePublish).mockResolvedValue({ jobId: 'job-accepted', platforms: ['ozon'], status: 'queued', createdAt: '2026-09-06' })
    vi.mocked(workflowApi.fetchDraftsIndex).mockRejectedValue(new Error('列表暂不可用'))
    await store.publishBatch.enqueueAll()
    await store.publishBatch.enqueueAll()
    expect(workflowApi.enqueuePublish).toHaveBeenCalledOnce()
    expect(ozon.state.queuedPublishJobId).toBe('job-accepted')
    expect(ozon.state.publishFailure).toBeNull()
    expect(store.draftsIndex[0].status).toBe('published')
  })

  it('各市场分别保存预检确认指纹，入队使用本市场指纹且不再保存草稿', async () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    store.activePublishTargetKey = 'yandex:global'
    const passed = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-09-05' }
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draft) => draftMutation(JSON.parse(JSON.stringify(draft))))
    vi.mocked(workflowApi.publishPrecheck).mockImplementation(async (draft, target) => ({
      draft: JSON.parse(JSON.stringify(draft)),
      precheck: passed,
      preview: {
        platform: target.platform, site: target.site, target: {}, status: 'ready',
        path: `/tmp/${target.platform}.json`, payload: { platform: target.platform }, warning: '',
        validationDigest: `${target.platform}-digest`, summary: {}, warnings: [],
      },
      platformResults: {},
    }))
    vi.mocked(workflowApi.enqueuePublish).mockResolvedValue({ jobId: 'job-ozon', status: 'queued', platforms: ['ozon'], createdAt: '2026-09-05' })
    vi.mocked(workflowApi.fetchDraftsIndex).mockResolvedValue([])
    const [yandex, ozon] = store.targetEditors
    await yandex.run(yandex.actions.runPrecheck)
    await ozon.run(ozon.actions.runPrecheck)
    expect(yandex.state.payloadPreview?.validationDigest).toBe('yandex-digest')
    expect(ozon.state.payloadPreview?.validationDigest).toBe('ozon-digest')
    vi.mocked(workflowApi.saveDraft).mockClear()

    await ozon.run(ozon.actions.enqueuePublish)
    expect(workflowApi.enqueuePublish).toHaveBeenCalledWith(expect.anything(), expect.objectContaining({ platform: 'ozon' }), 'ozon-digest')
    expect(workflowApi.saveDraft).not.toHaveBeenCalled()
    expect(store.selectedPublishTarget.platform).toBe('yandex')
  })

  it('平台字段变更只撤销该市场结果，共享资料变更撤销全部市场结果', () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    const [yandex, ozon] = store.targetEditors
    const passed = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-09-05' }
    yandex.state.precheck = { ...passed }
    ozon.state.precheck = { ...passed }
    ozon.draft.attributes.material = '涤纶'
    expect(ozon.state.precheck).toBeNull()
    expect(yandex.state.precheck?.ok).toBe(true)
    ozon.state.precheck = { ...passed }
    ozon.draft.allowGtinExemption = true
    expect(ozon.state.precheck?.ok).toBe(true)
    expect(yandex.state.precheck?.ok).toBe(true)
    ozon.draft.title = '修改共享标题'
    expect(ozon.state.precheck).toBeNull()
    expect(yandex.state.precheck).toBeNull()
  })

  it('Mercado 条码缺失原因编辑只撤销本市场结果与预览', () => {
    const store = useWorkflowStore()
    const draft = multiMarketCategoryDraft()
    draft.targetSites[1] = { ...draft.targetSites[1], platform: 'mercadolibre', site: 'CBT' }
    store.currentDraft = draft
    const [yandex, mercado] = store.targetEditors
    const passed = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-10-23' }
    yandex.state.precheck = { ...passed }
    mercado.state.precheck = { ...passed }
    const preview = { platform: 'yandex' as const, site: 'global', targetKey: yandex.key, status: 'preview_only', path: '', payload: {}, warning: '', validationDigest: 'keep-confirmation', summary: null, warnings: [] }
    yandex.state.payloadPreview = preview
    mercado.state.payloadPreview = { ...preview, platform: 'mercadolibre', targetKey: mercado.key }
    mercado.draft.attributes.EMPTY_GTIN_REASON = 'The product is handmade'
    expect(mercado.state.precheck).toBeNull()
    expect(mercado.state.payloadPreview).toBeNull()
    expect(yandex.state.precheck?.ok).toBe(true)
    expect(yandex.state.payloadPreview?.validationDigest).toBe('keep-confirmation')
  })

  it('修改 Mercado 保修只撤销 Mercado 的预检与发布预览', () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    store.currentDraft.targetSites.push({ platform: 'mercadolibre', site: 'CBT', language: 'en-US', listingCurrency: 'USD' })
    const [yandex, ozon, mercado] = store.targetEditors
    const passed = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-10-23' }
    for (const editor of store.targetEditors) {
      editor.state.precheck = { ...passed }
      editor.state.payloadPreview = { platform: editor.target.platform, site: editor.target.site, targetKey: editor.key, status: 'preview_only', path: '', payload: {}, warning: '', validationDigest: 'confirmed', summary: null, warnings: [] }
    }
    mercado.draft.saleTerms = [{ id: 'WARRANTY_TYPE', value_id: '6150835', value_name: 'Sin garantía' }]
    expect(mercado.state.precheck).toBeNull()
    expect(mercado.state.payloadPreview).toBeNull()
    for (const editor of [yandex, ozon]) {
      expect(editor.state.precheck?.ok).toBe(true)
      expect(editor.state.payloadPreview?.validationDigest).toBe('confirmed')
    }
  })

  it('修改 Yandex 保修只撤销 Yandex 的预检与发布预览', () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    store.currentDraft.targetSites.push({ platform: 'mercadolibre', site: 'CBT', language: 'en-US', listingCurrency: 'USD' })
    const [yandex, ozon, mercado] = store.targetEditors
    const passed = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-10-23' }
    for (const editor of store.targetEditors) {
      editor.state.precheck = { ...passed }
      editor.state.payloadPreview = { platform: editor.target.platform, site: editor.target.site, targetKey: editor.key, status: 'preview_only', path: '', payload: {}, warning: '', validationDigest: 'confirmed', summary: null, warnings: [] }
    }
    yandex.draft.guaranteePeriod = { timePeriod: 12, timeUnit: 'MONTH' }
    expect(yandex.state.precheck).toBeNull()
    expect(yandex.state.payloadPreview).toBeNull()
    for (const editor of [mercado, ozon]) {
      expect(editor.state.precheck?.ok).toBe(true)
      expect(editor.state.payloadPreview?.validationDigest).toBe('confirmed')
    }
  })

  it('各目标分别恢复已保存的预检结果', () => {
    const store = useWorkflowStore()
    const draft = multiMarketCategoryDraft()
    draft.targetSites[0].lastPrecheck = { ok: false, errors: ['Yandex 资料缺失'] }
    draft.targetSites[1].lastPrecheck = { ok: true, errors: [], warnings: [] }
    store.currentDraft = draft
    const [yandex, ozon] = store.targetEditors
    expect(yandex.state.precheck?.errors).toContain('Yandex 资料缺失')
    expect(ozon.state.precheck?.ok).toBe(true)
  })

  it('切换草稿后忽略迟到的预检响应并停止旧批次后续市场', async () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draft) => draftMutation(JSON.parse(JSON.stringify(draft))))
    let finish!: (result: Awaited<ReturnType<typeof workflowApi.publishPrecheck>>) => void
    vi.mocked(workflowApi.publishPrecheck).mockImplementation(() => new Promise((resolve) => { finish = resolve }))
    const oldDraft = JSON.parse(JSON.stringify(store.currentDraft))
    const pending = store.publishBatch.precheckAll()
    await vi.waitFor(() => expect(finish).toBeTypeOf('function'))
    const nextDraft = multiMarketCategoryDraft()
    nextDraft.draftId = 'draft-next-precheck'
    store.currentDraft = nextDraft
    finish({ draft: oldDraft, precheck: { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-09-05' }, platformResults: {} })
    await pending
    expect(workflowApi.publishPrecheck).toHaveBeenCalledOnce()
    expect(store.currentDraft.draftId).toBe('draft-next-precheck')
    expect(store.targetEditors[1].state.precheck).toBeNull()
  })

  it('打开类目标签并行自动加载各平台定义且不触发多余保存，单平台失败不影响另一平台', async () => {
    const store = useWorkflowStore()
    const draft = multiMarketCategoryDraft()
    draft.targetSites[0].categoryPath = '家居 / 清洁用具'
    draft.targetSites[1].attributes = {
      color: { values: [{ dictionaryValueId: '123', value: '白色' }, { value: '米色' }] },
      width: { value: '12', unit: 'cm' },
    }
    vi.mocked(workflowApi.fetchCategoryAttrs).mockImplementation(async (platform, categoryId) => {
      if (platform === 'ozon') throw new Error('平台接口超时')
      return {
        platform,
        categoryId,
        categoryPath: '家居 / 清洁用具',
        requiredAttributes: [{ id: 'material', name: 'Материал', nameZh: '材质', required: true, options: [] }],
        optionalAttributes: [],
        fetchedAt: '2026-09-05T00:00:00Z',
        raw: {},
      }
    })
    store.currentDraft = draft
    const wrapper = mount(DraftCategoryWorkspace, { attachTo: document.body })
    try {
      await flushPromises()
      const [yandex, ozon] = wrapper.findAll('[data-testid="category-target-editor"]')
      // 方案 A：多平台通过顶部状态标签页切换全宽工作区，默认激活首个平台，另一个以 v-show 保持挂载与并行加载。
      expect(yandex.isVisible()).toBe(true)
      expect(ozon.isVisible()).toBe(false)
      expect(yandex.get('[data-testid="selected-category-id"]').text()).toContain('yandex-old')
      expect(yandex.get('[data-testid="selected-category-path"]').text()).toContain('家居 / 清洁用具')
      expect(yandex.text()).toContain('材质')
      expect(yandex.find('[data-attribute-id="material"]').exists()).toBe(true)

      await wrapper.get('[data-testid="platform-tab-ozon:global"]').trigger('click')
      expect(wrapper.get('[data-testid="platform-tab-ozon:global"]').attributes('aria-selected')).toBe('true')
      expect(yandex.isVisible()).toBe(false)
      expect(ozon.isVisible()).toBe(true)
      expect(ozon.text()).toContain('平台接口超时')
      expect(ozon.text()).toContain('白色、米色')
      expect(ozon.text()).toContain('12 cm')
      expect(ozon.text()).not.toContain('棉')
      expect(workflowApi.fetchCategoryAttrs).toHaveBeenCalledTimes(2)
      expect(workflowApi.fetchCategoryAttrs).toHaveBeenCalledWith('yandex', 'yandex-old', 'global')
      expect(workflowApi.fetchCategoryAttrs).toHaveBeenCalledWith('ozon', 'ozon-old', 'global')
      expect(workflowApi.saveDraft).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('自动加载类目属性优先加载当前激活标签，且不启用全屏遮罩保留已填属性可读', async () => {
    const store = useWorkflowStore()
    const draft = multiMarketCategoryDraft()
    draft.targetSites[0].categoryPath = '家居 / 清洁用具'
    draft.targetSites[0].attributes = { material: '纯棉' }

    const callOrder: string[] = []
    let resolveYandex!: (val: Awaited<ReturnType<typeof workflowApi.fetchCategoryAttrs>>) => void
    let resolveOzon!: (val: Awaited<ReturnType<typeof workflowApi.fetchCategoryAttrs>>) => void
    vi.mocked(workflowApi.fetchCategoryAttrs).mockImplementation((platform) => {
      callOrder.push(platform)
      return new Promise((resolve) => {
        if (platform === 'yandex') resolveYandex = resolve
        else resolveOzon = resolve
      })
    })

    store.currentDraft = draft
    const wrapper = mount(DraftCategoryWorkspace, { attachTo: document.body })
    try {
      await flushPromises()
      // 仅优先发起当前激活 Tab（yandex）请求，未阻塞发 ozon。
      expect(callOrder).toEqual(['yandex'])
      const [yandexFieldset] = wrapper.findAll('[data-testid="category-target-editor"]')
      // 自动加载不设置 busy，不禁用 fieldset 也不显示全屏毛玻璃遮罩，已填属性只读预览立即可见。
      expect(yandexFieldset.attributes('disabled')).toBeUndefined()
      expect(yandexFieldset.text()).toContain('正在读取平台属性定义')
      expect(yandexFieldset.text()).toContain('纯棉')
      expect(yandexFieldset.text()).not.toContain('正在处理该平台的类目与属性')

      resolveYandex({
        platform: 'yandex',
        categoryId: 'yandex-old',
        categoryPath: '家居 / 清洁用具',
        requiredAttributes: [],
        optionalAttributes: [],
        fetchedAt: '2026-12-06T00:00:00Z',
        raw: {},
      })
      await flushPromises()
      // 激活 Tab 就绪后，后台自动预热另一平台。
      expect(callOrder).toEqual(['yandex', 'ozon'])
      resolveOzon({
        platform: 'ozon',
        categoryId: 'ozon-old',
        categoryPath: 'Одежда',
        descriptionCategoryId: 'ozon-parent',
        requiredAttributes: [],
        optionalAttributes: [],
        fetchedAt: '2026-12-06T00:00:00Z',
        raw: {},
      })
      await flushPromises()
    } finally {
      wrapper.unmount()
    }
  })

  it('无预检结果时短路跳过大草稿 JSON.stringify 监听，仅在有预检时轻量监听失效', () => {
    const store = useWorkflowStore()
    const draft = multiMarketCategoryDraft()
    draft.skuItems = [{
      sku_id: 's1',
      selected: true,
      sku: 'SKU-1',
      stock: '5',
      overrides: {},
      pricing: {
        applied: true,
        targets: {
          'yandex:global': {
            applied_price: { amount: '100', currency: 'RUB' },
            shipping_candidates: [{ giant: 'x'.repeat(2048) }],
            calculation_basis: { giant: 'y'.repeat(2048) },
          },
        },
      },
      publications: {},
      attributes_by_target: {},
    }]
    const stringifySpy = vi.spyOn(JSON, 'stringify')
    try {
      store.currentDraft = draft
      const [yandex] = store.targetEditors
      stringifySpy.mockClear()
      // precheck 与 payloadPreview 均为空时，编辑属性不触发 JSON.stringify。
      yandex!.draft.attributes.material = '亚麻'
      expect(stringifySpy).not.toHaveBeenCalled()

      // 设置 precheck 后仅序列化轻量投影（不含 shipping_candidates / calculation_basis）。
      yandex!.state.precheck = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-12-06' }
      const serialized = String(stringifySpy.mock.results.at(-1)?.value || '')
      expect(serialized).not.toContain('shipping_candidates')
      expect(serialized).not.toContain('calculation_basis')

      // 修改真实字段仍同步失效 precheck。
      yandex!.draft.attributes.material = '涤纶'
      expect(yandex!.state.precheck).toBeNull()
    } finally {
      stringifySpy.mockRestore()
    }
  })

  it('多平台类目区不切换当前平台即可独立搜索和编辑', async () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    const [yandex, ozon] = store.targetEditors
    vi.mocked(workflowApi.searchCategories).mockImplementation(async (platform) => ({ results: [
      { id: `${platform}-mask`, name: `${platform} 面罩`, path: `${platform} / 面罩`, raw: {} },
    ] }))
    yandex!.state.categoryQuery = 'маски'
    ozon!.state.categoryQuery = 'Маска-повязка'
    await yandex!.run(yandex!.actions.searchCategory)
    await ozon!.run(ozon!.actions.searchCategory)
    expect(workflowApi.searchCategories).toHaveBeenNthCalledWith(1, 'yandex', 'маски', 'global')
    expect(workflowApi.searchCategories).toHaveBeenNthCalledWith(2, 'ozon', 'Маска-повязка', 'global')
    expect(yandex!.state.categoryResults[0]?.id).toBe('yandex-mask')
    expect(ozon!.state.categoryResults[0]?.id).toBe('ozon-mask')
    ozon!.draft.attributes.material = '聚酯纤维'
    ozon!.actions.invalidateCategoryPrecheck()
    expect(yandex!.draft.attributes.material).toBe('棉')
    expect(store.currentDraft.targetSites[1]?.attributes?.material).toBe('聚酯纤维')
    expect(store.selectedPublishTarget.platform).toBe('yandex')
  })

  it('Ozon 类目确认保存到自身目标且保留 Yandex 编辑内容', async () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    store.currentDraft.skuItems = [{ sku_id: 'mask', selected: true, sku: 'mask', stock: '1', overrides: {}, pricing: {}, publications: {}, attributes_by_target: { 'yandex:global': { color: '黑' }, 'ozon:global': { old_color: '黑' } } }]
    const [yandex, ozon] = store.targetEditors
    yandex!.draft.attributes.material = '亚麻'
    yandex!.actions.invalidateCategoryPrecheck()
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draft) => draftMutation(JSON.parse(JSON.stringify(draft))))
    vi.mocked(workflowApi.fetchCategoryAttrs).mockResolvedValue({
      platform: 'ozon', categoryId: '970676618', categoryPath: 'Одежда / Маска',
      requiredAttributes: [], optionalAttributes: [], fetchedAt: '2026-09-05T00:00:00Z',
      raw: { description_category_id: '41777465' },
    })
    await ozon!.run(() => ozon!.actions.selectCategory({
      id: '970676618', name: 'Маска', path: 'Одежда / Маска', raw: { description_category_id: '41777465' },
    }))
    expect(ozon!.state.error).toBe('')
    expect(store.currentDraft.skuItems[0]?.attributes_by_target).toEqual({ 'yandex:global': { color: '黑' } })
    expect(workflowApi.fetchCategoryAttrs).toHaveBeenCalledWith('ozon', '970676618', 'global')
    expect(store.currentDraft.targetSites[0]).toMatchObject({ categoryId: 'yandex-old', attributes: { material: '亚麻' } })
    expect(store.currentDraft.targetSites[1]).toMatchObject({ categoryId: '970676618', descriptionCategoryId: '41777465', attributes: {} })
    expect(store.currentDraft.categoryId).toBe('yandex-old')
    expect(ozon!.state.category?.categoryId).toBe('970676618')
    expect(yandex!.state.category?.categoryId).toBe('yandex-old')
  })

  it('单个平台操作区的 AI 匹配只发起该平台的一次请求', async () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    const [yandex, ozon] = store.targetEditors
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draft) => draftMutation(JSON.parse(JSON.stringify(draft))))
    vi.mocked(workflowApi.matchCategories).mockResolvedValue([{
      ok: true, status: 'unresolved', selectedCategoryId: '', candidates: [], query: '面罩', failure: null,
      decision: { confidenceBand: 'low', modelConfidence: 0, decisionScore: 0, abstained: true, evidence: [], searchCount: 3 },
      trace: { taskRunId: 'category-ozon' },
    }])
    await ozon!.run(ozon!.actions.suggestCategoryByAi)
    expect(ozon!.state.error).toContain('没有找到')
    expect(workflowApi.matchCategories).toHaveBeenCalledTimes(1)
    expect(workflowApi.matchCategories).toHaveBeenCalledWith(expect.objectContaining({ draftId: 'draft-multi-category', platform: 'ozon' }), [expect.objectContaining({ platform: 'ozon', site: 'global' })], 'conversation-store-test')
    expect(yandex!.state.categoryQuery).toBe('')
    expect(store.selectedPublishTarget.platform).toBe('yandex')
  })

  it('切换草稿后旧平台的属性响应不会写入新草稿', async () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    const ozon = store.targetEditors[1]!
    let complete!: (result: Awaited<ReturnType<typeof workflowApi.fetchCategoryAttrs>>) => void
    vi.mocked(workflowApi.fetchCategoryAttrs).mockImplementation(() => new Promise((resolve) => { complete = resolve }))
    const pending = ozon.run(ozon.actions.loadCategoryAttributes)
    const next = createEmptyDraftDetail('yandex')
    next.draftId = 'new-draft'
    store.currentDraft = next
    complete({ platform: 'ozon', categoryId: 'ozon-old', categoryPath: '旧类目', requiredAttributes: [], optionalAttributes: [], raw: {}, fetchedAt: '2026-09-05' })
    await pending
    expect(store.currentDraft.draftId).toBe('new-draft')
    expect(store.currentDraft.categoryId).toBe('')
    expect(workflowApi.saveDraft).not.toHaveBeenCalled()
  })

  it('loads backend state without seeded sample data', async () => {
    const product = createEmptyProduct()
    vi.mocked(workflowApi.fetchState).mockResolvedValue({
      schemaVersion: 1,
      product,
      imagePool: [],
      appConfig: {},
      storeConfig: {},
      storeAuthSummary: {},
      outputDir: '',
      platformOptions: [],
    } satisfies AppStateResponse)

    const store = useWorkflowStore()
    await store.loadState()

    expect(store.product.productId).toBe('')
    expect(store.collectDiagnostics.status).toBe('idle')
    expect(workflowApi.fetchState).toHaveBeenCalledOnce()
  })

  it('通过 AI Work presentation 运行模型能力测试', async () => {
    const result: AuthResult = {
      ok: false,
      message: '接口连接正常，但对话能力未通过。',
      error: '',
      errorCode: '',
      nextAction: '检查模型实际输出。',
      raw: {
        channel: 'ai_model',
        model_id: 'model-a',
        unsupported_capabilities: ['chat'],
      },
    }
    vi.mocked(workflowApi.testAiModel).mockResolvedValue(result)

    const store = useWorkflowStore()
    await store.testAiSettings({
      id: 'model-a',
      name: '模型 A',
      model: 'provider-model-a',
      probe_only_capability: 'chat',
      probe_capabilities: true,
    })

    expect(withAiConversation).toHaveBeenCalledWith(
      '测试 AI 模型 · 模型 A',
      expect.any(Function),
    )
    expect(workflowApi.testAiModel).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'model-a' }),
      'conversation-store-test',
    )
    expect(store.lastAuthResult).toEqual(result)
    expect(workflowApi.saveAiConfig).not.toHaveBeenCalled()
  })

  it('能力测试成功只自动保存当前模型与真实回执，不提交其他本地编辑', async () => {
    const profile = { version: 2, tested: true, configuration_fingerprint: 'verified' }
    const result: AuthResult = { ok: true, message: '通过', error: '', errorCode: '', nextAction: '', raw: {
      channel: 'ai_model', model_id: 'canvas', supported_capabilities: ['image_edit'],
      capability_results: { image_edit: { ok: true, capability_profile: profile } },
    } }
    vi.mocked(workflowApi.testAiModel).mockResolvedValue(result)
    const other = { id: 'other', name: '服务器上的其他模型', capabilities: ['chat'] }
    vi.mocked(workflowApi.fetchAiConfig).mockResolvedValue({ raw: { ai_models: [other] } })
    vi.mocked(workflowApi.saveAiConfig).mockImplementation(async config => ({ raw: config }))
    const store = useWorkflowStore()
    store.aiConfig = { ai_models: [{ ...other, name: '不应提交的本地修改' }] }
    await store.testAiSettings({ id: 'canvas', name: '测试的模型', capabilities: [],
      test_trigger: 'capability_checkbox', probe_capabilities: true, probe_only_capability: 'image_edit' })
    expect(workflowApi.saveAiConfig).toHaveBeenCalledWith({ ai_models: [other, {
      id: 'canvas', name: '测试的模型', capabilities: ['image_edit'], capability_profiles: { image_edit: profile },
    }] })
    expect(store.lastAuthResult?.message).toContain('已自动保存')
    expect(store.aiConfig.ai_models).toEqual(expect.arrayContaining([expect.objectContaining({ id: 'canvas', capabilities: ['image_edit'] })]))
  })

  it('测试通过但保存失败不能显示已启用，也不能掩盖保存错误', async () => {
    vi.mocked(workflowApi.testAiModel).mockResolvedValue({ ok: true, message: '通过', error: '', errorCode: '', nextAction: '', raw: {
      supported_capabilities: ['chat'], capability_results: { chat: { ok: true, capability_profile: { tested: true } } },
    } })
    vi.mocked(workflowApi.fetchAiConfig).mockResolvedValue({ raw: { ai_models: [] } })
    vi.mocked(workflowApi.saveAiConfig).mockRejectedValue(new Error('保存失败'))
    const store = useWorkflowStore()
    await store.testAiSettings({ id: 'model', test_trigger: 'capability_checkbox', probe_capabilities: true, probe_only_capability: 'chat' })
    expect(store.lastAuthResult?.ok).toBe(false)
    expect(store.lastAuthResult?.error).toContain('能力测试通过，但自动保存失败')
  })

  it('整批只请求和保存一次，部分失败保留临时故障能力及主动关闭项', async () => {
    const keys = ['chat', 'json', 'tool_calling', 'web_search', 'image_edit']
    const profile = { tested: true, version: 2, configuration_fingerprint: 'verified' }
    const pass = { ok: true, status: 'supported', capability_profile: profile }
    const model = {
      id: 'text', model: 'sample', capabilities: ['web_search', 'image_edit'], disabled_capabilities: ['tool_calling'],
      capability_profiles: { web_search: profile, image_edit: profile },
    }
    vi.mocked(workflowApi.fetchAiConfig).mockResolvedValue({ raw: { ai_models: [model] } })
    vi.mocked(workflowApi.testAiModel).mockResolvedValue({
      ok: false, message: '部分未通过', error: '', errorCode: '', nextAction: '', raw: {
        channel: 'ai_model', model_id: 'text', model: 'sample', test_trigger: 'capability_batch',
        supported_capabilities: ['chat', 'json', 'tool_calling'], capability_results: {
          chat: pass, json: pass, tool_calling: pass,
          web_search: { status: 'inconclusive' }, image_edit: { status: 'unsupported' },
        },
      },
    })
    vi.mocked(workflowApi.saveAiConfig).mockImplementation(async config => ({ raw: config }))
    const store = useWorkflowStore()
    await store.testAiSettings({ ...model, probe_capabilities: keys, test_trigger: 'capability_batch' })
    expect(workflowApi.testAiModel).toHaveBeenCalledTimes(1)
    expect(workflowApi.saveAiConfig).toHaveBeenCalledTimes(1)
    expect(workflowApi.saveAiConfig).toHaveBeenCalledWith({ ai_models: [{
      ...model, capabilities: ['web_search', 'chat', 'json'],
      capability_profiles: { web_search: profile, chat: profile, json: profile, tool_calling: profile },
    }] })
    expect(store.lastAuthResult?.message).toContain('已通过 3 / 5')
  })

  it('检测将解除已有绑定时留给用户核对，模型已变化时拒绝覆盖', async () => {
    const model = { id: 'example', capabilities: ['chat', 'tool_calling'] }
    const config = { raw: {
      ai_models: [model], ai_use_cases: [{ id: 'global.chat', label: '全局 AI', required_capabilities: ['chat', 'tool_calling'] }],
      ai_use_case_bindings: { 'global.chat': { model_id: model.id } },
    } }
    const input = { ...model, test_trigger: 'capability_batch', probe_capabilities: ['chat', 'tool_calling'] }
    vi.mocked(workflowApi.fetchAiConfig).mockResolvedValue(config)
    vi.mocked(workflowApi.testAiModel).mockResolvedValue({
      ok: false, message: '', error: '', errorCode: '', nextAction: '', raw: {
        model_id: model.id, supported_capabilities: ['chat'], capability_results: {
          chat: { ok: true, status: 'supported', capability_profile: { tested: true } },
          tool_calling: { ok: false, status: 'unsupported' },
        },
      },
    })
    const store = useWorkflowStore()
    await store.testAiSettings(input)
    expect(store.lastAuthResult?.raw.review_required).toBe(true)
    expect(store.lastAuthResult?.message).toContain('全局 AI')
    vi.mocked(workflowApi.fetchAiConfig).mockResolvedValueOnce(config).mockResolvedValueOnce({ raw: { ai_models: [] } })
    await store.testAiSettings(input)
    expect(store.lastAuthResult?.error).toContain('其他位置修改')
    expect(workflowApi.saveAiConfig).not.toHaveBeenCalled()
  })

  it('仅查询模型目录时不创建对话', async () => {
    const result: AuthResult = {
      ok: true,
      message: '模型列表加载完成。',
      error: '',
      errorCode: '',
      nextAction: '',
      raw: { channel: 'ai_model', available_models: [] },
    }
    vi.mocked(workflowApi.testAiModel).mockResolvedValue(result)

    const store = useWorkflowStore()
    await store.testAiSettings({
      id: 'model-list-a',
      name: '模型列表 A',
      probe_capabilities: false,
      test_trigger: 'manual_model_list',
    })

    expect(withAiConversation).not.toHaveBeenCalled()
    expect(workflowApi.saveAiConfig).not.toHaveBeenCalled()
    expect(workflowApi.testAiModel).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'model-list-a' }),
    )
  })

  it('从商品 publish_preview 恢复父级与市场分层预检并失败关闭', async () => {
    const product = createEmptyProduct()
    product.productId = 'product-persisted-layered-precheck'
    product.drafts.mercadolibre.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'en-US',
      listingCurrency: 'USD',
      sitesToSell: [{ siteId: 'MLC', logisticType: 'remote' }],
    }]
    product.raw.publish_preview = {
      mercadolibre: {
        ok: true,
        errors: [],
        warnings: [],
        checked_at: '2026-08-31T00:00:00Z',
        parent: {
          ok: true,
          status: 'passed',
          errors: [],
          warnings: [],
        },
        markets: [{
          site_id: 'MLC',
          logistic_type: 'remote',
          ok: true,
          status: 'passed',
          errors: [{ code: 'MARKET_LIMIT', field: 'shipping', message: '智利物流限制不通过' }],
          warnings: [],
        }],
      },
    }
    vi.mocked(workflowApi.fetchState).mockResolvedValue({
      schemaVersion: 1,
      product,
      imagePool: [],
      appConfig: {},
      storeConfig: {},
      storeAuthSummary: {},
      outputDir: '',
      platformOptions: [],
    } satisfies AppStateResponse)

    const store = useWorkflowStore()
    await store.loadState()

    expect(store.precheck).toEqual(expect.objectContaining({
      ok: false,
      checkedAt: '2026-08-31T00:00:00Z',
      parent: expect.objectContaining({ status: 'passed', ok: true }),
      marketChecks: [expect.objectContaining({
        siteId: 'MLC',
        logisticType: 'remote',
        status: 'blocked',
        ok: false,
      })],
    }))
    expect(store.precheck?.errorItems).not.toEqual(expect.arrayContaining([
      expect.objectContaining({ code: 'LAYERED_PRECHECK_MARKETS_MISMATCH' }),
    ]))
    expect(store.workflowSteps.find((step) => step.key === 'precheck')?.status).not.toBe('done')
  })

  it('Mercado 旧式持久化 preview 缺少分层 scope 时不接受 stale ready 状态', async () => {
    const product = createEmptyProduct()
    product.productId = 'product-old-flat-precheck'
    product.drafts.mercadolibre.status = 'ready_to_publish'
    product.drafts.mercadolibre.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'en-US',
      listingCurrency: 'USD',
      sitesToSell: [{ siteId: 'MLA', logisticType: 'remote' }],
    }]
    product.raw.publish_preview = {
      mercadolibre: {
        ok: true,
        errors: [],
        warnings: [],
        checked_at: '2026-08-30T00:00:00Z',
      },
    }
    vi.mocked(workflowApi.fetchState).mockResolvedValue({
      schemaVersion: 1,
      product,
      imagePool: [],
      appConfig: {},
      storeConfig: {},
      storeAuthSummary: {},
      outputDir: '',
      platformOptions: [],
    } satisfies AppStateResponse)

    const store = useWorkflowStore()
    await store.loadState()

    expect(store.precheck?.ok).toBe(false)
    expect(store.precheck?.errorItems).toEqual([
      expect.objectContaining({ code: 'LAYERED_PRECHECK_REQUIRED' }),
    ])
    expect(store.workflowSteps.find((step) => step.key === 'precheck')?.status).not.toBe('done')
  })

  it('恢复持久化 Mercado preview 时按当前 target 的完整市场集合验收', async () => {
    const product = createEmptyProduct()
    product.productId = 'product-persisted-exact-markets'
    product.drafts.mercadolibre.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'en-US',
      listingCurrency: 'USD',
      sitesToSell: [
        { siteId: 'MLA', logisticType: 'remote' },
        { siteId: 'MLC', logisticType: 'remote' },
      ],
    }]
    product.raw.publish_preview = {
      mercadolibre: {
        ok: true,
        errors: [],
        warnings: [],
        checked_at: '2026-08-31T01:00:00Z',
        parent: { ok: true, status: 'passed', errors: [], warnings: [] },
        markets: [
          { site_id: 'MLC', logistic_type: 'remote', ok: true, status: 'passed', errors: [], warnings: [] },
          { site_id: 'MLA', logistic_type: 'remote', ok: true, status: 'passed', errors: [], warnings: [] },
        ],
      },
    }
    vi.mocked(workflowApi.fetchState).mockResolvedValue({
      schemaVersion: 1,
      product,
      imagePool: [],
      appConfig: {},
      storeConfig: {},
      storeAuthSummary: {},
      outputDir: '',
      platformOptions: [],
    } satisfies AppStateResponse)

    const store = useWorkflowStore()
    await store.loadState()

    expect(store.precheck).toEqual(expect.objectContaining({
      ok: true,
      checkedAt: '2026-08-31T01:00:00Z',
      errorItems: [],
    }))
    expect(store.workflowSteps.find((step) => step.key === 'precheck')?.status).toBe('done')
  })

  it('持久化 Mercado preview 缺少当前 target 的任一市场时失败关闭', async () => {
    const product = createEmptyProduct()
    product.productId = 'product-persisted-missing-market'
    product.drafts.mercadolibre.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'en-US',
      listingCurrency: 'USD',
      sitesToSell: [
        { siteId: 'MLA', logisticType: 'remote' },
        { siteId: 'MLC', logisticType: 'remote' },
      ],
    }]
    product.raw.publish_preview = {
      mercadolibre: {
        ok: true,
        errors: [],
        warnings: [],
        parent: { ok: true, status: 'passed', errors: [], warnings: [] },
        markets: [
          { site_id: 'MLA', logistic_type: 'remote', ok: true, status: 'passed', errors: [], warnings: [] },
        ],
      },
    }
    vi.mocked(workflowApi.fetchState).mockResolvedValue({
      schemaVersion: 1,
      product,
      imagePool: [],
      appConfig: {},
      storeConfig: {},
      storeAuthSummary: {},
      outputDir: '',
      platformOptions: [],
    } satisfies AppStateResponse)

    const store = useWorkflowStore()
    await store.loadState()

    expect(store.precheck?.ok).toBe(false)
    expect(store.precheck?.errorItems).toEqual([
      expect.objectContaining({ code: 'LAYERED_PRECHECK_MARKETS_MISMATCH' }),
    ])
    expect(store.workflowSteps.find((step) => step.key === 'precheck')?.status).not.toBe('done')
  })

  it('does not hydrate public credential fields into Pinia state', async () => {
    const product = createEmptyProduct()
    vi.mocked(workflowApi.fetchState).mockResolvedValue({
      schemaVersion: 1,
      product,
      imagePool: [],
      appConfig: {
        alibaba_cookie: 'cook...cret',
        '1688_api': {
          app_key: 'key...cret',
          app_secret: 'app...cret',
          access_token: 'toke...cret',
          masked_app_key: 'key...cret',
          masked_app_secret: 'app...cret',
          masked_access_token: 'toke...cret',
          status: '已配置',
        },
      },
      storeConfig: {},
      storeAuthSummary: {},
      outputDir: '',
      platformOptions: [],
    } satisfies AppStateResponse)

    const store = useWorkflowStore()
    await store.loadState()

    expect(store.appConfig.alibaba_cookie).toBe('')
    expect(store.appConfig).not.toHaveProperty('1688_api')
    expect(store.collectForm).not.toHaveProperty('alibabaCookie')
    expect(store.collectForm).not.toHaveProperty('alibabaAppSecret')
  })

  it('保存后不在状态中保留提交的 1688 明文凭据', async () => {
    vi.mocked(workflowApi.saveAiConfig).mockResolvedValue({
      raw: {
        '1688_api': {
          app_key: 'subm...-key',
          app_secret: 'subm...cret',
          access_token: 'subm...oken',
          masked_app_key: 'subm...-key',
          masked_app_secret: 'subm...cret',
          masked_access_token: 'subm...oken',
          status: '已配置',
        },
      },
    })
    const submitted = {
      '1688_api': {
        app_key: 'submitted-1688-app-key',
        app_secret: 'submitted-1688-app-secret',
        access_token: 'submitted-1688-access-token',
      },
    }

    const store = useWorkflowStore()
    await store.saveAiSettings(submitted)

    const serialized = JSON.stringify({
      appConfig: store.appConfig,
      aiConfig: store.aiConfig,
      collectForm: store.collectForm,
    })
    for (const secret of [
      'submitted-1688-app-key',
      'submitted-1688-app-secret',
      'submitted-1688-access-token',
    ]) {
      expect(serialized).not.toContain(secret)
    }
    expect(store.appConfig).not.toHaveProperty('1688_api')
  })

  it('keeps a newly saved API key configured when the provider model is still blank', async () => {
    vi.mocked(workflowApi.saveAiConfig).mockResolvedValue({
      raw: {
        ai_models: [{
          id: 'openai_text',
          connection_type: 'api',
          provider_id: 'openai',
          model: '',
          api_key_configured: true,
          api_key_masked: 'sk-t...-key',
        }],
      },
    })
    const submitted = {
      ai_models: [{
        id: 'openai_text',
        connection_type: 'api',
        provider_id: 'openai',
        model: '',
        api_key: 'sk-transient-api-key',
        api_key_configured: false,
      }],
    }

    const store = useWorkflowStore()
    await store.saveAiSettings(submitted)

    for (const config of [store.aiConfig, store.appConfig]) {
      const model = (config.ai_models as Array<Record<string, unknown>>)[0]
      expect(model.model).toBe('')
      expect(model.api_key_configured).toBe(true)
      expect(model.api_key).toBe('')
      expect(model.api_key_masked).toBe('sk-t...-key')
    }
    expect(JSON.stringify({ aiConfig: store.aiConfig, appConfig: store.appConfig })).not.toContain('sk-transient-api-key')
  })

  it('保存功能绑定时以服务端裁剪后的 ai_use_case_bindings 为准，并返回成功/失败结果', async () => {
    vi.mocked(workflowApi.saveAiConfig).mockResolvedValueOnce({
      raw: {
        ai_use_case_bindings: {
          'global.chat': { model_id: 'valid_model', timeout_override_seconds: '' },
        },
      },
    })
    const store = useWorkflowStore()
    const ok = await store.saveAiSettings({
      ai_use_case_bindings: {
        'global.chat': { model_id: 'valid_model', timeout_override_seconds: '' },
        'image.translate': { model_id: 'incompatible_model', timeout_override_seconds: '' },
      },
    })
    expect(ok).toBe(true)
    expect(store.aiConfig.ai_use_case_bindings).toEqual({
      'global.chat': { model_id: 'valid_model', timeout_override_seconds: '' },
    })

    vi.mocked(workflowApi.saveAiConfig).mockRejectedValueOnce(new Error('绑定保存被拒绝'))
    const failed = await store.saveAiSettings({ ai_use_case_bindings: {} })
    expect(failed).toBe(false)
    expect(store.error).toBe('绑定保存被拒绝')
  })

  it('keeps submitted store credentials out of global state', async () => {
    vi.mocked(workflowApi.saveStoreSettings).mockResolvedValue({
      storeConfig: {
        mercadolibre: {
          app_id: 'public-app-id',
          app_secret: 'secr...alue',
        },
      },
      storeAuthSummary: {
        mercadolibre: { configured: true },
      },
    })
    vi.mocked(workflowApi.fetchMercadoLibreAuthChecklist).mockResolvedValue({
      platform: 'mercadolibre',
      readyForAuthLink: true,
      tokenReady: false,
      missingCodes: [],
      fields: [],
      nextAction: '',
      copyText: '',
      raw: {},
    })

    const store = useWorkflowStore()
    await store.saveStoreConfig({
      mercadolibre: {
        app_id: 'public-app-id',
        app_secret: 'plain-secret-value',
      },
    })

    expect(JSON.stringify(store.storeConfig)).not.toContain('plain-secret-value')
    expect(store.storeAuthSummary).toEqual({
      mercadolibre: { configured: true },
    })
  })

  it('保存凭据不触发任何在线测试；可信状态只来自测试结果', async () => {
    vi.mocked(workflowApi.saveStoreSettings).mockResolvedValue({
      storeConfig: { yandex: { campaign_id: '111', api_token: 'tok...ken' } },
      storeAuthSummary: { yandex: { platform: 'yandex', status: '已保存，未测试' } },
    })
    vi.mocked(workflowApi.fetchMercadoLibreAuthChecklist).mockResolvedValue({
      platform: 'mercadolibre',
      readyForAuthLink: false,
      tokenReady: false,
      missingCodes: [],
      fields: [],
      nextAction: '',
      copyText: '',
      raw: {},
    })

    const store = useWorkflowStore()
    await store.saveStoreConfig({
      yandex: { api_token: 'secret-token-value', campaign_id: '111' },
    })

    // 删除“仅 Yandex 保存后自动复测”特殊分支：所有平台共用同一授权完成流程。
    expect(workflowApi.testStoreAuth).not.toHaveBeenCalled()
    expect(store.storeAuthSummary).toEqual({
      yandex: { platform: 'yandex', status: '已保存，未测试' },
    })
  })

  it('已保存配置的授权测试结果刷新 storeConfig 与币种状态', async () => {
    vi.mocked(workflowApi.testStoreAuth).mockResolvedValue({
      ok: true,
      message: '测试成功：授权可用。',
      error: '',
      errorCode: '',
      nextAction: '',
      raw: {
        ok: true,
        platform: 'ozon',
        publish_ready: true,
        currency_configuration: {
          listing_currency: 'CNY',
          currency_mode: 'locked',
          currency_status: 'ready',
        },
        storeConfig: {
          ozon: {
            client_id: 'client-1',
            listing_currency: 'CNY',
            currency_mode: 'locked',
            currency_status: 'ready',
          },
        },
        storeAuthSummary: { ozon: { platform: 'ozon', status: '测试成功' } },
      },
    })

    const store = useWorkflowStore()
    await store.testAuth('ozon')

    expect(workflowApi.testStoreAuth).toHaveBeenCalledWith('ozon', '', {})
    expect(store.storeAuthSummary).toEqual({ ozon: { platform: 'ozon', status: '测试成功' } })
    expect(store.storeConfig.ozon).toMatchObject({
      listing_currency: 'CNY',
      currency_status: 'ready',
    })
  })

  it('未保存 preview 测试不更新持久化展示', async () => {
    vi.mocked(workflowApi.testStoreAuth).mockResolvedValue({
      ok: true,
      message: '测试成功：授权可用。',
      error: '',
      errorCode: '',
      nextAction: '',
      raw: {
        ok: true,
        platform: 'yandex',
        preview: true,
        currency_configuration: { listing_currency: 'RUB', currency_status: 'ready' },
        storeConfig: { yandex: { listing_currency: 'RUB' } },
        storeAuthSummary: { yandex: { platform: 'yandex', status: '测试成功' } },
      },
    })

    const store = useWorkflowStore()
    await store.testAuth('yandex', '', { yandex: { api_token: 'unsaved', campaign_id: '111' } })

    expect(store.storeAuthSummary).toEqual({})
    expect(store.storeConfig).toEqual({})
  })

  it('大屏仅使用独立统计，不拉取商品全量索引', async () => {
    await useWorkflowStore().hydrateTab('dashboard')
    expect(workflowApi.fetchProductsIndex).not.toHaveBeenCalled()
  })

  it('将手动文案生成绑定到普通对话', async () => {
    const product = collectedProduct()
    vi.mocked(workflowApi.generateCopy).mockResolvedValue(mutation(product))
    const store = useWorkflowStore()
    store.product = product

    await store.generateCopy()

    expect(withAiConversation).toHaveBeenCalledWith(
      'AI 生成文案',
      expect.any(Function),
    )
    expect(workflowApi.generateCopy).toHaveBeenCalledWith(
      product,
      'mercadolibre',
      {},
      'conversation-store-test',
    )
  })

  it('本地化完成后仍保存所选草稿，并使用新文案对应的版本', async () => {
    const draft = { ...createEmptyDraftDetail('mercadolibre'), draftId: 'draft-original', productId: 'product-1', updatedAt: 'before-copy' }
    const localized = { ...draft, title: 'Kit de mosaico', description: '新文案', updatedAt: 'after-copy' }
    const product = { ...createEmptyProduct(), productId: 'product-1' }
    vi.mocked(workflowApi.generateCopy).mockResolvedValue({ ...mutation(product), ...draftMutation(localized) })
    vi.mocked(workflowApi.saveDraft).mockImplementation(async value => draftMutation(value))
    const store = useWorkflowStore()
    store.product = product
    store.currentDraft = draft

    await store.generateCopy(true)
    store.currentDraft.description += '，继续编辑'
    expect(await store.saveCurrentDraft()).toBe(true)
    expect(workflowApi.saveDraft).toHaveBeenCalledWith(expect.objectContaining({
      draftId: 'draft-original', title: 'Kit de mosaico', description: '新文案，继续编辑', updatedAt: 'after-copy',
    }))
  })

  it('将手动图生图绑定到普通对话', async () => {
    const product = collectedProduct()
    vi.mocked(workflowApi.imageEdit).mockResolvedValue(mutation(product))
    const store = useWorkflowStore()
    store.product = product

    await store.editImagesWithPrompt('去除背景', { sourceImageIds: ['img_1'] })

    expect(withAiConversation).toHaveBeenCalledWith(
      'AI 图生图',
      expect.any(Function),
    )
    expect(workflowApi.imageEdit).toHaveBeenCalledWith(
      product,
      'mercadolibre',
      '去除背景',
      { sourceImageIds: ['img_1'] },
      'conversation-store-test',
    )
  })

  it('uses the active non-Mercado Libre draft when calculating workflow progress', () => {
    const draft = createEmptyDraftDetail('yandex')
    draft.draftId = 'draft-yandex'
    draft.platform = 'yandex'
    draft.platforms = ['yandex']
    draft.pricing = { targets: { 'yandex:global': { applied_price: { amount: '7990', currency: 'RUB' } } } }
    draft.categoryId = 'yandex-category-1'
    draft.status = 'published'

    const store = useWorkflowStore()
    store.activeMarketplace = 'yandex'
    store.currentDraft = draft

    const statuses = Object.fromEntries(store.workflowSteps.map((step) => [step.key, step.status]))
    expect(statuses.pricing).toBe('done')
    expect(statuses.category).toBe('done')
    expect(statuses.precheck).toBe('done')
    expect(statuses.publish).toBe('done')
  })

  it('does not reuse completed Mercado Libre progress after switching to a pending Yandex draft', () => {
    const product = createEmptyProduct()
    product.productId = 'product-1'
    product.name = 'Cross-platform product'
    product.drafts.mercadolibre.draftId = 'draft-ml'
    product.drafts.mercadolibre.title = 'Mercado Libre copy'
    product.drafts.mercadolibre.description = 'Completed Mercado Libre description'
    product.drafts.mercadolibre.images = [{ assetId: 'ml-image', role: 'main', order: 0 }]
    product.drafts.mercadolibre.status = 'published'

    const yandexDraft = createEmptyDraftDetail('yandex')
    yandexDraft.draftId = 'draft-yandex'
    yandexDraft.site = 'global'
    yandexDraft.status = 'pending'
    product.drafts.yandex.draftId = yandexDraft.draftId

    const store = useWorkflowStore()
    store.product = product
    store.currentDraft = yandexDraft
    store.publishJob = {
      jobId: 'job-ml',
      status: 'completed',
      platforms: ['mercadolibre'],
      createdAt: '2026-07-29T00:00:00Z',
      draftId: 'draft-ml',
      targetKey: 'mercadolibre:cbt',
    }

    const mercadoLibreStatuses = Object.fromEntries(store.workflowSteps.map((step) => [step.key, step.status]))
    expect(mercadoLibreStatuses.copy).toBe('done')
    expect(mercadoLibreStatuses.images).toBe('done')
    expect(mercadoLibreStatuses.publish).toBe('done')

    store.setMarketplace('yandex')

    expect(store.publishJob).toBeNull()
    const yandexStatuses = Object.fromEntries(store.workflowSteps.map((step) => [step.key, step.status]))
    expect(yandexStatuses.copy).not.toBe('done')
    expect(yandexStatuses.images).not.toBe('done')
    expect(yandexStatuses.publish).not.toBe('done')

    store.publishJob = {
      jobId: 'stale-ml-job',
      status: 'completed',
      platforms: ['mercadolibre'],
      createdAt: '2026-07-29T00:00:00Z',
      draftId: 'draft-ml',
      targetKey: 'mercadolibre:cbt',
    }
    expect(store.workflowSteps.find((step) => step.key === 'publish')?.status).not.toBe('done')

    store.publishJob = {
      jobId: 'wrong-yandex-draft',
      status: 'completed',
      platforms: ['yandex'],
      createdAt: '2026-07-29T00:00:00Z',
      draftId: 'another-yandex-draft',
      targetKey: 'yandex:global',
    }
    expect(store.workflowSteps.find((step) => step.key === 'publish')?.status).not.toBe('done')

    store.publishJob = {
      jobId: 'wrong-yandex-target',
      status: 'completed',
      platforms: ['yandex'],
      createdAt: '2026-07-29T00:00:00Z',
      draftId: 'draft-yandex',
      targetKey: 'yandex:another-site',
    }
    expect(store.workflowSteps.find((step) => step.key === 'publish')?.status).not.toBe('done')
  })

  it('stores precheck result returned by backend', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-1'
    draft.productId = 'real-product-1'
    draft.sourceProductId = 'real-product-1'
    draft.site = 'CBT'
    draft.targetSites = [{ platform: 'mercadolibre', site: 'CBT', language: 'en-US', listingCurrency: 'USD' }]
    draft.status = 'ready_to_publish'
    vi.mocked(workflowApi.saveDraft).mockResolvedValue(draftMutation(draft))
    vi.mocked(workflowApi.publishPrecheck).mockResolvedValue({
      draft,
      precheck: { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-06-02T00:00:00Z' },
      platformResults: {},
      productContext: createEmptyDraftProductContext(),
    })

    const store = useWorkflowStore()
    store.currentDraft = draft
    store.storeConfig = { mercadolibre: { listing_model: 'user_products' } }
    await store.runPrecheck()

    expect(store.precheck?.ok).toBe(true)
    expect(store.currentDraft.status).toBe('ready_to_publish')
    expect(workflowApi.publishPrecheck).toHaveBeenCalledWith(
      expect.objectContaining({ draftId: 'draft-1', productId: 'real-product-1' }),
      expect.objectContaining({ platform: 'mercadolibre', site: 'CBT', categoryId: '', attributes: {} }),
    )
  })

  it('预检前保存并提交界面当前的保修与 GTIN 豁免数据', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-current-form-data'
    draft.productId = 'product-current-form-data'
    draft.sourceProductId = 'product-current-form-data'
    draft.site = 'CBT'
    draft.allowGtinExemption = true
    draft.saleTerms = [
      { id: 'WARRANTY_TYPE', value_id: '6150835', value_name: 'Sin garantía' },
    ]
    draft.targetSites = [{ platform: 'mercadolibre', site: 'CBT', language: 'en-US', listingCurrency: 'USD' }]
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (savedDraft) => draftMutation(savedDraft))
    vi.mocked(workflowApi.publishPrecheck).mockImplementation(async (savedDraft) => ({
      draft: savedDraft,
      precheck: { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-08-30T00:00:00Z' },
      platformResults: {},
      productContext: createEmptyDraftProductContext(),
    }))

    const store = useWorkflowStore()
    store.currentDraft = draft
    store.storeConfig = { mercadolibre: { listing_model: 'traditional_global_items' } }

    await store.runPrecheck()

    expect(workflowApi.saveDraft).toHaveBeenCalledWith(expect.objectContaining({
      allowGtinExemption: true,
      saleTerms: [
        { id: 'WARRANTY_TYPE', value_id: '6150835', value_name: 'Sin garantía' },
      ],
    }))
    expect(workflowApi.publishPrecheck).toHaveBeenCalledWith(
      expect.objectContaining({
          allowGtinExemption: true,
        saleTerms: [
          { id: 'WARRANTY_TYPE', value_id: '6150835', value_name: 'Sin garantía' },
        ],
      }),
      expect.objectContaining({ platform: 'mercadolibre', site: 'CBT' }),
    )
  })

  it('Payload 确认后直接入队，不再保存并改变已确认草稿', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-confirmed'
    draft.productId = 'product-confirmed'
    draft.sourceProductId = 'product-confirmed'
    draft.site = 'CBT'
    draft.status = 'ready_to_publish'
    draft.targetSites = [{ platform: 'mercadolibre', site: 'CBT', language: 'en-US', listingCurrency: 'USD' }]
    vi.mocked(workflowApi.enqueuePublish).mockResolvedValue({
      jobId: 'job-confirmed',
      status: 'queued',
      platforms: ['mercadolibre'],
      createdAt: '2026-08-30T00:00:00Z',
      draftId: draft.draftId,
      targetKey: 'mercadolibre:cbt',
    })
    vi.mocked(workflowApi.fetchDraftsIndex).mockResolvedValue([])

    const store = useWorkflowStore()
    store.currentDraft = draft
    store.storeConfig = { mercadolibre: { listing_model: 'traditional_global_items' } }
    store.precheck = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-08-30T00:00:00Z' }
    store.payloadPreview = {
      platform: 'mercadolibre',
      site: 'CBT',
      targetKey: 'mercadolibre:cbt',
      status: 'preview_only',
      path: '/tmp/confirmed-payload.json',
      payload: {},
      warning: '',
      validationDigest: 'confirmed-digest',
      summary: null,
      warnings: [],
    }

    await store.enqueuePublish()

    expect(workflowApi.saveDraft).not.toHaveBeenCalled()
    expect(workflowApi.enqueuePublish).toHaveBeenCalledWith(
      draft,
      expect.objectContaining({ platform: 'mercadolibre', site: 'CBT' }),
      'confirmed-digest',
    )
  })

  it('重新预检时立即废弃上一次 Payload 确认', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-recheck'
    draft.site = 'CBT'
    draft.targetSites = [{ platform: 'mercadolibre', site: 'CBT', language: 'en-US', listingCurrency: 'USD' }]
    vi.mocked(workflowApi.saveDraft).mockResolvedValue(draftMutation(draft))
    vi.mocked(workflowApi.publishPrecheck).mockRejectedValue(new Error('预检请求失败'))

    const store = useWorkflowStore()
    store.currentDraft = draft
    store.storeConfig = { mercadolibre: { listing_model: 'traditional_global_items' } }
    store.payloadPreview = {
      platform: 'mercadolibre',
      site: 'CBT',
      targetKey: 'mercadolibre:cbt',
      status: 'preview_only',
      path: '/tmp/old-payload.json',
      payload: {},
      warning: '',
      validationDigest: 'old-digest',
      summary: null,
      warnings: [],
    }

    await store.runPrecheck()

    expect(store.payloadPreview).toBeNull()
    expect(store.error).toBe('预检请求失败')
  })

  it('入队失败后撤销 Payload 确认，要求重新预检', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-stale-confirmation'
    draft.site = 'CBT'
    draft.targetSites = [{ platform: 'mercadolibre', site: 'CBT', language: 'en-US', listingCurrency: 'USD' }]
    vi.mocked(workflowApi.enqueuePublish).mockRejectedValue(new Error('商品或发布 payload 已变化，原发布确认已失效。'))

    const store = useWorkflowStore()
    store.currentDraft = draft
    store.storeConfig = { mercadolibre: { listing_model: 'traditional_global_items' } }
    store.payloadPreview = {
      platform: 'mercadolibre',
      site: 'CBT',
      targetKey: 'mercadolibre:cbt',
      status: 'preview_only',
      path: '/tmp/stale-payload.json',
      payload: {},
      warning: '',
      validationDigest: 'stale-digest',
      summary: null,
      warnings: [],
    }

    await store.enqueuePublish()

    expect(workflowApi.enqueuePublish).toHaveBeenCalledOnce()
    expect(store.payloadPreview).toBeNull()
    expect(store.error).toContain('原发布确认已失效')
  })

  it('保存 CBT 草稿后清除本地预检与 Payload 预览', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-marketplace-title-edited'
    draft.site = 'CBT'
    draft.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'en-US',
      listingCurrency: 'USD',
      sitesToSell: [{ siteId: 'MLM', logisticType: 'remote' }],
    }]
    vi.mocked(workflowApi.saveDraft).mockResolvedValue(draftMutation(draft))
    const store = useWorkflowStore()
    store.currentDraft = draft
    store.precheck = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-08-27T00:00:00Z' }
    store.precheckResults = { mercadolibre: { ok: true } }
    store.payloadPreview = {
      platform: 'mercadolibre',
      site: 'CBT',
      targetKey: 'mercadolibre:cbt',
      status: 'ready',
      path: '/tmp/old-payload.json',
      payload: {},
      warning: '',
      validationDigest: 'stale-digest',
      summary: null,
      warnings: [],
    }

    await store.saveCurrentDraft()

    expect(workflowApi.saveDraft).toHaveBeenCalledWith(expect.objectContaining({
      targetSites: [expect.objectContaining({
        sitesToSell: [{ siteId: 'MLM', logisticType: 'remote' }],
      })],
    }))
    expect(store.precheck).toBeNull()
    expect(store.precheckResults).toEqual({})
    expect(store.payloadPreview).toBeNull()
  })

  it('发布字段编辑会即时废弃 ready 状态、旧预检与 Payload 预览', () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-publish-field-edited'
    draft.site = 'CBT'
    draft.categoryId = 'CBT455865'
    draft.status = 'ready_to_publish'
    draft.publishStatus = 'ready'
    draft.lastPrecheck = { ok: true }
    draft.lastPrecheckTarget = { site: 'CBT' }
    draft.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'en-US',
      listingCurrency: 'USD',
      categoryId: 'CBT455865',
      status: 'ready_to_publish',
      publishStatus: 'ready',
      lastPrecheck: { ok: true },
      lastPrecheckTarget: { site: 'CBT' },
    }]
    const store = useWorkflowStore()
    store.currentDraft = draft
    store.activePublishTargetKey = 'mercadolibre:cbt'
    store.precheck = { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-08-29T00:00:00Z' }
    store.precheckResults = { mercadolibre: { ok: true } }
    store.payloadPreview = {
      platform: 'mercadolibre',
      site: 'CBT',
      targetKey: 'mercadolibre:cbt',
      status: 'ready',
      path: '/tmp/stale-payload.json',
      payload: {},
      warning: '',
      validationDigest: 'stale-digest',
      summary: null,
      warnings: [],
    }

    store.invalidatePublishValidation()

    expect(store.precheck).toBeNull()
    expect(store.precheckResults).toEqual({})
    expect(store.payloadPreview).toBeNull()
    expect(store.currentDraft).toEqual(expect.objectContaining({
      status: 'category_ready',
      publishStatus: '',
      lastPrecheck: {},
      lastPrecheckTarget: {},
    }))
    expect(store.currentDraft.targetSites[0]).toEqual(expect.objectContaining({
      status: 'category_ready',
      publishStatus: '',
      lastPrecheck: {},
      lastPrecheckTarget: {},
    }))
  })

  it('traditional_global_items 服从 binding pricing_model，并拒绝混合计价市场', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-cbt-traditional'
    draft.site = 'CBT'
    const bindings = [
      { seller_id: 'seller-mx', site_id: 'MLM', logistic_type: 'remote', pricing_model: 'price', user_product: false },
      { seller_id: 'seller-br', site_id: 'MLB', logistic_type: 'remote', business_model: 'cross_border', pricing_model: 'net_proceeds', user_product: false },
      { seller_id: 'seller-cl', site_id: 'MLC', logistic_type: 'remote', pricing_model: 'net_proceeds', user_product: false },
      { seller_id: 'seller-co', site_id: 'MCO', logistic_type: 'remote', pricing_model: 'price', user_product: false },
      { seller_id: 'seller-ar', site_id: 'MLA', logistic_type: 'remote', pricing_model: 'price', user_product: false },
      { seller_id: 'seller-uy', site_id: 'MLU', logistic_type: 'remote', pricing_model: 'net_proceeds', user_product: false },
      { seller_id: 'seller-pe', site_id: 'MPE', logistic_type: 'remote', pricing_model: 'price', user_product: false },
    ]
    const sitesToSell = bindings.map((binding, index) => ({
      siteId: binding.site_id,
      logisticType: binding.logistic_type,
      ...(binding.pricing_model === 'price'
        ? { price: `${20 + index}.00` }
        : { netProceeds: `${15 + index}.00` }),
    }))
    draft.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'en-US',
      listingCurrency: 'USD',
      sitesToSell,
    }]
    const store = useWorkflowStore()
    store.currentDraft = draft
    store.storeConfig = {
      mercadolibre: {
        account_site_id: 'CBT',
        listing_model: 'traditional_global_items',
        marketplace_bindings: bindings,
      },
    }
    store.pricingInput.targets = [{
      targetKey: 'mercadolibre:cbt',
      platform: 'mercadolibre',
      site: 'CBT',
      sitesToSell,
      listingCurrency: 'USD',
      paymentFeePercent: 0,
      otherFeePercent: 0,
      pricingMode: 'margin',
      targetMarginPercent: 30,
      markupPercent: 30,
      shippingQuoteMode: 'auto',
      shippingCurrency: 'USD',
      shippingAmount: 0,
      manualPrice: null,
    }]

    ensurePricingSku(store)
    await store.calculatePrice()
    expect(store.error).toBe('CBT 草稿至少需要选择一个当前授权的销售国家/物流后才能核价。')
    expect(workflowApi.priceDraft).not.toHaveBeenCalled()

    const singleNetProceedsMarket = [{
      siteId: 'MLC',
      logisticType: 'remote',
      netProceeds: '17.00',
    }]
    draft.targetSites[0]!.sitesToSell = singleNetProceedsMarket
    store.pricingInput.targets[0]!.sitesToSell = singleNetProceedsMarket
    store.error = ''
    vi.mocked(workflowApi.priceDraft).mockResolvedValue({
      items: [],
      applied: false,
      pricingBySku: {},
      errors: [],
      metrics: { batchId: 'batch', durationMs: 0, ozonDiscoveryMs: 0 },
    })
    await store.calculatePrice()
    expect(store.error).toBe('')
    expect(workflowApi.priceDraft).toHaveBeenCalledOnce()

    vi.mocked(workflowApi.saveDraft).mockImplementation(async (savedDraft) => draftMutation(savedDraft))
    vi.mocked(workflowApi.publishPrecheck).mockImplementation(async (savedDraft) => ({
      draft: savedDraft,
      precheck: { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-08-27T00:00:00Z' },
      platformResults: {},
      productContext: createEmptyDraftProductContext(),
    }))
    await store.runPrecheck()
    expect(workflowApi.publishPrecheck).toHaveBeenCalledOnce()
  })

  it('缺失 listing_model 时 store fail closed，不从 user_product_seller 推断', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-cbt-missing-listing-model'
    draft.site = 'CBT'
    draft.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'en-US',
      listingCurrency: 'USD',
      sitesToSell: [{ siteId: 'MLM', logisticType: 'remote' }],
    }]
    const store = useWorkflowStore()
    store.currentDraft = draft
    store.storeConfig = {
      mercadolibre: {
        account_site_id: 'CBT',
        user_product_seller: true,
        marketplace_bindings: [{ site_id: 'MLM', logistic_type: 'remote', user_product: true }],
      },
    }
    store.pricingInput.targets = [{
      targetKey: 'mercadolibre:cbt',
      platform: 'mercadolibre',
      site: 'CBT',
      sitesToSell: [{ siteId: 'MLM', logisticType: 'remote' }],
      listingCurrency: 'USD',
      paymentFeePercent: 0,
      otherFeePercent: 0,
      pricingMode: 'margin',
      targetMarginPercent: 30,
      markupPercent: 30,
      shippingQuoteMode: 'auto',
      shippingCurrency: 'USD',
      shippingAmount: 0,
      manualPrice: null,
    }]

    ensurePricingSku(store)
    await store.calculatePrice()
    expect(store.error).toContain('缺少 Mercado Libre listing_model')
    expect(workflowApi.priceDraft).not.toHaveBeenCalled()

    await store.runPrecheck()
    expect(store.error).toContain('缺少 Mercado Libre listing_model')
    expect(workflowApi.publishPrecheck).not.toHaveBeenCalled()
  })

  it('Fully Managed binding 按账号阻断核价与标准发布', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-cbt-fully-managed'
    draft.site = 'CBT'
    draft.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'en-US',
      listingCurrency: 'USD',
      sitesToSell: [{ siteId: 'MLM', logisticType: 'remote' }],
    }]
    const store = useWorkflowStore()
    store.currentDraft = draft
    store.storeConfig = {
      mercadolibre: {
        account_site_id: 'CBT',
        listing_model: 'traditional_global_items',
        marketplace_bindings: [
          { seller_id: 'seller-mx', site_id: 'MLM', logistic_type: 'remote', business_model: 'cross_border' },
          { seller_id: 'seller-co', site_id: 'MCO', logistic_type: 'remote', business_model: 'cross_border', user_product: null },
          { seller_id: 'seller-fm', site_id: 'MLB', logistic_type: 'fulfillment', business_model: 'CBT CN Fulfillment Managed', pricing_model: 'global_net_proceeds', user_product: true },
        ],
      },
    }
    const expectedError = '该账号需走 Fully Managed/global_net_proceeds 流程，当前尚未支持。'

    ensurePricingSku(store)
    await store.calculatePrice()
    expect(store.error).toBe(expectedError)
    expect(workflowApi.priceDraft).not.toHaveBeenCalled()

    await store.runPrecheck()
    await store.enqueuePublish()
    expect(store.error).toBe(expectedError)
    expect(workflowApi.publishPrecheck).not.toHaveBeenCalled()
    expect(workflowApi.enqueuePublish).not.toHaveBeenCalled()
  })

  it('uses category.match as the only automatic matching path and still requires manual selection', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-pr3'
    draft.productId = 'real-product-1'
    draft.sourceProductId = 'real-product-1'
    draft.site = 'MLM'
    draft.title = 'Ventilador portátil'
    draft.targetSites = [
      { platform: 'mercadolibre', site: 'MLM', language: 'es-MX', listingCurrency: 'MXN' },
    ]
    vi.mocked(workflowApi.saveDraft).mockResolvedValue(draftMutation(draft))
    vi.mocked(workflowApi.matchCategories).mockResolvedValue([{
      ok: true,
      status: 'completed',
      selectedCategoryId: 'MLM-FAN',
      candidates: [{
        id: 'MLM-FAN',
        name: 'Ventiladores',
        path: 'Hogar / Ventiladores',
        raw: { category_id: 'MLM-FAN' },
      }],
      query: 'ventilador',
      decision: {
        confidenceBand: 'high',
        modelConfidence: 0.95,
        decisionScore: 0.88,
        abstained: false,
        evidence: ['主体一致'],
        searchCount: 1,
      },
      failure: null,
      trace: { taskRunId: 'task-1' },
    }])

    const store = useWorkflowStore()
    store.currentDraft = draft
    await store.autoSuggestCategoriesForDraft()

    expect(workflowApi.matchCategories).toHaveBeenCalledOnce()
    expect(workflowApi.searchCategories).not.toHaveBeenCalled()
    expect(store.categoryResults[0]?.id).toBe('MLM-FAN')
    expect(store.currentDraft.categoryId).toBe('')
  })

  it('搜索候选类目与加载属性后按路径节点段去重静默补翻生词，跳过已有中文与大字典品牌选项', async () => {
    vi.mocked(workflowApi.searchCategories).mockResolvedValue({
      results: [
        { id: 'MLM-FAN', name: 'Ventiladores', path: 'Hogar / Ventiladores', raw: {} },
        { id: 'MLM-LAMP', name: 'Lámparas', path: 'Hogar / Lámparas', pathZh: '家居 / Lámparas', raw: {} },
        { id: 'MLM-KNOWN', name: 'Conocido', nameZh: '已知类目', path: 'Hogar / Conocido', pathZh: '家居 / 已知类目', raw: {} },
      ],
      translatedQuery: 'ventilador',
      searchLanguage: 'es',
    })
    vi.mocked(workflowApi.translateTextSilent)
      .mockResolvedValueOnce({
        translations: {
          'seg.0': '家居',
          'seg.1': '风扇',
          'seg.2': '灯具',
        },
        source: 'llm',
        degraded: false,
      })
      .mockResolvedValueOnce({
        translations: {
          'attribute.0.label': '材质',
          'attribute.0.description': '选择主要材质',
          'attribute.0.option.0': '塑料',
        },
        source: 'llm',
        degraded: false,
      })
    vi.mocked(workflowApi.fetchCategoryAttrs).mockResolvedValue({
      platform: 'mercadolibre',
      categoryId: 'MLM-FAN',
      categoryPath: 'Hogar / Ventiladores',
      requiredAttributes: [
        {
          id: 'MATERIAL',
          name: 'Material',
          description: 'Indica el material',
          required: true,
          options: ['Plástico', 'Metal'],
        },
        {
          id: 'SECONDARY_MATERIAL',
          name: 'Material',
          required: false,
          options: ['Plástico', 'Vidrio'],
        },
        {
          id: 'BRAND',
          name: 'Brand',
          nameZh: '品牌',
          required: true,
          options: ['Xiaomi'],
          skipValueLocalization: true,
        },
      ],
      optionalAttributes: [],
      fetchedAt: '2026-08-05T00:00:00Z',
      raw: {},
    })
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draft) => draftMutation(JSON.parse(JSON.stringify(draft))))

    const store = useWorkflowStore()
    store.currentDraft.draftId = 'draft-category'
    store.currentDraft.platform = 'mercadolibre'
    store.currentDraft.site = 'CBT'
    store.currentDraft.targetSites = [{ platform: 'mercadolibre', site: 'CBT', language: 'es', listingCurrency: 'USD' }]
    store.categoryQuery = 'ventilador'

    await store.searchCategory()
    await flushPromises()

    expect(withAiConversation).not.toHaveBeenCalled()
    // 共享上级段按段去重，部分 L2 命中的 MLM-LAMP 只补翻缺失的叶子段 Lámparas，完全已翻译的 MLM-KNOWN 跳过
    expect(workflowApi.translateTextSilent).toHaveBeenNthCalledWith(
      1,
      'zh-CN',
      {
        'seg.0': 'Hogar',
        'seg.1': 'Ventiladores',
        'seg.2': 'Lámparas',
      },
      expect.objectContaining({ domain: 'mercadolibre' }),
    )
    expect(store.categoryResultTranslations).toEqual({
      'MLM-FAN': '家居 / 风扇',
      'MLM-LAMP': '家居 / 灯具',
    })
    expect(store.logs.some((line) => line.includes('ventilador'))).toBe(true)

    store.currentDraft.categoryId = 'MLM-FAN'
    store.currentDraft.targetSites[0].categoryId = 'MLM-FAN'
    store.currentDraft.attributes = {
      MATERIAL: { values: [{ dictionaryValueId: '1', value: 'Plástico' }] },
      SECONDARY_MATERIAL: 'Plástico',
    }
    store.currentDraft.targetSites[0].attributes = { ...store.currentDraft.attributes }
    await store.loadCategoryAttributes({ auto: true })
    await flushPromises()

    // 首屏仅补翻属性名、说明与当前已填枚举值（未填选项 Metal/Vidrio 延后至展开下拉懒翻译），且重复原文去重只发一次。
    expect(workflowApi.translateTextSilent).toHaveBeenNthCalledWith(
      2,
      'zh-CN',
      {
        'attribute.0.label': 'Material',
        'attribute.0.description': 'Indica el material',
        'attribute.0.option.0': 'Plástico',
      },
      expect.objectContaining({ domain: 'mercadolibre' }),
    )
    expect(store.categoryAttributeTranslations.MATERIAL).toEqual({
      label: '材质',
      help: '选择主要材质',
      values: { 'Plástico': '塑料' },
    })
    expect(store.categoryAttributeTranslations.SECONDARY_MATERIAL).toEqual({
      label: '材质',
      help: '',
      values: { 'Plástico': '塑料' },
    })
  })

  it('多目标一键 AI 匹配类目与独立目标并行运行互不阻塞', async () => {
    const store = useWorkflowStore()
    store.currentDraft = multiMarketCategoryDraft()
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draft) => draftMutation(JSON.parse(JSON.stringify(draft))))
    vi.mocked(workflowApi.matchCategories).mockResolvedValue([
      {
        ok: true,
        status: 'completed',
        selectedCategoryId: 'y-1',
        candidates: [{ id: 'y-1', name: 'Маски', path: 'Дом / Маски', pathZh: '家居 / 面罩', raw: {} }],
        query: 'маски',
        decision: {
          confidenceBand: 'high',
          modelConfidence: 0.9,
          decisionScore: 0.9,
          abstained: false,
          evidence: ['一致'],
          searchCount: 1,
        },
        failure: null,
        trace: { taskRunId: 'task-batch-1' },
      },
      {
        ok: true,
        status: 'completed',
        selectedCategoryId: 'o-1',
        candidates: [{ id: 'o-1', name: 'Балаклава', path: 'Одежда / Балаклава', pathZh: '服装 / 面罩', raw: {} }],
        query: 'балаклава',
        decision: {
          confidenceBand: 'high',
          modelConfidence: 0.9,
          decisionScore: 0.9,
          abstained: false,
          evidence: ['一致'],
          searchCount: 1,
        },
        failure: null,
        trace: { taskRunId: 'task-batch-2' },
      },
    ])

    await store.autoMatchAllTargets()
    expect(workflowApi.matchCategories).toHaveBeenCalledOnce()
    const [yandex, ozon] = store.targetEditors
    expect(yandex!.state.categoryResults[0]?.id).toBe('y-1')
    expect(ozon!.state.categoryResults[0]?.id).toBe('o-1')

    // 验证两平台 editor.run 真正并行执行且不设置全局 store.loading
    let resolveYandex!: (val: { results: [] }) => void
    let resolveOzon!: (val: { results: [] }) => void
    vi.mocked(workflowApi.searchCategories)
      .mockImplementationOnce(() => new Promise((r) => { resolveYandex = r }))
      .mockImplementationOnce(() => new Promise((r) => { resolveOzon = r }))
    yandex!.state.categoryQuery = 'test1'
    ozon!.state.categoryQuery = 'test2'
    const p1 = yandex!.run(yandex!.actions.searchCategory)
    const p2 = ozon!.run(ozon!.actions.searchCategory)
    expect(yandex!.state.busy).toBe(true)
    expect(ozon!.state.busy).toBe(true)
    expect(store.loading).toBe(false)
    resolveYandex({ results: [] })
    resolveOzon({ results: [] })
    await Promise.all([p1, p2])
    expect(yandex!.state.busy).toBe(false)
    expect(ozon!.state.busy).toBe(false)
  })

  it('does not normalize root listing fields into missing or incomplete target sites', () => {
    const draft = createEmptyDraftDetail('yandex')
    draft.draftId = 'draft-no-root-target-fallback'
    draft.platform = 'yandex'
    draft.platforms = ['yandex']
    draft.site = 'global'
    draft.language = 'es-MX'
    draft.categoryId = '60996608'
    draft.descriptionCategoryId = '17028674'
    draft.categoryPath = 'Yandex / Бытовая техника'
    draft.attributes = { YANDEX_BRAND: 'Yandex brand' }
    draft.validationErrors = ['Yandex validation error']
    draft.publishStatus = 'ready'
    draft.status = 'ready_to_publish'

    const store = useWorkflowStore()
    store.currentDraft = draft
    expect(store.currentPublishTargets[0]).toEqual(expect.objectContaining({
      platform: 'yandex',
      site: 'global',
      language: '',
      categoryId: '',
      descriptionCategoryId: '',
      categoryPath: '',
      attributes: {},
      validationErrors: [],
      publishStatus: '',
      status: '',
    }))

    store.currentDraft.targetSites = [{
      platform: 'yandex',
      site: 'global',
      language: 'ru-RU',
      listingCurrency: 'RUB',
    }]
    expect(store.currentPublishTargets[0]).toEqual(expect.objectContaining({
      categoryId: '',
      descriptionCategoryId: '',
      categoryPath: '',
      attributes: {},
      validationErrors: [],
      publishStatus: '',
      status: '',
    }))
  })

  it('does not seed a newly selected market from root listing fields', async () => {
    const draft = createEmptyDraftDetail('yandex')
    draft.draftId = 'draft-add-ozon-isolation'
    draft.productId = 'product-add-ozon-isolation'
    draft.sourceProductId = 'product-add-ozon-isolation'
    draft.platform = 'yandex'
    draft.platforms = ['yandex']
    draft.site = 'global'
    draft.language = 'ru-RU'
    draft.categoryId = '60996608'
    draft.categoryPath = 'Yandex / Бытовая техника'
    draft.attributes = { YANDEX_BRAND: 'Yandex brand' }
    draft.validationErrors = ['Yandex validation error']
    draft.targetSites = [{
      platform: 'yandex',
      site: 'global',
      language: 'ru-RU',
      listingCurrency: 'RUB',
      categoryId: '60996608',
      categoryPath: 'Yandex / Бытовая техника',
      attributes: { YANDEX_BRAND: 'Yandex brand' },
      validationErrors: ['Yandex validation error'],
    }]
    const savedDrafts: DraftDetail[] = []
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draftToSave) => {
      const saved = JSON.parse(JSON.stringify(draftToSave)) as DraftDetail
      savedDrafts.push(saved)
      return draftMutation(JSON.parse(JSON.stringify(saved)) as DraftDetail)
    })

    const store = useWorkflowStore()
    // Ozon 配置排在第一位，使新增 Ozon 成为新的 primary target。
    store.platformOptions = [
      { key: 'ozon', label: 'Ozon', sites: [{ key: 'global', code: 'global', label: '俄罗斯', language: 'ru-RU' }] },
      { key: 'yandex', label: 'Yandex', sites: [{ key: 'global', code: 'global', label: '俄罗斯', language: 'ru-RU' }] },
    ]
    store.currentDraft = draft

    await store.updateDraftTargets(draft, [
      { platform: 'ozon', site: 'global', language: 'ru-RU', listingCurrency: 'RUB' },
      { platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'RUB' },
    ])

    const savedOzon = savedDrafts[0]?.targetSites.find((target) => target.platform === 'ozon')
    const savedYandex = savedDrafts[0]?.targetSites.find((target) => target.platform === 'yandex')
    expect(savedOzon).toEqual(expect.objectContaining({
      categoryId: '',
      descriptionCategoryId: '',
      categoryPath: '',
      attributes: {},
      validationErrors: [],
    }))
    expect(savedYandex).toEqual(expect.objectContaining({
      categoryId: '60996608',
      categoryPath: 'Yandex / Бытовая техника',
      attributes: { YANDEX_BRAND: 'Yandex brand' },
      validationErrors: ['Yandex validation error'],
    }))
  })

  it('saves the selected category to the active target before loading attributes', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-1'
    draft.productId = 'real-product-1'
    draft.sourceProductId = 'real-product-1'
    draft.site = 'MLM'
    draft.categoryId = 'MLM-NEW'
    draft.categoryPath = '家居 / 新类目'
    draft.attributes = { OLD_ATTRIBUTE: '旧值' }
    draft.validationErrors = ['旧类目校验错误']
    draft.status = 'ready_to_publish'
    draft.publishStatus = 'ready'
    draft.targetSites = [
      {
        platform: 'mercadolibre',
        site: 'MLM',
        language: 'es-MX',
        listingCurrency: 'MXN',
        categoryId: 'MLM-OLD',
        categoryPath: '旧类目',
        attributes: { OLD_ATTRIBUTE: '旧值' },
        categoryPrecheck: { ok: true },
      },
      {
        platform: 'mercadolibre',
        site: 'CBT',
        language: 'en-US',
        listingCurrency: 'USD',
        categoryId: 'CBT-UNCHANGED',
        categoryPath: 'Unchanged',
        attributes: { BRAND: 'Keep' },
      },
    ]
    const savedDrafts: DraftDetail[] = []
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draftToSave) => {
      const saved = JSON.parse(JSON.stringify(draftToSave)) as DraftDetail
      savedDrafts.push(saved)
      return draftMutation(JSON.parse(JSON.stringify(saved)) as DraftDetail)
    })
    vi.mocked(workflowApi.fetchCategoryAttrs).mockResolvedValue({
      platform: 'mercadolibre',
      categoryId: 'MLM-NEW',
      categoryPath: '家居 / 新类目',
      requiredAttributes: [{ id: 'BRAND', name: 'Brand', required: true, options: [] }],
      optionalAttributes: [],
      source: 'mercadolibre_live',
      fetchedAt: '2026-07-25T12:00:00Z',
      raw: {},
    })

    const store = useWorkflowStore()
    store.currentDraft = draft
    await store.selectCategory({
      id: 'MLM-NEW',
      name: '新类目',
      path: '家居 / 新类目',
      raw: {},
    })

    // 仅保存 1 次：加载属性后路径和元数据未变化，不再触发多余二次 saveDraft。
    expect(savedDrafts).toHaveLength(1)
    expect(savedDrafts[0]).toEqual(expect.objectContaining({
      categoryId: 'MLM-NEW',
      categoryPath: '家居 / 新类目',
      attributes: {},
      validationErrors: [],
      status: 'category_ready',
      publishStatus: '',
    }))
    expect(savedDrafts[0].targetSites[0]).toEqual(expect.objectContaining({
      site: 'MLM',
      categoryId: 'MLM-NEW',
      categoryPath: '家居 / 新类目',
      attributes: {},
      categoryPrecheck: {},
    }))
    expect(savedDrafts[0].targetSites[0]).not.toHaveProperty('categoryAttributeSchema')
    expect(savedDrafts[0].targetSites[1]).toEqual(expect.objectContaining({
      site: 'CBT',
      categoryId: 'CBT-UNCHANGED',
      categoryPath: 'Unchanged',
      attributes: { BRAND: 'Keep' },
    }))
    expect(vi.mocked(workflowApi.saveDraft).mock.invocationCallOrder[0])
      .toBeLessThan(vi.mocked(workflowApi.fetchCategoryAttrs).mock.invocationCallOrder[0])
    expect(workflowApi.fetchCategoryAttrs).toHaveBeenCalledWith('mercadolibre', 'MLM-NEW', 'MLM')
    expect(store.category?.requiredAttributes[0]?.id).toBe('BRAND')
    expect(store.loading).toBe(false)
    expect(store.categoryAttributeLoading).toBe(false)
    expect(store.categoryAttributeError).toBe('')
  })

  it('keeps a selected category saved when loading its attributes fails', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-1'
    draft.productId = 'real-product-1'
    draft.sourceProductId = 'real-product-1'
    draft.site = 'MLM'
    draft.targetSites = [{ platform: 'mercadolibre', site: 'MLM', language: 'es-MX', listingCurrency: 'MXN' }]
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draftToSave) => draftMutation(draftToSave))
    vi.mocked(workflowApi.fetchCategoryAttrs).mockRejectedValue(new Error('平台类目属性接口超时'))

    const store = useWorkflowStore()
    store.currentDraft = draft
    await store.selectCategory({
      id: 'MLM-NEW',
      name: '新类目',
      path: '家居 / 新类目',
      raw: {},
    })

    expect(workflowApi.saveDraft).toHaveBeenCalledOnce()
    expect(store.currentDraft.categoryId).toBe('MLM-NEW')
    expect(store.currentDraft.targetSites[0]?.categoryId).toBe('MLM-NEW')
    expect(store.error).toBe('平台类目属性接口超时')
    expect(store.categoryAttributeLoading).toBe(false)
    expect(store.categoryAttributeError).toBe('平台类目属性接口超时')
  })

  it('persists the Ozon description category id returned for a selected type', async () => {
    const draft = createEmptyDraftDetail('ozon')
    draft.draftId = 'draft-ozon'
    draft.productId = 'product-ozon'
    draft.sourceProductId = 'product-ozon'
    draft.site = 'global'
    draft.targetSites = [{ platform: 'ozon', site: 'global', language: 'ru-RU', listingCurrency: 'RUB' }]
    const savedDrafts: DraftDetail[] = []
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draftToSave) => {
      const saved = JSON.parse(JSON.stringify(draftToSave)) as DraftDetail
      savedDrafts.push(saved)
      return draftMutation(saved)
    })
    vi.mocked(workflowApi.fetchCategoryAttrs).mockResolvedValue({
      platform: 'ozon',
      categoryId: '91443',
      categoryPath: 'Бытовая техника / Климатическая техника / Вентилятор',
      requiredAttributes: [],
      optionalAttributes: [],
      source: 'ozon_live',
      fetchedAt: '2026-08-05T12:00:00Z',
      raw: {
        category_id: '91443',
        type_id: '91443',
        description_category_id: '17039635',
      },
    })

    const store = useWorkflowStore()
    store.currentDraft = draft
    await store.selectCategory({
      id: '91443',
      name: 'Вентилятор',
      path: 'Бытовая техника / Климатическая техника / Вентилятор',
      raw: {
        category_id: '91443',
        type_id: '91443',
        description_category_id: '17039635',
      },
    })

    expect(savedDrafts).toHaveLength(1)
    expect(savedDrafts[0]?.descriptionCategoryId).toBe('17039635')
    expect(savedDrafts[0]?.targetSites[0]?.descriptionCategoryId).toBe('17039635')
    expect(store.currentDraft.descriptionCategoryId).toBe('17039635')
  })

  it('clears the Ozon description category id when type id is edited manually', () => {
    const draft = createEmptyDraftDetail('ozon')
    draft.draftId = 'draft-ozon'
    draft.categoryId = '91443'
    draft.descriptionCategoryId = '17039635'
    draft.targetSites = [{
      platform: 'ozon',
      site: 'global',
      language: 'ru-RU',
      listingCurrency: 'RUB',
      categoryId: '91443',
      descriptionCategoryId: '17039635',
    }]

    const store = useWorkflowStore()
    store.currentDraft = draft
    store.currentDraft.categoryId = '99999'
    store.invalidateCategoryPrecheck()

    expect(store.currentDraft.descriptionCategoryId).toBe('')
    expect(store.currentDraft.targetSites[0]?.descriptionCategoryId).toBe('')
  })

  it('restores the category identity from the draft and refetches attribute definitions live when reopening a draft', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-1'
    draft.productId = 'real-product-1'
    draft.sourceProductId = 'real-product-1'
    draft.site = 'MLM'
    draft.categoryId = 'MLM-NEW'
    draft.categoryPath = '家居 / 新类目'
    draft.targetSites = [{
      platform: 'mercadolibre',
      site: 'MLM',
      language: 'es-MX',
      listingCurrency: 'MXN',
      categoryId: 'MLM-NEW',
      categoryPath: '家居 / 新类目',
      attributes: {},
    }]
    vi.mocked(workflowApi.loadDraft).mockResolvedValue(draftMutation(draft))
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (draftToSave) => draftMutation(JSON.parse(JSON.stringify(draftToSave)) as DraftDetail))
    vi.mocked(workflowApi.fetchCategoryAttrs).mockResolvedValue({
      platform: 'mercadolibre',
      categoryId: 'MLM-NEW',
      categoryPath: '家居 / 新类目',
      requiredAttributes: [{ id: 'BRAND', name: 'Brand', required: true, options: [] }],
      optionalAttributes: [],
      source: 'mercadolibre_live',
      fetchedAt: '2026-07-25T12:00:00Z',
      raw: {},
    })
    const item: DraftIndexItem = {
      draftId: 'draft-1',
      productId: 'real-product-1',
      sourceProductId: 'real-product-1',
      platform: 'mercadolibre',
      platforms: ['mercadolibre'],
      targetSites: draft.targetSites,
      site: 'MLM',
      language: 'es-MX',
      status: 'category_ready',
      title: '测试草稿',
      productTitle: '测试商品',
      mainImage: '',
      sourcePlatform: '1688',
      sourceUrl: '',
      categoryId: 'MLM-NEW',
      categoryPath: '家居 / 新类目',
      publishStatus: '',
      createdAt: '',
      updatedAt: '',
      productFilePath: '',
      raw: {},
    }

    const store = useWorkflowStore()
    await store.loadDraft(item)

    // 重开草稿只恢复类目身份，属性定义不再从持久化 schema 读取。
    expect(store.category?.categoryId).toBe('MLM-NEW')
    expect(store.category?.categoryPath).toBe('家居 / 新类目')
    expect(store.category?.requiredAttributes).toEqual([])
    expect(store.category?.fetchedAt).toBeUndefined()
    expect(workflowApi.fetchCategoryAttrs).not.toHaveBeenCalled()

    // 用户主动读取平台定义后，完整字段进入编辑态。
    await store.loadCategoryAttributes()

    expect(workflowApi.fetchCategoryAttrs).toHaveBeenCalledWith('mercadolibre', 'MLM-NEW', 'MLM')
    expect(store.category?.requiredAttributes).toEqual([
      expect.objectContaining({ id: 'BRAND', name: 'Brand', required: true }),
    ])
    expect(store.category?.fetchedAt).toBe('2026-07-25T12:00:00Z')
    // 保存 payload 不包含已废弃的 category_attribute_schema。
    const saveCalls = vi.mocked(workflowApi.saveDraft).mock.calls
    const savedDraft = saveCalls[saveCalls.length - 1]?.[0]
    expect(savedDraft?.targetSites[0]).not.toHaveProperty('categoryAttributeSchema')
  })

  it('surfaces Mercado Libre refresh token failures instead of logging them as complete', async () => {
    vi.mocked(workflowApi.refreshMercadoLibreToken).mockResolvedValue({
      ok: false,
      message: '失败',
      error: '请先填写 App ID、App Secret 和 Refresh Token。',
      errorCode: '',
      nextAction: '先用 code 换 token，或检查已保存的 refresh token。',
      raw: { ok: false, platform: 'mercadolibre' },
    })
    vi.mocked(workflowApi.fetchMercadoLibreAuthChecklist).mockResolvedValue({
      platform: 'mercadolibre',
      readyForAuthLink: true,
      tokenReady: false,
      missingCodes: [],
      fields: [],
      nextAction: '生成授权链接，用 code 换 token。',
      copyText: '',
      raw: {},
    })

    const store = useWorkflowStore()
    await store.refreshMercadoLibreAuthToken()

    expect(store.lastAuthResult?.ok).toBe(false)
    expect(store.error).toBe('请先填写 App ID、App Secret 和 Refresh Token。')
    expect(workflowApi.fetchMercadoLibreAuthChecklist).toHaveBeenCalledOnce()
  })

  it('批量推到草稿只使用传入的商品和市场，不受当前平台影响', async () => {
    vi.mocked(workflowApi.claimProducts).mockResolvedValue({ claimedCount: 2, draftCount: 4, failures: [] })
    const targets = [
      { platform: 'mercadolibre', site: 'MLM', language: 'es', listingCurrency: '' },
      { platform: 'mercadolibre', site: 'MLC', language: 'es', listingCurrency: '' },
      { platform: 'ozon', site: 'global', language: 'ru-RU', listingCurrency: '' },
    ]
    const store = useWorkflowStore()
    const selection = useListSessionsStore().get('workflow:products', () => ({ ids: [] as string[] }))
    selection.ids = ['其他商品']
    store.setMarketplace('yandex')

    expect(await store.claimProductsToDrafts(['product-1', 'product-2'], targets)).toBe(true)
    expect(workflowApi.claimProducts).toHaveBeenCalledWith(['product-1', 'product-2'], targets)
    expect(vi.mocked(useSkuOcrStore().enqueue).mock.calls).toEqual([['product-1'], ['product-2']])
    expect(store.loading).toBe(false)
    expect(workflowApi.fetchDraftsIndex).not.toHaveBeenCalled()
  })

  it('单行推送只创建该行商品的草稿，空选择不回退到当前商品或整库', async () => {
    vi.mocked(workflowApi.claimProducts).mockResolvedValue({ claimedCount: 1, draftCount: 1, failures: [] })
    const targets = [{ platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: '' }]
    const store = useWorkflowStore()
    store.product = collectedProduct()
    const selection = useListSessionsStore().get('workflow:products', () => ({ ids: [] as string[] }))
    selection.ids = ['其他商品']

    expect(await store.claimProductsToDrafts([], targets)).toBe(false)
    expect(await store.claimProductsToDrafts(['row-product'], [])).toBe(false)
    expect(workflowApi.claimProducts).not.toHaveBeenCalled()
    expect(await store.claimProductsToDrafts(['row-product'], targets)).toBe(true)
    expect(workflowApi.claimProducts).toHaveBeenCalledOnce()
    expect(workflowApi.claimProducts).toHaveBeenCalledWith(['row-product'], targets)
  })

  it('推送中禁止重复提交，失败后解除加载状态并显示原因', async () => {
    const targets = [{ platform: 'ozon', site: 'global', language: 'ru-RU', listingCurrency: '' }]
    const store = useWorkflowStore()
    store.loading = true
    expect(await store.claimProductsToDrafts(['product-1'], targets)).toBe(false)
    expect(workflowApi.claimProducts).not.toHaveBeenCalled()
    store.loading = false
    vi.mocked(workflowApi.claimProducts).mockRejectedValueOnce(new Error('目标市场已失效'))
    expect(await store.claimProductsToDrafts(['product-1'], targets)).toBe(false)
    expect(store.error).toBe('目标市场已失效')
    expect(store.loading).toBe(false)
    expect(useSkuOcrStore().enqueue).not.toHaveBeenCalled()
  })

  it('部分商品失败时显示实际草稿数量，批量勾选仅保留失败商品', async () => {
    vi.mocked(workflowApi.claimProducts).mockResolvedValue({
      claimedCount: 1, draftCount: 2,
      failures: [{ productId: 'missing-product', error: '商品不存在' }],
    })
    const store = useWorkflowStore()
    const selection = useListSessionsStore().get('workflow:products', () => ({ ids: [] as string[] }))
    selection.ids = ['product-1', 'missing-product']
    const targets = [{ platform: 'ozon', site: 'global', language: 'ru-RU', listingCurrency: '' }]

    expect(await store.claimProductsToDrafts(['product-1', 'missing-product'], targets)).toBe(false)
    expect(store.error).toContain('已生成 2 份草稿；1 个商品失败')
    expect(selection.ids).toEqual(['missing-product'])
    expect(vi.mocked(useSkuOcrStore().enqueue).mock.calls).toEqual([['product-1']])
  })

  it('推送失败清单含范围外商品时不推断成功项，也不启动原图识别', async () => {
    vi.mocked(workflowApi.claimProducts).mockResolvedValue({
      claimedCount: 1, draftCount: 1, failures: [{ productId: 'other', error: '不存在' }],
    })
    const store = useWorkflowStore()
    const targets = [{ platform: 'ozon', site: 'global', language: 'ru-RU', listingCurrency: '' }]
    expect(await store.claimProductsToDrafts(['p1', 'p2'], targets)).toBe(false)
    expect(useSkuOcrStore().enqueue).not.toHaveBeenCalled()
  })

  it('duplicates a draft and replaces the draft index with the API result', async () => {
    const source: DraftIndexItem = {
      draftId: 'draft-1',
      productId: 'product-1',
      sourceProductId: 'product-1',
      platform: 'mercadolibre',
      platforms: ['mercadolibre'],
      targetSites: [{ platform: 'mercadolibre', site: 'MLM', language: 'es', listingCurrency: 'MXN' }],
      site: 'MLM',
      language: 'es',
      status: 'claimed',
      title: '原草稿',
      productTitle: '来源商品',
      mainImage: '',
      sourcePlatform: '1688',
      sourceUrl: 'https://example.com/source',
      categoryId: '',
      categoryPath: '',
      publishStatus: '',
      createdAt: '',
      updatedAt: '',
      productFilePath: '',
      raw: {},
    }
    const copy = { ...source, draftId: 'draft-2', title: '原草稿（副本）' }
    const copiedDraft = createEmptyDraftDetail('mercadolibre')
    copiedDraft.draftId = copy.draftId
    copiedDraft.productId = copy.productId
    copiedDraft.sourceProductId = copy.sourceProductId
    copiedDraft.title = copy.title
    vi.mocked(workflowApi.duplicateDraft).mockResolvedValue(draftMutation(copiedDraft, [source, copy]))

    const store = useWorkflowStore()
    store.draftsIndex = [source]
    await store.duplicateDraft(source)

    expect(workflowApi.duplicateDraft).toHaveBeenCalledWith('draft-1')
    expect(store.draftsIndex).toEqual([source, copy])
    expect(store.logs[0]).toContain('已复制草稿：来源商品')
    expect(store.error).toBe('')
  })

  it('duplicates multiple selected drafts and refreshes drafts index', async () => {
    const sourceA: DraftIndexItem = {
      draftId: 'draft-1',
      productId: 'product-1',
      sourceProductId: 'product-1',
      platform: 'mercadolibre',
      platforms: ['mercadolibre'],
      targetSites: [],
      site: 'CBT',
      language: 'es',
      status: 'claimed',
      title: '草稿 A',
      productTitle: '商品 A',
      mainImage: '',
      sourcePlatform: '1688',
      sourceUrl: '',
      categoryId: '',
      categoryPath: '',
      publishStatus: '',
      createdAt: '',
      updatedAt: '',
      productFilePath: '',
      raw: {},
    }
    const sourceB: DraftIndexItem = { ...sourceA, draftId: 'draft-2', title: '草稿 B', productTitle: '商品 B' }
    const copyA: DraftIndexItem = { ...sourceA, draftId: 'draft-3' }
    const copyB: DraftIndexItem = { ...sourceB, draftId: 'draft-4' }
    vi.mocked(workflowApi.duplicateDrafts).mockResolvedValue({
      duplicated: 2,
      duplicatedDraftIds: ['draft-3', 'draft-4'],
      sourceDraftIds: ['draft-1', 'draft-2'],
      missingIds: [],
      failures: [],
      productsIndex: [],
      draftsIndex: [sourceA, sourceB, copyA, copyB],
      message: '已批量复制 2 份草稿。',
    })

    const store = useWorkflowStore()
    store.draftsIndex = [sourceA, sourceB]
    const notice = await store.duplicateDrafts([sourceA.draftId, sourceB.draftId, sourceA.draftId])

    expect(workflowApi.duplicateDrafts).toHaveBeenCalledWith(['draft-1', 'draft-2'])
    expect(store.draftsIndex).toEqual([sourceA, sourceB])
    expect(notice).toBe('已批量复制 2 份草稿。')
    expect(store.logs[0]).toContain('已批量复制 2 份草稿。')
    expect(store.error).toBe('')

    vi.mocked(workflowApi.duplicateDrafts).mockResolvedValue({
      duplicated: 1,
      duplicatedDraftIds: ['draft-5'],
      sourceDraftIds: ['draft-1'],
      missingIds: ['draft-2'],
      failures: [{ draftId: 'draft-2', error: '草稿不存在' }],
      productsIndex: [],
      draftsIndex: [sourceA, copyA],
      message: '已复制 1 份草稿；1 份失败。',
    })
    const partialNotice = await store.duplicateDrafts([sourceA.draftId, sourceB.draftId])
    expect(partialNotice).toBe('')
    expect(store.error).toContain('draft-2：草稿不存在')
  })

  it('duplicates a single product and batch selected products in library', async () => {
    const sourceA = { productId: 'prod-1', title: '商品 A', sourcePlatform: '1688', sourceUrl: '' } as unknown as ProductIndexItem
    const sourceB = { productId: 'prod-2', title: '商品 B', sourcePlatform: '1688', sourceUrl: '' } as unknown as ProductIndexItem
    const copyA = { ...sourceA, productId: 'prod-3' }
    vi.mocked(workflowApi.duplicateProduct).mockResolvedValue({
      ok: true,
      product: { ...createEmptyProduct(), productId: 'prod-3', name: '商品 A' },
      productsIndex: [sourceA, copyA],
      draftsIndex: [],
      imagePool: [],
      message: '商品已复制。',
    })

    const store = useWorkflowStore()
    store.productsIndex = [sourceA]
    const singleNotice = await store.duplicateProduct(sourceA)
    expect(workflowApi.duplicateProduct).toHaveBeenCalledWith('prod-1')
    expect(singleNotice).toBe('商品已复制。')
    expect(store.productsIndex).toEqual([sourceA, copyA])
    expect(store.error).toBe('')

    vi.mocked(workflowApi.duplicateProducts).mockResolvedValue({
      duplicated: 2,
      duplicatedProductIds: ['prod-4', 'prod-5'],
      sourceProductIds: ['prod-1', 'prod-2'],
      missingIds: [],
      failures: [],
      productsIndex: [],
      message: '已批量复制 2 个商品。',
    })
    const batchNotice = await store.duplicateProducts([sourceA.productId, sourceB.productId, sourceA.productId])
    expect(workflowApi.duplicateProducts).toHaveBeenCalledWith(['prod-1', 'prod-2'])
    expect(batchNotice).toBe('已批量复制 2 个商品。')
    expect(store.error).toBe('')

    vi.mocked(workflowApi.duplicateProducts).mockResolvedValue({
      duplicated: 1,
      duplicatedProductIds: ['prod-6'],
      sourceProductIds: ['prod-1'],
      missingIds: ['prod-2'],
      failures: [{ productId: 'prod-2', error: '商品不存在' }],
      productsIndex: [],
      message: '已复制 1 个商品；1 个失败。',
    })
    const partialNotice = await store.duplicateProducts([sourceA.productId, sourceB.productId])
    expect(partialNotice).toBe('')
    expect(store.error).toContain('prod-2：商品不存在')
  })

  it('updates one draft to a selected secondary site', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-1'
    draft.productId = 'product-1'
    draft.sourceProductId = 'product-1'
    draft.title = 'Draft title'
    draft.platform = 'yandex'
    draft.platforms = ['yandex']
    draft.site = 'global'
    draft.language = 'ru-RU'
    draft.targetSites = [{ platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'RUB' }]
    const item: DraftIndexItem = {
      draftId: 'draft-1',
      productId: 'product-1',
      sourceProductId: 'product-1',
      platform: 'yandex',
      platforms: ['yandex'],
      targetSites: [{ platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'RUB' }],
      site: 'global',
      language: 'ru-RU',
      status: 'claimed',
      title: 'Draft title',
      productTitle: 'Source title',
      mainImage: '',
      sourcePlatform: '1688',
      sourceUrl: 'https://example.com/source',
      categoryId: '',
      categoryPath: '',
      publishStatus: '',
      createdAt: '',
      updatedAt: '',
      productFilePath: '',
      raw: {},
    }
    const savedTargets = [{ platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'RUB' }, { platform: 'ozon', site: 'global', language: 'ru-RU', listingCurrency: 'RUB' }]
    const savedDraft = { ...draft, platforms: ['yandex', 'ozon'], targetSites: savedTargets }
    const sibling = { ...item, draftId: 'draft-2', title: 'Sibling draft', platforms: ['yandex'] as DraftIndexItem['platforms'] }
    const savedIndex = [{ ...item, targetSites: savedDraft.targetSites, site: savedDraft.site, platforms: savedDraft.platforms }, sibling]
    vi.mocked(workflowApi.loadDraft).mockResolvedValue(draftMutation(draft, [item, sibling]))
    vi.mocked(workflowApi.saveDraft).mockResolvedValue(draftMutation(savedDraft, savedIndex))

    const store = useWorkflowStore()
    store.platformOptions = [
      { key: 'yandex', label: 'Yandex', sites: [{ key: 'global', code: 'global', label: '俄罗斯', language: 'ru-RU' }] },
      { key: 'ozon', label: 'Ozon', sites: [{ key: 'global', code: 'global', label: '俄罗斯', language: 'ru-RU' }] },
    ]
    await store.updateDraftTargets(item, savedTargets)

    expect(workflowApi.saveDraft).toHaveBeenCalledWith(expect.objectContaining({
      draftId: 'draft-1',
      platform: 'yandex',
      platforms: ['yandex', 'ozon'],
      site: 'global',
      language: 'ru-RU',
      targetSites: savedTargets.map((target) => expect.objectContaining(target)),
    }))
    expect(store.currentDraft.draftId).toBe('')
    expect(store.draftsIndex[0].targetSites).toEqual(savedTargets)
    expect(store.draftsIndex[0].platforms).toEqual(['yandex', 'ozon'])
    expect(store.draftsIndex[1].platforms).toEqual(['yandex'])
  })

  it('从列表选择市场时读取完整草稿，保留原类目、属性、核价币种与销售条件', async () => {
    const store = useWorkflowStore()
    store.platformOptions = [{ key: 'mercadolibre', label: '美客多', sites: [
      { key: 'MLM', code: 'MLM', label: '墨西哥', language: 'es' },
    ] }]
    store.storeConfig = { mercadolibre: { account_site_id: 'CBT', listing_model: 'traditional_global_items',
      marketplace_bindings: [{ site_id: 'MLM', logistic_type: 'remote', pricing_model: 'price', user_product: false }] } }
    const row = normalizeDraftIndexItem({ draft_id: 'd', platform: 'mercadolibre', language: 'es',
      target_sites: [{ platform: 'mercadolibre', site: 'CBT', language: 'es', sites_to_sell: [{ site_id: 'MLM', logistic_type: 'remote' }] }] })
    const draft = createEmptyDraftDetail()
    draft.draftId = row.draftId
    const target = { ...row.targetSites[0], listingCurrency: 'USD', currencyFingerprint: 'saved', categoryId: 'cat-123',
      attributes: { color: '红色' }, sitesToSell: [{ siteId: 'MLM', logisticType: 'remote', price: '25.99', freeShipping: true }] }
    draft.targetSites = [target]
    vi.mocked(workflowApi.loadDraft).mockResolvedValue(draftMutation(draft))
    vi.mocked(workflowApi.saveDraft).mockResolvedValue(draftMutation(draft))
    await store.updateDraftTargets(row, row.targetSites)
    expect(workflowApi.saveDraft).toHaveBeenCalledWith(expect.objectContaining({
      targetSites: [expect.objectContaining(target)],
    }))
  })

  it('通过草稿箱保存市场时拒绝混用 price 与 net_proceeds', async () => {
    const item: DraftIndexItem = {
      draftId: 'draft-cbt-mixed-pricing',
      productId: 'product-cbt-mixed-pricing',
      sourceProductId: 'product-cbt-mixed-pricing',
      platform: 'mercadolibre',
      platforms: ['mercadolibre'],
      targetSites: [],
      site: 'CBT',
      language: 'es',
      status: 'claimed',
      title: 'Mixed pricing draft',
      productTitle: 'Mixed pricing product',
      mainImage: '',
      sourcePlatform: '1688',
      sourceUrl: '',
      categoryId: '',
      categoryPath: '',
      publishStatus: '',
      createdAt: '',
      updatedAt: '',
      productFilePath: '',
      raw: {},
    }
    const store = useWorkflowStore()
    store.platformOptions = [{
      key: 'mercadolibre',
      label: '美客多',
      sites: [
        { key: 'CBT', code: 'CBT', label: '全局', language: 'en-US' },
        { key: 'MLM', code: 'MLM', label: '墨西哥', language: 'es' },
        { key: 'MCO', code: 'MCO', label: '哥伦比亚', language: 'es' },
      ],
    }]
    store.storeConfig = {
      mercadolibre: {
        account_site_id: 'CBT',
        listing_model: 'traditional_global_items',
        marketplace_bindings: [
          { site_id: 'MLM', logistic_type: 'remote', pricing_model: 'price', user_product: false },
          { site_id: 'MCO', logistic_type: 'remote', pricing_model: 'net_proceeds', user_product: false },
        ],
      },
    }

    await store.updateDraftTargets(item, [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'es',
      listingCurrency: 'USD',
      sitesToSell: [
        { siteId: 'MLM', logisticType: 'remote' },
        { siteId: 'MCO', logisticType: 'remote' },
      ],
    }])

    expect(workflowApi.saveDraft).not.toHaveBeenCalled()
    expect(store.error).toContain('不能混用 price 与 net_proceeds')
  })

  it('updates draft language from configured target market languages only', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-1'
    draft.productId = 'product-1'
    draft.sourceProductId = 'product-1'
    draft.platform = 'yandex'
    draft.platforms = ['yandex']
    draft.site = 'global'
    draft.language = 'ru-RU'
    draft.targetSites = [{ platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'RUB' }]
    const item: DraftIndexItem = {
      draftId: 'draft-1',
      productId: 'product-1',
      sourceProductId: 'product-1',
      platform: 'yandex',
      platforms: ['yandex'],
      targetSites: [{ platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'RUB' }],
      site: 'global',
      language: 'ru-RU',
      status: 'claimed',
      title: 'Draft title',
      productTitle: 'Source title',
      mainImage: '',
      sourcePlatform: '1688',
      sourceUrl: 'https://example.com/source',
      categoryId: '',
      categoryPath: '',
      publishStatus: '',
      createdAt: '',
      updatedAt: '',
      productFilePath: '',
      raw: {},
    }
    // 切换语言会按市场配置重建目标；发布币种不再来自站点 option，
    // 重建后的新目标币种为空，等待店铺授权配置在核价时写入。
    const selectedTarget = { platform: 'mercadolibre', site: 'CBT', language: 'pt-BR', listingCurrency: '', sitesToSell: [] }
    const savedDraft = { ...draft, platform: 'mercadolibre', platforms: ['mercadolibre'], site: 'CBT', language: 'pt-BR', targetSites: [selectedTarget] }
    vi.mocked(workflowApi.loadDraft).mockResolvedValue(draftMutation(draft, [item]))
    vi.mocked(workflowApi.saveDraft).mockResolvedValue(draftMutation(savedDraft, [{ ...item, ...savedDraft }]))

    const store = useWorkflowStore()
    store.platformOptions = [
      { key: 'mercadolibre', label: '美客多', sites: [
        { key: 'CBT', code: 'CBT', label: '全局', language: 'en-US' },
        { key: 'MLB', code: 'MLB', label: '巴西', language: 'pt-BR' },
      ] },
      { key: 'yandex', label: 'Yandex', sites: [{ key: 'global', code: 'global', label: '俄罗斯', language: 'ru-RU' }] },
    ]
    store.storeConfig = {
      mercadolibre: {
        account_site_id: 'CBT',
        listing_model: 'traditional_global_items',
        marketplace_bindings: [{ seller_id: 'seller-br', site_id: 'MLB', logistic_type: 'remote' }],
      },
    }
    await store.updateDraftLanguage(item, 'pt-BR')

    expect(workflowApi.saveDraft).toHaveBeenCalledWith(expect.objectContaining({
      draftId: 'draft-1',
      platform: 'mercadolibre',
      platforms: ['mercadolibre'],
      site: 'CBT',
      language: 'pt-BR',
      targetSites: [expect.objectContaining(selectedTarget)],
    }))
  })

  it('does not reuse stale draft price as pricing applied price', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-1'
    draft.productId = 'product-1'
    draft.sourceProductId = 'product-1'
    draft.platform = 'mercadolibre'
    draft.platforms = ['mercadolibre']
    draft.site = 'CBT'
    draft.language = 'en-US'
    draft.targetSites = [{ platform: 'mercadolibre', site: 'CBT', language: 'en-US', listingCurrency: 'USD' }]
    draft.pricing = {}
    vi.mocked(workflowApi.loadDraft).mockResolvedValue(draftMutation(draft))

    const store = useWorkflowStore()
    store.platformOptions = [
      { key: 'mercadolibre', label: '美客多', sites: [{ key: 'CBT', code: 'CBT', label: '全局', language: 'en-US' }] },
    ]
    await store.loadDraft(normalizeDraftIndexItem({ draft_id: 'draft-1' }))

    expect(store.pricingInput.targets).toHaveLength(1)
    expect(store.pricingInput.targets[0].targetKey).toBe('mercadolibre:cbt')
    expect(store.pricingInput.targets[0].manualPrice).toBeNull()
  })

  it('首次核价前只保存草稿资料时，保留套用默认模板的条件', async () => {
    const store = useWorkflowStore()
    const draft = createEmptyDraftDetail('yandex')
    draft.draftId = 'unpriced-draft'
    draft.site = 'global'
    draft.targetSites = [{ platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'CNY' }]
    store.acceptLoadedDraft(draftMutation(draft))
    store.currentDraft.title = '修改后的标题'
    vi.mocked(workflowApi.saveDraft).mockImplementation(async saved => draftMutation(JSON.parse(JSON.stringify(saved))))

    expect(await store.saveCurrentDraft()).toBe(true)
    expect(vi.mocked(workflowApi.saveDraft).mock.calls[0]![0].pricing).toEqual(draft.pricing)
    store.pricingInput.packagingCostCny = 5
    expect(await store.saveCurrentDraft()).toBe(true)
    expect(vi.mocked(workflowApi.saveDraft).mock.calls[1]![0].pricing.common).toMatchObject({ packaging_cost_cny: 5 })
  })

  it('选择模板后普通保存草稿，重新打开恢复模板名称和当前费用，无需先应用售价', async () => {
    const store = useWorkflowStore()
    const draft = createEmptyDraftDetail('yandex')
    draft.draftId = 'template-draft'
    draft.site = 'global'
    draft.targetSites = [{ platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'CNY' }]
    store.acceptLoadedDraft(draftMutation(draft))
    applyPricingTemplate(store.pricingInput, {
      id: 'chosen', name: '日常费用', updated_at: '',
      parameters: pricingTemplateParameters(store.pricingInput),
    })
    store.pricingInput.domesticFreightCny = 9
    store.pricingInput.exchangeRateOverrides = { usd_cny_rate: 7.2 }
    store.pricingInput.targets[0]!.targetMarginPercent = 35
    // 本次核价范围不应导致其他市场的表单参数漏存。
    store.pricingInput.selectedTargetKeys = []
    vi.mocked(workflowApi.saveDraft).mockImplementation(async saved => draftMutation(JSON.parse(JSON.stringify(saved))))

    expect(await store.saveCurrentDraft()).toBe(true)
    const saved = vi.mocked(workflowApi.saveDraft).mock.calls[0]![0]
    expect(saved.pricing).toMatchObject({
      template_source: { id: 'chosen', name: '日常费用' },
      common: { domestic_freight_cny: 9, exchange_rate_overrides: { usd_cny_rate: 7.2 } },
      targets: { 'yandex:global': { target_margin_percent: 35 } },
    })
    expect(workflowApi.priceDraft).not.toHaveBeenCalled()
    store.acceptLoadedDraft(draftMutation(createEmptyDraftDetail('yandex')))
    vi.mocked(workflowApi.loadDraft).mockResolvedValue(draftMutation(saved))
    await store.loadDraft(normalizeDraftIndexItem({ draft_id: 'template-draft' }))
    expect(store.pricingInput.templateSource).toEqual({ id: 'chosen', name: '日常费用' })
    expect(store.pricingInput.domesticFreightCny).toBe(9)
    expect(store.pricingInput.targets[0]!.targetMarginPercent).toBe(35)
    expect(store.pricingInput.exchangeRateOverrides).toEqual({ usd_cny_rate: 7.2 })
  })

  it('重新加载 AI 修改的利润后，用最新参数和版本继续核价', async () => {
    const store = useWorkflowStore()
    store.platformOptions = [{ key: 'yandex', label: 'Yandex', sites: [{ key: 'global', code: 'global', label: '俄罗斯', language: 'ru-RU' }] }]
    const saved = createEmptyDraftDetail('yandex')
    saved.draftId = 'draft-1'
    saved.updatedAt = 'version-after-ai'
    saved.site = 'global'
    saved.targetSites = [{ platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'CNY' }]
    saved.pricing = {
      template_source: { id: 'used', name: '原核价模板' },
      common: { domestic_freight_cny: 20, other_cost_cny: 30 },
      targets: { 'yandex:global': { target_margin_percent: 20, commission_percent: 20, shipping_selection: { warehouse_id: 31, route_id: 'chosen-route' } } },
    }
    saved.skuItems = [{ sku_id: 'sku-1', sku: 'SKU-1', stock: '5', selected: true, overrides: {}, attributes_by_target: {}, publications: {},
      pricing: { applied: true, targets: { 'yandex:global': { listing_currency: 'CNY', applied_price: { amount: '198.28', currency: 'CNY' } } } },
    }]
    store.currentDraft = { ...saved, updatedAt: 'version-before-ai' }
    store.pricingInput.otherCostCny = 99
    store.acceptLoadedDraft(draftMutation(saved))

    expect(store.currentDraft.updatedAt).toBe('version-after-ai')
    expect(store.pricingInput.otherCostCny).toBe(30)
    expect(store.pricingInput.templateSource).toEqual({ id: 'used', name: '原核价模板' })
    expect(store.pricingInput.targets[0]?.targetMarginPercent).toBe(20)
    expect(store.pricingInput.targets[0]?.shippingSelection).toEqual({ warehouse_id: 31, route_id: 'chosen-route' })
    expect(store.pricingResult?.results[0]?.appliedPrice).toEqual({ amount: '198.28', currency: 'CNY' })
    vi.mocked(workflowApi.priceDraft).mockResolvedValue({ items: [], applied: false, pricingBySku: {}, errors: [], metrics: { batchId: 'batch', durationMs: 0, ozonDiscoveryMs: 0 } })
    await store.calculatePrice()
    const [draft, input] = vi.mocked(workflowApi.priceDraft).mock.calls[0]!
    expect(publishingApi.draftPricingPayload(draft, input)).toMatchObject({
      expected_updated_at: 'version-after-ai',
      template_source: { id: 'used', name: '原核价模板' },
      targets: { 'yandex:global': { target_margin_percent: 20, shipping_selection: { warehouse_id: 31, route_id: 'chosen-route' } } },
    })
    store.acceptLoadedDraft(draftMutation({ ...saved, draftId: 'other-draft', pricing: {} }))
    expect(store.pricingInput.templateSource).toBeNull()
  })

  it('类目预检不会把公共核价表单尺寸写入草稿', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-1'
    draft.productId = 'product-1'
    draft.sourceProductId = 'product-1'
    draft.site = 'MLM'
    draft.language = 'es'
    draft.categoryId = 'MLM123'
    draft.targetSites = [{
      platform: 'mercadolibre',
      site: 'MLM',
      language: 'es',
      listingCurrency: 'MXN',
      categoryId: 'MLM123',
    }]
    const productContext = createEmptyDraftProductContext()
    productContext.weightKg = '0.419'
    productContext.dimensions = { lengthCm: '21', widthCm: '15.5', heightCm: '12' }
    vi.mocked(workflowApi.loadDraft).mockResolvedValue({
      ...draftMutation(draft),
      productContext,
    })
    vi.mocked(workflowApi.saveDraft).mockImplementation(async (savedDraft) => ({
      ...draftMutation(savedDraft),
      productContext,
    }))
    vi.mocked(workflowApi.runCategoryPrecheck).mockResolvedValue({
      ...draftMutation({ ...draft, updatedAt: 'after-category-precheck' }),
      ok: true,
      errors: [],
      missingFields: [],
      checkedAt: '2026-08-04T00:00:00Z',
      raw: { ok: true, missing_fields: [] },
    })

    const store = useWorkflowStore()
    store.platformOptions = [{
      key: 'mercadolibre',
      label: '美客多',
      sites: [{ key: 'MLM', code: 'MLM', label: '墨西哥', language: 'es' }],
    }]
    await store.loadDraft(normalizeDraftIndexItem({ draft_id: 'draft-1' }))

    await store.runCategoryOnlyPrecheck()

    expect(workflowApi.saveDraft).toHaveBeenCalledOnce()
    expect(vi.mocked(workflowApi.saveDraft).mock.calls[0]![0]).not.toHaveProperty('packageDimensions')
    expect(workflowApi.runCategoryPrecheck).toHaveBeenCalledOnce()
    store.currentDraft.title = '预检后继续编辑'
    expect(await store.saveCurrentDraft()).toBe(true)
    expect(workflowApi.saveDraft).toHaveBeenLastCalledWith(expect.objectContaining({
      draftId: 'draft-1', title: '预检后继续编辑', updatedAt: 'after-category-precheck',
    }))
  })

  it('恢复旧 Mercado CBT 核价时，缺少 destination_results 即视为过期', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-old-cbt-pricing'
    draft.productId = 'product-old-cbt-pricing'
    draft.sourceProductId = 'product-old-cbt-pricing'
    draft.platform = 'mercadolibre'
    draft.platforms = ['mercadolibre']
    draft.site = 'CBT'
    draft.language = 'en-US'
    draft.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'en-US',
      listingCurrency: 'USD',
      sitesToSell: [{ siteId: 'MLM', logisticType: 'remote', price: '23.45' }],
    }]
    draft.skuItems = [{
      sku_id: 'sku-1',
      sku: 'SKU-1',
      stock: '5',
      selected: true,
      overrides: {},
      attributes_by_target: {},
      publications: {},
      pricing: {
        targets: {
          'mercadolibre:cbt': {
            listing_currency: 'USD',
            suggested_price: { amount: '23.45', currency: 'USD' },
            applied_price: { amount: '23.45', currency: 'USD' },
            calculation_basis: {
              sites_to_sell: [{ site_id: 'MLM', logistic_type: 'remote' }],
            },
            destination_results: [{
              site_id: 'MLM',
              logistic_type: 'remote',
              pricing_model: 'price',
              price: { amount: '23.45', currency: 'USD' },
              net_proceeds: null,
              calculation_fingerprint: 'fingerprint-valid',
            }],
            profit_cny: 47.76,
            errors: [],
          },
        },
      },
    }]

    const store = useWorkflowStore()
    store.storeConfig = {
      mercadolibre: {
        account_site_id: 'CBT',
        listing_model: 'traditional_global_items',
        marketplace_bindings: [{
          seller_id: 'seller-mx',
          site_id: 'MLM',
          logistic_type: 'remote',
          business_model: 'cross_border',
          pricing_model: 'price',
          user_product: false,
        }],
      },
    }
    store.platformOptions = [{
      key: 'mercadolibre',
      label: '美客多',
      sites: [
        { key: 'CBT', code: 'CBT', label: '全局', language: 'en-US' },
        { key: 'MLM', code: 'MLM', label: '墨西哥', language: 'es' },
      ],
    }]

    vi.mocked(workflowApi.loadDraft).mockResolvedValueOnce(draftMutation(JSON.parse(JSON.stringify(draft))))
    await store.loadDraft(normalizeDraftIndexItem({ draft_id: draft.draftId }))
    expect(store.pricingResult?.results[0]?.appliedPrice).toEqual({ amount: '23.45', currency: 'USD' })

    const targetPricing = (draft.skuItems[0]!.pricing.targets as Record<string, Record<string, unknown>>)['mercadolibre:cbt']!
    delete targetPricing.destination_results
    vi.mocked(workflowApi.loadDraft).mockResolvedValueOnce(draftMutation(JSON.parse(JSON.stringify(draft))))
    await store.loadDraft(normalizeDraftIndexItem({ draft_id: draft.draftId }))

    expect(store.pricingResult).toBeNull()
  })

  it('恢复 Mercado CBT 核价时，销售条件变化即视为过期', async () => {
    const draft = createEmptyDraftDetail('mercadolibre')
    draft.draftId = 'draft-changed-cbt-condition'
    draft.productId = 'product-changed-cbt-condition'
    draft.sourceProductId = 'product-changed-cbt-condition'
    draft.platform = 'mercadolibre'
    draft.platforms = ['mercadolibre']
    draft.site = 'CBT'
    draft.language = 'es'
    draft.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'es',
      listingCurrency: 'USD',
      sitesToSell: [{
        siteId: 'MLM',
        logisticType: 'remote',
        listingTypeId: 'gold_special',
        freeShipping: false,
        price: '23.45',
      }],
    }]
    draft.skuItems = [{
      sku_id: 'sku-1',
      sku: 'SKU-1',
      stock: '5',
      selected: true,
      overrides: {},
      attributes_by_target: {},
      publications: {},
      pricing: {
        targets: {
          'mercadolibre:cbt': {
            listing_currency: 'USD',
            suggested_price: { amount: '23.45', currency: 'USD' },
            applied_price: { amount: '23.45', currency: 'USD' },
            calculation_basis: {
              sites_to_sell: [{
                site_id: 'MLM',
                logistic_type: 'remote',
                listing_type_id: 'gold_special',
                free_shipping: false,
              }],
            },
            destination_results: [{
              site_id: 'MLM',
              logistic_type: 'remote',
              pricing_model: 'price',
              price: { amount: '23.45', currency: 'USD' },
              net_proceeds: null,
              calculation_fingerprint: 'fingerprint-old-condition',
            }],
            calculation_fingerprint: 'fingerprint-old-condition',
            profit_cny: 47.76,
            errors: [],
          },
        },
      },
    }]

    const store = useWorkflowStore()
    store.platformOptions = [{
      key: 'mercadolibre',
      label: '美客多',
      sites: [
        { key: 'CBT', code: 'CBT', label: '全局', language: 'en-US' },
        { key: 'MLM', code: 'MLM', label: '墨西哥', language: 'es' },
      ],
    }]

    vi.mocked(workflowApi.loadDraft).mockResolvedValueOnce(draftMutation(JSON.parse(JSON.stringify(draft))))
    await store.loadDraft(normalizeDraftIndexItem({ draft_id: draft.draftId }))
    expect(store.pricingResult?.results[0]?.appliedPrice).toEqual({ amount: '23.45', currency: 'USD' })

    draft.targetSites[0]!.sitesToSell![0]!.listingTypeId = 'gold_pro'
    vi.mocked(workflowApi.loadDraft).mockResolvedValueOnce(draftMutation(JSON.parse(JSON.stringify(draft))))
    await store.loadDraft(normalizeDraftIndexItem({ draft_id: draft.draftId }))

    expect(store.pricingResult).toBeNull()
  })

  it('草稿内切换目标市场时保留未保存核价参数并同步 pricingInput.targets', async () => {
    const store = useWorkflowStore()
    store.platformOptions = [
      { key: 'ozon', label: 'Ozon', sites: [{ key: 'global', code: 'global', label: '俄区', language: 'ru-RU' }] },
      { key: 'yandex', label: 'Yandex', sites: [{ key: 'global', code: 'global', label: '俄区', language: 'ru-RU' }] },
    ]
    const initial = createEmptyDraftDetail('ozon')
    initial.draftId = 'draft-targets'
    initial.productId = 'prod-1'
    initial.language = 'ru-RU'
    initial.site = 'global'
    initial.platforms = ['ozon', 'yandex']
    initial.targetSites = [
      { platform: 'ozon', site: 'global', language: 'ru-RU', listingCurrency: 'RUB', categoryId: '', attributes: {} },
      { platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'RUB', categoryId: '', attributes: {} },
    ]
    vi.mocked(workflowApi.loadDraft).mockResolvedValueOnce(draftMutation(JSON.parse(JSON.stringify(initial))))
    await store.loadDraft(normalizeDraftIndexItem({ draft_id: 'draft-targets' }))
    expect(store.pricingInput.targets.map(t => t.targetKey)).toEqual(['ozon:global', 'yandex:global'])

    store.pricingInput.domesticFreightCny = 18
    vi.mocked(workflowApi.saveDraft).mockImplementationOnce(async (payload) => draftMutation({
      ...JSON.parse(JSON.stringify(payload)),
      updatedAt: 'v-after-targets',
    }))

    await store.updateDraftTargets(store.currentDraft, [{ platform: 'yandex', site: 'global', language: 'ru-RU', listingCurrency: 'RUB' }])
    expect(workflowApi.saveDraft).toHaveBeenCalledWith(expect.objectContaining({
      pricing: expect.objectContaining({
        common: expect.objectContaining({ domestic_freight_cny: 18 }),
      }),
    }))
    expect(store.pricingInput.targets.map(t => t.targetKey)).toEqual(['yandex:global'])
    expect(store.pricingInput.domesticFreightCny).toBe(18)
  })

  it('删除草稿并勾选一并删除采集时同步清空最后一条商品索引且不回拉已删商品', async () => {
    const store = useWorkflowStore()
    const current = createEmptyProduct()
    current.productId = 'prod-last'
    current.name = '最后一个商品'
    store.product = current
    store.productsIndex = [{ productId: 'prod-last', title: '最后一个商品' } as typeof store.productsIndex[number]]
    const selection = useListSessionsStore().get('workflow:products', () => ({ ids: [] as string[] }))
    selection.ids = ['prod-last']

    const targetDraft = normalizeDraftIndexItem({
      draft_id: 'draft-last',
      product_id: 'prod-last',
      platform: 'yandex',
      product_draft_count: 1,
      product_in_library: true,
    })
    expect(targetDraft.productDraftCount).toBe(1)
    expect(targetDraft.productInLibrary).toBe(true)

    vi.mocked(workflowApi.deleteDraft).mockResolvedValueOnce(normalizeDeleteDraftsResult({
      ok: true,
      productsIndex: [],
      draftsIndex: [],
      deleted: 1,
      deletedDraftId: 'draft-last',
      deletedDraftIds: ['draft-last'],
      deletedIds: ['draft-last'],
      deletedProductIds: ['prod-last'],
      skippedProductIds: [],
      affectedProductIds: ['prod-last'],
      message: '草稿及关联的采集商品已删除。',
    }))

    await store.deleteDraft(targetDraft, { deleteProduct: true })

    expect(workflowApi.deleteDraft).toHaveBeenCalledWith('draft-last', { deleteProduct: true })
    expect(store.productsIndex).toEqual([])
    expect(selection.ids).toEqual([])
    expect(store.product.productId).toBe('')
    expect(workflowApi.loadProduct).not.toHaveBeenCalled()
  })

  it('列表删除没有返回商品或索引时只移除实际删除项并刷新保留的当前商品', async () => {
    const store = useWorkflowStore()
    store.product = { ...createEmptyProduct(), productId: 'keep', name: '原商品' }
    store.productsIndex = ['keep', 'removed'].map(productId => ({ productId } as ProductIndexItem))
    store.draftsIndex = ['d1', 'd2', 'other'].map(draft_id => normalizeDraftIndexItem({ draft_id }))
    const sessions = useListSessionsStore()
    const drafts = sessions.get('workflow:drafts', () => ({ ids: ['d1', 'd2', 'other'] }))
    const products = sessions.get('workflow:products', () => ({ ids: ['keep', 'removed'] }))
    vi.mocked(workflowApi.deleteDraft).mockResolvedValueOnce(normalizeDeleteDraftsResult({
      ok: true, deleted: 2, deletedDraftIds: ['d1', 'd2'], deletedProductIds: ['removed'],
      affectedProductIds: ['keep', 'removed'], skippedProductIds: ['keep'],
    }))
    vi.mocked(workflowApi.loadProduct).mockResolvedValueOnce({
      product: { ...createEmptyProduct(), productId: 'keep', name: '已刷新商品' },
    })
    await store.deleteDrafts(['d1', 'd2'], {
      deleteProduct: true, confirmation: { version: 'v1', query: { view: 'list' } },
    })
    expect(store.error).toBe('')
    expect(store.draftsIndex.map(row => row.draftId)).toEqual(['other'])
    expect(store.productsIndex.map(row => row.productId)).toEqual(['keep'])
    expect(drafts.ids).toEqual(['other'])
    expect(products.ids).toEqual(['keep'])
    expect(workflowApi.loadProduct).toHaveBeenCalledWith('keep')
    expect(store.product.name).toBe('已刷新商品')
  })

  it('删除最后一份草稿触发孤儿商品清理后若回拉商品返回 404 则重置当前商品状态', async () => {
    const store = useWorkflowStore()
    const current = createEmptyProduct()
    current.productId = 'prod-orphan'
    current.name = '已移出采集箱商品'
    store.product = current

    vi.mocked(workflowApi.deleteDraft).mockResolvedValueOnce(normalizeDeleteDraftsResult({
      ok: true,
      deleted: 1,
      deletedDraftId: 'draft-orphan',
      deletedDraftIds: ['draft-orphan'],
      deletedIds: ['draft-orphan'],
      deletedProductIds: [],
      skippedProductIds: [],
      affectedProductIds: ['prod-orphan'],
      message: '草稿已删除。',
    }))
    vi.mocked(workflowApi.loadProduct).mockRejectedValueOnce(
      Object.assign(new Error('商品不存在，请刷新采集箱后重试。'), { status: 404 }),
    )

    await store.deleteDrafts(['draft-orphan'], {
      deleteProduct: false,
      confirmation: { version: 'v1', query: { view: 'list' } },
    })

    expect(workflowApi.loadProduct).toHaveBeenCalledWith('prod-orphan')
    expect(store.product.productId).toBe('')
    expect(store.error).toBe('')
  })
})
