import { useListSessionsStore } from '@/stores/listSessions'
import { useWorkflowCollectionStore } from '@/stores/workflow/collection'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LibraryPanel from '../LibraryPanel.vue'
import type { MarketplaceOption, ProductIndexItem } from '@/types/workflow'
import { readCatalogPage, previewDelete } from '@/api/workflow/catalogPage'
import * as linksApi from '@/api/workflow/collectionLinks'
import * as alibabaAuthApi from '@/api/alibabaAuthorization'
import * as desktopHandoff from '@/utils/desktopHandoff'
import { setOperationAvailability } from '@/utils/desktop'
import { COLLECT_QUEUE_STORAGE_KEY } from '@/utils/collectQueue'
import { businessStorageKey } from '@/utils/accountTransport'

vi.mock('@/api/workflow/catalogPage', () => ({ readCatalogPage: vi.fn(), previewDelete: vi.fn() }))

type Fixture = ProductIndexItem
type LinkRow = linksApi.CollectionLink

const platformOptions: MarketplaceOption[] = [
  { key: 'mercadolibre', label: '美客多', sites: [
    { key: 'CBT', code: 'CBT', label: '全局刊登', language: 'es' },
    { key: 'MLM', code: 'MLM', label: '墨西哥', language: 'es' },
    { key: 'MLC', code: 'MLC', label: '智利', language: 'es' },
    { key: 'MLB', code: 'MLB', label: '巴西', language: 'pt-BR' },
  ] },
  { key: 'yandex', label: 'Yandex', sites: [{ key: 'global', code: 'global', label: '俄罗斯', language: 'ru-RU' }] },
  { key: 'ozon', label: 'Ozon', sites: [{ key: 'global', code: 'global', label: '俄罗斯', language: 'ru-RU' }] },
]
const storeConfig = { mercadolibre: {
  listing_model: 'traditional_global_items',
  marketplace_bindings: ['MLM', 'MLC', 'MLB'].map(site_id => ({ site_id, logistic_type: 'remote', pricing_model: 'price' })),
} }
const items = ['商品一', '商品二'].map((title, index) => ({
  productId: `product-${index + 1}`,
  title,
  sourcePlatform: '1688',
  sourceUrl: `https://detail.1688.com/offer/10000000000${index + 1}.html`,
})) as ProductIndexItem[]

function makeLink(id: string, extra: Partial<LinkRow> = {}): LinkRow {
  return {
    id,
    revision: 1,
    url: `https://detail.1688.com/offer/${id}.html`,
    mode: 'browser',
    platform: '1688',
    status: 'pending',
    title: `商品-${id}`,
    createdAt: '2026-12-15T08:00:00Z',
    updatedAt: '2026-12-15T08:00:00Z',
    ...extra,
  }
}

function makeQuota(overrides: Partial<alibabaAuthApi.OneBoundQuotaView> = {}): alibabaAuthApi.OneBoundQuotaView {
  return {
    ok: true,
    configured: true,
    is_admin: false,
    active_provider: 'onebound',
    authorized: true,
    buyer: {
      member_id: 'b2b-1',
      account_name: 'buyer',
      balance: 25,
      granted: 30,
      earned: 0,
      adjusted: 0,
      spent_total: 5,
      spent_trade: 0,
      spent_auth: 0,
      spent_collect: 5,
    },
    buyers: [],
    key: {
      configured: true,
      today_snapshot: 100,
      today_estimated: 10,
      daily_max: 1000,
      reserve: 50,
      expires: '2027-01-01',
      days_until_expiry: 300,
      expiring_soon: false,
      expired: false,
      observed_at: null,
      disabled: false,
      disabled_code: '',
      disabled_message: '',
      disabled_at: null,
      exhausted_until: null,
      initial_grant: 30,
    },
    entries: [],
    ...overrides,
  }
}

let fixture: Fixture[]

