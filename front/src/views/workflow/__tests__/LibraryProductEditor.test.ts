import { flushPromises, shallowMount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import * as pages from '@/api/workflow/catalogPage'
import * as catalog from '@/api/workflow/catalog'
import * as draftImagesApi from '@/api/draftImages'
import { normalizeProductIndexItem } from '@/api/workflow/normalizers/responses'
import { createEmptyProduct } from '@/constants/initialState'
import { useWorkflowStore } from '@/stores/workflow'
import { useWorkflowActivityStore } from '@/stores/workflow/activity'
import DraftBoxPanel from '@/components/domain/DraftBoxPanel.vue'
import DraftSkuPanel from '@/components/domain/DraftSkuPanel.vue'
import DraftWorkspacePanel from '@/components/domain/DraftWorkspacePanel.vue'
import LibraryPanel from '@/components/domain/LibraryPanel.vue'
import PricingPanel from '@/components/domain/PricingPanel.vue'
import ProductEditorPanel from '@/components/domain/ProductEditorPanel.vue'
import ProductVideoPanel from '@/components/domain/ProductVideoPanel.vue'
import WorkflowView from '../WorkflowView.vue'

vi.mock('@/api/videoTasks', async importOriginal => ({
  ...await importOriginal<typeof import('@/api/videoTasks')>(),
  videoTasks: async () => ({ items: [], more: false, connected: true }),
}))

const rows = ['first', 'second'].map(id => normalizeProductIndexItem({ product_id: id, title: id }))
function response(productId: string) {
  return { ok: true, product: { ...createEmptyProduct(), productId, name: productId }, productsIndex: rows, imagePool: [] }
}
async function setup(tab: 'library' | 'drafts' | 'auth' = 'library') {
  vi.spyOn(window, 'matchMedia').mockImplementation(query => ({
    matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  }))
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useWorkflowStore()
  store.productsIndex = rows
  vi.spyOn(pages, 'readCatalogPage').mockResolvedValue({ items: rows, total: 2, counts: {}, sources: [], ids: [], selected: [], page: 1 })
  vi.spyOn(store, 'loadState').mockResolvedValue(undefined)
  vi.spyOn(store, 'hydrateTab').mockResolvedValue(undefined)
  const load = vi.spyOn(catalog, 'loadProduct')
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: WorkflowView }] })
  await router.push(`/?tab=${tab}`)
  const wrapper = shallowMount(WorkflowView, {
    attachTo: document.body,
    global: {
      plugins: [pinia, router],
      stubs: { WorkspacePage: false, LibraryPanel: false, DraftWorkspacePanel: false, ProductVideoPanel: false,
        ProductImageEditorPanel: false, ImagePoolPanel: false, DraftImageWorkbench: false, DraftRegionVideos: false,
        ProductVideoCard: false, SourceVideoCard: false, WorkspaceTable: false, PageSaveButton: false },
    },
  })
  await flushPromises()
  const library = tab === 'library' ? wrapper.getComponent(LibraryPanel) : null
  async function select(index: number) {
    await library!.findAll('button[title="编辑商品"]')[index].trigger('click')
    await flushPromises()
  }
  return { wrapper, store, library: library!, load, select }
}
afterEach(() => vi.restoreAllMocks())

it.each(['正常返回', '请求失败', '返回上一件商品'])('打开第一件，再点第二件：%s', async scenario => {
  const { wrapper, library, load, select } = await setup()
  try {
    expect(library.get('section').isVisible()).toBe(true)
    load.mockResolvedValueOnce(response('first'))
    await select(0)
    expect(wrapper.getComponent(ProductEditorPanel).props('product').productId).toBe('first')
    expect(wrapper.get('[data-testid="product-editor-back"]').text()).toContain('返回采集箱')
    expect(library.get('section').isVisible()).toBe(false)
    await wrapper.get('[data-testid="product-editor-back"]').trigger('click')
    expect(wrapper.findComponent(ProductEditorPanel).exists()).toBe(false)
    expect(library.get('section').isVisible()).toBe(true)
    if (scenario === '请求失败') load.mockRejectedValueOnce(new Error('连接超时'))
    else load.mockResolvedValueOnce(response(scenario === '正常返回' ? 'second' : 'first'))
    await select(1)
    expect(load).toHaveBeenLastCalledWith('second', rows[1].productFilePath)
    if (scenario === '正常返回') {
      expect(wrapper.getComponent(ProductEditorPanel).props('product').productId).toBe('second')
    } else {
      expect(wrapper.findComponent(ProductEditorPanel).exists()).toBe(false)
      expect(library.text()).toContain(scenario === '请求失败' ? '连接超时' : '商品不一致')
    }
  } finally { wrapper.unmount() }
})

