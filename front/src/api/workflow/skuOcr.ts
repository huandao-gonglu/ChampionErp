import { apiClient } from '@/api/client'
import type { BackendSkuOcrResult, BackendSkuOcrRow } from '@/types/workflow.generated'

export type Receipt = Pick<BackendSkuOcrRow, 'sku_id' | 'asset_id' | 'sha256' | 'lines'>

export async function querySkuOcr(productId: string, signal: AbortSignal) {
  const { data } = await apiClient.get<BackendSkuOcrResult>('/api/business-queries/product.sku_ocr', {
    params: { product_id: productId, include_urls: true }, signal,
  })
  if (data.product_id !== productId || data.version !== 'pp-ocrv6-tiny-768-v1') {
    throw new Error('商品或识别版本不一致，请刷新页面')
  }
  return data
}

export async function prepareOriginals(productId: string, skuIds: string[], signal: AbortSignal) {
  const { data } = await apiClient.post<{ available: number }>('/api/products/sku-ocr/originals', {
    product_id: productId, sku_ids: skuIds,
  }, { signal })
  return data.available
}

export async function fetchOriginal(row: BackendSkuOcrRow, signal: AbortSignal) {
  if (!row.image_url.startsWith('/file?')) throw new Error('原图地址无效')
  const { data } = await apiClient.get<Blob>(row.image_url, { responseType: 'blob', signal })
  if (!data.size || data.size > 32 * 1024 * 1024) throw new Error('原图大小超出范围')
  const bytes = await crypto.subtle.digest('SHA-256', await data.arrayBuffer())
  const digest = Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, '0')).join('')
  if (digest !== row.sha256) throw new Error('原图内容已变更')
  return data
}

export async function saveSkuOcr(result: BackendSkuOcrResult, items: Receipt[], signal: AbortSignal) {
  await apiClient.post('/api/products/sku-ocr', {
    product_id: result.product_id, version: result.version, items,
  }, { signal })
}
