import { enableAutoUnmount, flushPromises, mount, type DOMWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { computed, reactive, ref } from 'vue'
import DraftImageWorkbench from '../DraftImageWorkbench.vue'
import { createEmptyDraftDetail, createEmptyDraftProductContext } from '@/constants/initialState'
import { setOperationAvailability } from '@/utils/desktop'
import { launchDesktop } from '@/utils/desktopHandoff'
import type { DraftImageWorkbenchController } from '@/composables/useDraftImageWorkbench'
import type { ImageBatchSnapshot } from '@/api/imageBatches'
import type { ImageAsset } from '@/types/workflow'

vi.mock('@/utils/desktopHandoff', () => ({ launchDesktop: vi.fn() }))

enableAutoUnmount(afterEach)
function button(wrapper: { findAll(selector: string): DOMWrapper<Element>[] }, text: string) { return wrapper.findAll('button').find(item => item.text() === text)! }
function fixture() {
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
  const wrapper = mount(DraftImageWorkbench, { attachTo: document.body, props: { draft, productContext: product, loading: false, controller }, global: { stubs: { Teleport: true } } })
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
