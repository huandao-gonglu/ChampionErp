import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/api/client'
import { duplicateDrafts, fetchDraftsIndex } from '@/api/workflow/catalog'

vi.mock('@/api/client', () => ({ API_REQUEST_TIMEOUT_MS: 30000, apiClient: { get: vi.fn(), post: vi.fn() } }))

describe('草稿箱列表加载', () => {
  beforeEach(() => vi.clearAllMocks())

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
