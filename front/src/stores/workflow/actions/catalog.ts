import { ref } from 'vue'
import { draftContextTitle, draftListTitle } from '@/utils/draftDisplayTitle'
import {
  claimProducts as claimProductsApi,
  deleteDraft as deleteDraftApi,
  deleteProducts as deleteProductsApi,
  duplicateDraft as duplicateDraftApi,
  duplicateDrafts as duplicateDraftsApi,
  exportDrafts as exportDraftsApi,
  exportProducts as exportProductsApi,
  fetchDraftsIndex,
  fetchProductsIndex,
  generateCopy as generateCopyApi,
  generateCopyBatch,
  generateImagePrompts,
  imagePoolAction,
  imageEdit as imageEditApi,
  imageTranslate as imageTranslateApi,
  importDrafts as importDraftsApi,
  importProducts as importProductsApi,
  loadDraft as loadDraftApi,
  loadProduct as loadProductApi,
  saveDraft as saveDraftApi,
  saveProduct as saveProductApi,
  uploadImages,
} from '@/api/workflow/catalog'
import type { ImageEditOptions, ImageTranslateOptions } from '@/api/workflow/catalog'
import type { DraftMutationResponse } from '@/api/workflow/normalizers'
import { assignUpc as assignUpcApi } from '@/api/workflow/settings'
import { listingLanguageValue } from '@/constants/locales'
import { withAiConversation } from '@/services/withAiConversation'
import {
  isMercadoLibreCbtTarget,
  MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED_MESSAGE,
  mercadoLibreHasFullyManagedBinding,
  mercadoLibreTargetPricingError,
} from '@/utils/mercadolibreGlobalSelling'
import type {

  DraftDetail,
  DraftIndexItem,
  MarketplaceTargetSite,
  Product,
  ProductIndexItem,
} from '@/types/workflow'
import {

  readFileAsDataUrl,
  type WorkflowRuntime,
} from '../orchestration/runtime'

type WorkflowCatalogActionsPort = Pick<
  WorkflowRuntime,
  | 'product'
  | 'productsIndex'
  | 'libraryRows'
  | 'draftsIndex'
  | 'selectedProductIds'
  | 'currentDraft'
  | 'currentDraftProductContext'
  | 'imagePrompt'
  | 'fillFormFromState'
  | 'pricingResult'
  | 'draftForSave'
  | 'categoryResults'
  | 'categoryRecommendations'
  | 'categoryAutoMatchProductName'
  | 'categoryPrecheck'
  | 'precheck'
  | 'precheckResults'
  | 'payloadPreview'
  | 'copyGenerating'
  | 'activeMarketplace'
  | 'appConfig'
  | 'storeConfig'
  | 'loading'
  | 'addLog'
  | 'setError'
  | 'currentStage'
  | 'mergeTargetDetails'
  | 'persistActiveTargetListingFields'
  | 'invalidateCategoryAttributeLoad'
  | 'configuredTargetsForLanguage'
  | 'configuredSelectedTargets'
  | 'targetPlatforms'
  | 'syncActivePublishTarget'
  | 'selectedPublishTarget'
  | 'draftDetailFromProduct'
  | 'applyMutationIndexes'
  | 'restorePrecheckFromProduct'
  | 'restoreCategoryFromProduct'
  | 'syncCollectDiagnosticsFromProduct'
  | 'syncPricingInputFromProduct'
>

type DraftTargetSelectionSource = DraftIndexItem | DraftDetail

export interface RefreshDraftsOptions {
  silent?: boolean
  force?: boolean
  minIntervalMs?: number
}

export type RefreshProductsOptions = RefreshDraftsOptions

function productsRowsSignature(rows: ProductIndexItem[]): string {
  return JSON.stringify(
    rows.map((row) => [
      row.productId,
      row.updatedAt,
      row.title,
      row.collectStatus,
      row.mainImage,
      row.mainImageFallback ?? '',
      row.libraryStage ?? '',
      row.draftCount ?? 0,
      row.publishedCount ?? 0,
      row.publishingCount ?? 0,
      row.failedCount ?? 0,
      row.platforms,
      row.publishedPlatforms ?? [],
    ]),
  )
}

function draftsRowsSignature(rows: DraftIndexItem[]): string {
  return JSON.stringify(
    rows.map((row) => [
      row.draftId,
      row.updatedAt,
      row.status,
      row.publishState ?? '',
      row.publishStatus,
      row.title,
      row.productTitle,
      row.language,
      row.mainImage,
      row.progress?.statusCode ?? '',
      row.progress?.completedSteps ?? 0,
      row.progress?.forbidden ?? false,
      row.targetSites.map((target) => [target.platform, target.site, target.language]),
    ]),
  )
}

