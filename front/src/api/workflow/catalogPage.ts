import { apiClient } from '@/api/client'
import { ensureOk, normalizeProductsIndex, normalizeDraftsIndex } from './normalizers'

export type ListKind = 'products' | 'drafts'
export type ListQuery = Record<string, string | number>
export type Confirmation = { query: ListQuery; version: string }
export interface Preview { ids: string[]; version: string; blocked: number; unavailable: number; detached: number; can_delete_product: boolean }

export async function readCatalogPage(kind: ListKind, query: ListQuery, ids: string[], signal: AbortSignal) {
  const normalize = kind === 'drafts' ? normalizeDraftsIndex : normalizeProductsIndex
  const response = ids.length
    ? await apiClient.post('/api/catalog/selection', { kind, query, ids }, { signal })
    : await apiClient.get('/api/' + kind + '-index', { params: query, signal })
  ensureOk(response.data, '读取列表失败')
  const selection = ids.length ? response.data : undefined
  const data = ids.length ? selection.listing : response.data
  if (!Array.isArray(data?.items) || !Number.isInteger(data.page) || !Number.isInteger(data.total)) {
    throw new Error('列表数据不完整，请刷新重试。')
  }
  if (ids.length) {
    const requested = new Set(ids)
    const { matched_ids, hidden_ids, unavailable_ids, items } = selection
    if (![matched_ids, hidden_ids, unavailable_ids, items].every(Array.isArray) ||
        items.length !== matched_ids.length ||
        items.some((row: Record<string, string>, index: number) =>
          row[kind === 'drafts' ? 'draft_id' : 'product_id'] !== matched_ids[index]) ||
        ![...matched_ids, ...hidden_ids, ...unavailable_ids].every(id => requested.delete(id)) || requested.size) {
      throw new Error('勾选范围异常，请刷新列表。')
    }
  }
  return { ...data, items: normalize(data.items), selected: normalize(selection?.items || []),
    ids: selection?.matched_ids || [], hidden: selection?.hidden_ids.length || 0, invalid: selection?.unavailable_ids.length || 0 }
}

export async function previewDelete(kind: ListKind, query: ListQuery, ids: string[], deleteProduct: boolean) {
  const { data } = await apiClient.post('/api/catalog/delete-preview', { kind, query, ids, delete_product: deleteProduct })
  ensureOk(data, '核对删除范围失败')
  if (!data.ids?.length || !data.version || data.ids.some((id: string) => !ids.includes(id))) throw new Error('没有可删除的记录，请刷新后重试。')
  return data as Preview
}
