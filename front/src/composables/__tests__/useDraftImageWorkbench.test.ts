import { effectScope, nextTick, ref } from 'vue'
import { flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createEmptyDraftDetail, createEmptyDraftProductContext, createEmptyProduct } from '@/constants/initialState'
import { confirmKeepDraftImages, fetchDraftImageState, generateDraftImageSet, planDraftImageSet, processDraftImages, resetDraftImages, type DraftImageState, type ImageSetPlan } from '@/api/draftImages'
import { saveDraft, uploadImages } from '@/api/workflow/catalog'
import type { DraftMutationResponse } from '@/api/workflow/normalizers'
import type { ImageBatchSnapshot } from '@/api/imageBatches'
import type { DraftProductContext, ProductSku } from '@/types/workflow'
import { useDraftImageWorkbench } from '../useDraftImageWorkbench'
import { setOperationAvailability } from '@/utils/desktop'
import { launchDesktop } from '@/utils/desktopHandoff'

vi.mock('@/utils/desktopHandoff', async importOriginal => {
  const actual = await importOriginal<typeof import('@/utils/desktopHandoff')>()
  return { ...actual, launchDesktop: vi.fn() }
})

vi.mock('@/api/draftImages', () => ({ fetchDraftImageState: vi.fn(), processDraftImages: vi.fn(), planDraftImageSet: vi.fn(), generateDraftImageSet: vi.fn(), confirmKeepDraftImages: vi.fn(), resetDraftImages: vi.fn() }))
vi.mock('@/api/workflow/catalog', () => ({ saveDraft: vi.fn(), uploadImages: vi.fn() }))
vi.mock('@/services/withAiConversation', () => ({
  withAiConversation: (_title: string, execute: (id: string) => Promise<unknown>) => execute('conversation-image-test'),
}))
const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value))
const scopes: ReturnType<typeof effectScope>[] = []
function fixture(hasUnsavedChanges = () => false) {
  const draft = ref(createEmptyDraftDetail())
  draft.value.draftId = 'd'; draft.value.productId = 'p'; draft.value.updatedAt = 'v1'
  draft.value.images = [{ assetId: 'common', role: 'main', order: 0 }, { assetId: 'shared', role: 'detail', order: 1 }]
  draft.value.skuItems = [{ sku_id: 'red', selected: true, overrides: { image_asset_id: 'shared' }, pricing: { applied: true }, sku: 'R', stock: '2', attributes_by_target: {}, publications: {} }]
  const product = ref(createEmptyProduct())
  product.value.productId = 'p'
  const productContext = ref({ ...createEmptyDraftProductContext(), productId: 'p' })
  const active = ref(true)
  const response = (value = draft.value, batch: ImageBatchSnapshot | null = null): DraftImageState => ({
    draft: clone(value), product: clone(product.value), productContext: undefined,
    imagePool: clone(product.value.source.imagePool), productsIndex: [], draftsIndex: [], ok: true, batch,
  }) as unknown as DraftImageState
  vi.mocked(fetchDraftImageState).mockImplementation(async () => response())
  vi.mocked(saveDraft).mockImplementation(async next => ({ ...response(next), draft: { ...clone(next), updatedAt: 'saved' } } as DraftMutationResponse))
  const save = vi.fn(async () => true)
  const scope = effectScope(); scopes.push(scope)
  const work = scope.run(() => useDraftImageWorkbench({ draft, productContext, active, save, hasUnsavedChanges,
    accept: result => { if (result.draft) draft.value = result.draft; if ('product' in result) product.value = result.product },
  }))!
  return { draft, product, productContext, active, response, work, save }
}
function batch(terminal = false): ImageBatchSnapshot {
  return { conversation_id: 'batch', draft_id: 'd', product_id: 'p', prompt: '修改', created_at: '', updated_at: '',
    total: 2, queued: 0, running: terminal ? 0 : 2, success: terminal ? 1 : 0, failed: terminal ? 1 : 0,
    completed: terminal ? 2 : 0, terminal,
    items: ['common', 'shared'].map((id, index) => ({ index, source_id: id, source_url: '', status: terminal ? index ? 'failed' : 'success' : 'running',
      error: terminal && index ? '服务繁忙' : '', outcome_unknown: false, result_urls: terminal && !index ? ['/result.png'] : [], started_at: '', finished_at: '' })),
  }
}
beforeEach(() => {
  vi.useFakeTimers(); vi.resetAllMocks()
  const values = new Map<string, string>()
  vi.stubGlobal('localStorage', { getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key), clear: () => values.clear() })
})
afterEach(() => { scopes.forEach(scope => scope.stop()); scopes.length = 0; vi.clearAllTimers(); vi.useRealTimers(); vi.unstubAllGlobals() })

