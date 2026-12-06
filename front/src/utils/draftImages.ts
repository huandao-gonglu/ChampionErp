import type { DraftDetail, DraftImageRef, ImageAsset, ProductSku } from '@/types/workflow'

export const imageRoles = [
  { value: 'main', label: '主图' }, { value: 'detail', label: '详情' },
  { value: 'size', label: '尺寸' }, { value: 'scene', label: '场景' },
  { value: 'package', label: '包装' }, { value: 'selling_point', label: '卖点' },
  { value: 'material', label: '材质' }, { value: 'other', label: '其他' },
] as const
export function imageSourceLabel(image: ImageAsset) {
  if (image.origin === 'ai_translated') return 'AI 翻译'
  if (['ai_generated', 'chatgpt_import'].includes(image.origin)) return 'AI 处理'
  if (['upload', 'local_upload'].includes(image.origin)) return '上传图片'
  return '采集图片'
}

export function imageUsageLabel(image: ImageAsset) { return imageRoles.find(role => role.value === image.usage)?.label || '其他' }
export function imageUrl(image: ImageAsset) { return image.previewUrl || image.url || image.path }
export function imageThumbUrl(image: ImageAsset) { return image.thumbUrl || image.previewUrl || image.url || image.path }
export function imagePreviewUrl(image: ImageAsset) { return image.previewUrl || image.url || image.path }
export function imageOriginalUrl(image: ImageAsset) { return image.originalUrl || image.previewUrl || image.url || image.path }
export function imageFallbackUrl(image: ImageAsset, tier: 'thumb' | 'preview' = 'preview') {
  if (tier === 'thumb') return image.fallbackThumbUrl || image.fallbackPreviewUrl || image.originalUrl || ''
  return image.fallbackPreviewUrl || image.originalUrl || ''
}

export function handleImageFallback(event: Event, fallbackUrl?: string) {
  const img = event.target as HTMLImageElement | null
  const next = String(fallbackUrl || '').trim()
  if (!img || !next) return
  if (img.dataset.fallbackApplied === next) return
  const currentAttr = img.getAttribute('src') || ''
  if (currentAttr === next || img.src === next) return
  img.dataset.fallbackApplied = next
  img.src = next
}

const OWN_S3_ASSET_PATH_RE = /^(.*\/)?assets\/([0-9a-f]{2})\/([0-9a-f]{64})\.(?:jpg|jpeg|png|webp)$/i

/**
 * 纯展示层改写在线商品快照图片为平台缩略图或自家 S3 preview/ 缩略图。
 * 绝不修改提交给平台 API 的 pictures 原值，配合 @error 自动回退原 URL。
 */
