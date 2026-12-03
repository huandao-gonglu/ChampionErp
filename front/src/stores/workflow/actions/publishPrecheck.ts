import { enqueuePublish as enqueuePublishApi, publishPrecheck } from '@/api/workflow/publishing'
import { fetchDraftsIndex } from '@/api/workflow/catalog'
import type { PublishPayloadSummary, UnknownRecord } from '@/types/workflow'
import {
  isMercadoLibreCbtTarget, MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED_MESSAGE,
  mercadoLibreHasFullyManagedBinding, mercadoLibreListingModel, mercadoLibreListingModelError,
} from '@/utils/mercadolibreGlobalSelling'
import type { WorkflowRuntime } from '../orchestration/runtime'

export type WorkflowPublishPrecheckActionsPort = Pick<WorkflowRuntime,
  | 'currentDraft' | 'currentDraftProductContext' | 'selectedPublishTarget'
  | 'precheck' | 'precheckResults' | 'payloadPreview' | 'publishJob'
  | 'draftsIndex' | 'storeConfig' | 'loading' | 'setError' | 'addLog'
  | 'persistCurrentDraftForPublish' | 'syncActivePublishTarget' | 'applyMutationIndexes'
  | 'pricingTargetKey' | 'currentStage'
> & { isCurrent?: () => boolean }

function normalizePayloadPreviewSummary(value: UnknownRecord): PublishPayloadSummary | null {
  if (!Object.keys(value).length) return null
  const text = (...keys: string[]) => {
    for (const key of keys) {
      const item = value[key]
      if (item !== undefined && item !== null && String(item).trim()) return String(item)
    }
    return ''
  }
  const imageCount = Number(value.image_count ?? value.imageCount ?? 0)
  return {
    productId: text('product_id', 'productId'),
    draftId: text('draft_id', 'draftId'),
    platform: text('platform'),
    site: text('site'),
    storeIdentity: text('store_identity', 'storeIdentity'),
    storeLabel: text('store_label', 'storeLabel'),
    skuItems: Array.isArray(value.sku_items) ? value.sku_items as UnknownRecord[] : [],
    groupingMode: text('grouping_mode'),
    title: text('title'),
    categoryId: text('category_id', 'categoryId'),
    listingCurrency: text('listing_currency', 'listingCurrency'),
    price: text('price'),
    stock: text('stock'),
    imageCount: Number.isFinite(imageCount) ? imageCount : 0,
  }
}

export function createWorkflowPublishPrecheckActions(runtime: WorkflowPublishPrecheckActionsPort) {
  const {
    currentDraft, currentDraftProductContext, selectedPublishTarget, precheck, precheckResults,
    payloadPreview, publishJob, draftsIndex, storeConfig,
    loading, setError, addLog, persistCurrentDraftForPublish, syncActivePublishTarget,
    applyMutationIndexes, pricingTargetKey, currentStage, } = runtime
  const isCurrent = () => runtime.isCurrent?.() ?? true

  function mercadoLibreCbtPublishBlocked(): boolean {
    if (!isMercadoLibreCbtTarget(selectedPublishTarget.value)) return false
    const listingModel = mercadoLibreListingModel(storeConfig.value)
    if (!listingModel) {
      setError(mercadoLibreListingModelError(storeConfig.value))
      return true
    }
    if (mercadoLibreHasFullyManagedBinding(storeConfig.value)) {
      setError(MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED_MESSAGE)
      return true
    }
    return false
  }

  async function runPrecheck(options: { saveDraft?: boolean } = {}) {
    if (!currentDraft.value.draftId) {
      setError('请先从草稿箱选择要预检的草稿。')
      return
    }
    if (mercadoLibreCbtPublishBlocked()) return
    loading.value = true
    setError('')
    precheck.value = null
    // 新一轮预检会重新保存和归一化草稿，之前的确认指纹不再代表本轮数据。
    payloadPreview.value = null
    try {
      if (options.saveDraft !== false) await persistCurrentDraftForPublish()
      if (!isCurrent()) return
      const target = selectedPublishTarget.value
      const result = await publishPrecheck(currentDraft.value, target)
      if (!isCurrent()) return
      currentDraft.value = result.draft
      if (result.productContext) currentDraftProductContext.value = result.productContext
      syncActivePublishTarget(target)
      precheck.value = result.precheck
      precheckResults.value = result.platformResults
      applyMutationIndexes(result)
      if (result.precheck.ok && result.preview?.validationDigest) {
        payloadPreview.value = {
          platform: result.preview.platform,
          site: result.preview.site,
          targetKey: pricingTargetKey(result.preview.platform, result.preview.site),
          status: result.preview.status,
          path: result.preview.path,
          payload: result.preview.payload,
          warning: result.preview.warning,
          validationDigest: result.preview.validationDigest,
          summary: normalizePayloadPreviewSummary(result.preview.summary),
          warnings: result.preview.warnings,
        }
        currentStage.value = 7
      }
      addLog(result.precheck.ok ? '预检通过，可核对发布摘要后确认发布。' : `预检未通过：${result.precheck.errors.join('、')}`)
      return result.precheck
    } catch (exc) {
      if (isCurrent()) setError(exc instanceof Error ? exc.message : '上架预检失败')
    } finally {
      loading.value = false
    }
  }

  async function enqueuePublish() {
    if (!currentDraft.value.draftId) {
      setError('请先从草稿箱选择要发布的草稿。')
      return
    }
    if (mercadoLibreCbtPublishBlocked()) return
    const preview = payloadPreview.value
    const target = selectedPublishTarget.value
    if (!preview?.validationDigest || preview.targetKey !== pricingTargetKey(target.platform, target.site)) {
      setError('请先执行当前目标站点的发布预检并确认摘要后，再加入任务队列。')
      return
    }
    loading.value = true
    setError('')
    try {
      // 预检已经保存了草稿并生成确认指纹。确认之后不能再执行写入，
      // 否则保存归一化可能改变发布事实，却仍提交旧 validationDigest。
      const job = await enqueuePublishApi(currentDraft.value, target, preview.validationDigest)
      if (!isCurrent()) return
      publishJob.value = job
      draftsIndex.value = draftsIndex.value.map((draft) => (
        draft.draftId === currentDraft.value.draftId ? { ...draft, status: 'published' } : draft
      ))
      currentStage.value = 8
      addLog(`发布任务已入队：${job.jobId}`)
      // 队列已接受提交；列表刷新失败不能把成功入队误报为可重试的失败。
      try {
        const updatedIndex = await fetchDraftsIndex()
        if (isCurrent()) draftsIndex.value = updatedIndex
      } catch {
        addLog('发布任务已入队，列表暂未刷新，请在任务队列查看。')
      }
      return job
    } catch (exc) {
      // 入队失败后强制重新预检，避免重复提交已经被后端判定失效的确认指纹。
      payloadPreview.value = null
      if (isCurrent()) setError(exc instanceof Error ? exc.message : '发布入队失败')
    } finally {
      loading.value = false
    }
  }

  return { runPrecheck, enqueuePublish }
}
