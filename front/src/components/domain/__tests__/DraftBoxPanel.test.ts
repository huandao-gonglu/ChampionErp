import { useAiChatStore } from '@/stores/aiChat'
import { useSkuOcrStore } from '@/stores/skuOcr'
import { createPinia, setActivePinia } from 'pinia'
// @vitest-environment jsdom

import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import DraftBoxPanel from '@/components/domain/DraftBoxPanel.vue'
import { formatDateTime } from '@/utils/format'
import { useListSessionsStore } from '@/stores/listSessions'
import { useAiPageContextStore } from '@/stores/aiPageContext'
import type { DraftIndexItem, MarketplaceOption } from '@/types/workflow'

import { readCatalogPage, previewDelete } from '@/api/workflow/catalogPage'
vi.mock('@/api/workflow/catalogPage', () => ({ readCatalogPage: vi.fn(), previewDelete: vi.fn() }))

type Fixture = DraftIndexItem
let fixture: Fixture[]
async function mountFixture({ props }: { props: { drafts: Fixture[]; platformOptions: MarketplaceOption[]; storeConfig: object; loading: boolean; notice?: string }; global?: object }) {
  fixture = props.drafts
  vi.mocked(readCatalogPage).mockImplementation(async (_, query, ids) => {
    const counts: Record<string, number> = { all: fixture.length }
    const items = fixture.filter(row => {
      const state = row.publishState || 'unpublished'
      counts[state] = (counts[state] || 0) + 1
      return [state, 'all'].includes(String(query.scope)) && JSON.stringify(row).includes(String(query.q))
        && (query.prep === 'all' || query.prep === row.progress?.prepStage)
    })
    const selected = fixture.filter(row => ids.includes(row.draftId))
    return { items: items.slice(0, 50), counts, total: items.length, preparation: {}, sources: [], selected, page: 1, ids: selected.map(row => row.draftId) }
  })
  vi.mocked(previewDelete).mockImplementation(async (_, __, ids) => ({
    ids, version: 'v', blocked: 0, unavailable: 0, detached: 0, can_delete_product: fixture.filter(row => ids.includes(row.draftId)).every(row =>
      row.productInLibrary !== false && (row.productDraftCount ?? fixture.filter(other => other.productId === row.productId).length) === 1)
  }))
  const wrapper = mount(DraftBoxPanel, { props: { ...props, storeConfig: { ...props.storeConfig } }, global: { stubs: { Teleport: true } } })
  await flushPromises()
  return wrapper
}

const platformOptions: MarketplaceOption[] = [{
  key: 'mercadolibre',
  label: '美客多',
  sites: [
    { key: 'CBT', code: 'CBT', label: '全局', language: 'en-US' },
    { key: 'MLM', code: 'MLM', label: '墨西哥', language: 'es' },
    { key: 'MCO', code: 'MCO', label: '哥伦比亚', language: 'es' },
    { key: 'MLB', code: 'MLB', label: '巴西', language: 'pt-BR' },
  ],
}]

const storeConfig = {
  mercadolibre: {
    account_site_id: 'CBT',
    listing_model: 'traditional_global_items',
    marketplace_bindings: [
      { seller_id: 'seller-mx', site_id: 'MLM', logistic_type: 'remote', pricing_model: 'price' },
      { seller_id: 'seller-co', site_id: 'MCO', logistic_type: 'remote', pricing_model: 'price' },
      { seller_id: 'seller-br', site_id: 'MLB', logistic_type: 'remote', pricing_model: 'price' },
    ],
  },
}