it('先前的读取晚返回时仍显示最近选择的商品', async () => {
  const { wrapper, library, load } = await setup()
  try {
    let finishFirst!: (data: ReturnType<typeof response>) => void
    load.mockImplementationOnce(() => new Promise(resolve => { finishFirst = resolve }))
      .mockResolvedValueOnce(response('second'))
    library.vm.$emit('edit', rows[0])
    library.vm.$emit('edit', rows[1])
    await flushPromises()
    finishFirst(response('first'))
    await flushPromises()
    expect(wrapper.getComponent(ProductEditorPanel).props('product').productId).toBe('second')
  } finally { wrapper.unmount() }
})

it('草稿工作台原地替换视图，跳去补商品后可返回草稿再返回草稿箱', async () => {
  const { wrapper, store, load } = await setup('drafts')
  try {
    const draftItem = { draftId: 'draft-1', productId: 'first', platform: 'mercadolibre' as const }
    vi.spyOn(store, 'loadDraft').mockImplementation(async () => {
      store.currentDraft.draftId = 'draft-1'
      store.currentDraft.productId = 'first'
      store.currentDraft.platform = 'mercadolibre'
      return true
    })
    const draftBox = wrapper.getComponent(DraftBoxPanel)
    expect(draftBox.isVisible()).toBe(true)

    draftBox.vm.$emit('edit', draftItem, 'skus')
    await flushPromises()

    const draftWorkspace = wrapper.getComponent(DraftWorkspacePanel)
    expect(draftWorkspace.isVisible()).toBe(true)
    expect(draftBox.isVisible()).toBe(false)

    load.mockResolvedValueOnce(response('first'))
    wrapper.getComponent(DraftSkuPanel).vm.$emit('edit-product', 'sku-1')
    await flushPromises()

    expect(wrapper.getComponent(ProductEditorPanel).props('product').productId).toBe('first')
    expect(wrapper.get('[data-testid="product-editor-back"]').text()).toContain('返回草稿编辑')
    expect(draftWorkspace.isVisible()).toBe(false)
    expect(draftBox.isVisible()).toBe(false)

    await wrapper.get('[data-testid="product-editor-back"]').trigger('click')
    expect(wrapper.findComponent(ProductEditorPanel).exists()).toBe(false)
    expect(draftWorkspace.isVisible()).toBe(true)
    expect(draftBox.isVisible()).toBe(false)

    await draftWorkspace.findAll('button').find(b => b.text().includes('返回草稿箱'))!.trigger('click')
    expect(wrapper.findComponent(DraftWorkspacePanel).exists()).toBe(false)
    expect(draftBox.isVisible()).toBe(true)
  } finally { wrapper.unmount() }
})

it.each(['yandex', 'ozon', 'mercadolibre'] as const)('%s 草稿可制作视频，入池不触发草稿保存', async platform => {
  const { wrapper, store } = await setup('drafts')
  try {
    const draft = { draftId: 'draft-1', productId: 'first', platform }
    vi.spyOn(draftImagesApi, 'fetchDraftImageState').mockResolvedValue({ unchanged: true, batch: null } as never)
    vi.spyOn(store, 'loadDraft').mockImplementation(async () => {
      Object.assign(store.currentDraft, draft)
      store.currentDraftProductContext.productId = draft.productId
      store.currentDraftProductContext.videoPool = []
      return true
    })
    wrapper.getComponent(DraftBoxPanel).vm.$emit('edit', draft, 'text')
    await flushPromises()
    const workspace = wrapper.getComponent(DraftWorkspacePanel)
    await workspace.findAll('button[role="tab"]').find(tab => tab.text().includes('图片与视频'))!.trigger('click')
    await flushPromises()
    expect(workspace.get('[aria-label="图片与视频工具栏"]').text()).toContain('图集合成视频')
    const panel = workspace.get('[data-region="common"]')
    workspace.getComponent(ProductVideoPanel).vm.$emit('poolChange', {
      video_id: 'a', updated_at: '2026-12-17T00:00:00Z',
      video_pool: [{ id: 'a', filename: '演示.mp4', width: 1920, height: 1080,
        duration: 30, fps: 25, size_bytes: 600000, codec: 'h264' }],
    })
    await flushPromises()
    expect(store.currentDraftProductContext.updatedAt).toBe('2026-12-17T00:00:00Z')
    expect(store.currentDraft.videoAssetIds ?? []).toEqual([])
    expect(panel.text()).toContain('演示.mp4')
    const save = () => workspace.get('[data-testid="page-save-button"]')
    expect(save().attributes('disabled')).toBeDefined()
    if (platform !== 'yandex') {
      expect(panel.find('input[aria-label="随商品发布 演示.mp4"]').exists()).toBe(false)
      return
    }
    await panel.get('input[aria-label="随商品发布 演示.mp4"]').setValue(true)
    await flushPromises()
    expect(store.currentDraft.videoAssetIds).toEqual(['a'])
    expect(save().attributes('disabled')).toBeUndefined()
  } finally { wrapper.unmount() }
})

