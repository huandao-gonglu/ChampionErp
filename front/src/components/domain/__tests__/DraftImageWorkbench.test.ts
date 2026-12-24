import { enableAutoUnmount, flushPromises, mount, DOMWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { computed, reactive, ref } from 'vue'
import DraftImageWorkbench from '../DraftImageWorkbench.vue'
import { apiClient } from '@/api/client'
import { normalizeDraftDetail, toBackendDraftDetail } from '@/api/workflow/normalizers/product'
import { createEmptyDraftDetail, createEmptyDraftProductContext } from '@/constants/initialState'
import { setOperationAvailability } from '@/utils/desktop'
import { launchDesktop } from '@/utils/desktopHandoff'
import type { DraftImageWorkbenchController } from '@/composables/useDraftImageWorkbench'
import type { ImageBatchSnapshot } from '@/api/imageBatches'
import type { ImageAsset } from '@/types/workflow'

vi.mock('@/api/videoTasks', async importOriginal => ({
  ...await importOriginal<typeof import('@/api/videoTasks')>(),
  videoTasks: async () => ({ items: [], more: false, connected: true }),
}))

vi.mock('@/utils/desktopHandoff', () => ({ launchDesktop: vi.fn() }))

enableAutoUnmount(afterEach)
function button(wrapper: { findAll(selector: string): DOMWrapper<Element>[] }, text: string) { return wrapper.findAll('button').find(item => item.text() === text)! }
function fixture(stubTeleport = true) {
  const images = ['common', 'red', 'pink', 'old', 'result'].map(id => ({ id, url: `/${id}.png`, path: '', previewUrl: '', origin: 'source', usage: 'detail', platforms: [], selected: true, isMain: false, status: 'ready', width: 800, height: 800 } as ImageAsset))
  const product = reactive(createEmptyDraftProductContext())
  product.skuItems = ['red', 'pink', 'red'].map((id, index) => ({ id: `sku${index}`, name: `${id}款`, image_asset_id: id, active: true } as typeof product.skuItems[number]))
  product.imagePool = images
  const draft = reactive(createEmptyDraftDetail()); draft.draftId = 'd'; draft.language = 'ru'
  draft.images = [{ assetId: 'common', role: 'main', order: 0 }]
  draft.skuItems = product.skuItems.map(sku => ({ sku_id: sku.id, selected: true, overrides: {}, sku: sku.id, stock: '20', pricing: {}, publications: {}, attributes_by_target: {} }))
  const busy = ref(false), batch = ref<ImageBatchSnapshot | null>(null)
  const controller: DraftImageWorkbenchController = {
    busy: computed(() => busy.value), saving: ref(false), checking: ref(false), batch, skuInspection: ref(null), notice: ref(''), undoLabel: computed(() => 'AI 修改 2 张'), redoLabel: computed(() => ''),
    start: vi.fn(), resumeTranslation: vi.fn(), resumeImageSet: vi.fn(), add: vi.fn(), upload: vi.fn(), confirmKeep: vi.fn(), resetOriginal: vi.fn(), remove: vi.fn(), reorder: vi.fn(), undo: vi.fn(), redo: vi.fn(),
    planSet: vi.fn(), generateSet: vi.fn(), applySet: vi.fn(),
  }
  const wrapper = mount(DraftImageWorkbench, { attachTo: document.body, props: { draft, productContext: product, loading: false, controller }, global: { stubs: { Teleport: stubTeleport } } })
  return { wrapper, draft, product, images, controller, busy, batch }
}

describe('草稿图片 V2 工作台', () => {
  it('图片模型使用桌面端时，网页仍可移出和添加共用图', async () => {
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: ['image.translate'], desktop_reason: '', blocked_use_cases: {} })
    const { wrapper, controller } = fixture()
    await wrapper.get('input[aria-label="选择处理图片 common"]').setValue(true)
    await button(wrapper, '移出共用区（1）').trigger('click')
    await button(wrapper, '移出共用区').trigger('click')
    expect(controller.remove).toHaveBeenCalledWith(['common'])

    await button(wrapper, '添加素材').trigger('click')
    await button(wrapper, '添加图片').trigger('click')
    await wrapper.get('input[aria-label="添加共用图片 red"]').setValue(true)
    await button(wrapper, '添加 1 张').trigger('click')
    expect(controller.add).toHaveBeenCalledWith(['red'])
    expect(launchDesktop).not.toHaveBeenCalled()

    await wrapper.get('input[aria-label="选择处理图片 common"]').setValue(true)
    await button(wrapper, '翻译图片').trigger('click')
    expect(launchDesktop).not.toHaveBeenCalled()
    await button(wrapper, '开始处理 1 张').trigger('click')
    expect(controller.start).toHaveBeenCalledOnce()
    expect(controller.start).toHaveBeenCalledWith('translate', ['common'], '')
    expect(wrapper.vm.pendingImageAction()).toBeUndefined()
  })
  it('按绑定限制修图，预设直出套图不再被已退役的规划模型阻断', async () => {
    const { wrapper, draft } = fixture()
    await wrapper.get('[data-region="sku"] input[aria-label="选择处理图片 red"]').setValue(true)
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: [], desktop_reason: '使用桌面端', blocked_use_cases: { 'image.translate': 'Gemini Canvas 需要桌面端' } })
    await flushPromises()
    expect(button(wrapper, 'AI 修改').attributes('disabled')).toBeDefined()
    expect(button(wrapper, '翻译图片').attributes('disabled')).toBeDefined()
    expect(button(wrapper, '生成套图').attributes('disabled')).toBeUndefined()
    expect(wrapper.text()).toContain('Gemini Canvas 需要桌面端')
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: [], desktop_reason: '', blocked_use_cases: {} })
    await flushPromises()
    expect(button(wrapper, 'AI 修改').attributes('disabled')).toBeUndefined()
    expect(button(wrapper, '生成套图').attributes('disabled')).toBeUndefined()
    await button(wrapper, '生成套图').trigger('click')
    await wrapper.get('input[value="sku"]').setValue()
    expect(button(wrapper, '预览/微调方案').attributes('disabled')).toBeUndefined()
    draft.images = []
    draft.skuItems.forEach(row => { row.selected = false })
    await flushPromises()
    expect(button(wrapper, '生成套图').attributes('disabled')).toBeDefined()
  })
  it('共用图仍展示在 SKU 区，两区勾选同步且批量处理只提交一次', async () => {
    const { wrapper, draft, product, controller } = fixture()
    draft.images.push({ assetId: 'red', role: 'detail', order: 1 })
    product.skuItems[2].name = '红色加大款'
    const originalImages = JSON.stringify(draft.images)
    const originalSkus = JSON.stringify(draft.skuItems)
    await flushPromises()
    const common = wrapper.get('[data-region="common"]')
    const sku = wrapper.get('[data-region="sku"]')
    expect(common.findAll('[data-image-id]')).toHaveLength(2)
    expect(sku.findAll('[data-image-id]')).toHaveLength(2)
    expect(sku.get('[data-image-id="red"]').text()).toContain('关联 SKU：red款、红色加大款')
    expect(sku.get('[data-image-id="red"]').text()).toContain('同时用于共用区')
    expect(wrapper.get('footer').text()).toContain('共 3 张图片（已去重）')
    const commonRed = common.get('input[aria-label="选择处理图片 red"]')
    const skuRed = sku.get('input[aria-label="选择处理图片 red"]')
    await commonRed.setValue(true)
    expect(skuRed.element).toHaveProperty('checked', true)
    await skuRed.setValue(false)
    expect(commonRed.element).toHaveProperty('checked', false)
    await button(common, '全选本区').trigger('click')
    await button(sku, '全选本区').trigger('click')
    expect(wrapper.text()).toContain('已选 3 张')
    await button(wrapper, '翻译图片').trigger('click')
    await flushPromises()
    expect(wrapper.get('dialog[open]').findAll('img')).toHaveLength(3)
    await button(wrapper, '开始处理 3 张').trigger('click')
    expect(controller.start).toHaveBeenCalledTimes(1)
    expect(controller.start).toHaveBeenCalledWith('translate', ['common', 'red', 'pink'], '')
    expect(commonRed.element).toHaveProperty('checked', false)
    expect(skuRed.element).toHaveProperty('checked', false)
    expect(JSON.stringify(draft.images)).toBe(originalImages)
    expect(JSON.stringify(draft.skuItems)).toBe(originalSkus)
  })
  it('共用引用移除后保留 SKU 卡片、选择及唯一图片总数', async () => {
    const { wrapper, draft, controller } = fixture()
    draft.images.push({ assetId: 'red', role: 'detail', order: 1 })
    await flushPromises()
    await wrapper.get('[data-region="sku"] input[aria-label="选择处理图片 red"]').setValue(true)
    draft.images = draft.images.filter(image => image.assetId !== 'red')
    await flushPromises()
    expect(wrapper.find('[data-region="common"] [data-image-id="red"]').exists()).toBe(false)
    expect(wrapper.get('[data-region="sku"] input[aria-label="选择处理图片 red"]').element).toHaveProperty('checked', true)
    expect(wrapper.text()).not.toContain('同时用于共用区')
    expect(wrapper.get('footer').text()).toContain('共 3 张图片（已去重）')
    await button(wrapper, 'AI 修改').trigger('click')
    await flushPromises()
    await wrapper.get('textarea').setValue('保留商品颜色，调整背景')
    await button(wrapper, '开始处理 1 张').trigger('click')
    expect(controller.start).toHaveBeenCalledTimes(1)
    expect(controller.start).toHaveBeenCalledWith('edit', ['red'], '保留商品颜色，调整背景')
  })
  it('按当前引用去重，原位置替换后勾选发送当前结果，不显示历史版本卡片', async () => {
    const { wrapper, draft, controller } = fixture()
    expect(wrapper.findAll('[data-image-id]')).toHaveLength(3)
    expect(wrapper.find('[data-image-id="old"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('设置 SKU 主图')
    draft.skuItems[0].overrides.image_asset_id = 'result'
    draft.skuItems[2].overrides.image_asset_id = 'result'
    await flushPromises()
    expect(wrapper.find('[data-image-id="red"]').exists()).toBe(false)
    await wrapper.get('input[aria-label="选择处理图片 result"]').setValue(true)
    await button(wrapper, 'AI 修改').trigger('click')
    await flushPromises()
    await wrapper.get('textarea').setValue('把刚修改的标题缩小')
    await button(wrapper, '开始处理 1 张').trigger('click')
    expect(controller.start).toHaveBeenCalledWith('edit', ['result'], '把刚修改的标题缩小')
    expect(wrapper.get('input[aria-label="选择处理图片 result"]').element).toHaveProperty('checked', false)
  })
  it('混选时只移出共用图，全选本区不影响另一区', async () => {
    const { wrapper, controller } = fixture()
    await wrapper.get('input[aria-label="选择处理图片 common"]').setValue(true)
    await button(wrapper.get('[data-region="sku"]'), '全选本区').trigger('click')
    expect(wrapper.text()).toContain('已选 3 张')
    await button(wrapper, '移出共用区（1）').trigger('click')
    await flushPromises()
    expect(wrapper.get('dialog[open]').text()).toContain('独立的 SKU 图片关联保留')
    await button(wrapper, '移出共用区').trigger('click')
    expect(controller.remove).toHaveBeenCalledWith(['common'])
    expect(wrapper.text()).toContain('勾选图片开始处理')
    await button(wrapper.get('[data-region="common"]'), '全选本区').trigger('click')
    await button(wrapper.get('[data-region="sku"]'), '全选本区').trigger('click')
    await button(wrapper.get('[data-region="sku"]'), '取消本区选择').trigger('click')
    expect(wrapper.text()).toContain('已选 1 张')
    expect(wrapper.get('input[aria-label="选择处理图片 common"]').element).toHaveProperty('checked', true)
  })
  it('放大、选择、排序互不干扰；弹窗正确区分拖出和遮罩点击', async () => {
    const { wrapper, draft, controller } = fixture()
    draft.images.push({ assetId: 'pink', role: 'detail', order: 1 })
    await flushPromises()
    await wrapper.get('[data-image-id="common"] button[aria-label^="排序"]').trigger('keydown', { key: 'ArrowRight' })
    expect(controller.reorder).toHaveBeenCalledWith(['pink', 'common'])
    expect(wrapper.find('dialog[open]').exists()).toBe(false)
    await wrapper.get('[data-image-id="common"] button[aria-label^="放大"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('input[aria-label="选择处理图片 common"]').element).toHaveProperty('checked', false)
    const dialog = wrapper.get('dialog[open]')
    const backdrop = wrapper.get('[data-testid="workspace-dialog-backdrop"]')
    const pointer = { isPrimary: true, button: 0, pointerId: 1 }
    await dialog.get('img').trigger('pointerdown', pointer); await backdrop.trigger('pointerup', pointer)
    expect(wrapper.find('dialog[open]').exists()).toBe(true)
    await backdrop.trigger('pointerdown', pointer); await backdrop.trigger('pointerup', pointer)
    await flushPromises()
    expect(wrapper.find('dialog[open]').exists()).toBe(false)
    await wrapper.get('input[aria-label="选择处理图片 common"]').setValue(true)
    expect(wrapper.find('dialog[open]').exists()).toBe(false)
  })
  it('处理中允许勾选与查看，禁用提交、排序和撤销；失败项替换选择', async () => {
    const { wrapper, busy, batch } = fixture()
    busy.value = true
    await flushPromises()
    await wrapper.get('input[aria-label="选择处理图片 common"]').setValue(true)
    expect(button(wrapper, 'AI 修改').attributes('disabled')).toBeDefined()
    expect(wrapper.get('button[title="撤销：AI 修改 2 张"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('button[aria-label^="排序"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-image-id="red"] button[aria-label^="放大"]').attributes('disabled')).toBeUndefined()
    busy.value = false
    batch.value = { terminal: true, success: 1, failed: 1, items: [{ source_id: 'red', status: 'failed', error: '服务繁忙', result_urls: [] }] } as unknown as ImageBatchSnapshot
    await flushPromises()
    expect(wrapper.text()).toContain('服务繁忙')
    await button(wrapper, '选中失败项').trigger('click')
    expect(wrapper.get('input[aria-label="选择处理图片 common"]').element).toHaveProperty('checked', false)
    expect(wrapper.get('input[aria-label="选择处理图片 red"]').element).toHaveProperty('checked', true)
  })
  it('提交范围在确认窗口打开时固定，翻译与单张共用同一入口', async () => {
    const { wrapper, controller } = fixture()
    await wrapper.get('input[aria-label="选择处理图片 red"]').setValue(true)
    await button(wrapper, '翻译图片').trigger('click'); await flushPromises()
    await wrapper.get('input[aria-label="选择处理图片 red"]').setValue(false)
    await wrapper.get('input[aria-label="选择处理图片 pink"]').setValue(true)
    await button(wrapper, '开始处理 1 张').trigger('click')
    expect(controller.start).toHaveBeenCalledWith('translate', ['red'], '')
    expect(wrapper.text()).toContain('勾选图片开始处理')
  })
  it('套图结果页支持一键重试全部失败项', async () => {
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: [], desktop_reason: '', blocked_use_cases: {} })
    const { wrapper, draft, batch, controller } = fixture()
    draft.updatedAt = '2026-11-23T00:00:00Z'
    batch.value = {
      conversation_id: 'set-1', terminal: true, total: 3, completed: 3, success: 1, failed: 2,
      image_set: {
        style: '明亮极简',
        pages: [
          { key: 'p1', title: '主图', role: 'main', scope: 'common', source_image_ids: ['common'], prompt: 'p1' },
          { key: 'p2', title: '卖点图', role: 'detail', scope: 'common', source_image_ids: ['common'], prompt: 'p2' },
          { key: 'p3', title: '场景图', role: 'scene', scope: 'common', source_image_ids: ['common'], prompt: 'p3' },
        ],
      },
      items: [
        { source_id: 'p1', status: 'success', result_asset_ids: ['result'], result_urls: [] },
        { source_id: 'p2', status: 'failed', error: '网络超时', result_urls: [] },
        { source_id: 'p3', status: 'failed', error: '结果待核对', outcome_unknown: true, result_urls: [] },
      ],
    } as unknown as ImageBatchSnapshot
    await button(wrapper, '生成套图').trigger('click')
    await flushPromises()
    const retryAll = wrapper.get('[data-testid="retry-all-failed-pages"]')
    expect(retryAll.text()).toContain('重试全部失败项（2）')
    await retryAll.trigger('click')
    expect(controller.generateSet).toHaveBeenCalledWith(undefined, '2026-11-23T00:00:00Z', ['p2', 'p3'])
  })
  it('工作台展示缺图 SKU 态势条与卡片筛选，点击仅补画缺图直达缺图模式', async () => {
    const { wrapper, controller } = fixture()
    controller.skuInspection.value = {
      bound_sku_count: 2,
      candidate_reference_ids: ['common'],
      missing_with_facts: [{
        group_key: 'm_mint', sku_ids: ['mint-500', 'mint-750'], names: ['薄荷绿 500ml', '薄荷绿 750ml'],
        options_summary: '薄荷绿', has_visual_facts: true, auto_description: '目标规格：薄荷绿。',
        candidate_reference_ids: ['common'],
      }],
      missing_needs_visual_fact: [{
        group_key: 'm_amb', sku_ids: ['style-a'], names: ['尊享A款'],
        options_summary: '尊享A款', has_visual_facts: false, auto_description: '',
        candidate_reference_ids: ['common'],
      }],
    }
    await flushPromises()
    expect(wrapper.get('[data-testid="missing-sku-banner"]').text()).toContain('检测到 3 个已选 SKU 缺少独立原图')
    expect(wrapper.findAll('[data-testid="missing-sku-card-clear"]')).toHaveLength(1)
    expect(wrapper.findAll('[data-testid="missing-sku-card-ambiguous"]')).toHaveLength(1)

    // 切换到「缺图待补」筛选后只显示缺图卡片
    await wrapper.findAll('[role="tab"]').find(t => t.text().includes('缺图待补'))!.trigger('click')
    expect(wrapper.findAll('[data-region="sku"] [data-image-id]')).toHaveLength(0)
    expect(wrapper.findAll('[data-testid="missing-sku-card-clear"]')).toHaveLength(1)

    // 一键打开「仅补画缺图 SKU」模式
    await wrapper.get('[data-testid="quick-fill-missing-skus"]').trigger('click')
    await flushPromises()
    const missingRadio = wrapper.get('input[name="image-set-scope"][value="missing_only"]').element as HTMLInputElement
    expect(missingRadio.checked).toBe(true)
  })
  it('未加工原图展示确认原图可用按钮；已加工或已确认保留后显示图片已就绪徽章', async () => {
    const { wrapper, draft, product, controller } = fixture()
    expect(wrapper.find('[data-testid="draft-images-ready-badge"]').exists()).toBe(false)
    const confirmBtn = wrapper.get('[data-testid="confirm-keep-images"]')
    await confirmBtn.trigger('click')
    expect(controller.confirmKeep).toHaveBeenCalledOnce()

    // 变为已加工图片后自动显示就绪徽章并隐藏原图确认按钮
    product.imagePool[0].origin = 'ai_generated'
    await flushPromises()
    expect(wrapper.get('[data-testid="draft-images-ready-badge"]').text()).toContain('图片已就绪')
    expect(wrapper.find('[data-testid="confirm-keep-images"]').exists()).toBe(false)

    // 原图确认保留（mode='kept'）同样视为已就绪
    product.imagePool[0].origin = 'source'
    draft.raw = { image_preparation: { mode: 'kept', fingerprint: 'fp' } }
    await flushPromises()
    expect(wrapper.find('[data-testid="draft-images-ready-badge"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="confirm-keep-images"]').exists()).toBe(false)
  })
  it('共用图展示序号角标并支持一键设为首图', async () => {
    const { wrapper, draft, controller } = fixture()
    draft.images.push({ assetId: 'pink', role: 'detail', order: 1 })
    await flushPromises()
    const badges = wrapper.findAll('[data-region="common"] [data-testid="common-order-badge"]').map(node => node.text())
    expect(badges).toEqual(['01 主图', '02'])
    expect(wrapper.find('[data-region="common"] [data-image-id="common"] [data-testid="quick-set-main"]').exists()).toBe(false)
    await wrapper.get('[data-region="common"] [data-image-id="pink"] [data-testid="quick-set-main"]').trigger('click')
    expect(controller.reorder).toHaveBeenCalledWith(['pink', 'common'])
  })
  it('原始未改草稿隐藏恢复原图按钮；作图或修改后展示并经确认弹窗触发恢复', async () => {
    const { wrapper, draft, product, controller } = fixture()
    expect(wrapper.find('[data-testid="reset-original-images"]').exists()).toBe(false)

    // 变为已加工图片后出现「恢复原图」按钮
    product.imagePool[0].origin = 'ai_generated'
    await flushPromises()
    const resetBtn = wrapper.get('[data-testid="reset-original-images"]')
    await resetBtn.trigger('click')
    await flushPromises()
    const dialog = wrapper.get('dialog[open]')
    expect(dialog.text()).toContain('恢复为初始原图？')
    expect(dialog.text()).toContain('保留在商品素材池中')

    // 内部按下、外部松开不关闭弹窗；正常遮罩点击关闭弹窗
    const backdrop = wrapper.get('[data-testid="workspace-dialog-backdrop"]')
    const pointer = { isPrimary: true, button: 0, pointerId: 1 }
    await dialog.get('form').trigger('pointerdown', pointer)
    await backdrop.trigger('pointerup', pointer)
    expect(wrapper.find('dialog[open]').exists()).toBe(true)
    await backdrop.trigger('pointerdown', pointer)
    await backdrop.trigger('pointerup', pointer)
    await flushPromises()
    expect(wrapper.find('dialog[open]').exists()).toBe(false)

    // 重新打开并确认恢复
    await resetBtn.trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="confirm-reset-original-images"]').trigger('click')
    expect(controller.resetOriginal).toHaveBeenCalledOnce()

    // SKU 覆盖图或手工改图时间戳同样触发展示恢复按钮
    product.imagePool[0].origin = 'source'
    draft.skuItems[0].overrides.image_asset_id = 'result'
    await flushPromises()
    expect(wrapper.find('[data-testid="reset-original-images"]').exists()).toBe(true)
  })
  it('取消勾选的 SKU 图片不展示在 SKU 图片区，也不参与全选、计数或恢复原图触发', async () => {
    const { wrapper, draft } = fixture()
    expect(wrapper.find('[data-region="sku"] [data-image-id="pink"]').exists()).toBe(true)
    expect(wrapper.get('footer').text()).toContain('共 3 张图片（已去重）')

    draft.skuItems[1].selected = false
    draft.skuItems[1].overrides.image_asset_id = 'result'
    await flushPromises()

    expect(wrapper.find('[data-region="sku"] [data-image-id="pink"]').exists()).toBe(false)
    expect(wrapper.find('[data-region="sku"] [data-image-id="result"]').exists()).toBe(false)
    expect(wrapper.get('footer').text()).toContain('共 2 张图片（已去重）')
    expect(wrapper.find('[data-testid="reset-original-images"]').exists()).toBe(false)

    await button(wrapper.get('[data-region="sku"]'), '全选本区').trigger('click')
    expect(wrapper.text()).toContain('已选 1 张')
  })

  it('陈旧 skuInspection 含已绑图或已取消勾选的 SKU 时自动过滤，绝不同时展示成图与缺图卡片', async () => {
    const { wrapper, draft, product, controller } = fixture()
    product.skuItems.push(
      { id: 'bundle-bound', name: '2.5L*5', image_asset_id: '', active: true } as typeof product.skuItems[number],
      { id: 'bundle-missing', name: '1.75*3', image_asset_id: '', active: true } as typeof product.skuItems[number],
      { id: 'bundle-unselected', name: '1.75*5', image_asset_id: '', active: true } as typeof product.skuItems[number],
    )
    draft.skuItems.push(
      { sku_id: 'bundle-bound', selected: true, overrides: { image_asset_id: 'result' }, sku: 'B1', stock: '10', pricing: {}, publications: {}, attributes_by_target: {} },
      { sku_id: 'bundle-missing', selected: true, overrides: {}, sku: 'B2', stock: '10', pricing: {}, publications: {}, attributes_by_target: {} },
      { sku_id: 'bundle-unselected', selected: false, overrides: {}, sku: 'B3', stock: '10', pricing: {}, publications: {}, attributes_by_target: {} },
    )
    controller.skuInspection.value = {
      bound_sku_count: 2,
      candidate_reference_ids: ['common'],
      missing_with_facts: [
        {
          group_key: 'g_bound', sku_ids: ['bundle-bound'], names: ['2.5L*5'],
          options_summary: '2.5L*5', has_visual_facts: true, auto_description: '目标组合套装：2.5L*5',
          candidate_reference_ids: ['common'], is_bundle: true,
        },
        {
          group_key: 'g_mixed', sku_ids: ['bundle-bound', 'bundle-missing'], names: ['2.5L*5', '1.75*3'],
          options_summary: '组合', has_visual_facts: true, auto_description: '目标组合套装',
          candidate_reference_ids: ['common'], is_bundle: true,
        },
      ],
      missing_needs_visual_fact: [
        {
          group_key: 'g_unselected', sku_ids: ['bundle-unselected'], names: ['1.75*5'],
          options_summary: '1.75*5', has_visual_facts: false, auto_description: '',
          candidate_reference_ids: ['common'], is_bundle: true,
        },
      ],
    }
    await flushPromises()

    // 2.5L*5 已绑定成图，只保留成图卡片，不重复显示缺图卡片；1.75*5 已取消勾选，同样过滤掉；仅 1.75*3 保留为缺图卡片。
    expect(wrapper.find('[data-region="sku"] [data-image-id="result"]').exists()).toBe(true)
    const clearCards = wrapper.findAll('[data-testid="missing-sku-card-clear"]')
    expect(clearCards).toHaveLength(1)
    expect(clearCards[0].text()).toContain('1.75*3')
    expect(clearCards[0].text()).not.toContain('2.5L*5')
    expect(wrapper.findAll('[data-testid="missing-sku-card-ambiguous"]')).toHaveLength(0)

    // 当剩余的 1.75*3 也绑上图片后，缺图态势条和缺图卡片全部消失。
    draft.skuItems.find(row => row.sku_id === 'bundle-missing')!.overrides.image_asset_id = 'pink'
    await flushPromises()
    expect(wrapper.find('[data-testid="missing-sku-banner"]').exists()).toBe(false)
    expect(wrapper.findAll('[data-testid="missing-sku-card-clear"]')).toHaveLength(0)
  })
})