export function onlineDisplayImageUrl(rawUrl?: string, tier: 'thumb' | 'preview' = 'thumb'): string {
  const url = String(rawUrl || '').trim()
  if (!url) return ''
  try {
    const parsed = new URL(url)
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return url
    const host = parsed.hostname.toLowerCase()
    if ((host === 'avatars.mds.yandex.net' || host.endsWith('.mds.yandex.net')) && parsed.pathname.endsWith('/orig')) {
      const sizeSegment = tier === 'thumb' ? '/200x200' : '/600x600'
      parsed.pathname = `${parsed.pathname.slice(0, -'/orig'.length)}${sizeSegment}`
      return parsed.toString()
    }
    const ownMatch = OWN_S3_ASSET_PATH_RE.exec(parsed.pathname)
    if (ownMatch) {
      const prefix = ownMatch[1] || '/'
      const shard = ownMatch[2]
      const digest = ownMatch[3]
      parsed.pathname = `${prefix}preview/${shard}/${digest}_${tier}.webp`
      return parsed.toString()
    }
  } catch {
    return url
  }
  return url
}
export interface SkuImageAssignment {
  skuId: string; name: string; imageAssetId: string; inherited: boolean; selected: boolean
  isBundle?: boolean; bundleKey?: string
}
export interface MissingSkuGroupLike {
  group_key: string
  sku_ids: string[]
  names: string[]
  options_summary: string
  has_visual_facts: boolean
  auto_description: string
  candidate_reference_ids: string[]
  is_bundle?: boolean
}
export interface SkuImageBatchChange { assetId: string; skuIds: string[]; mode: 'assign' | 'inherit' | 'public' }
export function filterUnresolvedMissingSkuGroups<T extends MissingSkuGroupLike>(
  groups: readonly T[] | undefined,
  draft: DraftDetail,
  assignments: readonly SkuImageAssignment[],
  imagePoolById: ReadonlyMap<string, ImageAsset>,
  productSkus?: readonly ProductSku[],
): T[] {
  if (!groups?.length) return []
  const resolvedOrExcluded = new Set<string>()
  for (const sku of assignments) {
    if (!sku.selected) {
      resolvedOrExcluded.add(sku.skuId)
    } else if (sku.imageAssetId && imagePoolById.has(sku.imageAssetId)) {
      resolvedOrExcluded.add(sku.skuId)
    }
  }
  for (const row of draft.skuItems) {
    if (!row.selected) resolvedOrExcluded.add(row.sku_id)
  }
  if (productSkus) {
    for (const sku of productSkus) {
      if (!sku.active) resolvedOrExcluded.add(sku.id)
    }
  }
  if (!resolvedOrExcluded.size) return [...groups]
  const filtered: T[] = []
  for (const group of groups) {
    const keepIndices: number[] = []
    for (let i = 0; i < group.sku_ids.length; i += 1) {
      if (!resolvedOrExcluded.has(group.sku_ids[i]!)) keepIndices.push(i)
    }
    if (!keepIndices.length) continue
    if (keepIndices.length === group.sku_ids.length) {
      filtered.push(group)
      continue
    }
    const nextSkuIds = keepIndices.map(i => group.sku_ids[i]!)
    const nextNames = group.names.length === group.sku_ids.length
      ? keepIndices.map(i => group.names[i]!)
      : group.names
    filtered.push({ ...group, sku_ids: nextSkuIds, names: nextNames })
  }
  return filtered
}
export function skuImageAssignments(skus: ProductSku[], draft?: DraftDetail): SkuImageAssignment[] {
  return skus.filter(sku => sku.active).map(sku => {
    const row = draft?.skuItems.find(item => item.sku_id === sku.id)
    const components = sku.bundle_components || []
    const isBundle = components.length > 0
    const bundleKey = isBundle
      ? [...components].sort((a, b) => a.sku_id.localeCompare(b.sku_id)).map(c => `${c.sku_id}*${c.quantity}`).join('+')
      : ''
    return { skuId: sku.id, name: sku.name, imageAssetId: String(row?.overrides.image_asset_id ?? sku.image_asset_id ?? ''),
      inherited: Boolean(draft && row?.overrides.image_asset_id == null), selected: draft ? Boolean(row?.selected) : true,
      ...(isBundle ? { isBundle: true, bundleKey } : {}) }
  })
}
export function draftImageSignature(draft: DraftDetail) {
  return JSON.stringify([draft.images, draft.skuItems.map(row => [row.sku_id, row.overrides.image_asset_id ?? null])])
}
export function skuPublishImages(draft: DraftDetail, assignment: SkuImageAssignment, images: ImageAsset[]): DraftImageRef[] {
  const refs = [...draft.images].sort((a, b) => a.order - b.order)
  // 与发布投影一致：SKU 图片在最前，公共图集去重，原公共主图成为详情图。
  if (assignment.imageAssetId && images.some(image => image.id === assignment.imageAssetId)) {
    return [{ assetId: assignment.imageAssetId, role: 'main', order: 0 }, ...refs.filter(ref => ref.assetId !== assignment.imageAssetId)
      .map((ref, index) => ({ ...ref, role: ref.role === 'main' ? 'detail' as const : ref.role, order: index + 1 }))]
  }
  if (assignment.imageAssetId) return [] // 关联丢失时发布会报错，不能伪装成已回退到公共图集。
  return refs.map((ref, order) => ({ ...ref, order }))
}