function draft(draftId: string, status: string, title: string): DraftIndexItem {
  return {
    draftId,
    productId: `product-${draftId}`,
    sourceProductId: `source-${draftId}`,
    platform: 'mercadolibre',
    platforms: ['mercadolibre'],
    targetSites: [],
    site: 'MLM',
    language: 'es',
    status,
    title,
    productTitle: title,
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
}

describe('DraftBoxPanel', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.spyOn(useSkuOcrStore(), 'enqueue').mockImplementation(() => {})
  })
  it('只为新勾选的商品启动识别，同商品多份草稿、刷新及取消勾选不重复排队', async () => {
    const rows = [
      { ...draft('a', 'claimed', '甲'), sourceProductId: 'shared' },
      { ...draft('b', 'claimed', '乙'), sourceProductId: 'shared' },
      { ...draft('c', 'claimed', '丙'), sourceProductId: '' },
    ]
    const wrapper = await mountFixture({
      props: { drafts: rows, platformOptions: [], storeConfig: {}, loading: false },
    })
    const enqueue = vi.mocked(useSkuOcrStore().enqueue)
    expect(enqueue).not.toHaveBeenCalled()
    await wrapper.findAll('[aria-label="勾选草稿"]')[0].setValue(true)
    expect(enqueue.mock.calls).toEqual([['shared']])
    await wrapper.get('[aria-label="全选当前草稿"]').setValue(true)
    await wrapper.get('[aria-label="刷新草稿箱"]').trigger('click')
    await flushPromises()
    await wrapper.get('[aria-label="全选当前草稿"]').setValue(false)
    expect(enqueue.mock.calls).toEqual([['shared'], ['product-c']])
    wrapper.unmount()
  })
  it('跨页勾选 21 项后排除 8 项和失效 1 项，各入口只提交命中 12 项', async () => {
    const rows = Array.from({ length: 21 }, (_, i) => draft('d-' + i, 'claimed', '草稿'))
    const wrapper = await mountFixture({ props: { drafts: rows.slice(0, 3), platformOptions: [], storeConfig: {}, loading: false } })
    const session = useListSessionsStore().entries.get('workflow:drafts') as { ids: string[] }
    session.ids = rows.map(row => row.draftId)
    const ids = session.ids.slice(0, 12)
    vi.mocked(readCatalogPage).mockResolvedValueOnce({
      items: rows.slice(0, 3), selected: rows.slice(0, 12), ids, page: 1, total: 12,
      counts: {}, preparation: {}, sources: [], hidden: 8, invalid: 1,
    })
    await wrapper.get('[aria-label="刷新草稿箱"]').trigger('click')
    await flushPromises()
    expect(session.ids).toEqual(ids)
    expect(wrapper.text()).toContain('已取消 8')
    const prepare = vi.spyOn(useAiChatStore(), 'prepareDrafts').mockImplementation(() => {})
    expect(useAiPageContextStore().snapshot()?.selected_draft_ids).toEqual(ids)
    await wrapper.get('[data-testid="drafts-ai-prepare"]').trigger('click')
    expect(prepare).toHaveBeenCalledWith(ids)
    await wrapper.get('[data-testid="drafts-batch-duplicate"]').trigger('click')
    await wrapper.get('[data-testid="drafts-export-button"]').trigger('click')
    expect(wrapper.emitted('duplicateDrafts')?.[0][0]).toEqual(ids)
    expect(wrapper.emitted('exportDrafts')?.[0][0]).toEqual(ids)
    await wrapper.get('[data-testid="drafts-batch-delete"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="confirm-delete-draft"]').trigger('click')
    expect(wrapper.emitted('deleteDrafts')?.[0][0]).toEqual(ids)
    wrapper.unmount()
  })

  it('勾选、取消与删除同步到聊天背景，发送快照不受后续改选影响', async () => {
    localStorage.removeItem('ai-chat-read-background')
    const rows = [draft('draft-a', 'claimed', '草稿 A'), draft('draft-b', 'claimed', '草稿 B')]
    const wrapper = await mountFixture({
      props: { drafts: rows, platformOptions: [], storeConfig: {}, loading: false },
    })
    const context = useAiPageContextStore()
    expect(context.snapshot()).toEqual({ page: 'drafts', selected_draft_ids: [] })
    await wrapper.get('[aria-label="全选当前草稿"]').setValue(true)
    await flushPromises()
    const sent = context.snapshot()
    expect(sent?.selected_draft_ids).toEqual(['draft-a', 'draft-b'])
    await wrapper.findAll('[aria-label="勾选草稿"]')[0].setValue(false)
    await flushPromises()
    expect(context.snapshot()?.selected_draft_ids).toEqual(['draft-b'])
    expect(sent?.selected_draft_ids).toEqual(['draft-a', 'draft-b'])
    fixture = [rows[0]]
    await wrapper.get('[aria-label="刷新草稿箱"]').trigger('click')
    await flushPromises()
    await flushPromises()
    expect(context.snapshot()?.selected_draft_ids).toEqual([])
    wrapper.unmount()
    expect(context.snapshot()).toBeUndefined()
  })
  it.each([1000, 1001])('跨页选择 %i 项时聊天背景完整发送或完全省略', async count => {
    const rows = Array.from({ length: count }, (_, i) => draft('d-' + i, 'claimed', '草稿'))
    const wrapper = await mountFixture({ props: { drafts: rows.slice(0, 1), platformOptions: [], storeConfig: {}, loading: false } })
    const session = useListSessionsStore().entries.get('workflow:drafts') as { ids: string[] }
    session.ids = rows.map(row => row.draftId)
    fixture = rows
    await wrapper.get('[aria-label="刷新草稿箱"]').trigger('click')
    await flushPromises()
    expect(useAiPageContextStore().snapshot()?.selected_draft_ids).toEqual(count === 1000 ? session.ids : [])
    expect(session.ids).toHaveLength(count)
    if (count > 1000) expect(wrapper.text()).toContain('最多支持 1000')
    wrapper.unmount()
  })
  it('改写刊登标题后仍显示采集标题，缺少商品名称时显示商品编号', async () => {
    const row = draft('fan', 'claimed', '便携风扇')
    const wrapper = await mountFixture({
      props: { drafts: [row], platformOptions: [], storeConfig: {}, loading: false },
    })
    const localized = { ...row, title: 'Ventilador portátil' }
    fixture = [localized]
    await wrapper.get('[aria-label="刷新草稿箱"]').trigger('click')
    await flushPromises()
    await flushPromises()
    expect(wrapper.text()).toContain(row.productTitle)
    expect(wrapper.text()).not.toContain(localized.title)

    fixture = [{ ...localized, productTitle: '' }]
    await wrapper.get('[aria-label="刷新草稿箱"]').trigger('click')
    await flushPromises()
    await flushPromises()
    expect(wrapper.text()).toContain(row.productId)
    expect(wrapper.text()).not.toContain(localized.title)
  })

  it('展示草稿创建时间', async () => {
    const row = draft('created-time', 'claimed', '带创建时间的草稿')
    row.createdAt = '2026-09-01T12:34:56+08:00'
    const wrapper = await mountFixture({
      props: {
        drafts: [row],
        platformOptions: [],
        storeConfig: {},
        loading: false,
      },
    })

    expect(wrapper.text()).toContain('创建时间')
    const createdAt = wrapper.get('[data-testid="draft-created-at"]')
    expect(createdAt.attributes('title')).toBe(formatDateTime(row.createdAt))
    expect(createdAt.attributes('title')).not.toContain('T')
    expect(createdAt.text()).toContain('2026')
    expect(createdAt.text()).toContain('12:34:56')
  })

  it('点击复制草稿时请求创建副本，不操作剪贴板', async () => {
    const row = draft('draft-to-copy', 'claimed', '待复制草稿')
    const writeText = vi.fn()
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const wrapper = await mountFixture({
      props: {
        drafts: [row],
        platformOptions: [],
        storeConfig: {},
        loading: false,
      },
    })

    await wrapper.get('[data-testid="duplicate-draft-button"]').trigger('click')
    await flushPromises()

    expect(wrapper.emitted('duplicateDraft')).toEqual([[row]])
    expect(writeText).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('复制草稿')
  })

  it('勾选多份草稿后支持批量复制选中，未勾选时禁用且不操作剪贴板', async () => {
    const rowA = draft('draft-batch-a', 'claimed', '待复制草稿 A')
    const rowB = draft('draft-batch-b', 'claimed', '待复制草稿 B')
    const writeText = vi.fn()
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const wrapper = await mountFixture({
      props: {
        drafts: [rowA, rowB],
        platformOptions: [],
        storeConfig: {},
        loading: false,
      },
    })

    expect(wrapper.find('[data-testid="drafts-batch-duplicate"]').exists()).toBe(false)

    const checkboxes = wrapper.findAll('[aria-label="勾选草稿"]')
    await checkboxes[0].setValue(true)
    await flushPromises()
    await checkboxes[1].setValue(true)
    await flushPromises()

    const batchDupBtn = wrapper.get('[data-testid="drafts-batch-duplicate"]')
    expect(batchDupBtn.attributes('disabled')).toBeUndefined()
    expect(wrapper.get('header').text()).toContain('已选 2 份')

    await batchDupBtn.trigger('click')
    await flushPromises()
    expect(wrapper.emitted('duplicateDrafts')).toEqual([[[rowA.draftId, rowB.draftId]]])
    expect(writeText).not.toHaveBeenCalled()
  })

  it('移除来源列并在商品标题下方展示草稿 ID 与一键复制，同时保留来源字段搜索', async () => {
    const row = {
      ...draft('d1a2b3c4d5e6f', 'claimed', '真空封口机'),
      sourceUrl: 'https://detail.1688.com/offer/987654.html',
    }
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const wrapper = await mountFixture({
      props: {
        drafts: [row],
        platformOptions: [],
        storeConfig: {},
        loading: false,
      },
    })

    const headers = wrapper.findAll('thead th').map((th) => th.text().trim())
    expect(headers).toEqual(['', '商品', '创建时间', '语言', '市场', '状态与进度', '操作'])
    expect(headers).not.toContain('来源')

    const draftIdEl = wrapper.get('[data-testid="draft-id"]')
    expect(draftIdEl.text()).toBe('d1a2b3c4d5e6f')
    expect(wrapper.get('tbody').text()).not.toContain(row.sourceProductId)

    const copyBtn = wrapper.get('[data-testid="copy-draft-id-button"]')
    expect(copyBtn.attributes('title')).toBe('复制草稿 ID')
    await copyBtn.trigger('click')
    await flushPromises()
    await flushPromises()
    expect(writeText).toHaveBeenCalledWith('d1a2b3c4d5e6f')
    expect(copyBtn.attributes('title')).toBe('已复制草稿 ID')

    // 搜索框仍支持按来源商品 ID、来源链接和草稿 ID 检索
    const searchInput = wrapper.get('input[type="search"]')
    await searchInput.setValue(row.sourceProductId)
    await wrapper.get('input[type="search"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    await searchInput.setValue('987654')
    await wrapper.get('input[type="search"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    await searchInput.setValue('d1a2b3c4d5e6f')
    await wrapper.get('input[type="search"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
  })

  it('草稿箱按待发布、发布中、发布失败和已发布区分展示并支持搜索', async () => {
    const wrapper = await mountFixture({
      props: {
        drafts: [
          draft('category', 'category_ready', '类目已选择'),
          draft('future', 'awaiting_review', '待人工复核'),
          { ...draft('publishing', 'publishing', '正在发布商品'), publishState: 'publishing' },
          { ...draft('failed', 'failed', '发布失败商品'), publishState: 'publish_failed' },
          { ...draft('published', 'published', '已发布商品'), publishState: 'published' },
        ],
        platformOptions: [],
        storeConfig: {},
        loading: false,
      },
    })

    // 默认在「待发布」Tab
    expect(wrapper.text()).toContain('类目已选择')
    expect(wrapper.text()).toContain('待人工复核')
    expect(wrapper.text()).not.toContain('正在发布商品')
    expect(wrapper.text()).not.toContain('发布失败商品')
    expect(wrapper.text()).not.toContain('已发布商品')
    expect(wrapper.get('[data-testid="draft-tab-unpublished"] .tab-badge').text()).toBe('2')
    expect(wrapper.get('[data-testid="draft-tab-publishing"] .tab-badge').text()).toBe('1')
    expect(wrapper.get('[data-testid="draft-tab-failed"] .tab-badge').text()).toBe('1')
    expect(wrapper.get('[data-testid="draft-tab-published"] .tab-badge').text()).toBe('1')

    await wrapper.get('[data-testid="draft-tab-publishing"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('tbody').text()).toContain('正在发布商品')
    expect(wrapper.get('tbody').text()).not.toContain('已发布商品')

    await wrapper.get('[data-testid="draft-tab-failed"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('tbody').text()).toContain('发布失败商品')
    expect(wrapper.get('tbody').text()).not.toContain('正在发布商品')

    await wrapper.get('[data-testid="draft-tab-published"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('tbody').text()).toContain('已发布商品')
    expect(wrapper.get('tbody').text()).not.toContain('类目已选择')

    await wrapper.get('[data-testid="draft-tab-all"]').trigger('click')
    await flushPromises()
    await wrapper.get('input[type="search"]').setValue('发布失败')
    await wrapper.get('input[type="search"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    expect(wrapper.get('tbody').text()).toContain('发布失败商品')
  })

  it('通过共享的两个选择器分别更新语言和市场', async () => {
    const row = draft('editable', 'claimed', '可编辑草稿')
    row.site = 'CBT'
    row.targetSites = [{
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'es',
      listingCurrency: 'USD',
      sitesToSell: [{ siteId: 'MLM', logisticType: 'remote' }],
    }]
    const wrapper = await mountFixture({
      props: {
        drafts: [row],
        platformOptions,
        storeConfig,
        loading: false,
      },
    })

    await wrapper.get('[data-testid="draft-language-select"]').setValue('pt-BR')
    await flushPromises()
    expect(wrapper.emitted('updateLanguage')).toEqual([[row, 'pt-BR']])

    await wrapper.get('[data-testid="draft-market-select-button"]').trigger('click')
    await flushPromises()
    const checkboxes = wrapper.findAll('[data-testid="draft-target-checkbox"]')
    await checkboxes[1].setValue(true)
    await flushPromises()
    await wrapper.get('[data-testid="draft-market-select-save"]').trigger('click')
    await flushPromises()

    expect(wrapper.emitted('updateTargets')?.[0]?.[0]).toEqual(row)
    expect(wrapper.emitted('updateTargets')?.[0]?.[1]).toEqual([
      expect.objectContaining({
        platform: 'mercadolibre',
        site: 'CBT',
        language: 'es',
        sitesToSell: [
          { siteId: 'MLM', logisticType: 'remote' },
          { siteId: 'MCO', logisticType: 'remote' },
        ],
      }),
    ])
  })

  it('发布中草稿禁止删除，删除已发布草稿需弹窗二次确认', async () => {
    const publishingRow = { ...draft('pub-ing', 'publishing', '发布中商品'), publishState: 'publishing' as const }
    const publishedRow = { ...draft('pub-done', 'published', '已发布商品'), publishState: 'published' as const }
    const wrapper = await mountFixture({
      props: {
        drafts: [publishingRow, publishedRow],
        platformOptions: [],
        storeConfig: {},
        loading: false,
      },
      global: { stubs: { Teleport: true } },
    })

    await wrapper.get('[data-testid="draft-tab-publishing"]').trigger('click')
    await flushPromises()
    const publishingDeleteBtn = wrapper.get('[data-testid="delete-draft-button"]')
    expect(publishingDeleteBtn.attributes('disabled')).toBeDefined()
    await publishingDeleteBtn.trigger('click')
    await flushPromises()
    expect(wrapper.emitted('deleteDrafts')).toBeUndefined()

    await wrapper.get('[data-testid="draft-tab-published"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="delete-draft-button"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('deleteDrafts')).toBeUndefined()
    expect(wrapper.text()).toContain('确认删除已发布草稿')
    expect(wrapper.text()).toContain('不会下架或修改平台已发布的线上商品')

    await wrapper.get('[data-testid="confirm-delete-draft"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('deleteDrafts')).toEqual([[[publishedRow.draftId], expect.objectContaining({ confirmation: expect.any(Object) })]])
  })

  it('支持勾选导出草稿 ZIP 与导入 ZIP 校验', async () => {
    const row = draft('draft-exp-1', 'claimed', '待导出草稿')
    const wrapper = await mountFixture({
      props: {
        drafts: [row],
        platformOptions: [],
        storeConfig: {},
        loading: false,
        notice: '已成功导入 1 份草稿',
      },
    })

    expect(wrapper.text()).toContain('已成功导入 1 份草稿')
    expect(wrapper.find('[data-testid="drafts-export-button"]').exists()).toBe(false)

    await wrapper.get('[aria-label="勾选草稿"]').setValue(true)
    await flushPromises()
    const exportBtn = wrapper.get('[data-testid="drafts-export-button"]')
    expect(exportBtn.attributes('disabled')).toBeUndefined()
    await exportBtn.trigger('click')
    await flushPromises()
    expect(wrapper.emitted('exportDrafts')).toEqual([[['draft-exp-1']]])

    const input = wrapper.get('[data-testid="drafts-import-input"]')
    const badFile = new File(['hello'], 'notes.txt', { type: 'text/plain' })
    Object.defineProperty(input.element, 'files', { value: [badFile], configurable: true })
    await input.trigger('change')
    expect(wrapper.emitted('importDrafts')).toBeUndefined()
    expect(wrapper.text()).toContain('请选择从草稿箱导出的 ZIP 压缩包文件')

    const zipFile = new File([new Uint8Array([80, 75, 3, 4])], 'drafts.zip', { type: 'application/zip' })
    Object.defineProperty(input.element, 'files', { value: [zipFile], configurable: true })
    await input.trigger('change')
    expect(wrapper.emitted('importDrafts')).toHaveLength(1)
    expect(wrapper.emitted('importDrafts')?.[0]?.[0]).toBe(zipFile)
  })

  it('单行展示 6 步进度（无顶部重复胶囊），支持方案A筛选、悬停 hint 展示禁售明细与点击步骤直达编辑', async () => {
    const forbiddenRow: DraftIndexItem = {
      ...draft('draft-forbid', 'category_forbidden', '植物营养液'),
      progress: {
        forbidden: true,
        statusCode: 'category_forbidden',
        statusLabel: '禁售类目',
        statusTone: 'danger',
        prepStage: 'category_forbidden',
        completedSteps: 2,
        totalSteps: 6,
        alert: 'Yandex：上级类目 13793701 在禁售名单中',
        steps: [
          { key: 'category', short: '类', label: '类目', tab: 'category', state: 'blocked', summary: 'Yandex 禁售' },
          { key: 'copy', short: '文', label: '文案', tab: 'text', state: 'done', summary: '标题与描述已完成' },
          { key: 'images', short: '图', label: '图片', tab: 'images', state: 'done', summary: '图片已加工' },
          { key: 'attributes', short: '属', label: '属性', tab: 'category', state: 'pending', summary: '未填属性' },
          { key: 'pricing', short: '价', label: '核价', tab: 'pricing', state: 'pending', summary: '待核价' },
          { key: 'precheck', short: '检', label: '预检', tab: 'precheck', state: 'pending', summary: '未预检' },
        ],
        markets: [
          { platform: 'yandex', site: 'global', label: 'Yandex', forbidden: true, forbiddenReason: '上级类目 13793701 在禁售名单中', statusLabel: '禁售类目', tone: 'danger', summary: '上级类目 13793701 在禁售名单中' },
          { platform: 'ozon', site: 'global', label: 'Ozon', forbidden: false, forbiddenReason: '', statusLabel: '准备中', tone: 'info', summary: '类目 ✓ · 未核价' },
        ],
      },
    }
    const readyRow: DraftIndexItem = {
      ...draft('draft-ready', 'ready_to_publish', '便携充气泵'),
      progress: {
        forbidden: false,
        statusCode: 'ready_to_publish',
        statusLabel: '可发布',
        statusTone: 'success',
        prepStage: 'ready_to_publish',
        completedSteps: 6,
        totalSteps: 6,
        alert: '',
        steps: [
          { key: 'category', short: '类', label: '类目', tab: 'category', state: 'done', summary: '已选叶子类目' },
          { key: 'copy', short: '文', label: '文案', tab: 'text', state: 'done', summary: '文案已完成' },
          { key: 'images', short: '图', label: '图片', tab: 'images', state: 'done', summary: '图片已就绪' },
          { key: 'attributes', short: '属', label: '属性', tab: 'category', state: 'done', summary: '属性已填写' },
          { key: 'pricing', short: '价', label: '核价', tab: 'pricing', state: 'done', summary: '已核价' },
          { key: 'precheck', short: '检', label: '预检', tab: 'precheck', state: 'done', summary: '预检通过' },
        ],
        markets: [
          { platform: 'ozon', site: 'global', label: 'Ozon', forbidden: false, forbiddenReason: '', statusLabel: '可发布', tone: 'success', summary: '类目 ✓ · 预检通过 ✓' },
        ],
      },
    }

    const wrapper = await mountFixture({
      props: {
        drafts: [forbiddenRow, readyRow],
        platformOptions: [],
        storeConfig: {},
        loading: false,
      },
      global: { stubs: { Teleport: true } },
    })

    // 待发布行仅展示单行 6 步胶囊，不重复渲染顶部状态胶囊
    expect(wrapper.findAll('[data-testid="draft-progress-steps"]')).toHaveLength(2)
    expect(wrapper.find('[data-testid="draft-status-badge"]').exists()).toBe(false)
    expect(wrapper.findAll('[data-testid="draft-step-category"]')[0].text()).toBe('类!')
    expect(wrapper.findAll('[data-testid="draft-step-category"]')[0].attributes('data-step-state')).toBe('blocked')

    // 悬停状态单元格显示 hint 详情（含「禁售类目」、原因与分市场明细）
    expect(wrapper.find('[data-testid="draft-status-hint"]').exists()).toBe(false)
    await wrapper.findAll('[data-testid="draft-status-cell"]')[0].trigger('mouseenter')
    const hint = wrapper.get('[data-testid="draft-status-hint"]')
    expect(hint.text()).toContain('禁售类目')
    expect(hint.text()).toContain('13793701')
    expect(hint.text()).toContain('Yandex')
    expect(hint.text()).toContain('Ozon')

    // 方案 A：点击「禁售类目」二级筛选仅展示禁售草稿
    await wrapper.get('[data-testid="draft-prep-filters"]').setValue('category_forbidden')
    await flushPromises()
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    expect(wrapper.get('tbody').text()).toContain('植物营养液')
    expect(wrapper.get('tbody').text()).not.toContain('便携充气泵')

    // 点击「价」步骤胶囊直接透传对应编辑 Tab
    await wrapper.get('[data-testid="draft-step-pricing"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('edit')?.[0]).toEqual([forbiddenRow, 'pricing'])
  })

  it('删除草稿确认框仅在草稿与在库采集商品 1 对 1 时允许勾选一并删除采集，且支持安全遮罩手势', async () => {
    const soloRow: DraftIndexItem = {
      ...draft('draft-solo', 'claimed', '独立商品草稿'),
      productId: 'prod-solo',
      productDraftCount: 1,
      productInLibrary: true,
    }
    const multiRow: DraftIndexItem = {
      ...draft('draft-multi-1', 'claimed', '多草稿商品'),
      productId: 'prod-multi',
      productDraftCount: 2,
      productInLibrary: true,
    }
    const detachedRow: DraftIndexItem = {
      ...draft('draft-detached', 'claimed', '已移出采集箱商品'),
      productId: 'prod-detached',
      productDraftCount: 1,
      productInLibrary: false,
    }
    const wrapper = await mountFixture({
      props: {
        drafts: [soloRow, multiRow, detachedRow],
        platformOptions: [],
        storeConfig: {},
        loading: false,
      },
      global: { stubs: { Teleport: true } },
    })

    const deleteButtons = () => wrapper.findAll('[data-testid="delete-draft-button"]')

    // 1) 1 对 1 在库草稿：默认未勾选、可勾选；内部按下外部松开不关闭，正常遮罩点击关闭并重置勾选
    await deleteButtons()[0].trigger('click')
    await flushPromises()
    await flushPromises()
    expect(wrapper.text()).toContain('确认删除草稿')
    const soloCheckbox = wrapper.get<HTMLInputElement>('[data-testid="delete-draft-with-product-checkbox"]')
    expect(soloCheckbox.element.disabled).toBe(false)
    expect(soloCheckbox.element.checked).toBe(false)
    await soloCheckbox.setValue(true)
    await flushPromises()
    expect(soloCheckbox.element.checked).toBe(true)

    const dialog = wrapper.get('dialog')
    const pointer = { button: 0, pointerId: 1, isPrimary: true }
    await soloCheckbox.trigger('pointerdown', pointer)
    await dialog.trigger('pointerup', pointer)
    expect(wrapper.find('dialog').exists()).toBe(true)

    await dialog.trigger('pointerdown', pointer)
    await dialog.trigger('pointerup', pointer)
    await flushPromises()
    expect(wrapper.find('dialog').exists()).toBe(false)
    expect(wrapper.emitted('deleteDrafts')).toBeUndefined()

    // 重新打开应重置为未勾选，勾选后确认透传 { deleteProduct: true }
    await deleteButtons()[0].trigger('click')
    await flushPromises()
    await flushPromises()
    const reopenedCheckbox = wrapper.get<HTMLInputElement>('[data-testid="delete-draft-with-product-checkbox"]')
    expect(reopenedCheckbox.element.checked).toBe(false)
    await reopenedCheckbox.setValue(true)
    await flushPromises()
    await wrapper.get('[data-testid="confirm-delete-draft"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('deleteDrafts')?.[0]).toEqual([[soloRow.draftId], expect.objectContaining({ deleteProduct: true })])

    // 2) 多草稿商品（1 对多）：复选框禁用并提示草稿数
    await deleteButtons()[1].trigger('click')
    await flushPromises()
    await flushPromises()
    const multiCheckbox = wrapper.get<HTMLInputElement>('[data-testid="delete-draft-with-product-checkbox"]')
    expect(multiCheckbox.element.disabled).toBe(true)
    expect(wrapper.text()).toContain('仅当所有待删草稿')
    await wrapper.get('[data-testid="confirm-delete-draft"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('deleteDrafts')?.[1]).toEqual([[multiRow.draftId], expect.objectContaining({ deleteProduct: false })])

    // 3) 已移出采集箱商品：复选框禁用并说明原因
    await deleteButtons()[2].trigger('click')
    await flushPromises()
    await flushPromises()
    const detachedCheckbox = wrapper.get<HTMLInputElement>('[data-testid="delete-draft-with-product-checkbox"]')
    expect(detachedCheckbox.element.disabled).toBe(true)
    expect(wrapper.text()).toContain('仅当所有待删草稿')
    await wrapper.get('[data-testid="confirm-delete-draft"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('deleteDrafts')?.[2]).toEqual([[detachedRow.draftId], expect.objectContaining({ deleteProduct: false })])
  })

  it('批量删除草稿仅在全部所选草稿均为 1 对 1 在库关系时允许勾选一并删除采集', async () => {
    const soloA: DraftIndexItem = {
      ...draft('d-a', 'claimed', '商品A'),
      productId: 'p-a',
      productDraftCount: 1,
      productInLibrary: true,
    }
    const soloB: DraftIndexItem = {
      ...draft('d-b', 'claimed', '商品B'),
      productId: 'p-b',
      productDraftCount: 1,
      productInLibrary: true,
    }
    const shared1: DraftIndexItem = {
      ...draft('d-s1', 'claimed', '共享商品1'),
      productId: 'p-shared',
    }
    const shared2: DraftIndexItem = {
      ...draft('d-s2', 'claimed', '共享商品2'),
      productId: 'p-shared',
    }
    const wrapper = await mountFixture({
      props: {
        drafts: [soloA, soloB, shared1, shared2],
        platformOptions: [],
        storeConfig: {},
        loading: false,
      },
      global: { stubs: { Teleport: true } },
    })

    const rowChecks = wrapper.findAll('input[aria-label="勾选草稿"]')
    const batchDeleteBtn = () => wrapper.get('[data-testid="drafts-batch-delete"]')

    // 全为独立 1 对 1 草稿：可用
    await rowChecks[0].setValue(true)
    await flushPromises()
    await rowChecks[1].setValue(true)
    await flushPromises()
    await batchDeleteBtn().trigger('click')
    await flushPromises()
    await flushPromises()
    const checkboxOk = wrapper.get<HTMLInputElement>('[data-testid="delete-draft-with-product-checkbox"]')
    expect(checkboxOk.element.disabled).toBe(false)
    await checkboxOk.setValue(true)
    await flushPromises()
    await wrapper.get('[data-testid="confirm-delete-draft"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('deleteDrafts')?.[0]).toEqual([[soloA.draftId, soloB.draftId], expect.objectContaining({ deleteProduct: true })])

    // 勾选同一商品的 2 份草稿（预检返回非一对一）：禁用
    await rowChecks[0].setValue(false)
    await flushPromises()
    await rowChecks[1].setValue(false)
    await flushPromises()
    await rowChecks[2].setValue(true)
    await flushPromises()
    await rowChecks[3].setValue(true)
    await flushPromises()
    await batchDeleteBtn().trigger('click')
    await flushPromises()
    await flushPromises()
    const checkboxBlocked = wrapper.get<HTMLInputElement>('[data-testid="delete-draft-with-product-checkbox"]')
    expect(checkboxBlocked.element.disabled).toBe(true)
    await wrapper.get('[data-testid="confirm-delete-draft"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('deleteDrafts')?.[1]).toEqual([[shared1.draftId, shared2.draftId], expect.objectContaining({ deleteProduct: false })])
  })
})