async function videoFixture(ids = ['a', 'b']) {
  const env = fixture(false)
  const { wrapper, draft, product } = env
  draft.platform = 'yandex'
  draft.platforms = ['yandex']
  product.productId = 'p'
  product.videoPool = ids.map(id => ({
    id, filename: id + '.mp4', width: 1080, height: 1920, size_bytes: 600000, duration: 25, fps: 25, codec: 'h264',
  }))
  const common = (id: string) => wrapper.get<HTMLInputElement>(`input[aria-label="随商品发布 ${id}.mp4"]`)
  const own = (id: string) => dialog().get<HTMLInputElement>(`input[aria-label="选用视频 ${id}.mp4"]`)
  const press = async (name: string) => {
    await button(wrapper, name).trigger('click')
    await flushPromises()
  }
  const dialog = () => new DOMWrapper(document.body).get('dialog[open]')
  const inDialog = async (name: string) => {
    await button(dialog(), name).trigger('click')
    await flushPromises()
  }
  await flushPromises()
  return { ...env, common, own, press, dialog, inDialog }
}

describe.each(['yandex', 'ozon', 'mercadolibre'] as const)('%s 草稿视频制作', platform => {
  it('工具栏可直接合成视频，优先使用选中的图片，否则按草稿共用图顺序带入', async () => {
    const { wrapper, draft, product, press, dialog, inDialog } = await videoFixture([])
    draft.platform = platform
    draft.platforms = [platform]
    draft.images.push({ assetId: 'red', role: 'detail', order: 1 })
    await flushPromises()
    if (platform === 'ozon') await wrapper.get('[data-region="sku"] input[aria-label="选择处理图片 pink"]').setValue(true)
    const builtin = [{ id: 'builtin:fresh_showcase', name: '轻快展示', source: 'builtin', removable: false, duration: 20 }]
    const get = vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { builtin, history: [], items: builtin } })
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue({ data: { video_id: 'b', video_pool: product.videoPool, updated_at: '2' } })
    const canvas = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
    try {
      expect(button(wrapper, '图集合成视频').isVisible()).toBe(true)
      await press('图集合成视频')
      await vi.dynamicImportSettled()
      await flushPromises()
      expect(dialog().find('[data-testid="video-compose-dialog"]').exists()).toBe(true)
      await inDialog('开始合成视频')
      expect(post).toHaveBeenCalledWith('/api/video-pool/compose-images', expect.objectContaining({
        product_id: 'p', image_ids: platform === 'ozon' ? ['pink'] : ['common', 'red'],
      }))
      expect(wrapper.emitted('poolChange')).toHaveLength(1)
      expect(draft.videoAssetIds).toBeUndefined()
    } finally {
      canvas.mockRestore()
      get.mockRestore()
      post.mockRestore()
    }
  })

  it('预览、上传和编辑只更新商品池，发布选择仅对 Yandex 开放', async () => {
    const { wrapper, common, draft, product, press, dialog, inDialog } = await videoFixture()
    draft.platform = platform
    draft.platforms = [platform]
    await flushPromises()
    if (platform === 'yandex') {
      await common('a').setValue(true)
      draft.skuItems[0]!.overrides.video_asset_ids = []
    } else {
      expect(wrapper.find('[aria-label^="随商品发布"]').exists()).toBe(false)
      expect(wrapper.text()).not.toContain('设置 SKU 视频')
      expect(wrapper.text()).toContain('不随当前平台的草稿发布')
    }
    await wrapper.get('[aria-label="预览视频 b.mp4"]').trigger('click')
    await flushPromises()
    expect(dialog().get('video').attributes('src')).toBe('/file?video=b')
    await inDialog('关闭')
    const result = { data: { video_id: 'b', video_pool: product.videoPool, updated_at: '2' } }
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue(result)
    const get = vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { builtin: [], history: [] } })
    try {
      await press('添加素材')
      await press('上传或导入视频')
      const input = dialog().get('input[type=file]')
      Object.defineProperty(input.element, 'files', { value: [new File(['内容'], 'b.mp4')] })
      await input.trigger('change')
      await flushPromises()
      await inDialog('完成')
      expect(wrapper.emitted('poolChange')).toHaveLength(1)
      await wrapper.get('[aria-label="编辑视频 a.mp4"]').trigger('click')
      await vi.dynamicImportSettled()
      await flushPromises()
      await dialog().get('[aria-label="关闭视频原声"]').trigger('click')
      await inDialog('生成新视频')
      await flushPromises()
      expect(wrapper.emitted('poolChange')).toHaveLength(2)
      if (platform === 'yandex') {
        expect(common('b').element.checked).toBe(false)
        expect(draft.videoAssetIds).toEqual(['a'])
        expect(draft.skuItems[0]!.overrides.video_asset_ids).toEqual([])
      } else {
        expect(draft.videoAssetIds).toBeUndefined()
        expect(draft.skuItems.every(row => row.overrides.video_asset_ids === undefined)).toBe(true)
        await press('发布预览')
        expect(dialog().find('[data-preview-video-sku]').exists()).toBe(false)
      }
    } finally {
      get.mockRestore()
      post.mockRestore()
    }
  })
})

