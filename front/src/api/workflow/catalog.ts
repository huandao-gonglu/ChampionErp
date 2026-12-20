import { apiClient } from '@/api/client'
import { submitCollection } from './collectionReceipt'
import { normalizeCollectUrl } from '@/utils/collectQueue'
import { listingLanguageValue } from '@/constants/locales'
import type {
  CollectBatchResultRow,
  CollectionVerification,
  DraftIndexItem,
  DraftDetail,
  DraftProductContext,
  CollectForm,
  Marketplace,
  MarketplaceTargetSite,
  Product,
  ProductIndexItem,
  UnknownRecord,
} from '@/types/workflow'
import type {

  DeleteDraftsResult,
  DeleteProductsResult,
  DraftMutationResponse,
  ProductMutationResponse,
} from './normalizers'
import {
  asRecord,
  ensureOk,
  getBoolean,
  getNumber,
  getString,
  normalizeBackendProduct,
  normalizeDeleteDraftsResult,
  normalizeDeleteProductsResult,
  normalizeDraftMutation,
  normalizeDraftsIndex,
  normalizeProductMutation,
  normalizeProductsIndex,
  toBackendDraftDetail,
  toBackendProduct,
} from './normalizers'


import { imageTranslateTimeoutMs, requiredProductId } from './shared'

export async function fetchProductsIndex(view: 'full' | 'list' = 'full'): Promise<ProductIndexItem[]> {
  const response = await apiClient.get(view === 'list' ? '/api/products-index?view=list' : '/api/products-index')
  const data = asRecord(response.data)
  ensureOk(data, '读取采集箱失败')
  return normalizeProductsIndex(data.items)
}

export async function fetchDraftsIndex(scope = 'all'): Promise<DraftIndexItem[]> {
  const params = new URLSearchParams({ scope, view: 'list' })
  const response = await apiClient.get(`/api/drafts-index?${params.toString()}`)
  const data = asRecord(response.data)
  ensureOk(data, '读取草稿箱失败')
  return normalizeDraftsIndex(data.items)
}

export async function saveProduct(product: Product): Promise<ProductMutationResponse> {
  const response = await apiClient.post('/api/save-product', { product: toBackendProduct(product) })
  return normalizeProductMutation(response.data)
}

export async function confirmSkuPackageMeasured(
  productId: string,
  expectedUpdatedAt: string,
  skuIds: string[],
  fields?: string[],
): Promise<ProductMutationResponse> {
  const payload: Record<string, unknown> = {
    product_id: requiredProductId({ productId }),
    expected_updated_at: String(expectedUpdatedAt || '').trim(),
    sku_ids: skuIds,
  }
  if (fields && fields.length) {
    payload.fields = fields
  }
  const response = await apiClient.post('/api/products/sku-package-confirm', payload)
  return normalizeProductMutation(response.data)
}

export async function loadProduct(productId: string, productFilePath = ''): Promise<Pick<ProductMutationResponse, 'product' | 'publishedSkuIds'>> {
  const response = await apiClient.post('/api/load-product', { product_id: productId, product_file_path: productFilePath, editor_only: true })
  const data = asRecord(response.data)
  ensureOk(data, '读取商品失败')
  const publishedSkuIds = Array.isArray(data.publishedSkuIds)
    ? data.publishedSkuIds.map((id) => String(id || '').trim()).filter(Boolean)
    : []
  return { product: normalizeBackendProduct(data.product, data.imagePool), publishedSkuIds }
}

export async function loadDraft(draftId: string): Promise<DraftMutationResponse> {
  const response = await apiClient.post('/api/load-draft', { draft_id: draftId, editor_only: true })
  return normalizeDraftMutation(response.data)
}

export async function duplicateProduct(productId: string): Promise<ProductMutationResponse> {
  const response = await apiClient.post('/api/duplicate-product', { product_id: productId })
  return normalizeProductMutation(response.data)
}

export interface DuplicateProductsResult {
  duplicated: number
  duplicatedProductIds: string[]
  sourceProductIds: string[]
  missingIds: string[]
  failures: { productId: string; error: string }[]
  productsIndex: ProductIndexItem[]
  message: string
}