it('商品编辑与草稿编辑顶栏保存按钮在全部子页签常驻右上角并遵守脏状态禁用', async () => {
  const { wrapper, store, load, select } = await setup('library')
  try {
    load.mockResolvedValueOnce(response('first'))
    await select(0)
    const header = wrapper.get('section[aria-label="商品编辑工作台"] header.page-header-sticky')
    expect(header.get('[data-testid="page-save-button"]').text()).toBe('保存商品')
    expect(header.get('[data-testid="page-save-button"]').attributes('disabled')).toBeDefined()

    // 全部 4 个子页签（含图片与视频）均常驻顶栏「保存商品」按钮，未修改时禁用
    for (const label of ['规格与 SKU', '商品属性', '图片与视频', '基础资料']) {
      await header.findAll('button[role="tab"]').find(tab => tab.text().includes(label))!.trigger('click')
      expect(header.get('[data-testid="page-save-button"]').text()).toBe('保存商品')
      expect(header.get('[data-testid="page-save-button"]').attributes('disabled')).toBeDefined()
    }

    // 修改主档字段后启用保存按钮，切换至图片与视频页签仍保持启用
    await header.findAll('button[role="tab"]').find(tab => tab.text().includes('图片与视频'))!.trigger('click')
    expect(wrapper.get('section[aria-label="商品素材池"]').text()).toContain('上传或导入视频')
    store.product.name = '已修改标题'
    await flushPromises()
    expect(header.get('[data-testid="page-save-button"]').text()).toBe('保存商品')
    expect(header.get('[data-testid="page-save-button"]').attributes('disabled')).toBeUndefined()
  } finally { wrapper.unmount() }

  const draftEnv = await setup('drafts')
  try {
    vi.spyOn(draftImagesApi, 'fetchDraftImageState').mockResolvedValue({ unchanged: true, batch: null } as never)
    vi.spyOn(draftEnv.store, 'loadDraft').mockImplementation(async () => {
      draftEnv.store.currentDraft.draftId = 'draft-1'
      draftEnv.store.currentDraft.productId = 'first'
      draftEnv.store.currentDraft.platform = 'mercadolibre'
      draftEnv.store.currentDraft.title = '原标题'
      return true
    })
    draftEnv.wrapper.getComponent(DraftBoxPanel).vm.$emit('edit', { draftId: 'draft-1', productId: 'first', platform: 'mercadolibre' }, 'text')
    await flushPromises()

    const draftWorkspace = draftEnv.wrapper.getComponent(DraftWorkspacePanel)
    const saveBtn = () => draftWorkspace.get('[data-testid="page-save-button"]')
    const switchTab = async (label: string) => {
      await draftWorkspace.findAll('button[role="tab"]').find(tab => tab.text().includes(label))!.trigger('click')
      await flushPromises()
    }

    // 全部 6 个子页签均常驻顶栏「保存草稿」，未修改时禁用
    for (const label of ['编辑文本', '图片与视频', '类目/属性', 'SKU', '核价', '发布预检']) {
      await switchTab(label)
      expect(saveBtn().text()).toBe('保存草稿')
      expect(saveBtn().attributes('disabled')).toBeDefined()
    }

    // 调整核价费用参数会启用顶栏「保存草稿」，与应用售价后同步重置脏态一致
    await switchTab('核价')
    draftEnv.store.pricingInput.domesticFreightCny = 12
    await flushPromises()
    expect(saveBtn().attributes('disabled')).toBeUndefined()

    const appliedDraft = structuredClone(JSON.parse(JSON.stringify(draftEnv.store.currentDraft)))
    appliedDraft.updatedAt = 'v-applied'
    appliedDraft.pricing = { common: { domestic_freight_cny: 12 } }
    vi.spyOn(draftEnv.store, 'applyPrice').mockImplementation(async () => {
      draftEnv.store.currentDraft.pricing = appliedDraft.pricing
      draftEnv.store.currentDraft.updatedAt = appliedDraft.updatedAt
      return { applied: true, savedDraft: appliedDraft }
    })
    draftEnv.wrapper.getComponent(PricingPanel).vm.$emit('apply')
    await flushPromises()
    expect(saveBtn().attributes('disabled')).toBeDefined()

    // 修改草稿文本后，在图片/预检等任意页签均启用「保存草稿」，点击后显示保存中并在顶栏展示「草稿已保存」
    draftEnv.store.currentDraft.title = '新标题'
    await flushPromises()
    await switchTab('图片与视频')
    expect(saveBtn().text()).toBe('保存草稿')
    expect(saveBtn().attributes('disabled')).toBeUndefined()

    let resolveDraftSave!: (ok: boolean) => void
    vi.spyOn(draftEnv.store, 'saveCurrentDraft').mockImplementationOnce(() => new Promise(resolve => { resolveDraftSave = resolve }))
    await saveBtn().trigger('click')
    await flushPromises()
    expect(saveBtn().text()).toBe('保存中…')
    expect(saveBtn().attributes('aria-busy')).toBe('true')
    draftEnv.store.currentDraft = { ...structuredClone(JSON.parse(JSON.stringify(draftEnv.store.currentDraft))), updatedAt: 'v-saved' }
    resolveDraftSave(true)
    await flushPromises()
    expect(saveBtn().text()).toBe('保存草稿')
    expect(saveBtn().attributes('disabled')).toBeDefined()
    expect(draftWorkspace.get('[data-testid="page-save-feedback"]').text()).toBe('草稿已保存')

    draftEnv.store.currentDraft.title = '再改一次'
    await flushPromises()
    expect(draftWorkspace.find('[data-testid="page-save-feedback"]').exists()).toBe(false)
  } finally { draftEnv.wrapper.unmount() }
})

