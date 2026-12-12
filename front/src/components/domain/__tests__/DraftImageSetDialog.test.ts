import { enableAutoUnmount, flushPromises, mount, type DOMWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { computed, ref } from 'vue'
import DraftImageSetDialog from '../DraftImageSetDialog.vue'
import { createEmptyDraftDetail } from '@/constants/initialState'
import type { DraftImageWorkbenchController } from '@/composables/useDraftImageWorkbench'
import type { ImageBatchSnapshot } from '@/api/imageBatches'
import type { DraftSkuImageInspection, ImageSetPlan } from '@/api/draftImages'
import type { ImageAsset } from '@/types/workflow'
import { setOperationAvailability } from '@/utils/desktop'
import { launchDesktop } from '@/utils/desktopHandoff'

vi.mock('@/utils/desktopHandoff', () => ({ launchDesktop: vi.fn() }))
vi.mock('@/api/imagePresets', () => ({
  fetchImagePresets: vi.fn(async () => ({
    default_preset_by_platform: { mercadolibre: 'clean_white_ecom', yandex: 'yandex_vertical_info', ozon: 'yandex_vertical_info' },
    presets: [
      {
        id: 'clean_white_ecom', name: '极简白底高转化', description: '纯白干净主图', builtin: true,
        platforms: ['mercadolibre', 'yandex', 'ozon'], aspect_ratio: '1:1', default_common_strategy: 'preset_slots',
        style_prompt: '纯白极简风格', main_page_prompt: '主图', secondary_page_prompt: '副图',
        sku_page_prompt: 'SKU主图', missing_sku_page_prompt: '缺图SKU合成',
        slots: [
          { key: 'main', title: '主图', role: 'main', prompt: '主图' },
          { key: 'selling_point', title: '卖点', role: 'selling_point', prompt: '卖点' },
          { key: 'detail', title: '细节', role: 'detail', prompt: '细节' },
          { key: 'scene', title: '场景', role: 'scene', prompt: '场景' },
        ],
      },
      {
        id: 'yandex_vertical_info', name: '俄语竖版卖点信息图', description: '竖版信息图', builtin: true,
        platforms: ['yandex', 'ozon'], aspect_ratio: '3:4', default_common_strategy: 'preset_slots',
        style_prompt: '俄语竖版视觉', main_page_prompt: '竖版主图', secondary_page_prompt: '竖版副图',
        sku_page_prompt: 'SKU竖版', missing_sku_page_prompt: '缺图SKU竖版',
        slots: [
          { key: 'main', title: '主图', role: 'main', prompt: '主图' },
          { key: 'selling_point', title: '卖点', role: 'selling_point', prompt: '卖点' },
        ],
      },
    ],
    builtin_system_prompt: '内置系统规则',
  })),
}))

enableAutoUnmount(afterEach)
function button(wrapper: { findAll(selector: string): DOMWrapper<Element>[] }, text: string) {
  return wrapper.findAll('button').find(item => item.text() === text)!
}
const plan: ImageSetPlan = { style: '统一白色背景', user_prompt: '', pages: [
  { key: 'main', title: '主图', role: 'main', prompt: '重新构图展示商品', source_image_ids: ['source'] },
  { key: 'detail', title: '细节', role: 'detail', prompt: '展示已有材质细节', source_image_ids: ['source'] },
] }
function snapshot(): ImageBatchSnapshot {
  return { conversation_id: 'set', product_id: 'p', draft_id: 'd', prompt: '生成套图', created_at: '', updated_at: '',
    total: 2, completed: 2, success: 2, failed: 0, queued: 0, running: 0, terminal: true, image_set: plan,
    items: plan.pages.map((page, index) => ({ index, source_id: page.key, source_url: '', status: 'success', error: '',
      outcome_unknown: false, started_at: '', finished_at: '', result_asset_ids: [page.key], result_urls: [`/${page.key}.png`] })),
  }
}
async function fixture(
  saved?: ImageBatchSnapshot,
  withSkus = false,
  inspection: DraftSkuImageInspection | null = null,
  stubTeleport = true,
) {
  setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: [], desktop_reason: '', blocked_use_cases: {} })
  const draft = createEmptyDraftDetail(); draft.draftId = 'd'; draft.updatedAt = 'version'; draft.language = 'ru'; draft.platform = 'mercadolibre'
  const images: ImageAsset[] = ['source', 'main', 'detail', 'red-original', 'red-result'].map(id => ({ id, url: `/${id}.png`, path: '', previewUrl: '', origin: 'source', usage: 'detail', platforms: [], selected: true, isMain: false, status: 'ready', width: 800, height: 800 }))
  const batch = ref<ImageBatchSnapshot | null>(saved || null), busy = ref(false)
  const skuInspection = ref<DraftSkuImageInspection | null>(inspection)
  const controller: DraftImageWorkbenchController = {
    busy: computed(() => busy.value), saving: ref(false), checking: ref(false), batch, skuInspection, notice: ref(''), undoLabel: computed(() => ''), redoLabel: computed(() => ''),
    start: vi.fn(), resumeTranslation: vi.fn(), resumeImageSet: vi.fn(), add: vi.fn(), upload: vi.fn(), confirmKeep: vi.fn(), resetOriginal: vi.fn(), remove: vi.fn(), reorder: vi.fn(), undo: vi.fn(), redo: vi.fn(),
    planSet: vi.fn(async () => ({ ok: true, plan: structuredClone(plan), updated_at: 'planned-version' })), generateSet: vi.fn(), applySet: vi.fn(),
  }
  const skus = withSkus ? ['red-small', 'red-large'].map(skuId => ({ skuId, name: skuId, imageAssetId: 'red-original', inherited: true, selected: true })) : []
  const wrapper = mount(DraftImageSetDialog, {
    attachTo: document.body,
    props: { open: false, draft, images, referenceIds: ['source'], controller, skus },
    global: stubTeleport ? { stubs: { Teleport: true } } : undefined,
  })
  await flushPromises()
  await wrapper.setProps({ open: true }); await flushPromises()
  return { wrapper, controller, batch, busy }
}