export async function duplicateProducts(productIds: string[]): Promise<DuplicateProductsResult> {
  const response = await apiClient.post('/api/duplicate-product', { product_ids: productIds, include_indexes: false })
  const data = asRecord(response.data)
  ensureOk(data, '批量复制商品失败')
  const duplicatedProductIds = Array.isArray(data.duplicatedProductIds)
    ? data.duplicatedProductIds.map((id) => String(id || '').trim()).filter(Boolean)
    : []
  const sourceProductIds = Array.isArray(data.sourceProductIds)
    ? data.sourceProductIds.map((id) => String(id || '').trim()).filter(Boolean)
    : []
  const missingIds = Array.isArray(data.missingIds)
    ? data.missingIds.map((id) => String(id || '').trim()).filter(Boolean)
    : []
  const failures = Array.isArray(data.failures)
    ? data.failures
      .map((item) => {
        const record = asRecord(item)
        return {
          productId: getString(record, ['product_id', 'productId']),
          error: getString(record, ['error'], '复制商品失败'),
        }
      })
      .filter((item) => item.productId || item.error)
    : []
  return {
    duplicated: getNumber(data, ['duplicated']) || duplicatedProductIds.length,
    duplicatedProductIds,
    sourceProductIds,
    missingIds,
    failures,
    productsIndex: normalizeProductsIndex(data.productsIndex),
    message: getString(data, ['message']),
  }
}

export async function duplicateDraft(draftId: string): Promise<DraftMutationResponse> {
  const response = await apiClient.post('/api/duplicate-draft', { draft_id: draftId })
  return normalizeDraftMutation(response.data)
}

export interface DuplicateDraftsResult {
  duplicated: number
  duplicatedDraftIds: string[]
  sourceDraftIds: string[]
  missingIds: string[]
  failures: { draftId: string; error: string }[]
  productsIndex: ProductIndexItem[]
  draftsIndex: DraftIndexItem[]
  message: string
}

export async function duplicateDrafts(draftIds: string[]): Promise<DuplicateDraftsResult> {
  const response = await apiClient.post('/api/duplicate-draft', { draft_ids: draftIds, include_indexes: false })
  const data = asRecord(response.data)
  ensureOk(data, '批量复制草稿失败')
  const duplicatedDraftIds = Array.isArray(data.duplicatedDraftIds)
    ? data.duplicatedDraftIds.map((id) => String(id || '').trim()).filter(Boolean)
    : []
  const sourceDraftIds = Array.isArray(data.sourceDraftIds)
    ? data.sourceDraftIds.map((id) => String(id || '').trim()).filter(Boolean)
    : []
  const missingIds = Array.isArray(data.missingIds)
    ? data.missingIds.map((id) => String(id || '').trim()).filter(Boolean)
    : []
  const failures = Array.isArray(data.failures)
    ? data.failures
      .map((item) => {
        const record = asRecord(item)
        return {
          draftId: getString(record, ['draft_id', 'draftId']),
          error: getString(record, ['error'], '复制草稿失败'),
        }
      })
      .filter((item) => item.draftId || item.error)
    : []
  return {
    duplicated: getNumber(data, ['duplicated']) || duplicatedDraftIds.length,
    duplicatedDraftIds,
    sourceDraftIds,
    missingIds,
    failures,
    productsIndex: normalizeProductsIndex(data.productsIndex),
    draftsIndex: normalizeDraftsIndex(data.draftsIndex),
    message: getString(data, ['message']),
  }
}

export async function saveDraft(draft: DraftDetail): Promise<DraftMutationResponse> {
  const response = await apiClient.post('/api/save-draft', { draft: toBackendDraftDetail(draft) })
  return normalizeDraftMutation(response.data)
}

export interface SaveDraftBundleSkuPayload {
  draft_id: string
  expected_product_updated_at: string
  expected_draft_updated_at: string
  sku_id?: string
  name: string
  options?: Record<string, string>
  bundle_components: { sku_id: string; quantity: number }[]
  weight_kg?: number
  weight_override?: boolean
  package_dimensions?: {
    length_cm?: number
    width_cm?: number
    height_cm?: number
    weight_kg?: number
  }
  barcode?: string
  active?: boolean
  selected?: boolean
  stock?: number
}