describe('Yandex 图片和视频混排', () => {
  it('视频与图片在同一网格，全选、取消和批量处理图片都不改变视频的发布选择', async () => {
    const { wrapper, common, draft, controller, press, inDialog } = await videoFixture()
    const area = wrapper.get('[data-region="common"]')
    expect(area.get('[data-video-id="a"]').element.parentElement).toBe(area.get('[data-image-id="common"]').element.parentElement)
    expect(area.text()).toContain('00:25')
    expect(wrapper.text()).toContain('0 / 3 个 SKU 带视频')
    await button(area, '全选图片').trigger('click')
    expect(common('a').element.checked).toBe(false)
    await common('a').setValue(true)
    expect(wrapper.text()).toContain('3 / 3 个 SKU 带视频')
    await press('处理图片（1）')
    expect(wrapper.get('[role="dialog"][aria-label="批量处理图片"]').isVisible()).toBe(true)
    await press('处理图片（1）')
    await press('取消图片选择')
    expect(common('a').element.checked).toBe(true)
    await button(area, '全选图片').trigger('click')
    await press('移出共用区（1）')
    await inDialog('移出共用区')
    expect(controller.remove).toHaveBeenCalledWith(['common'])
    expect(draft.videoAssetIds).toEqual(['a'])
    await common('a').setValue(false)
    expect(draft.videoAssetIds).toEqual([])
    draft.targetSites = [{ platform: 'ozon', site: 'global', language: 'ru', listingCurrency: 'RUB' }]
    await flushPromises()
    expect(wrapper.find('[data-video-id]').exists()).toBe(true)
    expect(wrapper.find('[aria-label^="随商品发布"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('设置 SKU 视频')
  })

  it('共用一张图片的 SKU 能分别设专属和停用，保存、恢复跟随以及预览顺序一致', async () => {
    const { wrapper, common, own, draft, press, dialog, inDialog } = await videoFixture()
    await common('a').setValue(true)
    await wrapper.get('[data-region="sku"] [data-image-id="red"] button[aria-label^="设置"]').trigger('click')
    await flushPromises()
    const select = dialog().get('select')
    expect(select.findAll('option').map(item => item.element.value)).toEqual(['sku0', 'sku2'])
    await inDialog('单独选择')
    expect(button(dialog(), '确定').attributes('disabled')).toBeDefined()
    expect(own('a').element.checked).toBe(false)
    await own('b').setValue(true)
    await select.setValue('sku2')
    await inDialog('不带视频')
    expect(draft.skuItems.every(row => row.overrides.video_asset_ids === undefined)).toBe(true)
    await inDialog('确定')
    const sku = wrapper.get('[data-region="sku"]')
    expect(sku.get('[data-video-id="b"]').text()).toContain('专属')
    expect(wrapper.find('[data-region="common"] [data-video-id="b"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('2 / 3 个 SKU 带视频')
    const saved = normalizeDraftDetail(toBackendDraftDetail(draft))
    expect(saved.videoAssetIds).toEqual(['a'])
    expect(saved.skuItems.map(row => row.overrides.video_asset_ids)).toEqual([['b'], undefined, []])
    await press('发布预览')
    expect(dialog().get('[data-preview-video-sku="sku0"]').text()).toContain('b.mp4')
    expect(dialog().get('[data-preview-video-sku="sku1"]').text()).toContain('a.mp4')
    expect(dialog().get('[data-preview-video-sku="sku2"]').text()).toContain('不带视频')
    await dialog().get('button[aria-label="关闭发布预览 · Yandex"]').trigger('click')
    await press('设置 SKU 视频')
    await inDialog('跟随共用')
    await inDialog('确定')
    expect(draft.skuItems[0]!.overrides).not.toHaveProperty('video_asset_ids')
    await common('b').setValue(true)
    await wrapper.get('button[aria-label="后移视频 a.mp4"]').trigger('click')
    expect(draft.videoAssetIds).toEqual(['b', 'a'])
    await press('发布预览')
    expect(dialog().get('[data-preview-video-sku="sku0"]').findAll('button').map(btn => btn.text())).toEqual(['1 · b.mp4', '2 · a.mp4'])
  })

  it('专属视频独立调序，移除最后一个专属视频时保持明确停用，仍可手动恢复共用', async () => {
    const { wrapper, common, own, draft, inDialog, dialog } = await videoFixture()
    await common('a').setValue(true)
    const card = wrapper.get('[data-region="sku"] [data-image-id="pink"]')
    await card.get('button[aria-label^="设置"]').trigger('click')
    await flushPromises()
    await inDialog('单独选择')
    await own('a').setValue(true)
    await own('b').setValue(true)
    await dialog().get('button[aria-label="前移视频 b.mp4"]').trigger('click')
    await inDialog('确定')
    expect(draft.skuItems[1]!.overrides.video_asset_ids).toEqual(['b', 'a'])
    expect(draft.videoAssetIds).toEqual(['a'])
    for (const id of ['b', 'a']) {
      await wrapper.get(`[data-region="sku"] [data-video-id="${id}"] input`).setValue(false)
    }
    expect(draft.skuItems[1]!.overrides.video_asset_ids).toEqual([])
    expect(card.text()).toContain('不带视频')
    expect(common('a').element.checked).toBe(true)
    await card.get('button[aria-label^="设置"]').trigger('click')
    await flushPromises()
    await inDialog('跟随共用')
    await inDialog('确定')
    expect(card.text()).toContain('跟随共用 · 1')
  })

  it('多个 SKU 单独使用同一视频时，加入共用和取消共用不改动各自的选择', async () => {
    const { wrapper, draft, common, press, dialog, inDialog } = await videoFixture()
    draft.skuItems[0]!.overrides.video_asset_ids = ['b']
    draft.skuItems[1]!.overrides.video_asset_ids = ['b']
    await flushPromises()
    expect(wrapper.text()).toContain('2 / 3 个 SKU 带视频')
    await wrapper.get('[aria-label="将 b.mp4 也设为共用视频"]').trigger('click')
    expect(common('b').element.checked).toBe(true)
    expect(wrapper.text()).toContain('3 / 3 个 SKU 带视频')
    await common('b').setValue(false)
    expect(wrapper.text()).toContain('2 / 3 个 SKU 带视频')
    await press('2 个 SKU 单独使用')
    expect(dialog().get('select').findAll('option').map(item => item.element.value)).toEqual(['sku0', 'sku1'])
    await inDialog('不带视频')
    await inDialog('确定')
    expect(draft.skuItems.map(row => row.overrides.video_asset_ids)).toEqual([[], ['b'], undefined])
  })

  it('从无图 SKU 入口可配置视频，未选发布的 SKU 不计入统计或发布预览', async () => {
    const { wrapper, product, draft, press, dialog, inDialog, own } = await videoFixture()
    product.skuItems[0]!.image_asset_id = ''
    draft.skuItems[1]!.selected = false
    await press('设置 SKU 视频')
    await inDialog('单独选择')
    await own('b').setValue(true)
    await dialog().get('select').setValue('sku1')
    expect(dialog().text()).toContain('未选发布')
    await inDialog('单独选择')
    await own('a').setValue(true)
    await inDialog('确定')
    expect(wrapper.text()).toContain('1 / 2 个 SKU 带视频')
    expect(draft.skuItems[1]!.selected).toBe(false)
    await press('发布预览')
    expect(dialog().get('[data-preview-video-sku="sku0"]').text()).toContain('b.mp4')
    expect(dialog().find('[data-preview-video-sku="sku1"]').exists()).toBe(false)
  })

  it('选择上限为六个，弹窗内按下后移出不会关闭，点遮罩关闭并丢弃暂选', async () => {
    const ids = ['a', 'b', 'c', 'd', 'e', 'f', 'g']
    const { common, own, draft, press, dialog, inDialog } = await videoFixture(ids)
    for (const id of ids.slice(0, 6)) await common(id).setValue(true)
    expect(common('g').element.disabled).toBe(true)
    await common('a').setValue(false)
    expect(common('g').element.disabled).toBe(false)
    await press('设置 SKU 视频')
    const modal = dialog()
    await inDialog('单独选择')
    for (const id of ids.slice(0, 6)) await own(id).setValue(true)
    expect(own('g').element.disabled).toBe(true)
    const pointer = { isPrimary: true, button: 0, pointerId: 1 }
    await modal.get('select').trigger('pointerdown', pointer)
    await modal.trigger('pointerup', pointer)
    expect(!!document.querySelector('dialog[open]')).toBe(true)
    await modal.trigger('pointerdown', pointer)
    await modal.trigger('pointerup', pointer)
    expect(!!document.querySelector('dialog[open]')).toBe(false)
    expect(draft.skuItems[0]!.overrides).not.toHaveProperty('video_asset_ids')
  })

  it('未导入的采集源视频直接与图片混排在 Yandex 共用区，导入后原地替换为正式视频卡不重复', async () => {
    const { wrapper, draft, product } = await videoFixture([])
    const sourceUrl = 'https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/4001.mp4'
    product.sourceVideos = [{ url: sourceUrl, cover_url: 'https://img.alicdn.com/s4001.jpg', title: '实拍演示', position: 'main' }]
    await flushPromises()
    const area = wrapper.get('[data-region="common"]')
    const sourceCard = area.get(`[data-source-video-url="${sourceUrl}"]`)
    expect(sourceCard.element.parentElement).toBe(area.get('[data-image-id="common"]').element.parentElement)
    expect(area.text()).toContain('1 个采集视频待导入')
    expect(sourceCard.text()).toContain('采集视频 · 待导入')

    const importedAsset = {
      id: 'c'.repeat(64), filename: '实拍演示.mp4', width: 1080, height: 1080,
      size_bytes: 512000, duration: 18, fps: 25, codec: 'h264', source_url: sourceUrl,
    }
    let resolveImport!: (value: unknown) => void
    const post = vi.spyOn(apiClient, 'post').mockImplementationOnce(
      () => new Promise(resolve => { resolveImport = resolve }),
    )
    try {
      await sourceCard.findAll('button').find(btn => btn.text().includes('导入素材池'))!.trigger('click')
      await flushPromises()
      // 导入进行中时不弹出阻塞弹窗，仅在卡片上展示蒙层进度条，其他图片操作仍可正常勾选
      expect(document.querySelector('dialog[open]')).toBeNull()
      const overlay = sourceCard.get('[data-testid="video-progress-overlay"]')
      expect(overlay.text()).toContain('正在登记视频任务')
      expect(overlay.text()).not.toContain('%')
      await button(area, '全选图片').trigger('click')
      expect(wrapper.text()).toContain('处理图片（1）')

      resolveImport({ data: { video_id: importedAsset.id, video_pool: [importedAsset], updated_at: '10' } })
      await flushPromises()
      expect(post).toHaveBeenCalledWith('/api/video-pool/import-source', {
        product_id: 'p',
        source_url: sourceUrl,
        audio_mode: 'keep',
      })
      product.videoPool = [importedAsset]
      await flushPromises()
      expect(area.find(`[data-source-video-url="${sourceUrl}"]`).exists()).toBe(false)
      expect(area.get(`[data-video-id="${importedAsset.id}"]`).text()).toContain('随商品发布')
    } finally {
      post.mockRestore()
    }

    // 切换平台后仍可导入同一商品的源视频
    product.videoPool = []
    draft.platform = 'ozon'
    await flushPromises()
    expect(wrapper.find(`[data-source-video-url="${sourceUrl}"]`).exists()).toBe(true)
  })

  it('Yandex 草稿共用区源视频导入失败时，错误直接显示在对应视频卡片上', async () => {
    const { wrapper, product } = await videoFixture([])
    const sourceUrl = 'https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/4002.mp4'
    product.sourceVideos = [{ url: sourceUrl, cover_url: 'https://img.alicdn.com/s4002.jpg', title: '草稿源视频', position: 'main' }]
    await flushPromises()
    const post = vi.spyOn(apiClient, 'post').mockRejectedValueOnce(new Error('源视频下载失败（HTTP 403）'))
    try {
      const area = wrapper.get('[data-region="common"]')
      const sourceCard = area.get(`[data-source-video-url="${sourceUrl}"]`)
      await sourceCard.findAll('button').find(btn => btn.text().includes('导入素材池'))!.trigger('click')
      await flushPromises()
      expect(sourceCard.get('[data-testid="video-card-error"]').text()).toContain('HTTP 403')
      expect(sourceCard.text()).toContain('重试导入')
      expect(wrapper.findAll('[role="alert"]')).toHaveLength(1)
    } finally {
      post.mockRestore()
    }
  })
})