export function createWorkflowCatalogActions(runtime: WorkflowCatalogActionsPort) {
  const {
    product, productsIndex, libraryRows, draftsIndex, selectedProductIds, currentDraft,
    currentDraftProductContext, imagePrompt, fillFormFromState, pricingResult, draftForSave,
    categoryResults, categoryRecommendations, categoryAutoMatchProductName, categoryPrecheck, precheck, precheckResults,
    payloadPreview, copyGenerating, activeMarketplace, appConfig, storeConfig, loading,
    addLog, setError, currentStage, mergeTargetDetails, persistActiveTargetListingFields,
    invalidateCategoryAttributeLoad, configuredTargetsForLanguage, configuredSelectedTargets, targetPlatforms, syncActivePublishTarget, selectedPublishTarget,
    draftDetailFromProduct, applyMutationIndexes, restorePrecheckFromProduct, restoreCategoryFromProduct, syncCollectDiagnosticsFromProduct,
    syncPricingInputFromProduct,
  } = runtime

  const productsRefreshing = ref(false)
  const libraryLoaded = ref(false)
  let productsRefreshSequence = 0
  let libraryLastFetchedAt = 0
  let libraryLastSignature = ''
  let libraryLastArrayRef: ProductIndexItem[] | null = null
  let libraryInflight: { sequence: number; promise: Promise<void> } | null = null

  async function refreshProductsIndex(
    view: 'full' | 'list' = 'full',
    options: RefreshProductsOptions = {},
  ) {
    if (view === 'list') {
      const silent = Boolean(options.silent)
      const force = Boolean(options.force)
      const minIntervalMs = Number(options.minIntervalMs || 0)
      const hasMutatedExternally = libraryLastArrayRef !== null && libraryRows.value !== libraryLastArrayRef
      const recentlyFetched = (
        !force
        && !hasMutatedExternally
        && libraryLoaded.value
        && minIntervalMs > 0
        && Date.now() - libraryLastFetchedAt < minIntervalMs
      )
      if (recentlyFetched) return
      if (silent && libraryInflight) {
        return libraryInflight.promise
      }

      const sequence = ++productsRefreshSequence
      const previous = libraryRows.value
      const showRefreshing = !silent || !libraryLoaded.value
      if (showRefreshing) {
        productsRefreshing.value = true
        setError('')
      }
      const run = (async () => {
        try {
          const rows = await fetchProductsIndex('list')
          if (sequence !== productsRefreshSequence || previous !== libraryRows.value) return
          const nextSignature = productsRowsSignature(rows)
          const unchanged = libraryLoaded.value && nextSignature === libraryLastSignature
          libraryLoaded.value = true
          libraryLastFetchedAt = Date.now()
          if (!unchanged) {
            libraryRows.value = rows
            libraryLastSignature = nextSignature
            libraryLastArrayRef = libraryRows.value
            addLog(`采集箱已刷新：${libraryRows.value.length} 条。`)
          } else {
            libraryLastArrayRef = libraryRows.value
          }
        } catch (exc) {
          if (!silent && sequence === productsRefreshSequence) {
            setError(exc instanceof Error ? exc.message : '刷新采集箱失败')
          }
        } finally {
          if (sequence === productsRefreshSequence && showRefreshing) {
            productsRefreshing.value = false
          }
          if (libraryInflight?.sequence === sequence) {
            libraryInflight = null
          }
        }
      })()
      libraryInflight = { sequence, promise: run }
      return run
    }

    const sequence = ++productsRefreshSequence
    const previous = productsIndex.value
    productsRefreshing.value = true
    setError('')
    try {
      const rows = await fetchProductsIndex(view)
      if (sequence !== productsRefreshSequence || previous !== productsIndex.value) return
      productsIndex.value = rows
      addLog(`采集箱已刷新：${rows.length} 条。`)
    } catch (exc) {
      if (sequence === productsRefreshSequence) setError(exc instanceof Error ? exc.message : '刷新采集箱失败')
    } finally {
      if (sequence === productsRefreshSequence) productsRefreshing.value = false
    }
  }

  const draftsRefreshing = ref(false)
  const draftsLoaded = ref(false)
  let draftsRefreshSequence = 0
  let draftsLastFetchedAt = 0
  let draftsLastScope = ''
  let draftsLastSignature = ''
  let draftsLastArrayRef: DraftIndexItem[] | null = null
  let draftsInflight: { scope: string; sequence: number; promise: Promise<void> } | null = null

  async function refreshDraftsIndex(scope = 'all', options: RefreshDraftsOptions = {}) {
    const silent = Boolean(options.silent)
    const force = Boolean(options.force)
    const minIntervalMs = Number(options.minIntervalMs || 0)
    const hasMutatedExternally = draftsLastArrayRef !== null && draftsIndex.value !== draftsLastArrayRef
    const recentlyFetched = (
      !force
      && !hasMutatedExternally
      && draftsLoaded.value
      && draftsLastScope === scope
      && minIntervalMs > 0
      && Date.now() - draftsLastFetchedAt < minIntervalMs
    )
    if (recentlyFetched) return
    if (silent && draftsInflight && draftsInflight.scope === scope) {
      return draftsInflight.promise
    }

    const sequence = ++draftsRefreshSequence
    const previous = draftsIndex.value
    const showRefreshing = !silent || !draftsLoaded.value
    if (showRefreshing) {
      draftsRefreshing.value = true
      setError('')
    }
    const run = (async () => {
      try {
        const rows = await fetchDraftsIndex(scope)
        if (sequence !== draftsRefreshSequence || previous !== draftsIndex.value) return
        const nextSignature = draftsRowsSignature(rows)
        const unchanged = draftsLoaded.value && draftsLastScope === scope && nextSignature === draftsLastSignature
        draftsLoaded.value = true
        draftsLastFetchedAt = Date.now()
        draftsLastScope = scope
        if (!unchanged) {
          draftsIndex.value = rows
          draftsLastSignature = nextSignature
          draftsLastArrayRef = draftsIndex.value
          addLog(`草稿箱已刷新：${draftsIndex.value.length} 条。`)
        } else {
          draftsLastArrayRef = draftsIndex.value
        }
      } catch (exc) {
        if (!silent && sequence === draftsRefreshSequence) {
          setError(exc instanceof Error ? exc.message : '刷新草稿箱失败')
        }
      } finally {
        if (sequence === draftsRefreshSequence && showRefreshing) {
          draftsRefreshing.value = false
        }
        if (draftsInflight?.sequence === sequence) {
          draftsInflight = null
        }
      }
    })()
    draftsInflight = { scope, sequence, promise: run }
    return run
  }

  let productLoadSequence = 0
  async function loadProduct(item: Pick<ProductIndexItem, 'productId' | 'productFilePath'>) {
    const sequence = ++productLoadSequence
    loading.value = true
    setError('')
    try {
      const result = await loadProductApi(item.productId, item.productFilePath)
      if (sequence !== productLoadSequence) return false
      const expectedId = item.productId || item.productFilePath?.match(/^sqlite:\/\/products\/([^/]+)$/)?.[1]
      if (!expectedId || result.product.productId !== expectedId) {
        throw new Error('返回的商品与所选商品不一致，请刷新采集箱后重试。')
      }
      product.value = result.product
      restoreCategoryFromProduct()
      restorePrecheckFromProduct()
      fillFormFromState(appConfig.value)
      syncCollectDiagnosticsFromProduct('已加载采集箱中的商品。')
      syncPricingInputFromProduct()
      addLog(`已加载商品：${product.value.source.title || product.value.name || item.productId}`)
      return true
    } catch (exc) {
      if (sequence === productLoadSequence) {
        setError(exc instanceof Error ? `加载商品失败：${exc.message}` : '加载商品失败')
      }
      return false
    } finally {
      if (sequence === productLoadSequence) loading.value = false
    }
  }

  function acceptLoadedDraft(result: DraftMutationResponse, preserveTarget = true) {
    const previousTarget = preserveTarget ? selectedPublishTarget.value : undefined
    invalidateCategoryAttributeLoad()
    currentDraft.value = result.draft
    currentDraftProductContext.value = result.productContext
    activeMarketplace.value = result.draft.platform
    categoryRecommendations.value = {}
    categoryAutoMatchProductName.value = ''
    syncActivePublishTarget(previousTarget, true)
    categoryResults.value = []
    precheck.value = null
    precheckResults.value = {}
    payloadPreview.value = null
    syncPricingInputFromProduct()
  }

  async function loadDraft(item: DraftIndexItem) {
    invalidateCategoryAttributeLoad()
    loading.value = true
    setError('')
    try {
      const result = await loadDraftApi(item.draftId)
      if (result.draft.draftId !== item.draftId) throw new Error('返回的草稿与所选草稿不一致，请刷新后重试。')
      acceptLoadedDraft(result, false)
      addLog(`已加载草稿：${draftListTitle(item)}`)
      return true
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '加载草稿失败')
      return false
    } finally {
      loading.value = false
    }
  }

  async function loadDraftForPricing(itemOrDraftId: DraftIndexItem | string) {
    const draftId = typeof itemOrDraftId === 'string' ? itemOrDraftId : itemOrDraftId.draftId
    if (!String(draftId || '').trim()) {
      setError('草稿缺少 ID，无法进入核价。')
      return false
    }
    invalidateCategoryAttributeLoad()
    loading.value = true
    setError('')
    try {
      const result = await loadDraftApi(String(draftId))
      currentDraft.value = result.draft
      currentDraftProductContext.value = result.productContext
      activeMarketplace.value = result.draft.platform
      syncActivePublishTarget(undefined, true)
      pricingResult.value = null
      syncPricingInputFromProduct()
      currentStage.value = 5
      addLog(`已进入草稿核价：${draftContextTitle(result.productContext, result.draft.draftId)}`)
      return true
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '加载核价草稿失败')
      return false
    } finally {
      loading.value = false
    }
  }

  async function duplicateDraft(item: DraftIndexItem) {
    const draftId = String(item.draftId || '').trim()
    if (!draftId) {
      setError('草稿缺少 ID，无法复制。')
      return
    }
    loading.value = true
    setError('')
    try {
      const result = await duplicateDraftApi(draftId)
      applyMutationIndexes(result)
      const sourceTitle = draftListTitle(item)
      addLog(result.message || `已复制草稿：${sourceTitle}`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '复制草稿失败')
    } finally {
      loading.value = false
    }
  }

  async function duplicateDrafts(items: DraftIndexItem[]) {
    const ids = Array.from(new Set(items.map((item) => String(item.draftId || '').trim()).filter(Boolean)))
    if (!ids.length) {
      setError('请先勾选要复制的草稿。')
      return ''
    }
    loading.value = true
    setError('')
    try {
      const result = await duplicateDraftsApi(ids)
      applyMutationIndexes(result)
      const message = result.message || `已批量复制 ${result.duplicated} 份草稿。`
      addLog(message)
      if (result.failures.length) {
        const detail = result.failures
          .map((item) => [item.draftId, item.error].filter(Boolean).join('：'))
          .join('；')
        setError(`${message}${detail ? `（${detail}）` : ''}`)
        return ''
      }
      return message
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '批量复制草稿失败')
      return ''
    } finally {
      loading.value = false
    }
  }

  async function updateDraftTargets(item: DraftTargetSelectionSource, targets: MarketplaceTargetSite[]) {
    const draftId = String(item.draftId || '').trim()
    if (!draftId) {
      setError('草稿缺少 ID，无法保存站点。')
      return
    }
    const expectedLanguage = String(targets[0]?.language || item.language || '').trim()
    if (!expectedLanguage) {
      setError('请先选择草稿语言。')
      return
    }
    const configuredTargets = configuredTargetsForLanguage(expectedLanguage)
    if (!configuredTargets.length) {
      setError('当前语言没有配置可发布站点。')
      return
    }
    const validTargets = configuredSelectedTargets(expectedLanguage, targets)
    if (!validTargets.length) {
      setError('请选择来自市场配置且与草稿语言匹配的站点。')
      return
    }
    for (const target of validTargets.filter(isMercadoLibreCbtTarget)) {
      if (mercadoLibreHasFullyManagedBinding(storeConfig.value)) {
        setError(MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED_MESSAGE)
        return
      }
      const requested = targets.find((candidate) => (
        candidate.platform.toLowerCase() === target.platform.toLowerCase()
        && candidate.site.toUpperCase() === target.site.toUpperCase()
      ))
      if ((requested?.sitesToSell || []).length !== (target.sitesToSell || []).length) {
        setError('所选 Mercado 销售操作缺少有效 pricing_model，或已不在当前店铺授权中。')
        return
      }
      const pricingError = mercadoLibreTargetPricingError(target, storeConfig.value, false)
      if (pricingError) {
        setError(pricingError)
        return
      }
    }
    const primaryTarget = validTargets[0]
    const platforms = targetPlatforms(validTargets)
    const previousDraftsIndex = draftsIndex.value
    draftsIndex.value = draftsIndex.value.map((draft) => (
      draft.draftId === draftId
        ? { ...draft, platform: primaryTarget.platform, site: primaryTarget.site, language: primaryTarget.language, platforms, targetSites: validTargets }
        : draft
    ))
    loading.value = true
    setError('')
    try {
      const editingCurrentDraft = 'skuItems' in item && currentDraft.value.draftId === draftId
      if (editingCurrentDraft) {
        persistActiveTargetListingFields(categoryPrecheck.value ? { categoryPrecheck: categoryPrecheck.value.raw || categoryPrecheck.value } : {})
      }
      const loaded = editingCurrentDraft
        ? { draft: draftForSave(), productContext: currentDraftProductContext.value }
        : await loadDraftApi(draftId)
      const draftToSave: DraftDetail = {
        ...loaded.draft,
        platform: primaryTarget.platform,
        platforms,
        targetSites: configuredSelectedTargets(expectedLanguage, mergeTargetDetails(validTargets, loaded.draft.targetSites || [])),
        site: primaryTarget.site,
        language: primaryTarget.language,
      }
      const result = await saveDraftApi(draftToSave)
      if (currentDraft.value.draftId === draftId) {
        currentDraft.value = result.draft
        currentDraftProductContext.value = result.productContext
        activeMarketplace.value = result.draft.platform
        syncActivePublishTarget(primaryTarget, true)
        syncPricingInputFromProduct()
      }
      applyMutationIndexes(result)
      addLog(`草稿目标市场已更新：${validTargets.map((target) => `${target.platform} · ${target.site}`).join('、')}。`)
    } catch (exc) {
      draftsIndex.value = previousDraftsIndex
      setError(exc instanceof Error ? exc.message : '更新草稿站点失败')
    } finally {
      loading.value = false
    }
  }

  async function updateDraftLanguage(item: DraftTargetSelectionSource, language: string) {
    const selectedLanguage = String(language || '').trim()
    if (!selectedLanguage) {
      setError('请选择草稿语言。')
      return
    }
    const matchingTargets = configuredTargetsForLanguage(selectedLanguage)
    if (!matchingTargets.length) {
      setError('当前语言没有配置可发布站点。')
      return
    }
    const existingTargets = configuredSelectedTargets(selectedLanguage, item.targetSites || [])
    await updateDraftTargets(item, existingTargets.length ? existingTargets : matchingTargets.slice(0, 1))
  }

  async function deleteDraftsByIds(
    draftIds: string[],
    items: DraftIndexItem[] = [],
    options: { deleteProduct?: boolean } = {},
  ) {
    const ids = Array.from(new Set(draftIds.map((id) => String(id || '').trim()).filter(Boolean)))
    if (!ids.length) {
      setError('请先选择要删除的草稿。')
      return
    }
    loading.value = true
    setError('')
    try {
      const targetArg = ids.length === 1 ? ids[0] : ids
      const result = options.deleteProduct
        ? await deleteDraftApi(targetArg, { deleteProduct: true })
        : await deleteDraftApi(targetArg)
      applyMutationIndexes(result)
      const deletedProductIds = result.deletedProductIds || []
      if (deletedProductIds.length) {
        if (Array.isArray(result.raw?.productsIndex)) {
          productsIndex.value = result.productsIndex
        } else {
          productsIndex.value = productsIndex.value.filter((item) => !deletedProductIds.includes(item.productId))
        }
        selectedProductIds.value = selectedProductIds.value.filter((id) => !deletedProductIds.includes(id))
      }
      const deletedIds = result.deletedDraftIds?.length
        ? result.deletedDraftIds
        : result.deletedIds?.length
          ? result.deletedIds
          : result.deletedDraftId
            ? [result.deletedDraftId]
            : []
      const affectedProductIds = result.affectedProductIds?.length
        ? result.affectedProductIds
        : Array.from(new Set(items.filter((item) => deletedIds.includes(item.draftId)).map((item) => item.productId).filter(Boolean)))
      const currentProductId = product.value.productId
      if (currentProductId && deletedProductIds.includes(currentProductId)) {
        product.value = result.product
        syncCollectDiagnosticsFromProduct('当前商品已删除。')
        syncPricingInputFromProduct()
      } else if (result.product.productId && result.product.productId === product.value.productId) {
        product.value = result.product
        restoreCategoryFromProduct()
        restorePrecheckFromProduct()
        syncPricingInputFromProduct()
      } else if (currentProductId && affectedProductIds.includes(currentProductId)) {
        try {
          const refreshed = await loadProductApi(currentProductId)
          product.value = refreshed.product
          restoreCategoryFromProduct()
          restorePrecheckFromProduct()
          syncPricingInputFromProduct()
        } catch (refreshExc) {
          addLog(`当前商品刷新失败：${refreshExc instanceof Error ? refreshExc.message : '未知错误'}`)
        }
      }
      const deletedCount = result.deleted ?? deletedIds.length
      const fallbackTitle = items[0] ? draftListTitle(items[0]) : ids[0]
      addLog(result.message || (deletedCount === 1 ? `已删除草稿：${fallbackTitle}` : `已删除 ${deletedCount} 个草稿。`))
      if (result.missingIds?.length) addLog(`未找到草稿：${result.missingIds.join('、')}`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '删除草稿失败')
    } finally {
      loading.value = false
    }
  }

  async function deleteDraft(item: DraftIndexItem, options?: { deleteProduct?: boolean }) {
    await deleteDraftsByIds([item.draftId], [item], options)
  }

  async function deleteDrafts(items: DraftIndexItem[], options?: { deleteProduct?: boolean }) {
    await deleteDraftsByIds(items.map((item) => item.draftId), items, options)
  }

  async function deleteProductsByIds(productIds: string[]) {
    const ids = Array.from(new Set(productIds.map((id) => String(id || '').trim()).filter(Boolean)))
    if (!ids.length) {
      setError('请先选择要删除的商品。')
      return
    }
    loading.value = true
    setError('')
    try {
      const result = await deleteProductsApi(ids)
      productsIndex.value = result.productsIndex
      selectedProductIds.value = selectedProductIds.value.filter((id) => !result.deletedIds.includes(id))
      if (result.product && result.deletedIds.includes(product.value.productId)) {
        product.value = result.product
        syncCollectDiagnosticsFromProduct('当前商品已删除。')
        syncPricingInputFromProduct()
      }
      addLog(result.message || `已删除 ${result.deleted} 个商品。`)
      if (result.missingIds.length) addLog(`未找到商品：${result.missingIds.join('、')}`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '删除商品失败')
    } finally {
      loading.value = false
    }
  }

  async function deleteProduct(item: ProductIndexItem) {
    await deleteProductsByIds([item.productId])
  }

  async function deleteSelectedProducts() {
    await deleteProductsByIds(selectedProductIds.value)
  }

  function formatArchiveSize(sizeBytes: number) {
    if (!Number.isFinite(sizeBytes) || sizeBytes <= 0) return ''
    if (sizeBytes >= 1024 * 1024) return `${(sizeBytes / (1024 * 1024)).toFixed(1)} MB`
    if (sizeBytes >= 1024) return `${Math.max(1, Math.round(sizeBytes / 1024))} KB`
    return `${sizeBytes} B`
  }

  function triggerNativeDownload(downloadUrl: string, filename: string) {
    const link = document.createElement('a')
    link.href = downloadUrl
    link.download = filename
    link.rel = 'noopener'
    document.body.appendChild(link)
    link.click()
    link.remove()
  }

  async function exportSelectedProducts(productIds: string[]) {
    const ids = Array.from(new Set(productIds.map((id) => String(id || '').trim()).filter(Boolean)))
    if (!ids.length) {
      setError('请先勾选要导出的商品。')
      return ''
    }
    loading.value = true
    setError('')
    try {
      const result = await exportProductsApi(ids)
      triggerNativeDownload(result.downloadUrl, result.filename)
      const sizeLabel = formatArchiveSize(result.sizeBytes)
      const detail = sizeLabel ? `${result.filename}，${sizeLabel}` : result.filename
      const message = result.message || `已打包 ${result.count} 个商品，开始下载。`
      addLog(`${message}（${detail}）`)
      return `${message}（${detail}）`
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '导出商品失败')
      return ''
    } finally {
      loading.value = false
    }
  }

  async function importProductsFromZip(file: File) {
    loading.value = true
    setError('')
    try {
      const result = await importProductsApi(file)
      libraryRows.value = result.productsIndex
      productsIndex.value = result.productsIndex
      const message = result.message || `已导入 ${result.imported} 个商品到采集箱。`
      addLog(message)
      return message
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '导入商品失败')
      return ''
    } finally {
      loading.value = false
    }
  }

  async function exportSelectedDrafts(draftIds: string[]) {
    const ids = Array.from(new Set(draftIds.map((id) => String(id || '').trim()).filter(Boolean)))
    if (!ids.length) {
      setError('请先勾选要导出的草稿。')
      return ''
    }
    loading.value = true
    setError('')
    try {
      const result = await exportDraftsApi(ids)
      triggerNativeDownload(result.downloadUrl, result.filename)
      const sizeLabel = formatArchiveSize(result.sizeBytes)
      const detail = sizeLabel ? `${result.filename}，${sizeLabel}` : result.filename
      const message = result.message || `已打包 ${result.count} 份草稿，开始下载。`
      addLog(`${message}（${detail}）`)
      return `${message}（${detail}）`
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '导出草稿失败')
      return ''
    } finally {
      loading.value = false
    }
  }

  async function importDraftsFromZip(file: File) {
    loading.value = true
    setError('')
    try {
      const result = await importDraftsApi(file)
      draftsIndex.value = result.draftsIndex
      const message = result.message || `已成功导入 ${result.imported} 份草稿，请核对核价与 SKU 编码并重新预检。`
      addLog(message)
      return message
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '导入草稿失败')
      return ''
    } finally {
      loading.value = false
    }
  }

  function toggleProductSelection(productId: string, checked?: boolean) {
    const exists = selectedProductIds.value.includes(productId)
    const shouldAdd = checked ?? !exists
    if (shouldAdd && !exists) selectedProductIds.value.push(productId)
    if (!shouldAdd) selectedProductIds.value = selectedProductIds.value.filter((id) => id !== productId)
  }

  function selectAllProducts(checked: boolean, productIds?: string[]) {
    const targetIds = (productIds?.length ? productIds : libraryRows.value.map((item) => item.productId)).filter(Boolean)
    if (!checked) {
      selectedProductIds.value = selectedProductIds.value.filter((id) => !targetIds.includes(id))
      return
    }
    selectedProductIds.value = Array.from(new Set([...selectedProductIds.value, ...targetIds]))
  }

  async function claimProductsToDrafts(productIds: string[], targets: MarketplaceTargetSite[]) {
    if (loading.value) return false
    const ids = [...new Set(productIds.map((id) => id.trim()).filter(Boolean))]
    if (!ids.length) {
      setError('请先选择商品。')
      return false
    }
    if (!targets.length) {
      setError('请至少选择一个目标市场。')
      return false
    }
    loading.value = true
    setError('')
    try {
      const result = await claimProductsApi(ids, targets)
      applyMutationIndexes(result)
      addLog(`已将 ${result.claimedCount} 个商品推到草稿箱，生成 ${result.draftCount} 份草稿。`)
      if (result.failures.length) {
        const failedIds = new Set(result.failures.map((item) => item.productId))
        selectedProductIds.value = selectedProductIds.value.filter((id) => !ids.includes(id) || failedIds.has(id))
        setError(`已生成 ${result.draftCount} 份草稿；${result.failures.length} 个商品失败：${result.failures.map((item) => `${item.productId}：${item.error}`).join('；')}`)
        return false
      }
      return true
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '推到草稿箱失败')
      return false
    } finally {
      loading.value = false
    }
  }

  async function generateCopyForSelectedProducts() {
    const ids = selectedProductIds.value.length ? selectedProductIds.value : product.value.productId ? [product.value.productId] : []
    if (!ids.length) {
      setError('请先选择要批量生成文案的商品。')
      return
    }
    loading.value = true
    setError('')
    try {
      const platform = activeMarketplace.value
      const result = await withAiConversation(
        'AI 批量生成文案',
        id => generateCopyBatch(ids, platform, id),
      )
      productsIndex.value = await fetchProductsIndex()
      addLog(`批量 AI 文案完成：${ids.length} 个商品，平台 ${platform}。${String(result.message || '')}`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '批量生成文案失败')
    } finally {
      loading.value = false
    }
  }

  async function enqueueSelectedProducts() {
    setError('发布入队已改为草稿目标级操作，请从草稿箱进入对应草稿并完成预检后入队。')
  }

  async function uploadReferenceImages(files: File[]) {
    if (!files.length) return
    loading.value = true
    setError('')
    try {
      const uploads = await Promise.all(
        files.map(async (file) => ({
          filename: file.name,
          data_url: await readFileAsDataUrl(file),
        })),
      )
      const result = await uploadImages({ productId: product.value.productId, imagePool: product.value.source.imagePool }, uploads)
      product.value = result.product
      if (result.productsIndex.length) productsIndex.value = result.productsIndex
      syncCollectDiagnosticsFromProduct('参考图片已上传。')
      addLog(`已上传 ${files.length} 张参考图片。`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '上传参考图片失败')
    } finally {
      loading.value = false
    }
  }

  async function clearSourceImages() {
    loading.value = true
    setError('')
    try {
      const nextProduct: Product = { ...product.value, source: { ...product.value.source, imagePool: [] } }
      const result = await saveProductApi(nextProduct)
      product.value = result.product
      if (result.productsIndex.length) productsIndex.value = result.productsIndex
      syncCollectDiagnosticsFromProduct('已清除参考图片。')
      addLog('已清除参考图片并保存商品。')
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '清除参考图片失败')
    } finally {
      loading.value = false
    }
  }

  async function setMainImage(imageId: string) {
    loading.value = true
    setError('')
    try {
      const result = await imagePoolAction(product.value, 'set_main', { image_id: imageId })
      product.value = result.product
      if (result.productsIndex.length) productsIndex.value = result.productsIndex
      addLog(`已设置主图：${imageId}`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '设置主图失败')
    } finally {
      loading.value = false
    }
  }

  async function deleteImages(imageIds: string[]) {
    if (!imageIds.length) return
    loading.value = true
    setError('')
    try {
      const result = await imagePoolAction(product.value, 'delete', { image_ids: imageIds })
      product.value = result.product
      if (result.productsIndex.length) productsIndex.value = result.productsIndex
      addLog(`已删除 ${imageIds.length} 张图片。`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '删除图片失败')
    } finally {
      loading.value = false
    }
  }

  async function editImagesWithPrompt(prompt: string, options: ImageEditOptions = {}) {
    const userPrompt = String(prompt || '').trim()
    if (!userPrompt) {
      setError('请输入图生图提示词')
      return
    }
    loading.value = true
    setError('')
    try {
      const result = await withAiConversation(
        'AI 图生图',
        id => imageEditApi(product.value, activeMarketplace.value, userPrompt, options, id),
      )
      product.value = result.product
      if (result.draft) currentDraft.value = result.draft
      if (result.productContext) currentDraftProductContext.value = result.productContext
      applyMutationIndexes(result)
      currentStage.value = 3
      const generatedCount = Number(result.raw?.generated_count || 0)
      addLog(`图生图完成${generatedCount ? `：新增 ${generatedCount} 张图片` : ''}。${result.message ? `提示：${result.message}` : ''}`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '图生图失败')
    } finally {
      loading.value = false
    }
  }

  async function saveCurrentProduct() {
    loading.value = true
    setError('')
    try {
      const result = await saveProductApi(product.value)
      product.value = result.product
      applyMutationIndexes(result)
      syncPricingInputFromProduct()
      addLog('商品资料已保存。')
      return true
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '保存商品失败')
      return false
    } finally {
      loading.value = false
    }
  }

  async function saveCurrentDraft() {
    loading.value = true
    setError('')
    try {
      persistActiveTargetListingFields(categoryPrecheck.value ? { categoryPrecheck: categoryPrecheck.value.raw || categoryPrecheck.value } : {})
      const result = await saveDraftApi(draftForSave())
      currentDraft.value = result.draft
      currentDraftProductContext.value = result.productContext
      activeMarketplace.value = result.draft.platform
      syncActivePublishTarget()
      precheck.value = null
      precheckResults.value = {}
      payloadPreview.value = null
      applyMutationIndexes(result)
      addLog(result.message || `草稿已保存：${draftContextTitle(result.productContext, result.draft.draftId)}`)
      return true
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '保存草稿失败')
      return false
    } finally {
      loading.value = false
    }
  }

  async function assignUpc() {
    loading.value = true
    setError('')
    try {
      const saved = await saveProductApi(product.value)
      product.value = saved.product
      applyMutationIndexes(saved)
      const result = await assignUpcApi(product.value.productId)
      product.value = result.product
      applyMutationIndexes(result)
      const assignments = Array.isArray(result.raw?.assignments) ? result.raw.assignments : []
      addLog(`已为 ${assignments.length} 个 SKU 分配 UPC，已有条码保持不变。`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '分配 UPC 失败')
    } finally {
      loading.value = false
    }
  }

  async function generateCopy(useCurrentDraft = false) {
    loading.value = true
    copyGenerating.value = true
    setError('')
    try {
      const draftProductId = useCurrentDraft ? currentDraft.value.productId || currentDraftProductContext.value.productId : ''
      const productForCopy = draftProductId && draftProductId !== product.value.productId
        ? { ...product.value, productId: draftProductId }
        : product.value
      const platform = activeMarketplace.value
      const action = useCurrentDraft ? {
        draftId: currentDraft.value.draftId,
        language: currentDraft.value.language,
        mode: 'rewrite' as const,
      } : {}
      const result = await withAiConversation(
        useCurrentDraft ? '生成/改写本地化文案' : 'AI 生成文案',
        id => generateCopyApi(productForCopy, platform, action, id),
      )
      product.value = result.product
      if (result.draft) {
        currentDraft.value = result.draft
        currentDraftProductContext.value = result.productContext || currentDraftProductContext.value
        activeMarketplace.value = result.draft.platform
        product.value.drafts[result.draft.platform] = result.draft
        syncActivePublishTarget(undefined, true)
      } else if (useCurrentDraft && result.product.productId) {
        const generatedDraft = draftDetailFromProduct(activeMarketplace.value, result.product)
        currentDraft.value = {
          ...currentDraft.value,
          ...generatedDraft,
          draftId: generatedDraft.draftId || currentDraft.value.draftId,
          productId: generatedDraft.productId || draftProductId || currentDraft.value.productId,
        }
      }
      applyMutationIndexes(result)
      currentStage.value = 2
      const copyWarnings = result.draft?.copyWarnings || []
      const warningText = result.warning || (copyWarnings.length ? `含 ${copyWarnings.length} 条数据核对提醒，请在文案区查看` : '')
      addLog(`${activeMarketplace.value} 文案已生成。${warningText ? `提示：${warningText}` : ''}`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '生成文案失败')
    } finally {
      copyGenerating.value = false
      loading.value = false
    }
  }

  async function generateImagePromptPack(targetLanguage?: string) {
    loading.value = true
    setError('')
    try {
      const language = String(targetLanguage || product.value.drafts[activeMarketplace.value]?.language || listingLanguageValue(activeMarketplace.value)).trim()
      imagePrompt.value = await withAiConversation(
        '生成图片提示词',
        id => generateImagePrompts(product.value, activeMarketplace.value, language, id),
      )
      addLog(`生图提示词已生成。${language ? `目标语言：${language}` : ''}`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '生成图片提示词失败')
    } finally {
      loading.value = false
    }
  }

  async function translateImages(targetLanguage?: string, options: ImageTranslateOptions = {}) {
    loading.value = true
    setError('')
    try {
      const language = String(targetLanguage || product.value.drafts[activeMarketplace.value]?.language || listingLanguageValue(activeMarketplace.value)).trim()
      const result = await withAiConversation(
        'AI 翻译/重绘图片',
        id => imageTranslateApi(product.value, activeMarketplace.value, language, options, id),
      )
      product.value = result.product
      if (result.draft) currentDraft.value = result.draft
      if (result.productContext) currentDraftProductContext.value = result.productContext
      if (result.productsIndex.length) productsIndex.value = result.productsIndex
      if (result.draftsIndex) draftsIndex.value = result.draftsIndex
      currentStage.value = 3
      addLog(`图片翻译/重绘完成：${language}。${result.message ? `提示：${result.message}` : ''}`)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '图片翻译/重绘失败')
    } finally {
      loading.value = false
    }
  }


  return {
    acceptLoadedDraft,
    productsRefreshing, libraryLoaded, draftsRefreshing, draftsLoaded, refreshProductsIndex, refreshDraftsIndex, loadProduct, loadDraft, loadDraftForPricing, duplicateDraft, duplicateDrafts, updateDraftTargets,
    updateDraftLanguage, deleteDraft, deleteDrafts, deleteProduct, deleteSelectedProducts, exportSelectedProducts, importProductsFromZip, exportSelectedDrafts, importDraftsFromZip, toggleProductSelection,
    selectAllProducts, claimProductsToDrafts, generateCopyForSelectedProducts, enqueueSelectedProducts,
    uploadReferenceImages, clearSourceImages, setMainImage, deleteImages, editImagesWithPrompt,
    saveCurrentProduct, saveCurrentDraft, assignUpc, generateCopy, generateImagePromptPack, translateImages,
  }
}
