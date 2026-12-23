import type { BackendSourceVideoAsset, BackendVideoAsset, DraftDetail, DraftProductContext, DraftSku } from '@/types/workflow'

export const maxVideos = 6

export function sourceVideoPositionLabel(position?: string) {
  if (position === 'main') return '主图视频'
  if (position === 'detail') return '详情视频'
  return '源视频'
}

export function pendingSourceVideos(
  sourceVideos?: BackendSourceVideoAsset[],
  videoPool?: BackendVideoAsset[],
): BackendSourceVideoAsset[] {
  const imported = new Set(
    (videoPool ?? [])
      .map(item => String(item.source_url || '').trim())
      .filter(Boolean),
  )
  const seen = new Set<string>()
  const result: BackendSourceVideoAsset[] = []
  for (const item of sourceVideos ?? []) {
    const url = String(item?.url || '').trim()
    if (!url || imported.has(url) || seen.has(url)) continue
    seen.add(url)
    result.push(item)
  }
  return result
}

export function videoDuration(seconds: number) {
  const total = Math.ceil(seconds)
  return [Math.floor(total / 60), total % 60].map(n => String(n).padStart(2, '0')).join(':')
}

export function orderedVideos(pool: BackendVideoAsset[], ids: string[]) {
  const byId = new Map(pool.map(item => [item.id, item]))
  return [
    ...ids.map(id => byId.get(id)).filter((item): item is BackendVideoAsset => !!item),
    ...pool.filter(item => !ids.includes(item.id)),
  ]
}

export function videoModeLabel(ids: string[] | undefined, shared: string[]) {
  if (ids === undefined) return `跟随共用 · ${shared.length}`
  return ids.length ? `专属视频 · ${ids.length}` : '不带视频'
}

export interface VideoSku {
  row: DraftSku
  name: string
  ids: string[]
  mode: string
}

// 与发布端一致，空数组表示明确不带视频，只有缺省才跟随共用。
export function draftVideoState(draft: DraftDetail, context: DraftProductContext) {
  const shared = draft.videoAssetIds ?? []
  const pool = context.videoPool ?? []
  const products = new Map(context.skuItems.map(item => [item.id, item]))
  const byImage = new Map<string, VideoSku[]>()
  const byVideo = new Map<string, VideoSku[]>()
  const skus: VideoSku[] = []
  let following = 0
  let individual = 0
  let withVideo = 0
  for (const row of draft.skuItems) {
    const product = products.get(row.sku_id)
    const own = row.overrides.video_asset_ids
    const name = [product?.name, row.sku].filter(Boolean).join(' · ') || row.sku_id
    const sku = { row, name, ids: own ?? shared, mode: videoModeLabel(own, shared) }
    skus.push(sku)
    if (!row.selected) continue
    const image = String(row.overrides.image_asset_id ?? product?.image_asset_id ?? '')
    if (image) {
      if (!byImage.has(image)) byImage.set(image, [])
      byImage.get(image)!.push(sku)
    }
    if (sku.ids.length) withVideo++
    if (own === undefined) following++
    else if (own.length) individual++
    for (const id of own ?? []) {
      if (!byVideo.has(id)) byVideo.set(id, [])
      byVideo.get(id)!.push(sku)
    }
  }
  const selected = skus.filter(sku => sku.row.selected)
  // 只被 SKU 单独选用的素材归到 SKU 区，避免同一视频在共用区显示为未勾选。
  const common = orderedVideos(pool, shared).filter(item => shared.includes(item.id) || !byVideo.has(item.id))
  const exclusive = pool.filter(item => byVideo.has(item.id))
  return { shared, pool, skus, selected, byImage, byVideo, common, exclusive, following, individual, withVideo }
}

export type DraftVideoState = ReturnType<typeof draftVideoState>