export interface SaveDraftBundleSkuResponse {
  ok: boolean
  product_id: string
  draft_id: string
  sku_id: string
  sku: string
  product_updated_at: string
  draft_updated_at: string
  cost_cny: string
  weight_kg: string
  total_units: number
  created: boolean
  dimensions_cleared: boolean
  pricing_invalidated: boolean
  active: boolean
  selected: boolean
  sku_items: import('@/types/workflow').ProductSku[]
  draft_sku_row: import('@/types/workflow').DraftSku
  draft_validation_errors?: unknown[]
}

export async function saveDraftBundleSku(payload: SaveDraftBundleSkuPayload): Promise<SaveDraftBundleSkuResponse> {
  const response = await apiClient.post<SaveDraftBundleSkuResponse>('/api/drafts/bundle-sku', payload)
  const data = asRecord(response.data)
  ensureOk(data, '保存组合 SKU 失败')
  return response.data
}

export async function deleteDraft(
  draftIds: string | string[],
  options: import('@/types/workflow').DeleteDraftOptions = {},
): Promise<DeleteDraftsResult> {
  const basePayload = Array.isArray(draftIds) ? { draft_ids: draftIds } : { draft_id: draftIds }
  const payload = options.deleteProduct ? { ...basePayload, delete_product: true } : basePayload
  const response = await apiClient.post('/api/delete-draft', options.confirmation ? { ...payload, list_action: true, confirmation: options.confirmation } : payload)
  return normalizeDeleteDraftsResult(response.data)
}

export async function deleteProducts(productIds: string[], confirmation?: import('./catalogPage').Confirmation): Promise<DeleteProductsResult> {
  const response = await apiClient.post('/api/delete-products', { product_ids: productIds, ...(confirmation ? { list_action: true, confirmation } : {}) })
  return normalizeDeleteProductsResult(response.data)
}

export interface ExportProductsResult {
  downloadUrl: string
  count: number
  missingIds: string[]
  filename: string
  sizeBytes: number
  message: string
}

export interface ImportProductsResult {
  imported: number
  importedIds: string[]
  productsIndex: ProductIndexItem[]
  message: string
}

export interface ExportDraftsResult {
  downloadUrl: string
  count: number
  missingIds: string[]
  filename: string
  sizeBytes: number
  message: string
}

export interface ImportDraftsResult {
  imported: number
  importedDraftIds: string[]
  draftsIndex: DraftIndexItem[]
  message: string
}

function normalizeExportTicket(
  data: UnknownRecord,
  fallbackFilename: string,
  fallbackCount: number,
  fallbackMessage: string,
): { downloadUrl: string; count: number; missingIds: string[]; filename: string; sizeBytes: number; message: string } {
  const downloadUrl = getString(data, ['downloadUrl', 'download_url'])
  if (!downloadUrl) throw new Error('未返回导出文件下载地址，请重试。')
  const count = getNumber(data, ['count']) || fallbackCount
  return {
    downloadUrl,
    count,
    missingIds: Array.isArray(data.missingIds) ? data.missingIds.map((id) => String(id || '')).filter(Boolean) : [],
    filename: getString(data, ['filename']) || fallbackFilename,
    sizeBytes: getNumber(data, ['sizeBytes', 'size_bytes']),
    message: getString(data, ['message']) || fallbackMessage,
  }
}

export async function exportDrafts(draftIds: string[]): Promise<ExportDraftsResult> {
  const response = await apiClient.post('/api/drafts/export', { draft_ids: draftIds })
  const data = asRecord(response.data)
  ensureOk(data, '导出草稿失败')
  return normalizeExportTicket(data, 'drafts.zip', draftIds.length, `已打包 ${draftIds.length} 份草稿，开始下载。`)
}

