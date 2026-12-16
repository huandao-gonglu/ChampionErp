import { webcrypto } from 'node:crypto'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { BackendSkuOcrRow } from '@/types/workflow.generated'
import { useSkuOcrStore } from '../skuOcr'
import { fetchOriginal, querySkuOcr, saveSkuOcr } from '@/api/workflow/skuOcr'
import { createReader } from '@/ocr/engine'

vi.mock('@/api/workflow/skuOcr', () => ({
  querySkuOcr: vi.fn(), fetchOriginal: vi.fn(), saveSkuOcr: vi.fn(),
}))
vi.mock('@/ocr/engine', () => ({ createReader: vi.fn() }))

const close = vi.fn()
const read = vi.fn()
const saved = new Set<string>()
const rows: BackendSkuOcrRow[] = []

function pending(index: number, hash = index): BackendSkuOcrRow {
  return {
    sku_id: 'sku-' + index, asset_id: 'img-' + index, sha256: String(hash).padStart(64, '0'),
    status: 'pending', match_text: '', lines: [], candidates: {}, image_url: '/file?path=img-' + index,
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto)
  vi.resetAllMocks()
  setActivePinia(createPinia())
  saved.clear()
  rows.length = 0
  vi.mocked(querySkuOcr).mockImplementation(async id => ({
    version: 'pp-ocrv6-tiny-768-v1', product_id: id, updated_at: '2026-12-16T01:00:00Z',
    rows: rows.map(row => saved.has(row.sha256) ? { ...row, status: 'empty' } : row),
  }))
  vi.mocked(fetchOriginal).mockResolvedValue(new Blob(['test']))
  read.mockResolvedValue([])
  vi.mocked(createReader).mockResolvedValue({ read, close, stopped: false })
  vi.mocked(saveSkuOcr).mockImplementation(async (_, items) => {
    for (const item of items) saved.add(item.sha256)
  })
})

it('未命中缓存才初始化，一个队列只建一个识别器，每种内容只识别一次并分批保存', async () => {
  rows.push(...Array.from({ length: 9 }, (_, i) => pending(i)), pending(9, 0))
  const store = useSkuOcrStore()
  store.enqueue('甲')
  store.enqueue('甲')
  store.enqueue('乙')
  await vi.waitFor(() => expect(close).toHaveBeenCalledTimes(1))
  expect(createReader).toHaveBeenCalledTimes(1)
  expect(read).toHaveBeenCalledTimes(9)
  expect(vi.mocked(saveSkuOcr).mock.calls.map(([, batch]) => batch.length)).toEqual([8, 1])
  expect(store.progress.get('甲')).toMatchObject({ total: 9, completed: 9, busy: false, error: '' })
  expect(store.progress.get('乙')?.rows.size).toBe(10)
  store.enqueue('丙')
  await vi.waitFor(() => expect(store.progress.get('丙')?.busy).toBe(false))
  expect(createReader).toHaveBeenCalledTimes(1)
})

it('个别图失败不阻塞其余图片，重试只补缺项', async () => {
  rows.push(pending(1), pending(2))
  vi.mocked(fetchOriginal).mockRejectedValueOnce(new Error('原图内容已变更'))
  const store = useSkuOcrStore()
  store.enqueue('甲')
  await vi.waitFor(() => expect(store.progress.get('甲')?.busy).toBe(false))
  expect(store.progress.get('甲')).toMatchObject({ completed: 1, error: '原图内容已变更' })
  store.enqueue('甲')
  await vi.waitFor(() => expect(store.progress.get('甲')?.completed).toBe(2))
  expect(fetchOriginal).toHaveBeenCalledTimes(3)
  expect(store.progress.get('甲')?.error).toBe('')
})

it('切换账号取消在途回执和排队任务', async () => {
  rows.push(pending(1))
  const store = useSkuOcrStore()
  let resolve!: (result: []) => void
  read.mockImplementationOnce(() => new Promise<[]>(finish => { resolve = finish }))
  store.enqueue('甲')
  store.enqueue('乙')
  await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(1))
  store.reset()
  resolve([])
  await vi.waitFor(() => expect(close).toHaveBeenCalled())
  expect(vi.mocked(querySkuOcr).mock.calls[0][1].aborted).toBe(true)
  expect(querySkuOcr).toHaveBeenCalledTimes(1)
  expect(saveSkuOcr).not.toHaveBeenCalled()
  expect(store.progress.size).toBe(0)
})

it('识别器初始化失败时保留可重试状态', async () => {
  rows.push(pending(1))
  vi.spyOn(console, 'error').mockImplementation(() => {})
  vi.mocked(createReader).mockRejectedValueOnce(new Error('加载失败'))
  const store = useSkuOcrStore()
  store.enqueue('甲')
  await vi.waitFor(() => expect(store.progress.get('甲')?.error).toContain('组件加载失败'))
  expect(saveSkuOcr).not.toHaveBeenCalled()
  store.enqueue('甲')
  await vi.waitFor(() => expect(store.progress.get('甲')?.completed).toBe(1))
})