it('授权配置页透传全局错误与 storeSaving，避免保存功能绑定或授权失败时静默无提示', async () => {
  const { wrapper } = await setup('auth')
  const activity = useWorkflowActivityStore()
  try {
    activity.setError('保存功能绑定失败：桌面未连接')
    await flushPromises()
    const authStub = wrapper.get('auth-settings-panel-stub')
    expect(authStub.attributes('error')).toBe('保存功能绑定失败：桌面未连接')
  } finally { wrapper.unmount() }
})

it('核价错误仅在核价页展示，不串扰其他草稿页签、商品编辑或列表页；草稿保存错误在全部页签可见且可关闭', async () => {
  const { wrapper, store, load } = await setup('drafts')
  const activity = useWorkflowActivityStore()
  try {
    vi.spyOn(draftImagesApi, 'fetchDraftImageState').mockResolvedValue({ unchanged: true, batch: null } as never)
    vi.spyOn(store, 'loadDraft').mockImplementation(async () => {
      store.currentDraft.draftId = 'draft-1'
      store.currentDraft.productId = 'first'
      store.currentDraft.platform = 'yandex'
      store.currentDraft.title = '测试草稿'
      return true
    })
    wrapper.getComponent(DraftBoxPanel).vm.$emit('edit', { draftId: 'draft-1', productId: 'first', platform: 'yandex' }, 'pricing')
    await flushPromises()

    const draftWorkspace = wrapper.getComponent(DraftWorkspacePanel)
    const switchTab = async (label: string) => {
      await draftWorkspace.findAll('button[role="tab"]').find(tab => tab.text().includes(label))!.trigger('click')
      await flushPromises()
    }

    // 核价错误仅传入 PricingPanel，不出现在 DraftWorkspacePanel 顶栏
    activity.setError('部分 SKU 的采购成本或包装资料缺失。', 'draft:draft-1:pricing')
    await flushPromises()
    expect(wrapper.getComponent(PricingPanel).props('error')).toBe('部分 SKU 的采购成本或包装资料缺失。')
    expect(draftWorkspace.props('errorMessage')).toBe('')

    // 切换到「编辑文本」时自动清理错误；即使异步晚到写入 pricing 作用域也不会泄漏到其他页签
    await switchTab('编辑文本')
    expect(activity.error).toBe('')
    activity.setError('部分 SKU 的采购成本或包装资料缺失。', 'draft:draft-1:pricing')
    await flushPromises()
    expect(draftWorkspace.props('errorMessage')).toBe('')

    // 跳转到商品编辑页也不会携带核价错误
    await switchTab('核价')
    activity.setError('部分 SKU 的采购成本或包装资料缺失。', 'draft:draft-1:pricing')
    await flushPromises()
    load.mockResolvedValueOnce(response('first'))
    wrapper.getComponent(PricingPanel).vm.$emit('edit-product', 'sku-1')
    await flushPromises()
    expect(wrapper.find('section[aria-label="商品编辑工作台"] [role="alert"]').exists()).toBe(false)

    await wrapper.get('[data-testid="product-editor-back"]').trigger('click')
    await flushPromises()

    // 在「核价」页触发普通保存草稿失败时，错误展示在 DraftWorkspacePanel 下方且不劫持 PricingPanel
    activity.setError('草稿保存失败：网络异常')
    await flushPromises()
    expect(draftWorkspace.props('errorMessage')).toBe('草稿保存失败：网络异常')
    expect(wrapper.getComponent(PricingPanel).props('error')).toBe('')

    await draftWorkspace.get('button[aria-label="关闭错误提示"]').trigger('click')
    await flushPromises()
    expect(activity.error).toBe('')

    // 关闭草稿工作台后不把错误带回草稿箱
    activity.setError('草稿页错误')
    await flushPromises()
    await draftWorkspace.findAll('button').find(b => b.text().includes('返回草稿箱'))!.trigger('click')
    await flushPromises()
    expect(wrapper.getComponent(DraftBoxPanel).props('error')).toBe('')
  } finally { wrapper.unmount() }
})