export async function importDrafts(file: Blob): Promise<ImportDraftsResult> {
  const response = await apiClient.post('/api/drafts/import', file, {
    headers: { 'Content-Type': 'application/zip' },
  })
  const data = asRecord(response.data)
  ensureOk(data, '导入草稿失败')
  return {
    imported: getNumber(data, ['imported']),
    importedDraftIds: Array.isArray(data.importedDraftIds)
      ? data.importedDraftIds.map((id) => String(id || '')).filter(Boolean)
      : [],
    draftsIndex: normalizeDraftsIndex(data.draftsIndex),
    message: getString(data, ['message']),
  }
}

export async function exportProducts(productIds: string[]): Promise<ExportProductsResult> {
  const response = await apiClient.post('/api/products/export', { product_ids: productIds })
  const data = asRecord(response.data)
  ensureOk(data, '导出商品失败')
  return normalizeExportTicket(data, 'library-products.zip', productIds.length, `已打包 ${productIds.length} 个商品，开始下载。`)
}

export async function importProducts(file: Blob): Promise<ImportProductsResult> {
  const response = await apiClient.post('/api/products/import', file, {
    headers: { 'Content-Type': 'application/zip' },
  })
  const data = asRecord(response.data)
  ensureOk(data, '导入商品失败')
  return {
    imported: getNumber(data, ['imported']),
    importedIds: Array.isArray(data.importedIds) ? data.importedIds.map((id) => String(id || '')).filter(Boolean) : [],
    productsIndex: normalizeProductsIndex(data.productsIndex),
    message: getString(data, ['message']),
  }
}

export type CollectionAttempt =
  | (ProductMutationResponse & { verification?: undefined })
  | { verification: CollectionVerification; diagnostics: UnknownRecord }

function normalizeVerification(value: unknown): CollectionVerification | undefined {
  const record = asRecord(value)
  const browserTabId = getString(record, ['browser_tab_id'])
  const sourceUrl = getString(record, ['source_url'])
  return browserTabId && sourceUrl ? { browserTabId, sourceUrl, platform: getString(record, ['platform']) } : undefined
}

function normalizeCollectionAttempt(value: unknown): CollectionAttempt {
  const data = asRecord(value)
  const verification = normalizeVerification(data.verification)
  if (data.status === 'waiting_verification' && verification) {
    return { verification, diagnostics: asRecord(data.diagnostics) }
  }
  return normalizeProductMutation(data)
}

export async function inspectCollectionVerification(verification: CollectionVerification, signal: AbortSignal): Promise<{
  status: 'waiting_verification' | 'loading' | 'ready' | 'unavailable'; message: string
}> {
  const response = await apiClient.post('/api/collect-verification', {
    browser_tab_id: verification.browserTabId, source_url: verification.sourceUrl,
  }, { signal })
  const data = asRecord(response.data)
  ensureOk(data, '检查验证状态失败')
  const status = getString(data, ['status'])
  if (!['waiting_verification', 'loading', 'ready', 'unavailable'].includes(status)) throw new Error('验证状态无效，请重新采集。')
  return { status: status as 'waiting_verification' | 'loading' | 'ready' | 'unavailable', message: getString(data, ['message']) }
}

export async function collectProduct(
  form: CollectForm,
): Promise<CollectionAttempt> {
  const url = form.productUrl.trim()
  if (!url) throw new Error('请先输入商品链接。')
  if (form.mode === 'api') {
    const hostname = new URL(normalizeCollectUrl(url)).hostname
    if (hostname !== '1688.com' && !hostname.endsWith('.1688.com')) throw new Error('请输入 1688 商品详情链接。')
    const response = await apiClient.post('/api/collect-1688', { url, mode: 'api' })
    return normalizeCollectionAttempt(response.data)
  }
  const path = form.platform.toLowerCase() === '1688' ? '/api/collect-1688' : '/api/collect-source'
  const response = await apiClient.post(path, {
    url,
    mode: form.mode,
    platform: form.platform === 'unknown' ? '' : form.platform,
  })
  return normalizeCollectionAttempt(response.data)
}