describe('预设直出套图与缺图 SKU 合成', () => {
  it('默认按模板槽位生成共用主图并合并共用原图 SKU，支持一键直出', async () => {
    const { wrapper, controller } = await fixture(undefined, true)
    expect(wrapper.findAll('input[aria-label^="生成 SKU 图"]')).toHaveLength(1)
    expect(wrapper.text()).toContain('red-small、red-large')
    expect(wrapper.get('[data-testid="active-preset-slots"]').text()).toContain('1. 主图')
    expect(wrapper.get('[data-testid="active-preset-slots"]').text()).toContain('4. 场景')
    expect(wrapper.text()).toContain('预计生成 5 张图片')
    await button(wrapper, '按预设直出 5 张').trigger('click'); await flushPromises()
    expect(controller.planSet).toHaveBeenCalledWith(['source'], 4, '', ['red-small', 'red-large'], {
      presetId: 'clean_white_ecom', commonStrategy: 'preset_slots', skuVisualSpecs: [],
    })
    expect(controller.generateSet).toHaveBeenCalledWith(expect.objectContaining({ style: '统一白色背景' }), 'planned-version')
  })

  it('缺图 SKU 区分规格明确自动合成与外观模糊需补描述', async () => {
    const inspection: DraftSkuImageInspection = {
      bound_sku_count: 1,
      candidate_reference_ids: ['source'],
      missing_with_facts: [{
        group_key: 'm_black', sku_ids: ['black-s', 'black-m'], names: ['黑色 S', '黑色 M'],
        options_summary: '黑色', has_visual_facts: true, auto_description: '目标规格：黑色。',
        candidate_reference_ids: ['source'],
      }],
      missing_needs_visual_fact: [{
        group_key: 'm_amb', sku_ids: ['style-a'], names: ['A款'],
        options_summary: 'A款', has_visual_facts: false, auto_description: '',
        candidate_reference_ids: ['source'],
      }],
    }
    const { wrapper, controller } = await fixture(undefined, true, inspection)
    // 规格明确缺图默认勾选，外观模糊缺图默认不勾选（4 共用槽位 + 1 有图 SKU + 1 明确缺图 SKU = 6）
    expect(wrapper.text()).toContain('缺图 SKU · 规格明确')
    expect(wrapper.text()).toContain('缺图 SKU · 规格名不足以确认外观')
    expect(wrapper.text()).toContain('预计生成 6 张图片')
    // 缺图模糊 SKU 通过可视化缩略图切换基准图（非 ID 下拉框）并填写描述
    await wrapper.get('input[aria-label="合成缺图 SKU A款"]').setValue(true)
    expect(wrapper.findAll('[data-testid="ambiguous-ref-option"]')).toHaveLength(1)
    expect(button(wrapper, '预览/微调方案').attributes('disabled')).toBeDefined()
    await wrapper.get('input[aria-label="外观描述 A款"]').setValue('墨绿色磨砂机身')
    expect(button(wrapper, '预览/微调方案').attributes('disabled')).toBeUndefined()
    await button(wrapper, '预览/微调方案').trigger('click'); await flushPromises()
    expect(controller.planSet).toHaveBeenCalledWith(
      ['source'], 4, '', ['red-small', 'red-large', 'black-s', 'black-m'],
      {
        presetId: 'clean_white_ecom',
        commonStrategy: 'preset_slots',
        skuVisualSpecs: [{ sku_ids: ['style-a'], reference_image_ids: ['source'], visual_description: '墨绿色磨砂机身' }],
      },
    )
  })

  it('支持仅补画缺图 SKU 模式、预设卡片切换与快捷补充要求追加', async () => {
    const inspection: DraftSkuImageInspection = {
      bound_sku_count: 1,
      candidate_reference_ids: ['source', 'detail'],
      missing_with_facts: [{
        group_key: 'm_black', sku_ids: ['black-s'], names: ['黑色 S'],
        options_summary: '黑色', has_visual_facts: true, auto_description: '目标规格：黑色。',
        candidate_reference_ids: ['source'],
      }],
      missing_needs_visual_fact: [{
        group_key: 'm_amb', sku_ids: ['style-a'], names: ['A款'],
        options_summary: 'A款', has_visual_facts: false, auto_description: '',
        candidate_reference_ids: ['source', 'detail'],
      }],
    }
    const { wrapper, controller } = await fixture(undefined, true, inspection)
    // 点击第二张风格预设卡片切换预设（槽位数自动同步为 2 张），并点击快捷标签追加要求
    await wrapper.get('[data-testid="image-preset-card"][data-preset-id="yandex_vertical_info"]').trigger('click')
    expect(wrapper.text()).toContain('将按当前模板槽位生成（2 / 2 张）')
    await wrapper.findAll('button').find(b => b.text().includes('去掉全部装饰文字与角标'))!.trigger('click')
    // 切换至「仅补画缺图 SKU」范围，不提交共用图和已有原图 SKU
    await wrapper.get('input[value="missing_only"]').setValue()
    await wrapper.get('input[aria-label="合成缺图 SKU A款"]').setValue(true)
    await wrapper.get('button[aria-label="选择基准图 detail"]').trigger('click')
    await wrapper.get('input[aria-label="外观描述 A款"]').setValue('深海蓝磨砂款')
    await button(wrapper, '按预设直出 2 张').trigger('click'); await flushPromises()
    expect(controller.planSet).toHaveBeenCalledWith(
      [], undefined, '去掉全部装饰文字与角标', ['black-s'],
      {
        presetId: 'yandex_vertical_info',
        commonStrategy: 'preset_slots',
        skuVisualSpecs: [{ sku_ids: ['style-a'], reference_image_ids: ['detail'], visual_description: '深海蓝磨砂款' }],
      },
    )
  })

  it('支持调整固定槽位张数与切换 1 对 1 原图换风，只生成共用主图时仅提交共用参考素材', async () => {
    const { wrapper, controller } = await fixture(undefined, true)
    await wrapper.get('input[value="common"]').setValue()
    await wrapper.get('[data-testid="image-set-count"]').setValue('3')
    expect(wrapper.find('input[aria-label^="生成 SKU 图"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('预计生成 3 张图片')
    await wrapper.get('form').trigger('submit'); await flushPromises()
    expect(controller.planSet).toHaveBeenCalledWith(['source'], 3, '', [], {
      presetId: 'clean_white_ecom', commonStrategy: 'preset_slots', skuVisualSpecs: [],
    })
    // 切回按原图 1 对 1 换风时，按所选参考原图张数提交
    await button(wrapper, '返回调整').trigger('click')
    await wrapper.get('input[value="redraw_each"]').setValue()
    expect(wrapper.text()).toContain('预计生成 1 张图片')
    await wrapper.get('form').trigger('submit'); await flushPromises()
    expect(controller.planSet).toHaveBeenLastCalledWith(['source'], 1, '', [], {
      presetId: 'clean_white_ecom', commonStrategy: 'redraw_each', skuVisualSpecs: [],
    })
  })

  it('只生成 SKU 图时只提交已选规格，缺少目标时不能提交', async () => {
    const { wrapper, controller } = await fixture(undefined, true)
    await wrapper.get('input[value="sku"]').setValue()
    expect(wrapper.find('[data-testid="image-set-count"]').exists()).toBe(false)
    expect(wrapper.find('input[aria-label^="套图参考"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('预计生成 1 张图片')
    const sku = wrapper.get('input[aria-label^="生成 SKU 图"]')
    await sku.setValue(false)
    await wrapper.get('form').trigger('submit')
    expect(controller.planSet).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('预计生成 0 张图片')
    await wrapper.get('input[aria-label^="生成 SKU 图"]').setValue(true)
    expect(wrapper.text()).toContain('预计生成 1 张图片')
    expect(button(wrapper, '预览/微调方案').attributes('disabled')).toBeUndefined()
    await wrapper.get('form').trigger('submit')
    expect(controller.planSet).toHaveBeenCalledWith([], undefined, '', ['red-small', 'red-large'], {
      presetId: 'clean_white_ecom', commonStrategy: 'preset_slots', skuVisualSpecs: [],
    })
  })

  it('SKU 合成图结果展示核对提示徽章，可单独采用且不参与共用图排序', async () => {
    const saved = snapshot()
    saved.image_set = { style: plan.style, pages: [...plan.pages, {
      key: 'sku-red', title: '红色规格图', role: 'main', prompt: '规格主图',
      source_image_ids: ['red-original'], scope: 'sku', sku_ids: ['red-small', 'red-large'],
      sku_source_mode: 'synthesized', visual_description: '红色主体',
    }] }
    saved.items.push({ ...saved.items[0], index: 2, source_id: 'sku-red', result_asset_ids: ['red-result'] })
    const { wrapper, controller } = await fixture(saved, true)
    const skuCard = wrapper.get('[data-set-page="sku-red"]')
    expect(skuCard.text()).toContain('SKU 合成图 · red-small、red-large')
    expect(skuCard.text()).toContain('由基准图按规格合成')
    expect(skuCard.find('[data-testid="synthesized-comparison"]').exists()).toBe(true)
    expect(skuCard.text()).toContain('依据事实：红色主体')
    expect(skuCard.find('button[aria-label^="前移"]').exists()).toBe(false)
    await wrapper.get('input[aria-label="采用 主图"]').setValue(false)
    await wrapper.get('input[aria-label="采用 细节"]').setValue(false)
    await button(wrapper, '采用 1 张并更新图片').trigger('click')
    expect(controller.applySet).toHaveBeenCalledWith([], ['sku-red'])
  })

  it('先组装预设方案，允许调整风格、补充要求与单页设计后再生成', async () => {
    const { wrapper, controller } = await fixture()
    await wrapper.get('textarea').setValue('简洁风格')
    await wrapper.get('form').trigger('submit'); await flushPromises()
    expect(controller.planSet).toHaveBeenCalledWith(['source'], 4, '简洁风格', [], {
      presetId: 'clean_white_ecom', commonStrategy: 'preset_slots', skuVisualSpecs: [],
    })
    expect(controller.generateSet).not.toHaveBeenCalled()
    const areas = wrapper.findAll('textarea')
    await areas[0].setValue('统一浅灰背景')
    await areas[2].setValue('保留商品颜色，重新设计主图')
    await button(wrapper, '开始生成 2 张').trigger('click')
    expect(controller.generateSet).toHaveBeenCalledWith(expect.objectContaining({ style: '统一浅灰背景', pages: expect.arrayContaining([
      expect.objectContaining({ prompt: '保留商品颜色，重新设计主图' }),
    ]) }), 'planned-version')
    expect(controller.applySet).not.toHaveBeenCalled()
  })

  it('设计内容缺失时不提交套图，补全后确认生成交由工作台交接桌面', async () => {
    const { wrapper, controller } = await fixture()
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: ['image.translate'], desktop_reason: '需要本机', blocked_use_cases: {} })
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    await wrapper.findAll('textarea')[2].setValue('')
    expect(wrapper.get('form').element.checkValidity()).toBe(false)
    await button(wrapper, '开始生成 2 张').trigger('click')
    expect(launchDesktop).not.toHaveBeenCalled()
    expect(controller.generateSet).not.toHaveBeenCalled()
    await wrapper.findAll('textarea')[2].setValue('保留商品颜色')
    expect(wrapper.get('form').element.checkValidity()).toBe(true)
    await button(wrapper, '开始生成 2 张').trigger('click')
    expect(launchDesktop).not.toHaveBeenCalled()
    expect(controller.generateSet).toHaveBeenCalledOnce()
  })

  it('结果页单张重做在网页需要桌面时交由工作台携带参数交接，不裸唤桌面', async () => {
    const { wrapper, controller } = await fixture(snapshot())
    setOperationAvailability({ delegated_use_cases: [], desktop_use_cases: ['image.translate'], desktop_reason: '需要本机', blocked_use_cases: {} })
    await wrapper.get('button[aria-label="重做 主图"]').trigger('click')
    expect(launchDesktop).not.toHaveBeenCalled()
    expect(controller.generateSet).toHaveBeenCalledOnce()
    expect(controller.generateSet).toHaveBeenCalledWith(undefined, 'version', ['main'])
  })

  it('恢复已有结果，调整采用顺序，单张重做使用原任务', async () => {
    const { wrapper, controller } = await fixture(snapshot())
    expect(wrapper.findAll('[data-set-page]')).toHaveLength(2)
    await wrapper.get('button[aria-label="前移 细节"]').trigger('click')
    expect(wrapper.text()).toContain('1. 细节 → 2. 主图')
    await button(wrapper, '采用 2 张并替换共用图').trigger('click')
    expect(controller.applySet).toHaveBeenCalledWith([
      { assetId: 'detail', role: 'main', order: 0, label: '细节' },
      { assetId: 'main', role: 'detail', order: 1, label: '主图' },
    ])
    await wrapper.get('button[aria-label="重做 主图"]').trigger('click')
    expect(controller.generateSet).toHaveBeenCalledWith(undefined, 'version', ['main'])
  })

  it('部分失败只采用成功项；取消采用不会因重新读取结果而恢复', async () => {
    const saved = snapshot(); saved.items[1].status = 'failed'; saved.items[1].error = '服务繁忙'; saved.success = 1; saved.failed = 1
    const { wrapper, controller, batch } = await fixture(saved)
    expect(wrapper.text()).toContain('服务繁忙')
    await wrapper.get('input[aria-label="采用 主图"]').setValue(false)
    batch.value = structuredClone(saved); await flushPromises()
    expect(button(wrapper, '采用 0 张并替换共用图').attributes('disabled')).toBeDefined()
    expect(controller.applySet).not.toHaveBeenCalled()
    expect(wrapper.find('input[aria-label="采用 细节"]').exists()).toBe(false)
  })

  it('处理中禁用重做和采用，允许关闭后重新查看', async () => {
    const { wrapper, busy } = await fixture(snapshot())
    busy.value = true; await flushPromises()
    expect(button(wrapper, '采用 2 张并替换共用图').attributes('disabled')).toBeDefined()
    expect(wrapper.get('button[aria-label="重做 主图"]').attributes('disabled')).toBeDefined()
    await button(wrapper, '关闭').trigger('click')
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('完成先后不改变默认采用顺序', async () => {
    const partial = snapshot(); partial.terminal = false; partial.completed = 1; partial.success = 1; partial.running = 1
    partial.items[0].status = 'running'; partial.items[0].result_asset_ids = []
    const { wrapper, batch } = await fixture(partial)
    expect(wrapper.text()).toContain('1. 细节')
    batch.value = snapshot(); await flushPromises()
    expect(wrapper.text()).toContain('1. 主图 → 2. 细节')
  })

  it('生成套图改为原地工作区展示，支持返回图片列表而不创建顶层抽屉遮罩', async () => {
    const showModal = vi.spyOn(HTMLDialogElement.prototype, 'showModal')
    try {
      const { wrapper } = await fixture()
      expect(showModal).not.toHaveBeenCalled()
      expect(wrapper.find('dialog[open]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="image-set-dialog"]').exists()).toBe(true)
      await wrapper.get('[data-testid="image-set-back"]').trigger('click')
      expect(wrapper.emitted('close')).toHaveLength(1)
    } finally {
      showModal.mockRestore()
    }
  })

  it('1 对 1 生成时单卡按住「查看原图」仅切换当前卡片为对应原图，松开即恢复，且不展示全局查看原图', async () => {
    const saved = snapshot()
    saved.image_set = {
      style: plan.style,
      common_strategy: 'redraw_each',
      pages: [
        { key: 'main', title: '主图', role: 'main', prompt: '重新构图展示商品', source_image_ids: ['source'] },
        { key: 'detail', title: '细节', role: 'detail', prompt: '展示已有材质细节', source_image_ids: ['red-original'] },
      ],
    }
    const { wrapper } = await fixture(saved)
    const card = (key: string) => wrapper.get(`[data-set-page="${key}"]`)
    expect(wrapper.find('[data-testid="toggle-global-originals"]').exists()).toBe(false)
    expect(card('main').get('img').attributes('src')).toBe('/main.png')
    expect(card('detail').get('img').attributes('src')).toBe('/detail.png')

    // 普通 click 不会停留在原图状态
    await card('main').get('[data-testid="hold-view-original"]').trigger('click')
    expect(card('main').get('img').attributes('src')).toBe('/main.png')

    // 按住第一张卡的查看原图：仅第一张切换为原图 source，第二张保持生成图不变
    await card('main').get('[data-testid="hold-view-original"]').trigger('pointerdown', { pointerType: 'mouse', button: 0 })
    expect(card('main').get('img').attributes('src')).toBe('/source.png')
    expect(card('main').find('[data-testid="holding-original-badge"]').exists()).toBe(true)
    expect(card('detail').get('img').attributes('src')).toBe('/detail.png')
    expect(card('detail').find('[data-testid="holding-original-badge"]').exists()).toBe(false)

    // 松开后立即恢复生成图
    await card('main').get('[data-testid="hold-view-original"]').trigger('pointerup')
    expect(card('main').get('img').attributes('src')).toBe('/main.png')
    expect(card('main').find('[data-testid="holding-original-badge"]').exists()).toBe(false)

    // 按住第二张卡切换为其独立原图 red-original，移出指针区域自动恢复
    await card('detail').get('[data-testid="hold-view-original"]').trigger('pointerdown', { pointerType: 'mouse', button: 0 })
    expect(card('detail').get('img').attributes('src')).toBe('/red-original.png')
    await card('detail').get('[data-testid="hold-view-original"]').trigger('pointerleave')
    expect(card('detail').get('img').attributes('src')).toBe('/detail.png')
  })

  it('非 1 对 1 生成（固定槽位 / 合成图）隐藏单卡查看原图，提供全局查看原图并在对照灯箱支持多参考图切换', async () => {
    const saved = snapshot()
    saved.image_set = {
      style: plan.style,
      common_strategy: 'preset_slots',
      pages: [
        { key: 'main', title: '主图', role: 'main', prompt: '白底主图', source_image_ids: ['source'] },
        { key: 'detail', title: '卖点图', role: 'detail', prompt: '多参考图卖点', source_image_ids: ['source', 'red-original'] },
        {
          key: 'sku-bound', title: '已有图 SKU', role: 'main', prompt: 'SKU 换风',
          source_image_ids: ['red-original'], scope: 'sku', sku_ids: ['red-small'], sku_source_mode: 'original',
        },
      ],
    }
    saved.items.push({ ...saved.items[0], index: 2, source_id: 'sku-bound', result_asset_ids: ['red-result'] })
    saved.total = 3; saved.completed = 3; saved.success = 3

    await fixture(saved, true, null, false)
    // 非 1 对 1 的共用槽位卡不展示单卡「查看原图」，而 1 对 1 的已有图 SKU 卡仍保留单卡「查看原图」
    expect(document.body.querySelector('[data-set-page="main"] [data-testid="hold-view-original"]')).toBeNull()
    expect(document.body.querySelector('[data-set-page="detail"] [data-testid="hold-view-original"]')).toBeNull()
    expect(document.body.querySelector('[data-set-page="sku-bound"] [data-testid="hold-view-original"]')).not.toBeNull()

    // 顶部展示全局「查看原图（2）」按钮，点击展开全局原图面板
    const globalBtn = document.body.querySelector('[data-testid="toggle-global-originals"]') as HTMLButtonElement
    expect(globalBtn.textContent).toContain('查看原图（2）')
    globalBtn.click()
    await flushPromises()
    const panel = document.body.querySelector('[data-testid="global-originals-panel"]')!
    const globalThumbs = panel.querySelectorAll<HTMLButtonElement>('[data-testid="global-original-thumb"]')
    expect(globalThumbs).toHaveLength(2)

    // 点击全局原图缩略图打开放大预览，同样保持非模态且层级在主抽屉之上、AI 气泡之下
    const showModal = vi.spyOn(HTMLDialogElement.prototype, 'showModal')
    try {
      globalThumbs[0].click()
      await flushPromises()
      expect(showModal).not.toHaveBeenCalled()
      const previewDialog = document.body.querySelector<HTMLDialogElement>('dialog[open] img[alt="全局原图完整预览"]')?.closest('dialog')
      expect(previewDialog?.getAttribute('aria-modal')).toBe('false')
      expect(previewDialog?.getAttribute('style')).toContain('z-index: 60')
    } finally {
      showModal.mockRestore()
    }

    // 多参考图卡片点击「对照」打开灯箱，可在多张参考素材间切换
    ;(document.body.querySelector('[data-set-page="detail"] [data-testid="open-compare-lightbox"]') as HTMLButtonElement).click()
    await flushPromises()
    const lightbox = document.body.querySelector('[data-testid="image-set-compare-lightbox"]')!
    expect(lightbox.textContent).toContain('本页参考素材')
    const switcherBtns = lightbox.querySelectorAll<HTMLButtonElement>('[data-testid="compare-ref-switcher"] button')
    expect(switcherBtns).toHaveLength(2)
    expect(lightbox.querySelector('img')?.getAttribute('src')).toBe('/source.png')
    switcherBtns[1].click()
    await flushPromises()
    expect(switcherBtns[1].getAttribute('aria-pressed')).toBe('true')
    expect(lightbox.querySelector('img')?.getAttribute('src')).toBe('/red-original.png')
  })

  it('套图验收支持按分组筛选，合成图点击悬浮基准角标可打开站内并排对照灯箱并遵循遮罩手势', async () => {
    const saved = snapshot()
    saved.image_set = {
      style: plan.style,
      pages: [
        ...plan.pages,
        {
          key: 'sku-red', title: '红色规格图', role: 'main', prompt: '规格主图',
          source_image_ids: ['red-original'], scope: 'sku', sku_ids: ['red-small', 'red-large'],
          sku_source_mode: 'synthesized', visual_description: '红色主体，哑光杯身',
        },
      ],
    }
    saved.items[1].status = 'failed'
    saved.items[1].error = '网络超时'
    saved.items[1].result_asset_ids = []
    saved.items.push({ ...saved.items[0], index: 2, source_id: 'sku-red', result_asset_ids: ['red-result'] })
    saved.total = 3; saved.completed = 3; saved.success = 2; saved.failed = 1

    const { wrapper } = await fixture(saved, true)
    const tabs = wrapper.get('[data-testid="result-filter-tabs"]').findAll('[role="tab"]')
    expect(tabs.map(t => t.text())).toEqual(['全部 (3)', '共用主图 (2)', 'SKU 缺图合成 (1)', '失败项 (1)'])

    // 切到「SKU 缺图合成」仅展示合成图卡片，同时底部顺序胶片条仍展示已采用共用图
    await tabs.find(t => t.text().startsWith('SKU 缺图合成'))!.trigger('click')
    expect(wrapper.findAll('[data-set-page]')).toHaveLength(1)
    expect(wrapper.find('[data-set-page="sku-red"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="adoption-filmstrip"]').exists()).toBe(true)

    // 点击右下角悬浮基准缩略角标打开站内并排对照灯箱（保持非模态、层级位于主抽屉之上且低于 AI 气泡）
    const showModal = vi.spyOn(HTMLDialogElement.prototype, 'showModal')
    try {
      await wrapper.get('[data-set-page="sku-red"] [data-testid="synthesized-ref-pip"]').trigger('click')
      await flushPromises()
      expect(showModal).not.toHaveBeenCalled()
      const lightbox = wrapper.get('[data-testid="image-set-compare-lightbox"]')
      expect(lightbox.text()).toContain('参考基准图')
      expect(lightbox.text()).toContain('新生成结果图')
      expect(lightbox.text()).toContain('依据事实：红色主体，哑光杯身')

      // 验证灯箱层级与遮罩手势：内部按下拖出到遮罩松开不关闭；正常在遮罩按下并松开仅关闭灯箱、不关闭主抽屉
      const openDialogs = wrapper.findAll('dialog[open]')
      const compareDialog = openDialogs[openDialogs.length - 1]
      const backdrops = wrapper.findAll('[data-testid="workspace-dialog-backdrop"]')
      const compareBackdrop = backdrops[backdrops.length - 1]
      expect(compareDialog.attributes('aria-modal')).toBe('false')
      expect(compareDialog.attributes('style')).toContain('z-index: 60')
      expect(compareBackdrop.attributes('style')).toContain('z-index: 60')

      const pointer = { isPrimary: true, button: 0, pointerId: 1 }
      await compareDialog.get('img').trigger('pointerdown', pointer)
      await compareBackdrop.trigger('pointerup', pointer)
      expect(wrapper.find('[data-testid="image-set-compare-lightbox"]').exists()).toBe(true)

      await compareBackdrop.trigger('pointerdown', pointer)
      await compareBackdrop.trigger('pointerup', pointer)
      await flushPromises()
      expect(wrapper.find('[data-testid="image-set-compare-lightbox"]').exists()).toBe(false)
      expect(wrapper.emitted('close')).toBeUndefined()
    } finally {
      showModal.mockRestore()
    }
  })

  it('查看套图与预览微调页简要展示所选模板、生成方式、比例与补充要求', async () => {
    const saved = snapshot()
    saved.image_set = {
      style: plan.style,
      mode: 'preset_direct',
      preset_id: 'yandex_vertical_info',
      common_strategy: 'redraw_each',
      aspect_ratio: '3:4',
      user_prompt: '彻底擦除底部配件文字',
      pages: plan.pages,
    }
    const { wrapper } = await fixture(saved)
    const meta = wrapper.get('[data-testid="image-set-result-meta"]')
    expect(meta.text()).toContain('模板：俄语竖版卖点信息图')
    expect(meta.text()).toContain('原图 1 对 1 换风')
    expect(meta.text()).toContain('3:4')
    expect(wrapper.get('[data-testid="image-set-result-user-prompt"]').text()).toContain('补充要求：彻底擦除底部配件文字')

    // 预览微调页同样展示已选模板与生成方式
    const previewFixture = await fixture()
    const previewPlan: ImageSetPlan = {
      style: plan.style,
      mode: 'preset_direct',
      preset_id: 'clean_white_ecom',
      common_strategy: 'preset_slots',
      aspect_ratio: '1:1',
      user_prompt: '',
      pages: plan.pages,
    }
    previewFixture.controller.planSet = vi.fn(async () => ({
      ok: true,
      updated_at: 'planned-v2',
      plan: previewPlan,
    }))
    await previewFixture.wrapper.get('form').trigger('submit')
    await flushPromises()
    const previewMeta = previewFixture.wrapper.get('[data-testid="image-set-preview-meta"]')
    expect(previewMeta.text()).toContain('模板：极简白底高转化')
    expect(previewMeta.text()).toContain('固定槽位直出')
    expect(previewMeta.text()).toContain('1:1')
  })

  it('结果素材读取中仅展示正在读取结果，不误报红色素材缺失；仅终态空闲且素材真缺失时才提示', async () => {
    const partial = snapshot()
    partial.terminal = false
    partial.completed = 1
    partial.success = 1
    partial.running = 1
    partial.items[0].status = 'success'
    partial.items[0].result_asset_ids = ['not-loaded-yet']
    partial.items[1].status = 'running'
    partial.items[1].result_asset_ids = []

    const { wrapper, batch, busy } = await fixture(partial)
    busy.value = true
    await flushPromises()
    const firstCard = () => wrapper.get('[data-set-page="main"]')
    expect(firstCard().text()).toContain('正在读取结果…')
    expect(firstCard().text()).not.toContain('结果素材缺失')

    // 批次已终态且空闲，但结果素材仍不在素材池中：不再显示正在读取，明确提示缺失并引导重做。
    const missingTerminal = snapshot()
    missingTerminal.items[0].result_asset_ids = ['deleted-from-pool']
    batch.value = missingTerminal
    busy.value = false
    await flushPromises()
    expect(firstCard().text()).toContain('结果素材缺失')
    expect(firstCard().text()).not.toContain('正在读取结果…')
    expect(firstCard().text()).toContain('该结果已不在商品素材池中')
  })

  it('缺图诊断包含已绑图 SKU 时自动剔除，不将其继续列为缺图待补目标', async () => {
    const staleInspection: DraftSkuImageInspection = {
      bound_sku_count: 0,
      candidate_reference_ids: ['source'],
      missing_with_facts: [
        {
          group_key: 'm_already_bound', sku_ids: ['red-small', 'red-large'], names: ['red-small', 'red-large'],
          options_summary: '红色', has_visual_facts: true, auto_description: '目标规格：红色。',
          candidate_reference_ids: ['source'],
        },
      ],
      missing_needs_visual_fact: [],
    }
    const { wrapper, controller } = await fixture(undefined, true, staleInspection)
    // red-small / red-large 在 skus 中已绑定有效图片 red-original，不应再出现缺图区或「仅补画缺图 SKU」选项。
    expect(wrapper.text()).not.toContain('缺图 SKU · 规格明确')
    expect(wrapper.find('input[name="image-set-scope"][value="missing_only"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('预计生成 5 张图片')
    await button(wrapper, '按预设直出 5 张').trigger('click')
    await flushPromises()
    expect(controller.planSet).toHaveBeenCalledWith(['source'], 4, '', ['red-small', 'red-large'], {
      presetId: 'clean_white_ecom', commonStrategy: 'preset_slots', skuVisualSpecs: [],
    })
  })
})