describe('图片工作台操作与恢复', () => {
  it('当前端不能修图时可读原任务，翻译、编辑和重做均不保存草稿或创建批次', async () => {
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: [], desktop_reason: '需要桌面端', blocked_use_cases: { 'image.translate': 'Gemini Canvas 需要桌面端' } })
    const { work, save } = fixture()
    await flushPromises()
    await work.start('translate', ['common'])
    await work.start('edit', ['common'], '修图')
    await work.generateSet(undefined, 'v1', ['page-1'])
    expect(work.notice.value).toContain('Gemini Canvas')
    expect(fetchDraftImageState).toHaveBeenCalled()
    expect(save).not.toHaveBeenCalled()
    expect(processDraftImages).not.toHaveBeenCalled()
    expect(generateDraftImageSet).not.toHaveBeenCalled()
  })
  it('已确认的翻译遇到版本变化或已有其他批次时停止，并说明原因', async () => {
    window.championDesktop = { localOperations: true, openLicenses: vi.fn() }
    try {
      const { work, save, draft } = fixture()
      await flushPromises()
      await work.resumeTranslation(['common'], 'draft_images_web', 'v0')
      expect(work.notice.value).toContain('草稿已更新')
      work.batch.value = batch()
      await work.resumeTranslation(['common'], 'draft_images_web', draft.value.updatedAt)
      expect(work.notice.value).toContain('已有操作进行中')
      expect(save).not.toHaveBeenCalled()
      expect(processDraftImages).not.toHaveBeenCalled()
    } finally { delete window.championDesktop }
  })
  it('只生成 SKU 图可独立提交，空选择不会创建方案', async () => {
    const { work, draft, save } = fixture()
    await flushPromises()
    await work.planSet([], undefined, '', [])
    expect(save).not.toHaveBeenCalled()
    await work.planSet([], undefined, '统一光线', ['red'])
    expect(save).toHaveBeenCalledOnce()
    expect(planDraftImageSet).toHaveBeenCalledWith(draft.value, [], undefined, '统一光线', ['red'], {})
  })
  it('套图先保存后组装，生成完成仍保留旧引用；采用与撤销只修改共用图', async () => {
    const { work, draft, response, save } = fixture()
    await flushPromises()
    const plan: ImageSetPlan = { style: '简洁留白', pages: [
      { key: 'common', title: '主图', role: 'main', prompt: '商品展示', source_image_ids: ['common'] },
      { key: 'shared', title: '细节', role: 'detail', prompt: '材质展示', source_image_ids: ['shared'] },
    ] }
    vi.mocked(planDraftImageSet).mockResolvedValue({ ok: true, plan, updated_at: 'v1' })
    expect((await work.planSet(['common', 'shared'], 2, '明亮'))?.plan).toEqual(plan)
    expect(save).toHaveBeenCalledOnce()
    expect(planDraftImageSet).toHaveBeenCalledWith(draft.value, ['common', 'shared'], 2, '明亮', [], {})
    const active = { ...batch(), image_set: plan }
    vi.mocked(generateDraftImageSet).mockResolvedValue(response(draft.value, active))
    await work.generateSet(plan, 'v1')
    expect(work.busy.value).toBe(true)
    const completed = { ...batch(true), image_set: plan }
    completed.items[0].result_asset_ids = ['result']
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(draft.value, completed))
    await vi.advanceTimersByTimeAsync(1000)
    expect(draft.value.images.map(image => image.assetId)).toEqual(['common', 'shared'])
    expect(work.undoLabel.value).toBe('')
    const skus = clone(draft.value.skuItems)
    await work.applySet([{ assetId: 'result', role: 'main', order: 0 }])
    expect(draft.value.images.map(image => image.assetId)).toEqual(['result'])
    expect(draft.value.skuItems).toEqual(skus)
    await work.undo()
    expect(draft.value.images.map(image => image.assetId)).toEqual(['common', 'shared'])
    expect(draft.value.skuItems).toEqual(skus)
    expect(generateDraftImageSet).toHaveBeenCalledTimes(1)
    await work.applySet([{ assetId: 'foreign', role: 'main', order: 0 }])
    expect(draft.value.images.map(image => image.assetId)).toEqual(['common', 'shared'])
  })
  it('套图提交超时只恢复原任务，单张重做携带原批次与页面', async () => {
    const { work, draft, response } = fixture()
    await flushPromises()
    const plan: ImageSetPlan = { style: '简洁', pages: [
      { key: 'main', title: '主图', role: 'main', prompt: '主图', source_image_ids: ['common'] },
      { key: 'detail', title: '细节', role: 'detail', prompt: '细节', source_image_ids: ['shared'] },
    ] }
    vi.mocked(generateDraftImageSet).mockRejectedValueOnce(new Error('timeout'))
    await work.generateSet(plan)
    const requestId = localStorage.getItem('draft-image-request:d')
    expect(requestId).toBeTruthy()
    expect(work.busy.value).toBe(true)
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(draft.value, { ...batch(true), image_set: plan, conversation_id: requestId! }))
    await vi.advanceTimersByTimeAsync(1000)
    vi.mocked(generateDraftImageSet).mockResolvedValue(response(draft.value, { ...batch(), image_set: plan }))
    await work.generateSet(undefined, draft.value.updatedAt, ['detail'])
    expect(generateDraftImageSet).toHaveBeenLastCalledWith(draft.value, expect.any(String), {
      updatedAt: draft.value.updatedAt, plan: undefined, baseRequestId: requestId, retryPageIds: ['detail'],
    }, 'conversation-image-test')
    expect(generateDraftImageSet).toHaveBeenCalledTimes(2)
  })
  it('共用与 SKU 图同次采用并撤销；失败规格保留原图，SKU 结果不能混入共用图', async () => {
    const { work, draft } = fixture()
    await flushPromises()
    draft.value.skuItems.push({ ...clone(draft.value.skuItems[0]), sku_id: 'pink', overrides: { image_asset_id: 'pink-original' } })
    const initial = clone(draft.value)
    const plan: ImageSetPlan = { style: '统一风格', pages: [
      { key: 'common', title: '共用主图', role: 'main', prompt: '主图', source_image_ids: ['common'] },
      { key: 'shared', title: '共用细节', role: 'detail', prompt: '细节', source_image_ids: ['shared'] },
      { key: 'red-page', title: '红色款', role: 'main', prompt: '红色款主图', source_image_ids: ['shared'], scope: 'sku', sku_ids: ['red'] },
      { key: 'pink-page', title: '粉色款', role: 'main', prompt: '粉色款主图', source_image_ids: ['pink-original'], scope: 'sku', sku_ids: ['pink'] },
    ] }
    const completed = { ...batch(true), image_set: plan }
    completed.items[0].result_asset_ids = ['common-result']
    completed.items.push({ ...completed.items[0], index: 2, source_id: 'red-page', result_asset_ids: ['red-result'] },
      { ...completed.items[1], index: 3, source_id: 'pink-page' })
    work.batch.value = completed
    await work.applySet([{ assetId: 'red-result', role: 'main', order: 0 }])
    expect(saveDraft).not.toHaveBeenCalled()
    await work.applySet([{ assetId: 'common-result', role: 'main', order: 0 }], ['red-page'])
    expect(saveDraft).toHaveBeenCalledTimes(1)
    expect(draft.value.images.map(ref => ref.assetId)).toEqual(['common-result'])
    expect(draft.value.skuItems.map(row => row.overrides.image_asset_id)).toEqual(['red-result', 'pink-original'])
    expect(draft.value.skuItems[0].pricing).toEqual(initial.skuItems[0].pricing)
    await work.undo()
    expect(draft.value.images).toEqual(initial.images)
    expect(draft.value.skuItems).toEqual(initial.skuItems)
    await work.redo()
    expect(draft.value.skuItems[0].overrides.image_asset_id).toBe('red-result')
    expect(generateDraftImageSet).not.toHaveBeenCalled()
    await work.undo()
    await work.applySet([], ['red-page'])
    expect(draft.value.images).toEqual(initial.images)
    expect(draft.value.skuItems[0].overrides.image_asset_id).toBe('red-result')
    const saves = vi.mocked(saveDraft).mock.calls.length
    await work.applySet([], ['pink-page'])
    expect(saveDraft).toHaveBeenCalledTimes(saves)
  })
  it('移出仅保存共用引用，撤销重做不改 SKU、商品或核价；新操作清空重做', async () => {
    const { work, draft, product } = fixture()
    await flushPromises()
    const beforeProduct = clone(product.value)
    await work.remove(['shared'])
    expect(draft.value.images.map(image => image.assetId)).toEqual(['common'])
    expect(draft.value.skuItems[0].overrides.image_asset_id).toBe('shared')
    expect(work.undoLabel.value).toBe('移出 1 张共用图')
    await work.undo()
    expect(draft.value.images.map(image => image.assetId)).toEqual(['common', 'shared'])
    await work.redo()
    expect(draft.value.images.map(image => image.assetId)).toEqual(['common'])
    await work.undo()
    await work.reorder(['shared', 'common'])
    expect(draft.value.images).toEqual([{ assetId: 'shared', role: 'main', order: 0 }, { assetId: 'common', role: 'detail', order: 1 }])
    expect(work.redoLabel.value).toBe('')
    expect(draft.value.skuItems[0].pricing.applied).toBe(true)
    expect(product.value).toEqual(beforeProduct)
    expect(processDraftImages).not.toHaveBeenCalled()
  })
  it('一次部分成功算一步；重做恢复已生成引用，二次处理发送当前图片', async () => {
    const { work, draft, response } = fixture()
    await flushPromises()
    vi.mocked(processDraftImages).mockResolvedValue(response(draft.value, batch()))
    await work.start('edit', ['common', 'shared'], '修改标题')
    expect(work.busy.value).toBe(true)
    await work.start('edit', ['shared'], '不应提交')
    await work.remove(['shared'])
    expect(processDraftImages).toHaveBeenCalledTimes(1)
    const updated = clone(draft.value)
    updated.images[0].assetId = 'result'
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(updated, batch(true)))
    await vi.advanceTimersByTimeAsync(1000)
    expect(work.busy.value).toBe(false)
    expect(draft.value.images.map(image => image.assetId)).toEqual(['result', 'shared'])
    expect(work.undoLabel.value).toBe('AI 修改 2 张')
    await work.undo()
    expect(draft.value.images.map(image => image.assetId)).toEqual(['common', 'shared'])
    await work.redo()
    expect(draft.value.images.map(image => image.assetId)).toEqual(['result', 'shared'])
    expect(processDraftImages).toHaveBeenCalledTimes(1)
    vi.mocked(processDraftImages).mockResolvedValue(response(draft.value, { ...batch(), conversation_id: 'second' }))
    await work.start('edit', ['result'], '再次修改')
    expect(vi.mocked(processDraftImages).mock.calls[1][2]).toEqual(['result'])
    expect(work.redoLabel.value).toBe('')
  })
  it('超时与查询失败保持原任务，不重新提交；刷新按草稿恢复查询', async () => {
    const { work, draft, response, active } = fixture()
    await flushPromises()
    vi.mocked(processDraftImages).mockRejectedValue(new Error('timeout'))
    await work.start('translate', ['common'])
    expect(work.busy.value).toBe(true)
    expect(work.notice.value).toContain('尚未确认')
    const requestId = localStorage.getItem('draft-image-request:d')
    expect(requestId).toBeTruthy()
    vi.mocked(fetchDraftImageState).mockRejectedValueOnce(new Error('offline'))
    await vi.advanceTimersByTimeAsync(1000)
    expect(work.busy.value).toBe(true)
    expect(work.notice.value).toContain('重新连接')
    active.value = false; await nextTick()
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(draft.value, { ...batch(), conversation_id: requestId! }))
    active.value = true; await flushPromises()
    expect(fetchDraftImageState).toHaveBeenLastCalledWith('d', requestId, draft.value.updatedAt)
    expect(work.busy.value).toBe(true)
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(draft.value, { ...batch(true), conversation_id: requestId! }))
    await vi.advanceTimersByTimeAsync(2000)
    expect(work.busy.value).toBe(false)
    expect(localStorage.getItem('draft-image-request:d')).toBeNull()
    expect(processDraftImages).toHaveBeenCalledTimes(1)
    expect(work.undoLabel.value).toBe('') // 重新打开的历史边界不冒充旧操作可撤销。
  })
  it('全部失败不把外部引用变化记录成本批次可撤销的结果', async () => {
    const { work, draft, response } = fixture()
    await flushPromises()
    vi.mocked(processDraftImages).mockResolvedValue(response(draft.value, batch()))
    await work.start('edit', ['common'], '修改')
    const external = clone(draft.value); external.images[0].assetId = 'external'
    const failed = batch(true); failed.success = 0; failed.failed = 2
    failed.items.forEach(item => { item.status = 'failed'; item.result_urls = [] })
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(external, failed))
    await vi.advanceTimersByTimeAsync(1000)
    expect(work.undoLabel.value).toBe('')
    expect(draft.value.images[0].assetId).toBe('external')
  })
  it('预检失败后展示原因并恢复手动提交', async () => {
    const { work, response, active } = fixture()
    await flushPromises()
    active.value = false; await nextTick()
    const failed = batch(true)
    Object.assign(failed, { failed: 2, success: 0 })
    for (const item of failed.items) Object.assign(item, { status: 'failed', error: '未检测到 Canvas 应用预览', result_urls: [] })
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(undefined, failed))
    active.value = true; await flushPromises()
    expect(work.notice.value).toContain('2 张尚未执行。未检测到 Canvas 应用预览')
    expect(work.busy.value).toBe(false)
    expect(processDraftImages).not.toHaveBeenCalled()
  })
  it('终态含未知结果时释放草稿，刷新不重发，手动选择后可重新翻译', async () => {
    const { work, response, active } = fixture()
    await flushPromises()
    active.value = false; await nextTick()
    localStorage.setItem('draft-image-request:d', 'batch')
    const unknown = batch(true); unknown.items[1].outcome_unknown = true
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(undefined, unknown))
    active.value = true; await flushPromises()
    expect(work.busy.value).toBe(false)
    expect(work.notice.value).toContain('待核对')
    expect(localStorage.getItem('draft-image-request:d')).toBeNull()
    vi.mocked(fetchDraftImageState).mockClear()
    await vi.advanceTimersByTimeAsync(5000)
    expect(fetchDraftImageState).not.toHaveBeenCalled()
    expect(processDraftImages).not.toHaveBeenCalled()
    vi.mocked(processDraftImages).mockResolvedValue(response(undefined, batch()))
    await work.start('translate', ['shared'])
    expect(processDraftImages).toHaveBeenCalledOnce()
    expect(work.busy.value).toBe(true)
  })
  it('草稿切换使旧异步响应失效并清空历史', async () => {
    const { work, draft, response } = fixture()
    await flushPromises()
    await work.remove(['shared'])
    let resolve!: (value: DraftImageState) => void
    vi.mocked(processDraftImages).mockImplementation(() => new Promise(done => { resolve = done }))
    const running = work.start('edit', ['common'], '修改')
    await flushPromises()
    const old = response(draft.value, batch())
    draft.value = { ...clone(draft.value), draftId: 'another', images: [] }
    await flushPromises()
    resolve(old); await running
    expect(draft.value.draftId).toBe('another')
    expect(draft.value.images).toEqual([])
    expect(work.undoLabel.value).toBe('')
  })
  it('撤销保存失败不误报成功；回执丢失时以重新读取结果为准', async () => {
    const { work, draft, response } = fixture()
    await flushPromises()
    await work.remove(['shared'])
    const saved = clone(draft.value)
    vi.mocked(saveDraft).mockRejectedValueOnce(new Error('保存超时'))
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(saved))
    await work.undo()
    expect(draft.value.images.map(image => image.assetId)).toEqual(['common'])
    expect(work.notice.value).toContain('已重新读取')
    expect(work.notice.value).not.toContain('已撤销')
    expect(work.undoLabel.value).toBe('')
    expect(work.redoLabel.value).toBe('')
  })
  it('添加共用图片可撤销，刷新/重新打开不会保留误报的撤销状态', async () => {
    const { work, draft, active } = fixture()
    await flushPromises()
    await work.add(['new'])
    expect(draft.value.images.at(-1)?.assetId).toBe('new')
    await work.undo()
    expect(draft.value.images.map(image => image.assetId)).toEqual(['common', 'shared'])
    await work.redo()
    active.value = false; await nextTick(); active.value = true; await flushPromises()
    expect(work.undoLabel.value).toBe('')
    expect(draft.value.images.at(-1)?.assetId).toBe('new')
  })
  it('上传只加入本次回执的资产，不把另一任务新增的图片混入共用图', async () => {
    vi.useRealTimers()
    const { work, draft, response } = fixture()
    await flushPromises()
    vi.mocked(uploadImages).mockResolvedValue({ ...response(), raw: { uploaded_image_ids: ['uploaded'] },
      imagePool: [{ id: 'uploaded' }, { id: 'another-draft-result' }] as DraftImageState['imagePool'] })
    await work.upload([new File(['test'], 'example.png', { type: 'image/png' })])
    expect(draft.value.images.map(image => image.assetId)).toEqual(['common', 'shared', 'uploaded'])
  })
  it('保存前置失败时不提交图片任务', async () => {
    const { work, save } = fixture()
    await flushPromises()
    save.mockResolvedValue(false)
    await work.start('translate', ['common'])
    expect(processDraftImages).not.toHaveBeenCalled()
    expect(work.notice.value).toContain('尚未开始处理')
  })
  it('交接桌面后网页持续跟随原请求：等待期间不显示旧批次失败文案，桌面创建任务后展示新进度', async () => {
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: ['image.translate'], desktop_reason: '', blocked_use_cases: {} })
    const { work, draft, response } = fixture()
    await flushPromises()
    const oldFailed = batch(true); oldFailed.conversation_id = 'old-translate'
    oldFailed.items.forEach(item => Object.assign(item, { status: 'failed', error: '桌面连接已断开', started_at: '' }))
    work.batch.value = oldFailed
    const plan: ImageSetPlan = { style: '简洁白底', pages: [
      { key: 'main', title: '主图', role: 'main', prompt: '主图展示', source_image_ids: ['common'] },
    ] }
    await work.generateSet(plan, 'v1')
    const requestId = (vi.mocked(launchDesktop).mock.calls[0][0]!.state!.workflow as { draftImageSetAction: { requestId: string } }).draftImageSetAction.requestId
    expect(work.notice.value).toContain('等待桌面端')

    // 桌面尚未提交：服务端对该标识返回空，网页保持等待提示，不展示旧批次失败文案。
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(draft.value, null))
    await vi.advanceTimersByTimeAsync(2000)
    expect(fetchDraftImageState).toHaveBeenLastCalledWith('d', requestId, draft.value.updatedAt)
    expect(work.notice.value).toContain('等待桌面端')
    expect(work.notice.value).not.toContain('尚未执行')

    // 桌面创建任务后，网页按同一标识进入进度，完成后展示终态。
    const running = { ...batch(), conversation_id: requestId, image_set: plan }
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(draft.value, running))
    await vi.advanceTimersByTimeAsync(2000)
    expect(work.batch.value?.conversation_id).toBe(requestId)
    expect(work.busy.value).toBe(true)
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(draft.value, { ...batch(true), conversation_id: requestId, image_set: plan }))
    await vi.advanceTimersByTimeAsync(2000)
    expect(work.busy.value).toBe(false)
    expect(generateDraftImageSet).not.toHaveBeenCalled()
  })
  it('套图结果只进素材池、草稿版本不变时，轮询发现缺图后补读素材一次，且不覆盖本地草稿', async () => {
    const { work, draft, productContext, response, active } = fixture()
    await flushPromises()
    const plan: ImageSetPlan = { style: '简洁', pages: [
      { key: 'main', title: '主图', role: 'main', prompt: '主图', source_image_ids: ['common'] },
    ] }
    const done = { ...batch(true), conversation_id: 'set-1', image_set: plan }
    done.items = [{ ...done.items[0], status: 'success', error: '', source_id: 'main', result_asset_ids: ['generated-1'] }]
    vi.mocked(fetchDraftImageState).mockImplementation(async (_id, _request, version) => {
      if (version) return { unchanged: true, batch: done } as never
      return { ...response(draft.value, done), imagePool: [{ id: 'generated-1' }] as DraftImageState['imagePool'] }
    })
    draft.value.title = '未保存的本地标题'
    active.value = false; await nextTick()
    active.value = true; await flushPromises()
    expect(work.batch.value?.conversation_id).toBe('set-1')
    expect(productContext.value.imagePool.map(image => image.id)).toEqual(['generated-1'])
    expect(draft.value.title).toBe('未保存的本地标题')
    const fullReads = () => vi.mocked(fetchDraftImageState).mock.calls.filter(call => !call[2]).length
    expect(fullReads()).toBe(1)
    // 素材已存在后，再次轮询不重复补读。
    active.value = false; await nextTick()
    active.value = true; await flushPromises()
    expect(fullReads()).toBe(1)
  })
  it('交接请求过期后停止等待并提示重新发起', async () => {
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: ['image.translate'], desktop_reason: '', blocked_use_cases: {} })
    const { work, draft, response } = fixture()
    await flushPromises()
    await work.generateSet({ style: '简洁', pages: [
      { key: 'main', title: '主图', role: 'main', prompt: '主图', source_image_ids: ['common'] },
    ] }, 'v1')
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(draft.value, null))
    await vi.advanceTimersByTimeAsync(601_000)
    expect(work.notice.value).toContain('已过期')
    vi.mocked(fetchDraftImageState).mockClear()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(fetchDraftImageState).not.toHaveBeenCalled()
  })
  it('本账号有可代执行的在线桌面时，网页直接提交翻译和套图，不唤起桌面', async () => {
    setOperationAvailability({ delegated_use_cases: ['image.translate'], desktop_use_cases: ['image.translate'], desktop_reason: '需要本机', blocked_use_cases: {} })
    const { work, draft, response, save } = fixture()
    await flushPromises()
    vi.mocked(processDraftImages).mockResolvedValue(response(draft.value, batch()))
    await work.start('translate', ['common'])
    expect(save).toHaveBeenCalledOnce()
    expect(processDraftImages).toHaveBeenCalledOnce()
    expect(launchDesktop).not.toHaveBeenCalled()
    expect(work.notice.value).not.toContain('等待桌面端')
    const finished = batch(true)
    vi.mocked(fetchDraftImageState).mockResolvedValue(response(draft.value, finished))
    await vi.advanceTimersByTimeAsync(1000)
    expect(work.busy.value).toBe(false)
    const plan: ImageSetPlan = { style: '简洁', pages: [
      { key: 'main', title: '主图', role: 'main', prompt: '主图', source_image_ids: ['common'] },
    ] }
    vi.mocked(generateDraftImageSet).mockResolvedValue(response(draft.value, { ...batch(), conversation_id: 'set', image_set: plan }))
    await work.generateSet(plan, draft.value.updatedAt)
    expect(generateDraftImageSet).toHaveBeenCalledOnce()
    expect(launchDesktop).not.toHaveBeenCalled()
  })
  it('网页端需要桌面执行修图时，套图生成和单页重做携带完整动作交接桌面', async () => {
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: ['image.translate'], desktop_reason: '', blocked_use_cases: {} })
    const { work, draft } = fixture()
    await flushPromises()
    const plan: ImageSetPlan = { style: '简洁白底', pages: [
      { key: 'main', title: '主图', role: 'main', prompt: '主图展示', source_image_ids: ['common'] },
    ] }
    await work.generateSet(plan, 'v1')
    expect(generateDraftImageSet).not.toHaveBeenCalled()
    expect(launchDesktop).toHaveBeenCalledTimes(1)
    expect(vi.mocked(launchDesktop).mock.calls[0][0]).toEqual({
      state: {
        workflow: expect.objectContaining({
          draft: draft.value,
          draftTab: 'images',
          draftImageSetAction: {
            requestId: expect.stringMatching(/^draft_image_set_/),
            updatedAt: 'v1',
            plan,
          },
        }),
      },
    })

    work.batch.value = { ...batch(true), conversation_id: 'set-base', image_set: plan }
    await work.generateSet(undefined, 'v1', ['main'])
    expect(generateDraftImageSet).not.toHaveBeenCalled()
    expect(launchDesktop).toHaveBeenCalledTimes(2)
    expect(vi.mocked(launchDesktop).mock.calls[1][0]).toEqual({
      state: {
        workflow: expect.objectContaining({
          draftTab: 'images',
          draftImageSetAction: {
            requestId: expect.stringMatching(/^draft_image_set_/),
            updatedAt: 'v1',
            baseRequestId: 'set-base',
            retryPageIds: ['main'],
          },
        }),
      },
    })
  })
  it('桌面端恢复套图遇到版本变化、忙碌或旧批次变化时停止并说明，重做过期缓存时先刷新', async () => {
    window.championDesktop = { localOperations: true, openLicenses: vi.fn() }
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: ['image.translate'], desktop_reason: '', blocked_use_cases: {} })
    try {
      const { work, draft, response } = fixture()
      await flushPromises()
      const plan: ImageSetPlan = { style: '简洁白底', pages: [
        { key: 'main', title: '主图', role: 'main', prompt: '主图展示', source_image_ids: ['common'] },
      ] }

      await work.resumeImageSet({ requestId: 'draft_image_set_web', updatedAt: 'v0', plan })
      expect(work.notice.value).toContain('草稿已更新')
      expect(generateDraftImageSet).not.toHaveBeenCalled()

      work.batch.value = batch()
      await work.resumeImageSet({ requestId: 'draft_image_set_web', updatedAt: draft.value.updatedAt, plan })
      expect(work.notice.value).toContain('已有操作进行中')
      expect(generateDraftImageSet).not.toHaveBeenCalled()

      work.batch.value = { ...batch(true), conversation_id: 'draft_image_set_web', image_set: plan }
      await work.resumeImageSet({ requestId: 'draft_image_set_web', updatedAt: draft.value.updatedAt, plan })
      expect(generateDraftImageSet).not.toHaveBeenCalled()

      // 本地仍是更早批次时，单页重做先拉一次最新状态再校验并提交。
      work.batch.value = { ...batch(true), conversation_id: 'old-translate' }
      const refreshedBase = { ...batch(true), conversation_id: 'set-base', image_set: plan }
      vi.mocked(fetchDraftImageState).mockResolvedValueOnce(response(draft.value, refreshedBase))
      vi.mocked(generateDraftImageSet).mockResolvedValueOnce(response(draft.value, { ...batch(), conversation_id: 'draft_image_set_retry', image_set: plan }))
      await work.resumeImageSet({
        requestId: 'draft_image_set_retry', updatedAt: draft.value.updatedAt,
        baseRequestId: 'set-base', retryPageIds: ['main'],
      })
      expect(generateDraftImageSet).toHaveBeenCalledOnce()
      expect(generateDraftImageSet).toHaveBeenCalledWith(draft.value, 'draft_image_set_retry', {
        plan: undefined, updatedAt: draft.value.updatedAt, baseRequestId: 'set-base', retryPageIds: ['main'],
      }, 'conversation-image-test')
    } finally { delete window.championDesktop }
  })
  it.each(['confirmKeep', 'resetOriginal'] as const)('%s 先保存视频选择，保存失败时不继续覆盖草稿', async action => {
    let dirty = false
    const { work, draft, response, save } = fixture(() => dirty)
    await flushPromises()
    draft.value.videoAssetIds = ['common-video']
    draft.value.skuItems[0]!.overrides.video_asset_ids = []
    dirty = true
    save.mockResolvedValueOnce(false)
    await work[action]()
    expect(confirmKeepDraftImages).not.toHaveBeenCalled()
    expect(resetDraftImages).not.toHaveBeenCalled()
    expect(work.notice.value).toContain('保存草稿失败')

    save.mockImplementationOnce(async () => {
      draft.value.updatedAt = 'saved'
      dirty = false
      return true
    })
    const apply = async () => response() as DraftMutationResponse & { batch: null }
    vi.mocked(confirmKeepDraftImages).mockImplementationOnce(apply)
    vi.mocked(resetDraftImages).mockImplementationOnce(apply)
    await work[action]()
    expect(action === 'confirmKeep' ? confirmKeepDraftImages : resetDraftImages).toHaveBeenCalledWith(expect.objectContaining({ updatedAt: 'saved' }))
    expect(draft.value.videoAssetIds).toEqual(['common-video'])
    expect(draft.value.skuItems[0]!.overrides.video_asset_ids).toEqual([])
  })
  it('同版本图片查询回执不覆盖请求期间勾选的视频', async () => {
    const { draft } = fixture(() => true)
    draft.value.videoAssetIds = ['local']
    await flushPromises()
    expect(draft.value.videoAssetIds).toEqual(['local'])
  })
  it('恢复原图后更新草稿、清空旧批次与本地撤销栈并提示素材保留', async () => {
    const { work, draft, response } = fixture()
    await flushPromises()
    await work.remove(['shared'])
    expect(work.undoLabel.value).toContain('移出')
    work.batch.value = batch(true)

    const restored = clone(draft.value)
    restored.updatedAt = 'reset-v2'
    restored.images = [{ assetId: 'common', role: 'main', order: 0 }]
    restored.skuItems[0].overrides = {}
    vi.mocked(resetDraftImages).mockResolvedValueOnce({
      ...response(restored, null),
      draft: restored,
      batch: null,
      skuInspection: { bound_sku_count: 1, candidate_reference_ids: ['common'], missing_with_facts: [], missing_needs_visual_fact: [] },
    } as DraftMutationResponse & { batch: ImageBatchSnapshot | null; skuInspection: { bound_sku_count: number; candidate_reference_ids: string[]; missing_with_facts: []; missing_needs_visual_fact: [] } })

    const beforeReset = draft.value
    await work.resetOriginal()
    expect(resetDraftImages).toHaveBeenCalledWith(beforeReset)
    expect(draft.value.updatedAt).toBe('reset-v2')
    expect(draft.value.skuItems[0].overrides.image_asset_id).toBeUndefined()
    expect(work.batch.value).toBeNull()
    expect(work.undoLabel.value).toBe('')
    expect(work.redoLabel.value).toBe('')
    expect(work.skuInspection.value?.bound_sku_count).toBe(1)
    expect(work.notice.value).toContain('已恢复为初始原图')
  })
  it('套图补读素材完成前不提前切到 success 或解除忙态，补读临时失败时可自动重试并补齐', async () => {
    const { work, draft, productContext, response } = fixture()
    await flushPromises()
    const plan: ImageSetPlan = { style: '简洁', pages: [
      { key: 'main', title: '主图', role: 'main', prompt: '主图', source_image_ids: ['common'] },
    ] }
    const running: ImageBatchSnapshot = {
      ...batch(false),
      conversation_id: 'set-atomic',
      total: 1,
      running: 1,
      queued: 0,
      completed: 0,
      success: 0,
      failed: 0,
      image_set: plan,
      items: [{ index: 0, source_id: 'main', source_url: '', status: 'running', error: '', outcome_unknown: false, result_urls: [], result_asset_ids: [], started_at: '', finished_at: '' }],
    }
    const done: ImageBatchSnapshot = {
      ...running,
      running: 0,
      completed: 1,
      success: 1,
      terminal: true,
      items: [{ ...running.items[0], status: 'success', result_asset_ids: ['gen-atomic'], result_urls: ['/gen-atomic.png'] }],
    }
    vi.mocked(generateDraftImageSet).mockResolvedValueOnce(response(draft.value, running))
    await work.generateSet(plan, draft.value.updatedAt)
    expect(work.busy.value).toBe(true)

    // 第一次补读暂挂：在素材池返回前，批次保持 running 且 busy 保持 true，不会出现 success + 缺素材的中间态。
    let rejectFull!: (reason?: unknown) => void
    const deferredFull = new Promise<DraftImageState>((_resolve, reject) => { rejectFull = reject })
    let fullAttempt = 0
    vi.mocked(fetchDraftImageState).mockImplementation(async (_id, _request, version) => {
      if (version) return { unchanged: true, batch: done } as never
      fullAttempt += 1
      if (fullAttempt === 1) return deferredFull
      return { ...response(draft.value, done), imagePool: [{ id: 'gen-atomic' }] as DraftImageState['imagePool'] }
    })

    await vi.advanceTimersByTimeAsync(1000)
    expect(fullAttempt).toBe(1)
    expect(work.batch.value?.items[0].status).toBe('running')
    expect(work.busy.value).toBe(true)

    // 若第一次补读失败，保持忙态且不锁死重试，下轮轮询自动补读成功并同步落入素材池与终态。
    rejectFull(new Error('network'))
    await flushPromises()
    expect(work.batch.value?.items[0].status).toBe('running')
    expect(work.busy.value).toBe(true)
    expect(work.notice.value).toContain('重新连接')

    await vi.advanceTimersByTimeAsync(2000)
    expect(fullAttempt).toBe(2)
    expect(productContext.value.imagePool.map(image => image.id)).toEqual(['gen-atomic'])
    expect(work.batch.value?.items[0].status).toBe('success')
    expect(work.batch.value?.terminal).toBe(true)
    expect(work.busy.value).toBe(false)
  })

  it('存在未保存编辑时轮询不覆盖本地草稿并通知外部刷新，图片提交经过 prepareSave 合并参数', async () => {
    const draft = ref(createEmptyDraftDetail())
    draft.value.draftId = 'd'; draft.value.productId = 'p'; draft.value.updatedAt = 'v1'; draft.value.title = '本地未保存标题'
    draft.value.images = [{ assetId: 'common', role: 'main', order: 0 }, { assetId: 'shared', role: 'detail', order: 1 }]
    const productContext = ref({ ...createEmptyDraftProductContext(), productId: 'p' })
    const active = ref(true)
    const remoteDraft = clone(draft.value)
    remoteDraft.updatedAt = 'v2'
    remoteDraft.title = '远端标题'
    vi.mocked(fetchDraftImageState).mockResolvedValueOnce({
      ok: true,
      draft: remoteDraft,
      productContext: { ...productContext.value, imagePool: [{ id: 'new-pool-img' }] },
      imagePool: [{ id: 'new-pool-img' }],
      productsIndex: [],
      draftsIndex: [],
      batch: null,
    } as unknown as DraftImageState)
    const onExternalDraftUpdate = vi.fn()
    const prepareSave = vi.fn((next: typeof draft.value) => ({ ...next, pricing: { common: { domestic_freight_cny: 15 } } }))
    vi.mocked(saveDraft).mockImplementationOnce(async next => ({
      ok: true, draft: { ...clone(next), updatedAt: 'v3' }, productContext: productContext.value, productsIndex: [], draftsIndex: [], raw: {},
    } as DraftMutationResponse))
    const scope = effectScope(); scopes.push(scope)
    const work = scope.run(() => useDraftImageWorkbench({
      draft,
      productContext,
      active,
      save: async () => true,
      prepareSave,
      hasUnsavedChanges: () => true,
      onExternalDraftUpdate,
      accept: result => {
        if (result.draft) draft.value = result.draft
        if (result.productContext) productContext.value = result.productContext
      },
    }))!
    await flushPromises()
    expect(draft.value.title).toBe('本地未保存标题')
    expect(draft.value.updatedAt).toBe('v1')
    expect(productContext.value.imagePool.map(i => i.id)).toEqual(['new-pool-img'])
    expect(onExternalDraftUpdate).toHaveBeenCalledOnce()

    await work.remove(['shared'])
    expect(prepareSave).toHaveBeenCalledOnce()
    expect(saveDraft).toHaveBeenCalledWith(expect.objectContaining({
      pricing: { common: { domestic_freight_cny: 15 } },
    }))
  })

  it('同草稿在外部补齐组合 SKU 图片后重新打开或重载，会失效旧缺图诊断且不再残留幽灵缺图', async () => {
    const draft = ref(createEmptyDraftDetail())
    draft.value.draftId = 'd-bundle'
    draft.value.productId = 'p-bundle'
    draft.value.updatedAt = 'v1'
    draft.value.images = [{ assetId: 'common', role: 'main', order: 0 }]
    draft.value.skuItems = [
      { sku_id: 'b1', selected: true, overrides: {}, pricing: {}, sku: 'B1', stock: '10', attributes_by_target: {}, publications: {} },
      { sku_id: 'b2', selected: true, overrides: {}, pricing: {}, sku: 'B2', stock: '10', attributes_by_target: {}, publications: {} },
    ]
    const productContext = ref<DraftProductContext>({
      ...createEmptyDraftProductContext(),
      productId: 'p-bundle',
      updatedAt: 'pv1',
      skuItems: [
        { id: 'b1', name: '2.5L*3', image_asset_id: '', active: true } as ProductSku,
        { id: 'b2', name: '1.75*5', image_asset_id: '', active: true } as ProductSku,
      ],
      imagePool: [{ id: 'common' }] as DraftImageState['imagePool'],
    })
    const active = ref(true)
    const initialInspection = {
      bound_sku_count: 0,
      candidate_reference_ids: ['common'],
      missing_with_facts: [
        { group_key: 'g1', sku_ids: ['b1'], names: ['2.5L*3'], options_summary: '2.5L*3', has_visual_facts: true, auto_description: 'desc1', candidate_reference_ids: ['common'], is_bundle: true },
        { group_key: 'g2', sku_ids: ['b2'], names: ['1.75*5'], options_summary: '1.75*5', has_visual_facts: true, auto_description: 'desc2', candidate_reference_ids: ['common'], is_bundle: true },
      ],
      missing_needs_visual_fact: [],
    }
    vi.mocked(fetchDraftImageState).mockImplementation(async (_id, _req, version) => {
      if (version) return { unchanged: true, batch: null } as never
      return {
        ok: true,
        draft: clone(draft.value),
        product: clone(createEmptyProduct()),
        productContext: clone(productContext.value),
        imagePool: clone(productContext.value.imagePool),
        productsIndex: [],
        draftsIndex: [],
        batch: null,
        skuInspection: initialInspection,
      } as unknown as DraftImageState
    })

    const scope = effectScope(); scopes.push(scope)
    const work = scope.run(() => useDraftImageWorkbench({
      draft,
      productContext,
      active,
      save: async () => true,
      accept: result => {
        if (result.draft) draft.value = result.draft
        if (result.productContext) productContext.value = result.productContext
      },
    }))!
    await flushPromises()
    expect(work.skuInspection.value?.missing_with_facts).toHaveLength(2)

    // 关闭草稿后，AI 在服务端完成了全部 2 个组合 SKU 的生图与绑定，前端重新 loadDraft 再打开同一份草稿。
    active.value = false
    await nextTick()
    vi.mocked(fetchDraftImageState).mockClear()
    const updatedDraft = clone(draft.value)
    updatedDraft.updatedAt = 'v2'
    updatedDraft.skuItems[0].overrides.image_asset_id = 'edited-b1'
    updatedDraft.skuItems[1].overrides.image_asset_id = 'edited-b2'
    draft.value = updatedDraft
    productContext.value = {
      ...clone(productContext.value),
      updatedAt: 'pv2',
      imagePool: [{ id: 'common' }, { id: 'edited-b1' }, { id: 'edited-b2' }] as DraftImageState['imagePool'],
    }
    active.value = true
    await flushPromises()

    // 即使 /api/draft-images/state 因版本号一致返回 unchanged，旧缺图诊断也必须清空，且不再额外发起全量查询。
    expect(work.skuInspection.value).toBeNull()
    expect(vi.mocked(fetchDraftImageState).mock.calls.filter(call => !call[2])).toHaveLength(0)

    // 留在草稿内原地重载时，如果其中 1 个组合 SKU 仍缺图，自动重刷最新缺图诊断。
    const partialInspection = {
      bound_sku_count: 1,
      candidate_reference_ids: ['common'],
      missing_with_facts: [
        { group_key: 'g2', sku_ids: ['b2'], names: ['1.75*5'], options_summary: '1.75*5', has_visual_facts: true, auto_description: 'desc2', candidate_reference_ids: ['common'], is_bundle: true },
      ],
      missing_needs_visual_fact: [],
    }
    vi.mocked(fetchDraftImageState).mockResolvedValueOnce({
      ok: true,
      draft: clone(draft.value),
      product: clone(createEmptyProduct()),
      productContext: clone(productContext.value),
      imagePool: clone(productContext.value.imagePool),
      productsIndex: [],
      draftsIndex: [],
      batch: null,
      skuInspection: partialInspection,
    } as unknown as DraftImageState)
    const partialDraft = clone(draft.value)
    partialDraft.updatedAt = 'v3'
    delete partialDraft.skuItems[1].overrides.image_asset_id
    draft.value = partialDraft
    await flushPromises()

    expect(work.skuInspection.value?.missing_with_facts.map(g => g.group_key)).toEqual(['g2'])
    expect(vi.mocked(fetchDraftImageState).mock.calls.filter(call => !call[2])).toHaveLength(1)
  })

  it('手动采用套图补齐全部缺图 SKU 后立即清空旧缺图诊断，撤销后自动重查缺图诊断', async () => {
    const draft = ref(createEmptyDraftDetail())
    draft.value.draftId = 'd-apply'
    draft.value.productId = 'p-apply'
    draft.value.updatedAt = 'v1'
    draft.value.images = [{ assetId: 'common', role: 'main', order: 0 }]
    draft.value.skuItems = [
      { sku_id: 'b1', selected: true, overrides: {}, pricing: {}, sku: 'B1', stock: '10', attributes_by_target: {}, publications: {} },
    ]
    const productContext = ref<DraftProductContext>({
      ...createEmptyDraftProductContext(),
      productId: 'p-apply',
      skuItems: [
        { id: 'b1', name: '2.5L*3', image_asset_id: '', active: true } as ProductSku,
      ],
      imagePool: [{ id: 'common' }, { id: 'syn-b1' }] as DraftImageState['imagePool'],
    })
    const active = ref(true)
    const missingInspection = {
      bound_sku_count: 0,
      candidate_reference_ids: ['common'],
      missing_with_facts: [
        { group_key: 'g1', sku_ids: ['b1'], names: ['2.5L*3'], options_summary: '2.5L*3', has_visual_facts: true, auto_description: 'desc1', candidate_reference_ids: ['common'], is_bundle: true },
      ],
      missing_needs_visual_fact: [],
    }
    const plan: ImageSetPlan = {
      style: '简洁白底',
      pages: [
        { key: 'sku_syn_1', title: '组合 SKU 合成图 · 2.5L*3', role: 'main', prompt: '合成', source_image_ids: ['common'], scope: 'sku', sku_ids: ['b1'], sku_source_mode: 'synthesized' },
      ],
    }
    const doneBatch: ImageBatchSnapshot = {
      ...batch(true),
      conversation_id: 'set-apply',
      draft_id: 'd-apply',
      product_id: 'p-apply',
      total: 1,
      completed: 1,
      success: 1,
      failed: 0,
      image_set: plan,
      items: [{ index: 0, source_id: 'sku_syn_1', source_url: '', status: 'success', error: '', outcome_unknown: false, result_urls: ['/syn-b1.jpg'], result_asset_ids: ['syn-b1'], started_at: '', finished_at: '' }],
    }
    vi.mocked(fetchDraftImageState).mockImplementation(async (_id, _req, version) => {
      if (version) return { unchanged: true, batch: doneBatch } as never
      return {
        ok: true,
        draft: clone(draft.value),
        product: clone(createEmptyProduct()),
        productContext: clone(productContext.value),
        imagePool: clone(productContext.value.imagePool),
        productsIndex: [],
        draftsIndex: [],
        batch: doneBatch,
        skuInspection: missingInspection,
      } as unknown as DraftImageState
    })
    let saveCounter = 1
    vi.mocked(saveDraft).mockImplementation(async next => {
      saveCounter += 1
      return {
        ok: true,
        draft: { ...clone(next), updatedAt: `v${saveCounter}` },
        productContext: clone(productContext.value),
        productsIndex: [],
        draftsIndex: [],
        raw: {},
      } as DraftMutationResponse
    })

    const scope = effectScope(); scopes.push(scope)
    const work = scope.run(() => useDraftImageWorkbench({
      draft,
      productContext,
      active,
      save: async () => true,
      accept: result => {
        if (result.draft) draft.value = result.draft
        if (result.productContext) productContext.value = result.productContext
      },
    }))!
    await flushPromises()
    expect(work.skuInspection.value?.missing_with_facts).toHaveLength(1)

    vi.mocked(fetchDraftImageState).mockClear()
    await work.applySet([], ['sku_syn_1'])
    await flushPromises()
    expect(draft.value.skuItems[0].overrides.image_asset_id).toBe('syn-b1')
    expect(work.skuInspection.value).toBeNull()
    expect(fetchDraftImageState).not.toHaveBeenCalled()

    await work.undo()
    await flushPromises()
    expect(draft.value.skuItems[0].overrides.image_asset_id).toBeUndefined()
    expect(work.skuInspection.value?.missing_with_facts).toHaveLength(1)
    expect(fetchDraftImageState).toHaveBeenCalledTimes(1)
  })
})