export async function collectBatch(
  form: CollectForm,
): Promise<{ rows: CollectBatchResultRow[]; productsIndex: ProductIndexItem[] }> {
  const response = await submitCollection('/api/collect-batch', {
    urls: form.productUrls,
    mode: form.mode,
    platform: ['manual', 'unknown'].includes(form.platform) ? '' : form.platform,
  })
  const data = asRecord(response.data)
  ensureOk(data, '批量采集失败')
  const rows = Array.isArray(data.items)
    ? data.items.map((item) => {
      const record = asRecord(item)
      return {
        url: getString(record, ['url']),
        platform: getString(record, ['platform']),
        status: getString(record, ['status']),
        verification: normalizeVerification(record.verification),
        ok: getBoolean(record, ['ok']),
        title: getString(record, ['title']),
        image: getString(record, ['image']),
        error: getString(record, ['error']),
        errorCode: getString(record, ['error_code']),
        nextAction: getString(record, ['next_action']),
        productId: getString(record, ['product_id']),
        product: record.product ? normalizeBackendProduct(record.product) : undefined,
      }
    })
    : []
  return { rows, productsIndex: normalizeProductsIndex(data.productsIndex) }
}

/** 验证完成后只读取原商品页，沿用原采集连接。 */
export async function resumeCollection(verification: CollectionVerification): Promise<CollectionAttempt> {
  const response = await submitCollection('/api/collect-resume', {
    browser_tab_id: verification.browserTabId,
    source_url: verification.sourceUrl,
    platform: verification.platform,
  })
  return normalizeCollectionAttempt(response.data)
}

export interface ClaimProductsResult {
  claimedCount: number
  draftCount: number
  failures: { productId: string; error: string }[]
}

export async function claimProducts(productIds: string[], targets: MarketplaceTargetSite[]): Promise<ClaimProductsResult> {
  const response = await apiClient.post('/api/claim-products', {
    product_ids: productIds,
    include_indexes: false,
    targets: targets.map(({ platform, site, language }) => ({ platform, site, language })),
  })
  const data = asRecord(response.data)
  ensureOk(data, '推到草稿箱失败')
  if (productIds.length && getNumber(data, ['claimed_count']) <= 0) {
    const firstItem = asRecord(Array.isArray(data.items) ? data.items[0] : {})
    throw new Error(getString(firstItem, ['error'], '没有商品被推到草稿箱'))
  }
  return {
    claimedCount: getNumber(data, ['claimed_count']),
    draftCount: getNumber(data, ['draft_count']),
    failures: (Array.isArray(data.items) ? data.items : []).map(asRecord)
      .filter((item) => !item.ok)
      .map((item) => ({ productId: getString(item, ['product_id']), error: getString(item, ['error'], '推到草稿箱失败') })),
  }
}

export async function saveCollectSettings(
  form: CollectForm,
): Promise<void> {
  const response = await apiClient.post('/api/save-settings', {
    appConfig: {
      collect_output_dir: form.outputDir,
    },
  })
  ensureOk(asRecord(response.data), '保存设置失败')
}

export async function uploadImages(product: Pick<DraftProductContext, 'productId' | 'imagePool'>, uploads: Array<{ filename: string; data_url: string }>): Promise<ProductMutationResponse> {
  const response = await apiClient.post('/api/image-pool/upload', {
    product_id: requiredProductId(product, '上传图片'),
    uploads: uploads.map((upload, index) => ({
      ...upload,
      platforms: [],
      selected: true,
      is_main: index === 0 && product.imagePool.length === 0,
    })),
  })
  return normalizeProductMutation(response.data)
}

export async function imagePoolAction(product: Product, action: string, payload: UnknownRecord = {}): Promise<ProductMutationResponse> {
  const response = await apiClient.post('/api/image-pool/action', { action, ...payload, product_id: requiredProductId(product, '更新图片池') })
  return normalizeProductMutation(response.data)
}

export async function generateCopy(
  product: Product,
  platform: Marketplace,
  options: { draftId?: string; language?: string; mode?: 'rewrite' | 'generate' } = {},
  conversationId?: string,
): Promise<ProductMutationResponse> {
  const response = await apiClient.post('/api/generate-copy', {
    product_id: requiredProductId(product, '生成文案'),
    platform,
    ...(options.draftId ? { draft_id: options.draftId } : {}),
    ...(options.language ? { language: options.language } : {}),
    ...(options.mode ? { mode: options.mode } : {}),
  }, { aiConversationId: conversationId })
  return normalizeProductMutation(response.data)
}