async function mountFixture({
  props,
  links = [],
  quota = makeQuota(),
}: {
  props: {
    items: Fixture[]
    selectedIds: string[]
    platformOptions: MarketplaceOption[]
    storeConfig: object
    loading: boolean
    notice?: string
    initialTab?: 'uncollected'
  }
  links?: LinkRow[]
  quota?: alibabaAuthApi.OneBoundQuotaView | null
}) {
  fixture = props.items
  vi.mocked(readCatalogPage).mockImplementation(async (_, query, ids) => {
    const counts: Record<string, number> = { all: fixture.length }
    const matched = fixture.filter(row => {
      const state = row.libraryStage || 'unclaimed'
      counts[state] = (counts[state] || 0) + 1
      return [state, 'all'].includes(String(query.stage)) && JSON.stringify(row).includes(String(query.q))
    })
    const selected = fixture.filter(row => ids.includes(row.productId))
    return { items: matched, counts, total: matched.length, preparation: {}, sources: [], selected, page: 1, ids: selected.map(row => row.productId) }
  })
  vi.mocked(previewDelete).mockImplementation(async (_, __, ids) => ({
    ids, version: 'v', blocked: 0, unavailable: 0, detached: 0, can_delete_product: false,
  }))
  vi.spyOn(linksApi, 'listLinks').mockResolvedValue(links)
  vi.spyOn(linksApi, 'linkHistory').mockResolvedValue([])
  if (quota) {
    vi.spyOn(alibabaAuthApi, 'fetchOneBoundQuota').mockResolvedValue(quota)
  } else {
    vi.spyOn(alibabaAuthApi, 'fetchOneBoundQuota').mockRejectedValue(new Error('quota unavailable'))
  }
  const wrapper = mount(LibraryPanel, {
    props: { ...props, storeConfig: { ...props.storeConfig } },
    global: { stubs: { Teleport: true } },
  })
  await flushPromises()
  if (props.initialTab !== 'uncollected') {
    for (const [index, item] of fixture.entries()) {
      if (props.selectedIds.includes(item.productId)) {
        await wrapper.findAll('[aria-label="勾选商品"]')[index].setValue(true)
      }
    }
  }
  return wrapper
}

beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
  vi.stubGlobal('championDesktop', { localOperations: true })
  setOperationAvailability({ desktop_reason: '', blocked_use_cases: {}, desktop_use_cases: [], delegated_use_cases: [] })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  setOperationAvailability(null)
})

async function mountPanel(selectedIds: string[] = [], extra: { links?: LinkRow[]; initialTab?: 'uncollected'; quota?: alibabaAuthApi.OneBoundQuotaView | null } = {}) {
  return mountFixture({
    props: { items, selectedIds, platformOptions, storeConfig, loading: false, initialTab: extra.initialTab },
    links: extra.links,
    quota: extra.quota,
  })
}

