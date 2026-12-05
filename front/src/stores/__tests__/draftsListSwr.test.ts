import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { DraftIndexItem } from '@/types/workflow'

const fetchDraftsIndexMock = vi.fn<(...args: unknown[]) => Promise<DraftIndexItem[]>>()

vi.mock('@/api/workflow/catalog', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/workflow/catalog')>()
  return {
    ...actual,
    fetchDraftsIndex: (...args: unknown[]) => fetchDraftsIndexMock(...args),
  }
})

import { useWorkflowStore } from '@/stores/workflow'

function makeDraftRow(id: string, title = '测试草稿', updatedAt = '2026-12-05T00:00:00Z'): DraftIndexItem {
  return {
    draftId: id,
    productId: `p-${id}`,
    sourceProductId: `p-${id}`,
    platform: 'yandex',
    platforms: ['yandex'],
    targetSites: [{ platform: 'yandex', site: 'global', language: 'ru', listingCurrency: 'RUB' }],
    site: 'global',
    language: 'ru',
    status: 'preparing',
    publishState: 'unpublished',
    title,
    productTitle: title,
    mainImage: `/file?path=${id}.jpg&variant=thumb`,
    sourcePlatform: '1688',
    sourceUrl: 'https://detail.1688.com/offer/1.html',
    categoryId: '100',
    categoryPath: '类目',
    publishStatus: '',
    createdAt: '2026-12-05T00:00:00Z',
    updatedAt,
    productFilePath: `sqlite://products/p-${id}`,
    raw: {},
  }
}

describe('草稿列表空闲预热与 SWR 秒开行为', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    fetchDraftsIndexMock.mockReset()
  })

  it('空闲预热静默拉取不闪动刷新态；进入草稿 Tab 走 SWR 且短冷却内不重复发请求', async () => {
    const firstBatch = [makeDraftRow('d1', '预热草稿')]
    fetchDraftsIndexMock.mockResolvedValueOnce(firstBatch)

    const store = useWorkflowStore()
    expect(store.draftsLoaded).toBe(false)

    // 1) 空闲预热（静默）
    store.prefetchDraftsIndex()
    await vi.waitFor(() => expect(store.draftsLoaded).toBe(true))
    expect(fetchDraftsIndexMock).toHaveBeenCalledTimes(1)
    expect(store.draftsIndex).toEqual(firstBatch)
    expect(store.draftsRefreshing).toBe(false)

    // 2) 短冷却窗口内切到 drafts Tab：立即返回、不重复发请求
    await store.hydrateTab('drafts')
    expect(fetchDraftsIndexMock).toHaveBeenCalledTimes(1)
    expect(store.draftsIndex).toEqual(firstBatch)
  })

  it('SWR 后台校验返回等价数据（如命中 304）时保持原数组引用实现零重绘，有变化时平滑更新', async () => {
    const rowV1 = makeDraftRow('d1', '旧标题', '2026-12-05T00:00:00Z')
    const rowV1Clone = makeDraftRow('d1', '旧标题', '2026-12-05T00:00:00Z')
    const rowV2 = makeDraftRow('d1', '新标题', '2026-12-05T00:05:00Z')

    fetchDraftsIndexMock
      .mockResolvedValueOnce([rowV1])
      .mockResolvedValueOnce([rowV1Clone])
      .mockResolvedValueOnce([rowV2])

    const store = useWorkflowStore()
    await store.refreshDraftsIndex('all')
    const refBefore = store.draftsIndex
    expect(refBefore).toHaveLength(1)

    // 内容完全一致时强制校验 -> 不替换 draftsIndex 引用（零重绘）
    await store.refreshDraftsIndex('all', { silent: true, force: true })
    expect(fetchDraftsIndexMock).toHaveBeenCalledTimes(2)
    expect(store.draftsIndex).toBe(refBefore)

    // 内容有变更时 -> 平滑替换为最新列表
    await store.refreshDraftsIndex('all', { silent: true, force: true })
    expect(fetchDraftsIndexMock).toHaveBeenCalledTimes(3)
    expect(store.draftsIndex).not.toBe(refBefore)
    expect(store.draftsIndex[0]?.title).toBe('新标题')
  })

  it('草稿被本地写操作更新后冷却自动失效，手动刷新可立即重拉', async () => {
    fetchDraftsIndexMock
      .mockResolvedValueOnce([makeDraftRow('d1', 'A')])
      .mockResolvedValueOnce([makeDraftRow('d1', 'B')])

    const store = useWorkflowStore()
    await store.refreshDraftsIndex('all')
    expect(fetchDraftsIndexMock).toHaveBeenCalledTimes(1)

    // 模拟写操作替换了 draftsIndex 引用
    store.draftsIndex = [makeDraftRow('d1', 'A-edited')]
    await store.refreshDraftsIndex('all', { silent: true, minIntervalMs: 60_000 })
    expect(fetchDraftsIndexMock).toHaveBeenCalledTimes(2)
    expect(store.draftsIndex[0]?.title).toBe('B')
  })
})