export async function generateCopyBatch(
  productIds: string[],
  platform: Marketplace,
  conversationId?: string,
): Promise<UnknownRecord> {
  const response = await apiClient.post(
    '/api/generate-copy-batch',
    { product_ids: productIds, platform },
    { aiConversationId: conversationId },
  )
  const data = asRecord(response.data)
  ensureOk(data, '批量文案失败')
  const failedCount = getNumber(data, ['failed_count', 'failedCount'])
  if (failedCount > 0) {
    const failures = Array.isArray(data.items)
      ? data.items
        .map((item) => {
          const record = asRecord(item)
          if (record.ok === true) return ''
          const productId = getString(record, ['product_id', 'productId'])
          const error = getString(record, ['error', 'warning', 'message'], '生成失败')
          return [productId, error].filter(Boolean).join('：')
        })
        .filter(Boolean)
      : []
    throw new Error(failures.length ? failures.join('；') : `批量文案失败 ${failedCount} 个商品`)
  }
  return data
}

export async function generateImagePrompts(product: Product, platform: Marketplace, targetLanguage = '', conversationId?: string): Promise<string> {
  const listingLanguage = targetLanguage || product.drafts[platform]?.language || listingLanguageValue(platform)
  const response = await apiClient.post('/api/generate-image-prompts', {
    product_id: requiredProductId(product, '生成图片提示词'),
    platform,
    language: listingLanguage,
    target_language: listingLanguage,
    selected_image_ids: product.source.imagePool.filter((image) => image.selected).map((image) => image.id),
    include_description: true,
  }, { aiConversationId: conversationId })
  const data = asRecord(response.data)
  ensureOk(data, '生成图片提示词失败')
  return getString(data, ['prompt'])
}

export interface ImageTranslateOptions {
  draftId?: string
  applyToDraft?: boolean
  draftImageStrategy?: 'pool_only' | 'append' | 'replace_selected' | 'replace_all'
  sourceImageIds?: string[]
}

export type ImageEditOptions = ImageTranslateOptions

export async function imageTranslate(
  product: Product,
  platform: Marketplace,
  language: string,
  options: ImageTranslateOptions = {},
  conversationId?: string,
): Promise<ProductMutationResponse> {
  const listingLanguage = language || product.drafts[platform]?.language || listingLanguageValue(platform)
  const selectedImageIds = options.sourceImageIds ?? product.source.imagePool.filter((image) => image.selected).map((image) => image.id)
  if (!selectedImageIds.length) throw new Error('请先勾选要翻译/重绘的图片')
  const response = await apiClient.post('/api/image-translate', {
    product_id: requiredProductId(product, '翻译图片'),
    platform,
    language: listingLanguage,
    target_language: listingLanguage,
    draft_id: options.draftId,
    apply_to_draft: options.applyToDraft,
    draft_image_strategy: options.draftImageStrategy,
    source_image_ids: selectedImageIds,
  }, {
    timeout: imageTranslateTimeoutMs(selectedImageIds),
    aiConversationId: conversationId,
  })
  return normalizeProductMutation(response.data)
}

export async function imageEdit(
  product: Product,
  platform: Marketplace,
  prompt: string,
  options: ImageEditOptions = {},
  conversationId?: string,
): Promise<ProductMutationResponse> {
  const userPrompt = String(prompt || '').trim()
  if (!userPrompt) throw new Error('请输入图生图提示词')
  const selectedImageIds = options.sourceImageIds ?? product.source.imagePool.filter((image) => image.selected).map((image) => image.id)
  if (!selectedImageIds.length) throw new Error('请先勾选要用于图生图的图片')
  const response = await apiClient.post('/api/image-edit', {
    product_id: requiredProductId(product, '图生图'),
    platform,
    prompt: userPrompt,
    draft_id: options.draftId,
    apply_to_draft: options.applyToDraft,
    draft_image_strategy: options.draftImageStrategy,
    source_image_ids: selectedImageIds,
  }, {
    timeout: imageTranslateTimeoutMs(selectedImageIds),
    aiConversationId: conversationId,
  })
  return normalizeProductMutation(response.data)
}
