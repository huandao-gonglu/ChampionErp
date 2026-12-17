import { defineStore } from 'pinia'
import { shallowReactive } from 'vue'
import { fetchOriginal, prepareOriginals, querySkuOcr, saveSkuOcr, type Receipt } from '@/api/workflow/skuOcr'
import type { BackendSkuOcrRow } from '@/types/workflow.generated'
import type { createReader } from '@/ocr/engine'

export interface OcrProgress {
  busy: boolean
  completed: number
  total: number
  unavailable: number
  error: string
  rows: Map<string, BackendSkuOcrRow>
}

type Reader = Awaited<ReturnType<typeof createReader>>

function summarize(rows: BackendSkuOcrRow[]): OcrProgress {
  const images = new Map(rows.filter(row => row.sha256).map(row => [row.sha256, row.status]))
  return {
    busy: true, total: images.size, error: '',
    completed: [...images.values()].filter(status => status !== 'pending').length,
    unavailable: rows.filter(row => row.asset_id && row.status === 'unavailable').length,
    rows: new Map(rows.map(row => [row.sku_id, row])),
  }
}

export const useSkuOcrStore = defineStore('sku-ocr', () => {
  const progress = shallowReactive(new Map<string, OcrProgress>())
  const queue = new Set<string>()
  let controller = new AbortController()
  let running = false
  let reader: Reader | undefined

  async function recognize(id: string, signal: AbortSignal, state: OcrProgress) {
    let result = await querySkuOcr(id, signal)
    signal.throwIfAborted()
    const missing = result.rows.filter(row => row.asset_id && row.status === 'unavailable')
    let prepared = 0
    let failure = ''
    for (let i = 0; i < missing.length; i += 24) {
      const ids = missing.slice(i, i + 24).map(row => row.sku_id)
      try {
        prepared += await prepareOriginals(id, ids, signal)
      } catch (error) {
        signal.throwIfAborted()
        // 预取失败不影响本机已有原图和其他批次。
        failure = error instanceof Error ? error.message : '远程原图获取失败'
      }
      signal.throwIfAborted()
    }
    if (prepared) result = await querySkuOcr(id, signal)
    signal.throwIfAborted()
    Object.assign(state, summarize(result.rows))
    const pending = new Map(result.rows.filter(row => row.status === 'pending').map(row => [row.sha256, row]))
    if (!pending.size) {
      state.error = failure
      return
    }

    if (!globalThis.crypto?.subtle) throw new Error('请使用 HTTPS 或本机地址校验原图')
    if (!reader) {
      try {
        reader = await (await import('@/ocr/engine')).createReader(signal)
      } catch (error) {
        if (!signal.aborted) console.error('本机识别组件加载失败', error)
        throw new Error('本机识别组件加载失败，请检查网络和浏览器版本')
      }
    }
    const batch: Receipt[] = []
    for (const [sha256, row] of pending) {
      signal.throwIfAborted()
      try {
        const blob = await fetchOriginal(row, signal)
        signal.throwIfAborted()
        const lines = await reader.read(blob)
        signal.throwIfAborted()
        batch.push({ sku_id: row.sku_id, asset_id: row.asset_id, sha256, lines })
      } catch (error) {
        if (reader.stopped || signal.aborted) throw error
        failure = error instanceof Error ? error.message : '原图识别失败'
        continue
      }
      if (batch.length === 8) {
        await saveSkuOcr(result, batch.splice(0), signal)
        state.completed += 8
      }
    }
    signal.throwIfAborted()
    if (batch.length) await saveSkuOcr(result, batch, signal)
    // 以服务端当前的关联和解析结果为准，页面不自行推导尺寸。
    Object.assign(state, summarize((await querySkuOcr(id, signal)).rows))
    if (state.completed < state.total) state.error = failure || '原图有更新，部分图片待识别'
    else if (state.unavailable) state.error = failure
  }

  async function drain() {
    running = true
    try {
      for (const id of queue) {
        queue.delete(id)
        const state = progress.get(id)!
        const { signal } = controller
        try {
          await recognize(id, signal, state)
        } catch (error) {
          if (reader?.stopped || signal.aborted) {
            reader?.close()
            reader = undefined
          }
          if (!signal.aborted) state.error = error instanceof Error ? error.message : '原图识别失败'
        } finally {
          state.busy = false
        }
        // 仅保留近期浏览结果。原文已在个人空间按图片内容保存。
        const finished = [...progress].filter(([, entry]) => !entry.busy)
        for (const [key] of finished.slice(0, -8)) progress.delete(key)
      }
    } finally {
      reader?.close()
      reader = undefined
      running = false
    }
  }

  function enqueue(id: string) {
    if (!id || progress.get(id)?.busy) return
    progress.delete(id)
    progress.set(id, shallowReactive(summarize([])))
    queue.add(id)
    if (!running) void drain()
  }

  function reset() {
    controller.abort()
    controller = new AbortController()
    queue.clear()
    progress.clear()
  }

  return { progress, enqueue, reset }
})
