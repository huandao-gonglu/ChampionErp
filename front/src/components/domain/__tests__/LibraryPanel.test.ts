import { useListSessionsStore } from '@/stores/listSessions'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi, beforeEach } from 'vitest'
import LibraryPanel from '../LibraryPanel.vue'
import type { MarketplaceOption, ProductIndexItem } from '@/types/workflow'

import { readCatalogPage, previewDelete } from '@/api/workflow/catalogPage'
vi.mock('@/api/workflow/catalogPage', () => ({ readCatalogPage: vi.fn(), previewDelete: vi.fn() }))

type Fixture = ProductIndexItem
let fixture: Fixture[]
async function mountFixture({ props }: { props: { items: Fixture[]; selectedIds: string[]; platformOptions: MarketplaceOption[]; storeConfig: object; loading: boolean; notice?: string }; global?: object }) {
  fixture = props.items
  vi.mocked(readCatalogPage).mockImplementation(async (_, query, ids) => {
    const counts: Record<string, number> = { all: fixture.length }
    const items = fixture.filter(row => {
      const state = row.libraryStage || 'unclaimed'
      counts[state] = (counts[state] || 0) + 1
      return [state, 'all'].includes(String(query.stage)) && JSON.stringify(row).includes(String(query.q))

    })
    const selected = fixture.filter(row => ids.includes(row.productId))
    return { items, counts, total: items.length, preparation: {}, sources: [], selected, page: 1, ids: selected.map(row => row.productId) }
  })
  vi.mocked(previewDelete).mockImplementation(async (_, __, ids) => ({
    ids, version: 'v', blocked: 0, unavailable: 0, detached: 0, can_delete_product: false
  }))
  const wrapper = mount(LibraryPanel, { props: { ...props, storeConfig: { ...props.storeConfig } }, global: { stubs: { Teleport: true } } })
  await flushPromises()
  for (const [index, item] of fixture.entries()) if (props.selectedIds.includes(item.productId)) await wrapper.findAll('[aria-label="勾选商品"]')[index].setValue(true)
  return wrapper
}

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
const items = ['商品一', '商品二'].map((title, index) => ({ productId: `product-${index + 1}`, title })) as ProductIndexItem[]

beforeEach(() => setActivePinia(createPinia()))
async function mountPanel(selectedIds: string[] = []) {
  return mountFixture({ props: { items, selectedIds, platformOptions, storeConfig, loading: false } })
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
    await wrapper.get('header button').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('button').find(button => button.text() === '刷新中…')!.element.disabled).toBe(true)
    await wrapper.get('button[title="编辑商品"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('edit')?.[0]).toEqual([items[0]])
    expect(wrapper.get('[aria-label="勾选商品"]').attributes('disabled')).toBeDefined()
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
  })

  it('批量按钮仅使用勾选商品，行按钮仅使用该行，两者共享市场选择', async () => {
    const wrapper = await mountPanel(['product-1'])
    const batch = wrapper.get('[data-testid="library-claim-selected"]')
    expect(batch.attributes('disabled')).toBeDefined()
    await wrapper.get('button[aria-label="选择目标市场"]').trigger('click')
    await wrapper.get('[data-language="ru-RU"] input').setValue(true)
    expect(wrapper.get('[data-testid="library-claim-selected"]').attributes('disabled')).toBeDefined()
    await wrapper.findAll('button').find(b => b.text() === '应用')!.trigger('click')
    await flushPromises()
    await batch.trigger('click')
    await flushPromises()
    await wrapper.findAll('[data-testid="library-claim-row"]')[1].trigger('click')
    await flushPromises()
    const events = wrapper.emitted('claim')!
    expect(events[0][0]).toEqual(['product-1'])
    expect(events[1][0]).toEqual(['product-2'])
    expect(events[0][1]).toEqual(events[1][1])
    expect(events[0][1]).toEqual([
      expect.objectContaining({ platform: 'yandex', site: 'global', language: 'ru-RU' }),
      expect.objectContaining({ platform: 'ozon', site: 'global', language: 'ru-RU' }),
    ])
    await wrapper.get('[aria-label="勾选商品"]').setValue(false)
    await flushPromises()
    expect(batch.attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="library-claim-row"]').attributes('disabled')).toBeUndefined()
  })

  it('清空市场后禁用全部推送按钮，加载期间锁定市场勾选', async () => {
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
    expect(wrapper.findAll('[data-testid="library-claim-row"]').every(button => button.attributes('disabled') !== undefined)).toBe(true)
  })

  it('支持按标题搜索、取消市场选择并通过弹窗确认删除', async () => {
    const richItems = [
      { ...items[0], collectStatus: 'success', sourcePlatform: '1688', sourceUrl: 'https://detail.1688.com/offer/1.html' },
      { ...items[1], collectStatus: 'failed', sourcePlatform: 'generic', sourceUrl: 'https://example.com/2' },
    ] as ProductIndexItem[]
    const wrapper = await mountFixture({
      props: { items: richItems, selectedIds: [], platformOptions, storeConfig, loading: false },
      global: { stubs: { Teleport: true } },
    })
    expect(wrapper.text()).toContain('已采集')
    expect(wrapper.text()).toContain('采集失败')

    await wrapper.get('input[type="search"]').setValue('商品二')
    await wrapper.get('input[type="search"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    expect(wrapper.get('tbody').text()).toContain('商品二')

    await wrapper.get('button[aria-label="选择目标市场"]').trigger('click')
    await wrapper.get('[data-language="es"] input').setValue(true)
    await wrapper.findAll('button').find(b => b.text() === '取消')!.trigger('click')
    expect(wrapper.get('[data-testid="library-claim-row"]').attributes('disabled')).toBeDefined()
    await flushPromises()
    expect(wrapper.get('[data-language="es"]').isVisible()).toBe(false)

    await wrapper.get('button[title="删除商品"]').trigger('click')
    await flushPromises()
    await wrapper.findAll('dialog button').find(button => button.text().trim() === '确认删除')!.trigger('click')
    await flushPromises()
    expect(wrapper.emitted('deleteSelected')?.[0]?.[0]).toEqual([richItems[1].productId])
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

    // 非 ZIP 文件在前端预校验阶段即拦截提示
    const badFile = new File(['{}'], 'products.json', { type: 'application/json' })
    Object.defineProperty(fileInput.element, 'files', { value: [badFile], configurable: true })
    await fileInput.trigger('change')
    expect(wrapper.emitted('importProducts')).toHaveLength(1)
    expect(wrapper.get('[role="alert"]').text()).toContain('不支持的导入文件格式')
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
  })
})