describe('采集箱按语言选择目标市场', () => {
  it('跨页勾选 21 项后排除 8 项和失效 1 项，各入口只提交命中 12 项', async () => {
    const rows = Array.from({ length: 21 }, (_, i) => ({ ...items[0], productId: 'p-' + i }))
    const wrapper = await mountFixture({ props: { items: rows.slice(0, 3), selectedIds: [], platformOptions, storeConfig, loading: false } })
    const session = useListSessionsStore().entries.get('workflow:products') as { ids: string[] }
    session.ids = rows.map(row => row.productId)
    const ids = session.ids.slice(0, 12)
    vi.mocked(readCatalogPage).mockResolvedValueOnce({
      items: rows.slice(0, 3), selected: rows.slice(0, 12), ids, page: 1, total: 12,
      counts: {}, preparation: {}, sources: [], hidden: 8, invalid: 1,
    })
    await wrapper.get('[aria-label="刷新采集箱"]').trigger('click')
    await flushPromises()
    expect(session.ids).toEqual(ids)
    expect(wrapper.text()).toContain('已取消 8')
    await wrapper.get('button[aria-label="选择目标市场"]').trigger('click')
    await wrapper.get('[data-language="ru-RU"] input').setValue(true)
    expect(wrapper.get('[data-testid="library-claim-selected"]').attributes('disabled')).toBeDefined()
    await wrapper.findAll('button').find(b => b.text() === '应用')!.trigger('click')
    await wrapper.get('[data-testid="library-claim-selected"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('claim')?.[0][0]).toEqual(ids)
    await wrapper.get('[data-testid="library-actions-trigger"]').trigger('click')
    await wrapper.get('[data-testid="library-action-export"]').trigger('click')
    expect(wrapper.emitted('exportProducts')?.[0][0]).toEqual(ids)
    wrapper.unmount()
  })

  it('后台刷新保留现有商品的编辑和勾选', async () => {
    const wrapper = await mountPanel()
    vi.mocked(readCatalogPage).mockReturnValueOnce(new Promise(() => {}))
    await wrapper.get('[aria-label="刷新采集箱"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[aria-label="刷新采集箱"]').text()).toContain('刷新中…')
    expect((wrapper.get('[aria-label="刷新采集箱"]').element as HTMLButtonElement).disabled).toBe(true)
    await wrapper.get('button[title="编辑商品"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('edit')?.[0]).toEqual([items[0]])
    expect(wrapper.get('[aria-label="勾选商品"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('语言为父级，市场为子级，同语言跨平台归组且不展示 CBT', async () => {
    const wrapper = await mountPanel()
    await wrapper.get('button[aria-label="选择目标市场"]').trigger('click')
    const spanish = wrapper.get('[data-language="es"]')
    const russian = wrapper.get('[data-language="ru-RU"]')
    expect(spanish.text()).toContain('墨西哥')
    expect(spanish.text()).toContain('智利')
    expect(spanish.text()).not.toContain('巴西')
    expect(russian.text()).toContain('Yandex')
    expect(russian.text()).toContain('Ozon')
    expect(wrapper.text()).not.toContain('全局刊登')
    await spanish.get('input').setValue(true)
    await flushPromises()
    expect(spanish.findAll('input').every(input => (input.element as HTMLInputElement).checked)).toBe(true)
    expect(russian.findAll('input').every(input => !(input.element as HTMLInputElement).checked)).toBe(true)
    await spanish.findAll('input')[1].setValue(false)
    await flushPromises()
    expect((spanish.get('input').element as HTMLInputElement).indeterminate).toBe(true)
    expect(wrapper.text()).toContain('1 种语言 · 1 个市场')
    wrapper.unmount()
  })

  it('顶部推到草稿按钮仅使用勾选商品和所选市场，行内仅保留编辑与删除', async () => {
    const wrapper = await mountPanel(['product-1'])
    const batch = wrapper.get('[data-testid="library-claim-selected"]')
    expect(batch.attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="library-claim-row"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="library-recollect-row"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="library-duplicate-row"]').exists()).toBe(false)
    await wrapper.get('button[aria-label="选择目标市场"]').trigger('click')
    await wrapper.get('[data-language="ru-RU"] input').setValue(true)
    expect(wrapper.get('[data-testid="library-claim-selected"]').attributes('disabled')).toBeDefined()
    await wrapper.findAll('button').find(b => b.text() === '应用')!.trigger('click')
    await flushPromises()
    await batch.trigger('click')
    await flushPromises()
    const events = wrapper.emitted('claim')!
    expect(events[0][0]).toEqual(['product-1'])
    expect(events[0][1]).toEqual([
      expect.objectContaining({ platform: 'yandex', site: 'global', language: 'ru-RU' }),
      expect.objectContaining({ platform: 'ozon', site: 'global', language: 'ru-RU' }),
    ])
    await wrapper.get('[aria-label="勾选商品"]').setValue(false)
    await flushPromises()
    expect(batch.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('清空市场后禁用推送按钮，加载期间锁定市场勾选', async () => {
    const wrapper = await mountPanel(['product-1'])
    await wrapper.get('button[aria-label="选择目标市场"]').trigger('click')
    await wrapper.get('[data-language="es"] input').setValue(true)
    await wrapper.findAll('button').find(b => b.text() === '应用')!.trigger('click')
    await wrapper.get('button[aria-label^="目标市场"]').trigger('click')
    await flushPromises()
    await wrapper.setProps({ loading: true })
    expect(wrapper.findAll('[data-language] input').every(input => input.attributes('disabled') !== undefined)).toBe(true)
    await wrapper.setProps({ loading: false })
    await wrapper.findAll('button').find(button => button.text() === '清空选择')!.trigger('click')
    await wrapper.findAll('button').find(b => b.text() === '应用')!.trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="library-claim-selected"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('去掉冗余采集状态列与下拉，行内只保留编辑与删除并支持搜索和弹窗确认删除', async () => {
    const richItems = [
      { ...items[0], collectStatus: 'success', sourcePlatform: '1688', sourceUrl: 'https://detail.1688.com/offer/1.html' },
      { ...items[1], collectStatus: 'failed', sourcePlatform: 'generic', sourceUrl: 'https://example.com/2' },
    ] as ProductIndexItem[]
    const wrapper = await mountFixture({
      props: { items: richItems, selectedIds: ['product-1'], platformOptions, storeConfig, loading: false },
    })
    expect(wrapper.find('select[aria-label="按采集状态筛选"]').exists()).toBe(false)
    expect(wrapper.get('thead').text()).not.toContain('采集状态')
    expect(wrapper.findAll('tbody button[title="编辑商品"]')).toHaveLength(2)
    expect(wrapper.findAll('tbody button[title="删除商品"]')).toHaveLength(2)
    expect(wrapper.find('[data-testid="library-recollect-row"]').exists()).toBe(false)

    await wrapper.get('input[type="search"]').setValue('商品二')
    await wrapper.get('input[type="search"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    expect(wrapper.get('tbody').text()).toContain('商品二')

    await wrapper.get('button[aria-label="选择目标市场"]').trigger('click')
    await wrapper.get('[data-language="es"] input').setValue(true)
    await wrapper.findAll('button').find(b => b.text() === '取消')!.trigger('click')
    expect(wrapper.get('[data-testid="library-claim-selected"]').attributes('disabled')).toBeDefined()
    await flushPromises()
    expect(wrapper.get('[data-language="es"]').isVisible()).toBe(false)

    await wrapper.get('button[title="删除商品"]').trigger('click')
    await flushPromises()
    await wrapper.findAll('dialog button').find(button => button.text().trim() === '确认删除')!.trigger('click')
    await flushPromises()
    expect(wrapper.emitted('deleteSelected')?.[0]?.[0]).toEqual([richItems[1].productId])
    wrapper.unmount()
  })

  it('操作下拉支持导出已勾选商品以及选择 ZIP 文件导入商品', async () => {
    const wrapper = await mountPanel(['product-1'])
    await wrapper.get('[data-testid="library-actions-trigger"]').trigger('click')
    await flushPromises()
    const exportBtn = wrapper.get('[data-testid="library-action-export"]')
    expect(exportBtn.attributes('disabled')).toBeUndefined()
    await exportBtn.trigger('click')
    await flushPromises()
    expect(wrapper.emitted('exportProducts')?.[0]).toEqual([['product-1']])

    const zipFile = new File([new Uint8Array([80, 75, 3, 4])], 'products.zip', { type: 'application/zip' })
    const fileInput = wrapper.get<HTMLInputElement>('input[type="file"]')
    Object.defineProperty(fileInput.element, 'files', { value: [zipFile], configurable: true })
    await fileInput.trigger('change')
    expect(wrapper.emitted('importProducts')?.[0]).toEqual([zipFile])

    const badFile = new File(['{}'], 'products.json', { type: 'application/json' })
    Object.defineProperty(fileInput.element, 'files', { value: [badFile], configurable: true })
    await fileInput.trigger('change')
    expect(wrapper.emitted('importProducts')).toHaveLength(1)
    expect(wrapper.get('[role="alert"]').text()).toContain('不支持的导入文件格式')
    wrapper.unmount()
  })

  it('支持按未推草稿、已推草稿和已发布筛选，并展示已发布平台标签', async () => {
    const stagedItems = [
      { ...items[0], productId: 'p-unclaimed', title: '未推商品', draftCount: 0, platforms: [], publishedPlatforms: [], libraryStage: 'unclaimed' },
      { ...items[1], productId: 'p-claimed', title: '草稿中商品', draftCount: 1, platforms: ['ozon'], publishedPlatforms: [], libraryStage: 'claimed' },
      { ...items[0], productId: 'p-published', title: '已发布商品', draftCount: 2, platforms: ['yandex', 'ozon'], publishedPlatforms: ['yandex'], publishedCount: 1, libraryStage: 'published' },
    ] as ProductIndexItem[]
    const wrapper = await mountFixture({
      props: { items: stagedItems, selectedIds: [], platformOptions, storeConfig, loading: false },
    })

    expect(wrapper.findAll('tbody tr')).toHaveLength(3)
    expect(wrapper.text()).toContain('Yandex · 已发布')
    expect(wrapper.text()).toContain('未推草稿')

    await wrapper.get('[data-testid="library-tab-unclaimed"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    expect(wrapper.get('tbody').text()).toContain('未推商品')

    await wrapper.get('[data-testid="library-tab-claimed"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    expect(wrapper.get('tbody').text()).toContain('草稿中商品')

    await wrapper.get('[data-testid="library-tab-published"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    expect(wrapper.get('tbody').text()).toContain('已发布商品')
    wrapper.unmount()
  })

  it('勾选商品后可在顶部操作条执行复制并仅作用于勾选项', async () => {
    const wrapper = await mountPanel(['product-1', 'product-2'])
    expect(wrapper.find('[data-testid="library-duplicate-row"]').exists()).toBe(false)
    await wrapper.get('[data-testid="library-batch-duplicate"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('duplicateProducts')?.[0]).toEqual([['product-1', 'product-2']])
    wrapper.unmount()
  })
})

describe('融合采集箱：顶栏采集、未采集页签与重采', () => {
  it('顶栏快速输入回车加入并切到未采集，多行粘贴走批量弹窗', async () => {
    const manage = vi.spyOn(linksApi, 'manageLinks').mockResolvedValue({ added: 1, duplicates: 0 })
    const wrapper = await mountPanel()

    // 切默认采集方式为 1688 API 并检查万邦余额 hover hint（余额 > 0 不亮红点）
    expect(wrapper.find('[data-testid="api-quota-warning-dot"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="api-quota-hint"]').text()).toContain('万邦当前余额：25 次')
    await wrapper.get('[data-testid="library-mode-api"]').trigger('click')
    expect(wrapper.get('[data-testid="library-mode-api"]').attributes('aria-pressed')).toBe('true')

    // 回车快速加入单条链接
    const quickInput = wrapper.get('[data-testid="library-quick-url-input"]')
    await quickInput.setValue('https://detail.1688.com/offer/999000111222.html')
    await quickInput.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(manage).toHaveBeenCalledWith({
      action: 'add',
      items: [{ url: 'https://detail.1688.com/offer/999000111222.html', mode: 'api' }],
    })
    expect(wrapper.get('[data-testid="library-tab-uncollected"]').attributes('aria-pressed')).toBe('true')

    // 多行粘贴 2+ URL 自动打开批量添加弹窗并预填内容
    const multiText = 'https://detail.1688.com/offer/111111111111.html\nhttps://detail.1688.com/offer/222222222222.html'
    await quickInput.trigger('paste', {
      clipboardData: { getData: () => multiText },
    })
    await flushPromises()
    expect(wrapper.get('dialog').text()).toContain('批量添加采集链接')
    expect((wrapper.get('dialog textarea').element as HTMLTextAreaElement).value).toBe(multiText)
    wrapper.unmount()
  })

  it('万邦余额为 0 时 1688 API 按钮亮小红点，启动 API 采集前拦截不切浏览器', async () => {
    const apiLink = makeLink('88001', { mode: 'api', status: 'pending' })
    const zeroQuota = makeQuota({
      buyer: {
        member_id: 'b2b-1',
        account_name: 'buyer',
        balance: 0,
        granted: 10,
        earned: 0,
        adjusted: 0,
        spent_total: 10,
        spent_trade: 0,
        spent_auth: 0,
        spent_collect: 10,
      },
    })
    const runSpy = vi.spyOn(linksApi, 'runLink')
    const wrapper = await mountPanel([], { links: [apiLink], initialTab: 'uncollected', quota: zeroQuota })

    expect(wrapper.find('[data-testid="api-quota-warning-dot"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="api-quota-hint"]').text()).toContain('万邦余额 0 次')

    await wrapper.get('[data-testid="library-start-collect"]').trigger('click')
    await flushPromises()
    expect(runSpy).not.toHaveBeenCalled()
    expect(wrapper.get('[role="alert"]').text()).toContain('万邦采集额度不足')
    wrapper.unmount()
  })

  it('未采集页签自动隐藏已成功影子行，右侧动作自适应，成功后刷新商品列表并标「刚采集」', async () => {
    const pendingRow = makeLink('55001', { mode: 'api', status: 'pending', title: '待采玻璃杯' })
    const failedRow = makeLink('55002', { mode: 'api', status: 'failed', title: '失败餐具', error: '解析规格失败' })
    const successShadow = makeLink('55003', { mode: 'api', status: 'success', productId: 'product-1', title: '已入箱影子商品' })
    const succeededRow: LinkRow = { ...pendingRow, revision: 2, status: 'success', productId: 'product-1' }
    const runSpy = vi.spyOn(linksApi, 'runLink').mockImplementation(async () => {
      vi.mocked(linksApi.listLinks).mockResolvedValue([succeededRow, failedRow, successShadow])
      return succeededRow
    })
    const wrapper = await mountPanel([], { links: [pendingRow, failedRow, successShadow], initialTab: 'uncollected' })

    // 隐藏 success 影子行，未采集计数为 2 且因含失败项亮 rose 提示点
    expect(wrapper.get('[data-testid="uncollected-tab-badge"]').text()).toBe('2')
    expect(wrapper.find('[data-testid="uncollected-tab-dot"]').exists()).toBe(true)
    expect(wrapper.get('tbody').text()).toContain('待采玻璃杯')
    expect(wrapper.get('tbody').text()).toContain('失败餐具')
    expect(wrapper.get('tbody').text()).not.toContain('已入箱影子商品')
    expect(wrapper.get('tbody').text()).not.toContain('查看商品')

    // 页头右侧自适应为 刷新未采集 / 重试失败（1） / 开始采集（1）
    expect(wrapper.find('[data-testid="library-claim-selected"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="library-retry-failed"]').text()).toContain('重试失败（1）')
    expect(wrapper.get('[data-testid="library-start-collect"]').text()).toContain('开始采集（1）')

    // 执行采集完成后自动从「未采集」移出，并触发商品列表刷新
    const catalogCallsBefore = vi.mocked(readCatalogPage).mock.calls.length
    await wrapper.get('[data-testid="library-start-collect"]').trigger('click')
    await flushPromises()
    expect(runSpy).toHaveBeenCalledOnce()
    expect(wrapper.get('[data-testid="uncollected-tab-badge"]').text()).toBe('1')
    expect(vi.mocked(readCatalogPage).mock.calls.length).toBeGreaterThan(catalogCallsBefore)

    // 切回「全部商品」可见新采集的「刚采集」标识
    await wrapper.get('[data-testid="library-tab-all"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('tbody').text()).toContain('刚采集')
    wrapper.unmount()
  })

  it('单条诊断轻弹窗展示错误、截图/快照与日志，并支持批量改方式与批量移除', async () => {
    const failed1688 = makeLink('66001', {
      status: 'failed',
      title: '折叠椅',
      error: '未解析到规格价格',
      errorCode: 'NO_SKU_DATA',
      nextAction: '请检查商品是否已下架',
      screenshot: '/debug/shot.png',
      snapshot: '/debug/page.html',
    })
    const non1688 = makeLink('66002', {
      url: 'https://example.com/item/2',
      platform: 'generic',
      status: 'pending',
      title: '独立站商品',
    })
    const wrapper = await mountPanel([], { links: [failed1688, non1688], initialTab: 'uncollected' })
    vi.mocked(linksApi.linkHistory).mockResolvedValue([
      { at: '2026-12-15T08:05:00Z', status: 'failed', message: '规格解析失败', code: 'NO_SKU_DATA' },
    ])

    // 打开轻弹窗查看诊断
    await wrapper.findAll('button').find(b => b.text().trim() === '详情')!.trigger('click')
    await flushPromises()
    const dialogText = wrapper.get('dialog').text()
    expect(dialogText).toContain('采集诊断与记录')
    expect(dialogText).toContain('未解析到规格价格')
    expect(dialogText).toContain('NO_SKU_DATA')
    expect(dialogText).toContain('打开截图')
    expect(dialogText).toContain('打开 HTML 快照')
    expect(dialogText).toContain('规格解析失败')
    await wrapper.findAll('dialog button').find(b => b.text().trim() === '关闭')!.trigger('click')
    await flushPromises()

    // 勾选两行后弹出批量操作条：批量改方式自动提示跳过非 1688 链接
    await wrapper.get('[aria-label="全选当前筛选结果"]').setValue(true)
    await flushPromises()
    expect(wrapper.text()).toContain('已选 2 条未采集链接')
    const manageSpy = vi.spyOn(linksApi, 'manageLinks').mockResolvedValue({
      updated: 1,
      unchanged: 0,
      unsupported: 1,
      conflicts: 0,
      items: [{ ...failed1688, mode: 'api', revision: 2 }],
    })
    await wrapper.findAll('button').find(b => b.text().includes('批量改方式'))!.trigger('click')
    await flushPromises()
    expect(wrapper.get('dialog').text()).toContain('仅支持浏览器采集，提交时将自动跳过')
    await wrapper.get('dialog form').trigger('submit')
    await flushPromises()
    expect(manageSpy).toHaveBeenCalledWith({
      action: 'set_mode',
      mode: 'api',
      items: [
        { id: '66001', revision: 1 },
        { id: '66002', revision: 1 },
      ],
    })
    expect(wrapper.text()).toContain('跳过 1 条仅支持浏览器的非 1688 链接')
    wrapper.unmount()
  })

  it('网页端执行浏览器采集交接桌面到 unified 未采集入口，并支持跨 Tab 验证提示条', async () => {
    vi.stubGlobal('championDesktop', undefined)
    setOperationAvailability({ desktop_reason: '需要桌面端', blocked_use_cases: {}, desktop_use_cases: [], delegated_use_cases: [] })
    const launchSpy = vi.spyOn(desktopHandoff, 'launchDesktop').mockResolvedValue(undefined)
    const verifyRow = makeLink('77001', { mode: 'browser', status: 'waiting_verification', title: '需滑块验证商品' })
    const wrapper = await mountPanel([], { links: [verifyRow] })

    // 在「全部商品」页签也能看到单行待验证提示条，点击「查看未采集」跳转
    expect(wrapper.find('[data-testid="live-verification-banner"]').exists()).toBe(true)
    await wrapper.get('[data-testid="live-verification-banner"] button').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="library-tab-uncollected"]').attributes('aria-pressed')).toBe('true')

    // 点击「开始采集」交接桌面，target 指向 /?tab=library&library_tab=uncollected
    await wrapper.get('[data-testid="library-start-collect"]').trigger('click')
    await flushPromises()
    expect(launchSpy).toHaveBeenCalledWith({
      target: '/?tab=library&library_tab=uncollected',
      state: { workflow: { collectAction: { type: 'batch', targets: [{ id: '77001', revision: 1 }] } } },
    })
    wrapper.unmount()
  })

  it('顶部勾选操作条「重采」复用采集链接管道并携带 recollect=true 覆盖更新，且无来源链接时禁用', async () => {
    const existingLink = makeLink('100000000001', {
      url: items[0].sourceUrl,
      mode: 'api',
      status: 'success',
      productId: items[0].productId,
      revision: 3,
    })
    const runSpy = vi.spyOn(linksApi, 'runLink').mockResolvedValue({ ...existingLink, revision: 4 })
    const wrapper = await mountPanel(['product-1'], { links: [existingLink] })

    await wrapper.get('[data-testid="library-mode-api"]').trigger('click')
    await wrapper.get('[data-testid="library-batch-recollect"]').trigger('click')
    await flushPromises()
    expect(runSpy).toHaveBeenCalledWith(expect.objectContaining({ id: existingLink.id, revision: 3, recollect: true }))
    expect(wrapper.text()).toContain('已完成重采')
    wrapper.unmount()

    const noUrlItems = [{ productId: 'manual-1', title: '手工商品', sourceUrl: '' }] as ProductIndexItem[]
    const manualWrapper = await mountFixture({
      props: { items: noUrlItems, selectedIds: ['manual-1'], platformOptions, storeConfig, loading: false },
    })
    expect(manualWrapper.get('[data-testid="library-batch-recollect"]').attributes('disabled')).toBeDefined()
    manualWrapper.unmount()
  })

  it('挂载时自动迁移旧本地队列到账号链接清单', async () => {
    const saved = new Map<string, string>([[
      businessStorageKey(COLLECT_QUEUE_STORAGE_KEY),
      JSON.stringify([{ url: 'https://detail.1688.com/offer/333333333333.html', status: 'pending' }]),
    ]])
    vi.spyOn(localStorage, 'getItem').mockImplementation(key => saved.get(key) ?? null)
    vi.spyOn(localStorage, 'setItem').mockImplementation((key, value) => { saved.set(key, value) })
    vi.spyOn(localStorage, 'removeItem').mockImplementation(key => { saved.delete(key) })
    const manageSpy = vi.spyOn(linksApi, 'manageLinks').mockResolvedValue({ added: 1, duplicates: 0 })
    const wrapper = await mountPanel()
    expect(manageSpy).toHaveBeenCalledWith(expect.objectContaining({
      action: 'import',
      items: [expect.objectContaining({ url: 'https://detail.1688.com/offer/333333333333.html', status: 'pending' })],
    }))
    expect(saved.has(businessStorageKey(COLLECT_QUEUE_STORAGE_KEY))).toBe(false)
    expect(useWorkflowCollectionStore().ready).toBe(true)
    wrapper.unmount()
  })
})
