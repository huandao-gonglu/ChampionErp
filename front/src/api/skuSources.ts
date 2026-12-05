import { apiClient } from '@/api/client'
import type {
  OrderDetail,
  OrderPlatform,
  ResolvedAlibabaProduct,
  SalesSkuBinding,
  SkuSourceSummary,
  SkuSourceTarget,
} from '@/types/orders'

export interface SkuSourceMutationResponse {
  ok: boolean
  master_sku?: string
  linked_master_sku?: string
  binding?: SalesSkuBinding
  removed?: boolean
  bindings: SalesSkuBinding[]
  order_detail?: OrderDetail
}

export async function resolveAlibabaSource(url: string): Promise<ResolvedAlibabaProduct> {
  return (
    await apiClient.post<ResolvedAlibabaProduct>(
      '/api/sku-sources/resolve-1688',
      { url },
      { timeout: 30000 },
    )
  ).data
}

export async function querySkuSources(items: SkuSourceTarget[]): Promise<SkuSourceSummary[]> {
  if (!items.length) return []
  const { data } = await apiClient.post<{ ok: boolean; items: SkuSourceSummary[] }>(
    '/api/sku-sources/query',
    { items },
    { timeout: 15000 },
  )
  return data.items || []
}

export async function bindSkuSource(body: {
  platform: OrderPlatform
  account_id?: string
  seller_sku: string
  remote_id?: string
  variant_id?: string
  resolve_id: string
  source_sku_id: string
  set_default?: boolean
  shared_across_platforms?: boolean
  master_sku?: string
  order_id?: string
  line_key?: string
  revision?: number
}): Promise<SkuSourceMutationResponse> {
  return (await apiClient.post<SkuSourceMutationResponse>('/api/sku-sources/bind', body, { timeout: 15000 })).data
}

export async function bindSkuBundleSource(body: {
  platform: OrderPlatform
  account_id?: string
  seller_sku: string
  remote_id?: string
  variant_id?: string
  resolve_id: string
  items: { source_sku_id: string; quantity: number }[]
  set_default?: boolean
  shared_across_platforms?: boolean
  master_sku?: string
  order_id?: string
  line_key?: string
  revision?: number
}): Promise<SkuSourceMutationResponse> {
  return (await apiClient.post<SkuSourceMutationResponse>('/api/sku-sources/bind-bundle', body, { timeout: 15000 })).data
}

export async function setDefaultSkuSource(body: {
  platform: OrderPlatform
  account_id?: string
  seller_sku: string
  remote_id?: string
  variant_id?: string
  binding_id: string
  scope?: 'store' | 'master'
  shared_across_platforms?: boolean
  master_sku?: string
  order_id?: string
  line_key?: string
  revision?: number
}): Promise<SkuSourceMutationResponse> {
  return (await apiClient.post<SkuSourceMutationResponse>('/api/sku-sources/set-default', body, { timeout: 15000 })).data
}

export async function removeSkuSource(body: {
  platform: OrderPlatform
  account_id?: string
  seller_sku: string
  binding_id: string
  scope?: 'store' | 'master'
  master_sku?: string
}): Promise<SkuSourceMutationResponse> {
  return (await apiClient.post<SkuSourceMutationResponse>('/api/sku-sources/remove', body, { timeout: 15000 })).data
}

export async function linkMasterSku(body: {
  platform: OrderPlatform
  account_id?: string
  seller_sku: string
  master_sku: string
}): Promise<SkuSourceMutationResponse> {
  return (await apiClient.post<SkuSourceMutationResponse>('/api/sku-sources/link-master', body, { timeout: 15000 })).data
}