it('商品素材池与页签直接展示待导入采集视频，导入后原地变为正式视频卡片', async () => {
  const { apiClient } = await import('@/api/client')
  const { wrapper, load, select } = await setup('library')
  const sourceUrl = 'https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/5001.mp4'
  const res = response('first')
  res.product.source.sourceVideos = [{ url: sourceUrl, cover_url: 'https://img.alicdn.com/c5001.jpg', title: '防滑实测', position: 'main' }]
  res.product.source.videoPool = []
  const importedAsset = {
    id: 'f'.repeat(64), filename: '防滑实测.mp4', width: 1080, height: 1080,
    size_bytes: 520000, duration: 20, fps: 25, codec: 'h264', source_url: sourceUrl,
  }
  let resolveImport!: (value: unknown) => void
  const post = vi.spyOn(apiClient, 'post').mockImplementationOnce(
    () => new Promise(resolve => { resolveImport = resolve }),
  )
  try {
    load.mockResolvedValueOnce(res)
    await select(0)
    const header = wrapper.get('section[aria-label="商品编辑工作台"] header.page-header-sticky')
    const mediaTab = header.findAll('button[role="tab"]').find(tab => tab.text().includes('图片与视频'))!
    expect(mediaTab.text()).toContain('1')
    await mediaTab.trigger('click')
    await flushPromises()

    const poolSection = wrapper.get('section[aria-label="商品素材池"]')
    expect(poolSection.text()).toContain('0 张图片 · 1 个视频（1 个待导入）')
    const sourceCard = poolSection.get(`[data-source-video-url="${sourceUrl}"]`)
    expect(sourceCard.text()).toContain('防滑实测')
    expect(sourceCard.text()).toContain('采集视频 · 待导入')

    // 来源筛选「视频」可直接筛出待导入采集视频
    await poolSection.get('select[aria-label="素材来源"]').setValue('video')
    await flushPromises()
    expect(poolSection.find(`[data-source-video-url="${sourceUrl}"]`).exists()).toBe(true)

    // 点击卡片「导入素材池」后不弹窗阻挡，直接在卡片上显示蒙层进度条，完成后原地替换为正式视频卡
    await sourceCard.findAll('button').find(btn => btn.text().includes('导入素材池'))!.trigger('click')
    await flushPromises()
    expect(wrapper.find('dialog[open]').exists()).toBe(false)
    expect(sourceCard.get('[data-testid="video-progress-overlay"]').text()).toContain('正在登记视频任务')

    resolveImport({ data: { video_id: importedAsset.id, video_pool: [importedAsset], updated_at: '2026-12-21T00:00:00Z' } })
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/video-pool/import-source', {
      product_id: 'first',
      source_url: sourceUrl,
      audio_mode: 'keep',
    })
    expect(poolSection.find(`[data-source-video-url="${sourceUrl}"]`).exists()).toBe(false)
    expect(poolSection.get(`[data-video-id="${importedAsset.id}"]`).text()).toContain('防滑实测.mp4')
    expect(poolSection.text()).toContain('0 张图片 · 1 个视频')
    expect(poolSection.text()).not.toContain('待导入')
    expect(mediaTab.text()).toContain('1')
  } finally {
    post.mockRestore()
    wrapper.unmount()
  }
})

