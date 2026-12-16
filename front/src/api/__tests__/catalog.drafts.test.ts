import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/api/client'
import { deleteDraft, duplicateDrafts, fetchDraftsIndex } from '@/api/workflow/catalog'
import { PRODUCT_SCHEMA_VERSION } from '@/api/workflow/normalizers'

vi.mock('@/api/client', () => ({ API_REQUEST_TIMEOUT_MS: 30000, apiClient: { get: vi.fn(), post: vi.fn() } }))

describe('草稿箱列表加载', () => {
  beforeEach(() => vi.clearAllMocks())

  it('列表确认删除成功时仅返回删除回执，不要求完整商品和索引', async () => {
    const confirmation = { query: { view: 'list' as const }, version: 'v1' }
    vi.mocked(apiClient.post).mockResolvedValueOnce({ data: {
      ok: true, deleted: 1, deletedDraftIds: ['d1'], affectedProductIds: ['p1'],
      deletedProductIds: [], skippedProductIds: ['p1'], missingIds: [], message: '草稿已删除。',
    } })
    const result = await deleteDraft(['d1'], { confirmation, deleteProduct: true })
    expect(apiClient.post).toHaveBeenCalledWith('/api/delete-draft', {
      draft_ids: ['d1'], list_action: true, confirmation, delete_product: true,
    })
    expect(result).toMatchObject({ deleted: 1, deletedDraftIds: ['d1'], affectedProductIds: ['p1'], skippedProductIds: ['p1'] })
    expect(result.product).toBeUndefined()
    expect(result.productsIndex).toBeUndefined()
    expect(result.draftsIndex).toBeUndefined()
  })

  it('单条删除返回商品时继续校验版本并保留明确返回的空索引', async () => {
    const receipt = { ok: true, deleted: 1, deletedDraftId: 'd1', productsIndex: [], draftsIndex: [] }
    const product = { product_id: 'p1', source: {} }
    vi.mocked(apiClient.post)
      .mockResolvedValueOnce({ data: { ...receipt, product: { ...product, schema_version: PRODUCT_SCHEMA_VERSION } } })
      .mockResolvedValueOnce({ data: { ...receipt, product } })
      .mockResolvedValueOnce({ data: { ok: false, error: '草稿正在发布' } })
    const result = await deleteDraft('d1')
    expect(result.product?.productId).toBe('p1')
    expect(result.deletedDraftIds).toEqual(['d1'])
    expect(result.draftsIndex).toEqual([])
    expect(result.productsIndex).toEqual([])
    await expect(deleteDraft('d1')).rejects.toThrow('不支持的商品数据 schema_version：未声明')
    await expect(deleteDraft('d1')).rejects.toThrow('草稿正在发布')
  })

  it('默认同时加载未发布和已发布草稿，供分区筛选', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ data: { ok: true, items: [
      { draft_id: 'draft-active', status: 'claimed' },
      { draft_id: 'draft-submitted', status: 'published', publish_status: 'pending_confirmation' },
    ] } })
    const rows = await fetchDraftsIndex()
    expect(apiClient.get).toHaveBeenCalledWith('/api/drafts-index?scope=all&view=list')
    expect(rows.map(row => row.status)).toEqual(['claimed', 'published'])
    expect(rows[1].publishStatus).toBe('pending_confirmation')
  })

  it('批量复制草稿调用 /api/duplicate-draft 并归一化结果', async () => {
    vi.mocked(apiClient.post).mockResolvedValue({
      data: {
        ok: true,
        duplicated: 2,
        duplicatedDraftIds: ['copy-1', 'copy-2'],
        sourceDraftIds: ['draft-1', 'draft-2'],
        missingIds: ['draft-missing'],
        failures: [{ draft_id: 'draft-missing', error: '草稿不存在' }],
        productsIndex: [],
        draftsIndex: [
          { draft_id: 'draft-1', status: 'claimed' },
          { draft_id: 'copy-1', status: 'claimed' },
        ],
        message: '已复制 2 份草稿；1 份失败。',
      },
    })

    const result = await duplicateDrafts(['draft-1', 'draft-2', 'draft-missing'])
    expect(apiClient.post).toHaveBeenCalledWith('/api/duplicate-draft', {
      draft_ids: ['draft-1', 'draft-2', 'draft-missing'], include_indexes: false,
    })
    expect(result.duplicated).toBe(2)
    expect(result.duplicatedDraftIds).toEqual(['copy-1', 'copy-2'])
    expect(result.sourceDraftIds).toEqual(['draft-1', 'draft-2'])
    expect(result.missingIds).toEqual(['draft-missing'])
    expect(result.failures).toEqual([{ draftId: 'draft-missing', error: '草稿不存在' }])
    expect(result.draftsIndex.map(row => row.draftId)).toEqual(['draft-1', 'copy-1'])
    expect(result.message).toBe('已复制 2 份草稿；1 份失败。')
  })
})
