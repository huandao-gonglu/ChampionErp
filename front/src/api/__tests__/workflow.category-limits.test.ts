import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/api/client'
import { clearCategoryAttrsCache, fetchCategoryAttrs } from '@/api/workflow/publishing'
import { translateTextSilent } from '@/api/workflow/translation'
vi.mock('@/api/client', () => ({ API_REQUEST_TIMEOUT_MS: 30000, apiClient: { post: vi.fn() } }))
const page = (attributes: unknown[], has_more = false, next_cursor = '', extra: Record<string, unknown> = {}) => ({ data: {
  ok: true, platform: 'yandex', category_id: '70063695', site: 'global', attributes, has_more, next_cursor, ...extra,
} })
beforeEach(() => {
  clearCategoryAttrsCache()
  vi.resetAllMocks()
})
afterEach(() => {
  vi.useRealTimers()
})
describe('草稿属性完整分页与规则', () => {
  it('读取第 101 项及以后规则，保留零和缺失的区别', async () => {
    vi.mocked(apiClient.post).mockResolvedValueOnce(page(Array.from({ length: 100 }, (_, id) => ({ id: String(id), name: String(id) })), true, 'offset:100'))
      .mockResolvedValueOnce(page([{ id: '23476910', name: 'Версия', max_length: 100 }, { id: 'numeric', min_value: '0', max_value: '1.5' }]))
    const result = await fetchCategoryAttrs('yandex', '70063695', 'global')
    expect(result.optionalAttributes).toHaveLength(102)
    expect(result.optionalAttributes[100]).toMatchObject({ id: '23476910', maxLength: 100 })
    expect(result.optionalAttributes[101]).toMatchObject({ minValue: '0', maxValue: '1.5' })
    expect(result.optionalAttributes[0]?.maxLength).toBeUndefined()
    expect(apiClient.post).toHaveBeenNthCalledWith(2, '/api/category-attrs', expect.objectContaining({ cursor: 'offset:100', limit: 100 }))
  })
  it.each(['missing', 'repeated', 'identity', 'failure', 'duplicate', 'site', 'no_attributes'])('拒绝不完整分页：%s', async (reason) => {
    vi.mocked(apiClient.post).mockResolvedValueOnce(page([{ id: '1' }], true, reason === 'missing' ? '' : 'next'))
    if (reason === 'failure') vi.mocked(apiClient.post).mockRejectedValueOnce(new Error('平台读取失败'))
    else vi.mocked(apiClient.post).mockResolvedValueOnce(reason === 'identity'
      ? { data: { ...page([{ id: '2' }]).data, category_id: 'other' } }
      : reason === 'site' ? { data: { ...page([{ id: '2' }]).data, site: 'different' } }
      : reason === 'no_attributes' ? { data: { ...page([]).data, attributes: undefined } }
      : page([{ id: reason === 'duplicate' ? '1' : '2' }], reason === 'repeated', 'next'))
    await expect(fetchCategoryAttrs('yandex', '70063695', 'global')).rejects.toThrow()
    expect(apiClient.post).toHaveBeenCalledTimes(reason === 'missing' ? 1 : 2)
  })
  it('接受平台规范化站点，后续分页必须保持相同站点', async () => {
    vi.mocked(apiClient.post).mockResolvedValueOnce(page([{ id: '1' }], true, 'next'))
      .mockResolvedValueOnce(page([{ id: '2' }]))
    expect((await fetchCategoryAttrs('yandex', '70063695', 'RU')).optionalAttributes).toHaveLength(2)
  })

  it('跨草稿复用类目属性内存缓存与在途单飞去重，forceRefresh 可穿透并更新缓存', async () => {
    let resolveFirst!: (value: unknown) => void
    vi.mocked(apiClient.post).mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve }))
    const p1 = fetchCategoryAttrs('yandex', '70063695', 'global')
    const p2 = fetchCategoryAttrs('yandex', '70063695', 'global')
    expect(apiClient.post).toHaveBeenCalledTimes(1)
    resolveFirst(page([{ id: '1', name: 'Цвет' }], false, '', { cache_source: 'cache' }))
    const [r1, r2] = await Promise.all([p1, p2])
    expect(r1).toBe(r2)

    // 命中内存缓存不重复发请求
    const r3 = await fetchCategoryAttrs('yandex', '70063695', 'GLOBAL')
    expect(r3).toBe(r1)
    expect(apiClient.post).toHaveBeenCalledTimes(1)

    // forceRefresh 穿透并覆盖缓存
    vi.mocked(apiClient.post).mockResolvedValueOnce(page([{ id: '1', name: 'Цвет' }, { id: '2', name: 'Вес' }], false, '', { cache_source: 'live' }))
    const r4 = await fetchCategoryAttrs('yandex', '70063695', 'global', { forceRefresh: true })
    expect(r4.optionalAttributes).toHaveLength(2)
    expect(apiClient.post).toHaveBeenCalledTimes(2)
    const r5 = await fetchCategoryAttrs('yandex', '70063695', 'global')
    expect(r5.optionalAttributes).toHaveLength(2)
    expect(apiClient.post).toHaveBeenCalledTimes(2)
  })

  it('stale 响应使用 15s 短缓存，过期后自动重新拉取', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-06T00:00:00Z'))
    vi.mocked(apiClient.post)
      .mockResolvedValueOnce(page([{ id: '1', name: '旧' }], false, '', { cache_source: 'stale' }))
      .mockResolvedValueOnce(page([{ id: '1', name: '新' }], false, '', { cache_source: 'cache' }))

    const first = await fetchCategoryAttrs('yandex', '70063695', 'global')
    expect(first.cacheSource).toBe('stale')
    vi.advanceTimersByTime(10_000)
    await fetchCategoryAttrs('yandex', '70063695', 'global')
    expect(apiClient.post).toHaveBeenCalledTimes(1)

    vi.advanceTimersByTime(6_000)
    const refreshed = await fetchCategoryAttrs('yandex', '70063695', 'global')
    expect(refreshed.cacheSource).toBe('cache')
    expect(refreshed.optionalAttributes[0]?.name).toBe('新')
    expect(apiClient.post).toHaveBeenCalledTimes(2)
  })

  it('translateTextSilent 超过 200 条时自动分片提交并合并译文', async () => {
    const content: Record<string, string> = {}
    for (let i = 0; i < 250; i += 1) content[`k.${i}`] = `Term ${i}`
    vi.mocked(apiClient.post).mockImplementation(async (_url, body) => {
      const payload = (body as { content: Record<string, string> }).content
      return {
        data: {
          ok: true,
          source: 'ai',
          translations: Object.fromEntries(Object.entries(payload).map(([k, v]) => [k, `译:${v}`])),
        },
      }
    })

    const res = await translateTextSilent('zh-CN', content, { domain: 'yandex' })
    expect(apiClient.post).toHaveBeenCalledTimes(2)
    const firstChunk = (vi.mocked(apiClient.post).mock.calls[0]?.[1] as { content: Record<string, string> }).content
    const secondChunk = (vi.mocked(apiClient.post).mock.calls[1]?.[1] as { content: Record<string, string> }).content
    expect(Object.keys(firstChunk)).toHaveLength(200)
    expect(Object.keys(secondChunk)).toHaveLength(50)
    expect(Object.keys(res.translations)).toHaveLength(250)
    expect(res.translations['k.249']).toBe('译:Term 249')
    expect(res.degraded).toBe(false)
  })
})
