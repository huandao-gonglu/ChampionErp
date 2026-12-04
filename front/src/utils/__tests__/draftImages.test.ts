import { describe, expect, it } from 'vitest'
import { createEmptyDraftDetail, createEmptyProduct } from '@/constants/initialState'
import {
  handleImageFallback,
  imageFallbackUrl,
  imageOriginalUrl,
  imagePreviewUrl,
  imageThumbUrl,
  onlineDisplayImageUrl,
  skuImageAssignments,
  skuPublishImages,
} from '../draftImages'
import type { ImageAsset } from '@/types/workflow'
const images = ['red', 'common', 'detail'].map(id => ({ id }) as ImageAsset)
const assignment = { skuId: 'sku-red', name: '红色', imageAssetId: 'red', inherited: true, selected: true }
describe('SKU 发布图片组装', () => {
  it('SKU 主图在前并去重，公共图集和原对象保持不变', () => {
    const draft = createEmptyDraftDetail()
    draft.images = [{ assetId: 'common', role: 'main', order: 0 }, { assetId: 'red', role: 'detail', order: 1 }, { assetId: 'detail', role: 'size', order: 2 }]
    const before = JSON.stringify(draft)
    expect(skuPublishImages(draft, assignment, images)).toEqual([
      { assetId: 'red', role: 'main', order: 0 }, { assetId: 'common', role: 'detail', order: 1 }, { assetId: 'detail', role: 'size', order: 2 },
    ])
    expect(JSON.stringify(draft)).toBe(before)
  })
  it('无专属主图时沿用公共顺序；关联丢失时不能回退伪装成功', () => {
    const draft = createEmptyDraftDetail()
    draft.images = [{ assetId: 'detail', role: 'detail', order: 1 }, { assetId: 'common', role: 'main', order: 0 }]
    expect(skuPublishImages(draft, { ...assignment, imageAssetId: '' }, images).map(ref => ref.assetId)).toEqual(['common', 'detail'])
    expect(skuPublishImages(draft, { ...assignment, imageAssetId: 'missing' }, images)).toEqual([])
  })
  it('空覆盖明确使用公共图集，删除覆盖后才恢复继承', () => {
    const product = createEmptyProduct()
    product.skuItems = [{ id: 'red', name: '红色', image_asset_id: 'red', active: true } as typeof product.skuItems[number]]
    const draft = createEmptyDraftDetail()
    draft.skuItems = [{ sku_id: 'red', selected: true, overrides: { image_asset_id: '' }, sku: 'red', stock: '20', attributes_by_target: {}, pricing: {}, publications: {} }]
    expect(skuImageAssignments(product.skuItems, draft)[0]).toMatchObject({ imageAssetId: '', inherited: false, selected: true })
    delete draft.skuItems[0].overrides.image_asset_id
    expect(skuImageAssignments(product.skuItems, draft)[0]).toMatchObject({ imageAssetId: 'red', inherited: true })
  })
})

describe('多档位图片 URL 与降级改写', () => {
  it('按 thumb / preview / original 档位取值并提供本地兜底', () => {
    const asset = {
      id: 'a1',
      url: 'https://cdn.example.test/preview/aa/hash_preview.webp',
      path: 'data/images/p1/a.jpg',
      thumbUrl: 'https://cdn.example.test/preview/aa/hash_thumb.webp',
      previewUrl: 'https://cdn.example.test/preview/aa/hash_preview.webp',
      originalUrl: '/file?path=a.jpg&v=1234567890ab',
      fallbackThumbUrl: '/file?path=a.jpg&variant=thumb&v=1234567890ab',
      fallbackPreviewUrl: '/file?path=a.jpg&variant=preview&v=1234567890ab',
    } as ImageAsset
    expect(imageThumbUrl(asset)).toBe(asset.thumbUrl)
    expect(imagePreviewUrl(asset)).toBe(asset.previewUrl)
    expect(imageOriginalUrl(asset)).toBe(asset.originalUrl)
    expect(imageFallbackUrl(asset, 'thumb')).toBe(asset.fallbackThumbUrl)
    expect(imageFallbackUrl(asset, 'preview')).toBe(asset.fallbackPreviewUrl)
  })

  it('handleImageFallback 仅降级一次并防止死循环', () => {
    const img = document.createElement('img')
    img.src = 'https://cdn.example.test/preview/aa/hash_thumb.webp'
    const fallback = '/file?path=a.jpg&variant=thumb&v=1234567890ab'
    handleImageFallback({ target: img } as unknown as Event, fallback)
    expect(img.getAttribute('src')).toBe(fallback)
    // 第二次失败不应重复触发修改
    handleImageFallback({ target: img } as unknown as Event, fallback)
    expect(img.dataset.fallbackApplied).toBe(fallback)
  })

  it('onlineDisplayImageUrl 纯展示层改写 Yandex 与自家 S3 原图且不影响其他地址', () => {
    const yandex = 'https://avatars.mds.yandex.net/get-mpic/12345/img_id678/orig'
    expect(onlineDisplayImageUrl(yandex, 'thumb')).toBe('https://avatars.mds.yandex.net/get-mpic/12345/img_id678/200x200')
    expect(onlineDisplayImageUrl(yandex, 'preview')).toBe('https://avatars.mds.yandex.net/get-mpic/12345/img_id678/600x600')

    const sha = 'a'.repeat(64)
    const ownS3 = `https://img.example.test/shop/assets/aa/${sha}.jpg`
    expect(onlineDisplayImageUrl(ownS3, 'thumb')).toBe(`https://img.example.test/shop/preview/aa/${sha}_thumb.webp`)
    expect(onlineDisplayImageUrl(ownS3, 'preview')).toBe(`https://img.example.test/shop/preview/aa/${sha}_preview.webp`)

    const other = 'https://http2.mlstatic.com/D_NQ_NP_123456-MLA.jpg'
    expect(onlineDisplayImageUrl(other, 'thumb')).toBe(other)
  })
})