it('采集箱视频卡片导入或移除失败时，错误直接显示在对应卡片上而不在顶部扩散', async () => {
  const { apiClient } = await import('@/api/client')
  const { wrapper, load, select } = await setup('library')
  const sourceUrl = 'https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/5002.mp4'
  const importedAsset = {
    id: 'e'.repeat(64), filename: '演示失败重试.mp4', width: 1080, height: 1080,
    size_bytes: 520000, duration: 20, fps: 25, codec: 'h264', source_url: sourceUrl,
  }
  const res = response('first')
  res.product.source.sourceVideos = [{ url: sourceUrl, cover_url: 'https://img.alicdn.com/c5002.jpg', title: '演示失败重试', position: 'main' }]
  res.product.source.videoPool = []
  const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true)
  const post = vi.spyOn(apiClient, 'post')
    .mockRejectedValueOnce(new Error('视频域名解析到 198.18.0.0/15 保留地址，已在发送前拦截'))
    .mockResolvedValueOnce({ data: { video_id: importedAsset.id, video_pool: [importedAsset], updated_at: '2026-12-22T00:00:00Z' } })
    .mockRejectedValueOnce(new Error('视频仍被草稿引用，请先移出草稿并保存'))
  try {
    load.mockResolvedValueOnce(res)
    await select(0)
    const header = wrapper.get('section[aria-label="商品编辑工作台"] header.page-header-sticky')
    await header.findAll('button[role="tab"]').find(tab => tab.text().includes('图片与视频'))!.trigger('click')
    await flushPromises()

    const poolSection = wrapper.get('section[aria-label="商品素材池"]')
    const sourceCard = poolSection.get(`[data-source-video-url="${sourceUrl}"]`)
    await sourceCard.findAll('button').find(btn => btn.text().includes('导入素材池'))!.trigger('click')
    await flushPromises()

    // 错误直接展示在对应源视频卡片内，且不再向商品素材池顶部输出全局红字
    const cardError = sourceCard.get('[data-testid="video-card-error"]')
    expect(cardError.text()).toContain('198.18.0.0/15')
    expect(sourceCard.text()).toContain('导入失败')
    expect(sourceCard.text()).toContain('重试导入')
    expect(poolSection.findAll('[role="alert"]')).toHaveLength(1)

    // 关闭错误提示后卡片恢复默认态
    await cardError.get('button[aria-label="关闭导入错误提示"]').trigger('click')
    await flushPromises()
    expect(sourceCard.find('[data-testid="video-card-error"]').exists()).toBe(false)

    // 再次点击导入成功，卡片原地替换为正式视频卡
    await sourceCard.findAll('button').find(btn => btn.text().includes('导入素材池'))!.trigger('click')
    await flushPromises()
    const videoCard = poolSection.get(`[data-video-id="${importedAsset.id}"]`)

    // 正式视频卡移除失败时，错误同样原位显示在对应视频卡片上
    await videoCard.findAll('button').find(btn => btn.text().includes('移除视频'))!.trigger('click')
    await flushPromises()
    expect(videoCard.get('[data-testid="video-card-error"]').text()).toContain('视频仍被草稿引用')
    expect(poolSection.findAll('[role="alert"]')).toHaveLength(1)
  } finally {
    confirmSpy.mockRestore()
    post.mockRestore()
    wrapper.unmount()
  }
})
