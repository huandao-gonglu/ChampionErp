import { hasLocalOperations, modelOperationReason, modelRequiresDesktop } from '@/utils/desktop'
import { handoffModelOperation, launchDesktop, type DesktopImageSetAction } from '@/utils/desktopHandoff'
import { withAiConversation } from '@/services/withAiConversation'
import { computed, onScopeDispose, ref, watch, type Ref } from 'vue'
import {
  confirmKeepDraftImages,
  fetchDraftImageState,
  generateDraftImageSet,
  planDraftImageSet,
  processDraftImages,
  resetDraftImages,
  type DraftImagePoll,
  type DraftSkuImageInspection,
  type ImageSetPlan,
  type PlanDraftImageSetOptions,
} from '@/api/draftImages'
import { saveDraft, uploadImages } from '@/api/workflow/catalog'
import type { DraftMutationResponse, ProductMutationResponse } from '@/api/workflow/normalizers'
import type { ImageBatchSnapshot } from '@/api/imageBatches'
import type { DraftDetail, DraftImageRef, DraftProductContext } from '@/types/workflow'
import { businessStorageKey } from '@/utils/accountTransport'

export interface ImageSnapshot { images: DraftImageRef[]; skus: Array<[string, string | null]> }
interface ImageOperation { label: string; before: ImageSnapshot; after: ImageSnapshot }
const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value))
export function snapshotDraftImages(draft: DraftDetail): ImageSnapshot {
  return clone({ images: draft.images, skus: draft.skuItems.map(row => [row.sku_id, row.overrides.image_asset_id ?? null] as [string, string | null]) })
}
export function restoreDraftImages(draft: DraftDetail, snapshot: ImageSnapshot) {
  draft.images = clone(snapshot.images)
  for (const [id, asset] of snapshot.skus) {
    const row = draft.skuItems.find(row => row.sku_id === id)
    if (!row) continue
    if (asset === null) delete row.overrides.image_asset_id
    else row.overrides.image_asset_id = asset
  }
}
function signature(snapshot: ImageSnapshot) { return JSON.stringify(snapshot) }
function readFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(new Error(`无法读取图片：${file.name}`))
    reader.readAsDataURL(file)
  })
}
export function useDraftImageWorkbench(options: {
  draft: Ref<DraftDetail>; productContext: Ref<DraftProductContext>; active: Ref<boolean>
  save: () => Promise<boolean>
  prepareSave?: (draft: DraftDetail) => DraftDetail
  hasUnsavedChanges?: () => boolean
  onExternalDraftUpdate?: () => void
  accept: (result: DraftMutationResponse | ProductMutationResponse) => void
}) {
  const { draft, active } = options
  const batch = ref<ImageBatchSnapshot | null>(null)
  const skuInspection = ref<DraftSkuImageInspection | null>(null)
  const checking = ref(true)
  const saving = ref(false)
  const pending = ref('')
  const awaitingDesktop = ref<{ requestId: string; deadline: number } | null>(null)
  const notice = ref('')
  const past = ref<ImageOperation[]>([])
  const future = ref<ImageOperation[]>([])
  let epoch = 0
  let timer: ReturnType<typeof setTimeout> | undefined
  let processingBefore: ImageSnapshot | null = null
  let processingLabel = ''
  let acceptedSignature = ''
  let observedBatch = ''
  let skuInspectionSignature = ''
  const busy = computed(() => checking.value || saving.value || Boolean(pending.value) || Boolean(batch.value && !batch.value.terminal))
  const undoLabel = computed(() => past.value.at(-1)?.label || '')
  const redoLabel = computed(() => future.value.at(-1)?.label || '')
  const storagePrefix = businessStorageKey('draft-image-request')
  const key = (id: string) => `${storagePrefix}:${id}`
  function skuBindingState() {
    const poolIds = new Set(options.productContext.value.imagePool.map(image => image.id))
    const sourceById = new Map(options.productContext.value.skuItems.map(sku => [sku.id, sku]))
    return draft.value.skuItems.map(row => {
      const sku = sourceById.get(row.sku_id)
      const assetId = String(row.overrides.image_asset_id ?? sku?.image_asset_id ?? '').trim()
      const bundleSig = (sku?.bundle_components || [])
        .map(comp => {
          const childAssetId = String(sourceById.get(comp.sku_id)?.image_asset_id ?? '').trim()
          return `${comp.sku_id}*${comp.quantity}:${childAssetId && poolIds.has(childAssetId) ? childAssetId : ''}`
        })
        .join('+')
      return [
        row.sku_id,
        Boolean(row.selected),
        Boolean(sku?.active ?? true),
        assetId && poolIds.has(assetId) ? assetId : '',
        bundleSig,
      ] as const
    })
  }
  function skuInspectionBindingSignature() {
    return JSON.stringify([
      draft.value.draftId,
      draft.value.updatedAt,
      options.productContext.value.updatedAt || '',
      skuBindingState(),
    ])
  }
  function hasUnboundSelectedSku() {
    return skuBindingState().some(([, selected, activeSku, boundAssetId]) => selected && activeSku && !boundAssetId)
  }
  function setSkuInspection(next: DraftSkuImageInspection | null) {
    skuInspection.value = next
    const sig = skuInspectionBindingSignature()
    skuInspectionSignature = next ? sig : ''
    inspectionRequested = sig
  }
  function clearSkuInspection() {
    skuInspection.value = null
    skuInspectionSignature = ''
    inspectionRequested = ''
  }
  function remember(id: string, value: string) {
    try { if (value) localStorage.setItem(key(id), value); else localStorage.removeItem(key(id)) } catch { /* 后端仍按草稿恢复任务。 */ }
  }
  function accept(result: DraftMutationResponse | ProductMutationResponse) {
    options.accept(result)
    acceptedSignature = signature(snapshotDraftImages(draft.value))
  }
  function acceptRefresh(result: DraftMutationResponse | ProductMutationResponse) {
    if (!result.draft || !options.hasUnsavedChanges?.()) return accept(result)
    // 读取图片状态时保留尚未保存的视频选择等编辑，版本变化交由草稿同步处理。
    options.accept({ ...result, draft: undefined } as DraftMutationResponse | ProductMutationResponse)
    if (result.draft.updatedAt !== draft.value.updatedAt) options.onExternalDraftUpdate?.()
  }
  function record(label: string, before: ImageSnapshot) {
    const after = snapshotDraftImages(draft.value)
    if (signature(before) !== signature(after)) past.value.push({ label, before, after })
    future.value = []
  }
  function applyState(result: DraftImagePoll, fromPoll = false) {
    const next = result.batch
    const waiting = awaitingDesktop.value
    if (waiting) {
      if (next?.conversation_id === waiting.requestId) {
        // 桌面端已按固定标识创建任务，此后与本端提交的任务一样按进度和终态处理。
        awaitingDesktop.value = null
        pending.value = waiting.requestId
        remember(draft.value.draftId, pending.value)
      } else if (Date.now() >= waiting.deadline) {
        awaitingDesktop.value = null; checkedMissingAssets.clear()
        notice.value = '桌面端未开始处理，打开请求已过期，请重新发起。'
        return
      } else {
        // 桌面端尚未提交时，旧批次的失败文案不属于本次操作，保持等待提示。
        notice.value = '已交给桌面端，正在等待桌面端开始处理…'
        return
      }
    }
    if (!next && pending.value) {
      notice.value = '提交结果尚未确认，正在查询原任务…'
      return
    }
    const changed = next && (next.conversation_id !== observedBatch || !next.terminal || Boolean(pending.value))
    if (!('unchanged' in result) && (!('product' in result) || changed || checking.value)) {
      if (fromPoll && !pending.value && !processingBefore) acceptRefresh(result)
      else accept(result)
    }
    if ('skuInspection' in result && result.skuInspection !== undefined) {
      setSkuInspection(result.skuInspection ?? null)
    } else if (skuInspection.value !== null && skuInspectionBindingSignature() !== skuInspectionSignature) {
      clearSkuInspection()
    }
    batch.value = next
    if (!next) return
    observedBatch = next.conversation_id
    if (!next.terminal) {
      notice.value = ''
      return
    }
    if (processingBefore) {
      if (next.success > 0) record(processingLabel, processingBefore)
      else if (signature(processingBefore) !== signature(snapshotDraftImages(draft.value))) {
        // 全部失败时的引用变化来自外部，不能伪装成本批次的可撤销成果。
        past.value = []; future.value = []
      }
      processingBefore = null
    }
    pending.value = ''
    remember(draft.value.draftId, '')
    const uncertainCount = next.items.filter(item => item.outcome_unknown).length
    const unsent = next.items.filter(item => item.status === 'failed' && !item.outcome_unknown && !item.started_at)
    const summary = []
    if (uncertainCount) summary.push(`${uncertainCount} 张图片的结果待核对。可选择需要的图片重新处理。`)
    if (unsent.length) summary.push(`${unsent.length} 张尚未执行。${unsent[0].error}`)
    notice.value = summary.length ? `本批已结束，${summary.join('')}` : ''
  }
  // 套图结果只写入商品素材池，草稿版本不变；版本一致的轮询不带素材。
  // 需在写入 batch 状态前先补读素材池，避免生成图出现前短暂闪烁「结果素材缺失」或提前解除忙态。
  const checkedMissingAssets = new Set<string>()
  let inspectionRequested = ''
  function shouldIgnoreStaleBatch(next: ImageBatchSnapshot | null) {
    const waiting = awaitingDesktop.value
    return Boolean(waiting && next?.conversation_id !== waiting.requestId)
  }
  async function syncResultAssets(result: DraftImagePoll, token: number): Promise<DraftImagePoll> {
    if (!('unchanged' in result) || !result.batch || shouldIgnoreStaleBatch(result.batch)) return result
    if (result.batch.conversation_id !== observedBatch) checkedMissingAssets.clear()
    const known = new Set(options.productContext.value.imagePool.map(image => image.id))
    const missing = result.batch.items
      .filter(item => item.status === 'success')
      .flatMap(item => item.result_asset_ids || [])
      .filter(id => !known.has(id))
    if (!missing.some(id => !checkedMissingAssets.has(id))) return result
    const full = await fetchDraftImageState(draft.value.draftId, result.batch.conversation_id)
    if (token !== epoch || saving.value) return result
    // 只合入素材与缺图诊断，不覆盖页面上尚未保存的草稿编辑。
    options.productContext.value.imagePool = full.imagePool
    inspectionRequested = skuInspectionBindingSignature()
    const nextBatch = full.batch === undefined ? result.batch : full.batch
    const refreshedIds = new Set(full.imagePool.map(image => image.id))
    for (const id of missing) {
      if (!refreshedIds.has(id)) checkedMissingAssets.add(id)
    }
    if (nextBatch) {
      for (const item of nextBatch.items) {
        if (item.status !== 'success') continue
        for (const id of item.result_asset_ids || []) {
          if (!refreshedIds.has(id)) checkedMissingAssets.add(id)
        }
      }
    }
    return {
      unchanged: true,
      batch: nextBatch,
      skuInspection: full.skuInspection,
    }
  }
  async function fetchMissingSkuInspection(token: number) {
    if (!active.value || !draft.value.draftId || token !== epoch || skuInspection.value !== null) return
    const sig = skuInspectionBindingSignature()
    if (inspectionRequested === sig) return
    if (!hasUnboundSelectedSku()) return
    inspectionRequested = sig
    try {
      const full = await fetchDraftImageState(draft.value.draftId)
      if (token !== epoch || skuInspectionBindingSignature() !== sig) return
      if (full.skuInspection !== undefined) setSkuInspection(full.skuInspection ?? null)
    } catch {
      if (inspectionRequested === sig) inspectionRequested = ''
    }
  }
  async function refreshMissingSkuInspection(result: DraftImagePoll, token: number) {
    if (!('unchanged' in result) || skuInspection.value !== null) return
    await fetchMissingSkuInspection(token)
  }
  async function poll(token = epoch) {
    if (!active.value || token !== epoch) return
    try {
      const result = await fetchDraftImageState(draft.value.draftId, awaitingDesktop.value?.requestId || pending.value, draft.value.updatedAt)
      if (token !== epoch) return
      if (!saving.value) {
        const synced = await syncResultAssets(result, token)
        if (token !== epoch || saving.value) return
        applyState(synced, true)
        checking.value = false
        await refreshMissingSkuInspection(synced, token)
      }
    } catch {
      if (token !== epoch) return
      notice.value = '暂时无法查询图片任务，正在重新连接…'
      // 首次未确认和已有任务都保持只读；网络异常不改写批次状态。
    } finally {
      if (token === epoch && active.value && (busy.value || awaitingDesktop.value)) timer = setTimeout(() => void poll(token), 2000)
    }
  }
  function awaitDesktop(requestId: string) {
    // 交接请求最长保留 10 分钟；等待期间网页保持可操作，只跟随该标识的任务。
    awaitingDesktop.value = { requestId, deadline: Date.now() + 600_000 }
    checkedMissingAssets.clear()
    notice.value = '已交给桌面端，正在等待桌面端开始处理…'
    clearTimeout(timer)
    timer = setTimeout(() => void poll(), 2000)
  }
  watch([() => active.value, () => draft.value.draftId], ([opened, id], [, prevId]) => {
    ++epoch
    clearTimeout(timer)
    batch.value = null; pending.value = ''; past.value = []; future.value = []
    const currentSig = skuInspectionBindingSignature()
    if (id !== prevId) {
      clearSkuInspection()
    } else {
      if (skuInspection.value !== null && currentSig !== skuInspectionSignature) {
        skuInspection.value = null
        skuInspectionSignature = ''
      }
      if (inspectionRequested && currentSig !== inspectionRequested) {
        inspectionRequested = ''
      }
    }
    awaitingDesktop.value = null; checkedMissingAssets.clear()
    processingBefore = null; observedBatch = ''; saving.value = false; notice.value = ''
    acceptedSignature = signature(snapshotDraftImages(draft.value))
    if (!opened || !id) { checking.value = false; return }
    checking.value = true
    try { pending.value = localStorage.getItem(key(id)) || '' } catch { /* 本地存储不可用时按草稿查询。 */ }
    void poll()
  }, { immediate: true })
  watch(
    () => [
      skuInspectionBindingSignature(),
      draft.value.updatedAt,
      options.productContext.value.updatedAt || '',
    ] as const,
    ([nextSig, nextDraftUpdatedAt, nextProductUpdatedAt], [prevSig, prevDraftUpdatedAt, prevProductUpdatedAt]) => {
      if (nextSig === prevSig || nextSig === skuInspectionSignature || nextSig === inspectionRequested) return
      clearSkuInspection()
      const serverVersionChanged = nextDraftUpdatedAt !== prevDraftUpdatedAt || nextProductUpdatedAt !== prevProductUpdatedAt
      if (
        serverVersionChanged
        && active.value
        && draft.value.draftId
        && !saving.value
        && !checking.value
        && !pending.value
        && !awaitingDesktop.value
        && hasUnboundSelectedSku()
      ) {
        void fetchMissingSkuInspection(epoch)
      }
    },
  )
  watch(() => signature(snapshotDraftImages(draft.value)), value => {
    if (value !== acceptedSignature && !saving.value && !pending.value && !checking.value) {
      past.value = []; future.value = []
      acceptedSignature = value
    }
  })
  onScopeDispose(() => { ++epoch; clearTimeout(timer) })

  function platformBlocked(useCase: string) {
    if (handoffModelOperation(useCase)) return true
    const reason = modelOperationReason(useCase)
    if (reason) notice.value = reason
    return Boolean(reason)
  }

  function resumeTranslation(ids: string[], requestId: string, updatedAt: string) {
    if (!hasLocalOperations() || !active.value || batch.value?.conversation_id === requestId) return
    if (busy.value) {
      notice.value = '草稿已有操作进行中，本次翻译尚未提交。'
      return
    }
    if (draft.value.updatedAt !== updatedAt) {
      notice.value = '草稿已更新，请核对图片和目标语言后重新翻译。'
      return
    }
    return start('translate', ids, '', requestId)
  }

  async function start(operation: 'translate' | 'edit', ids: string[], prompt = '', confirmedRequestId?: string) {
    if (busy.value || !ids.length) return
    const handoff = operation === 'translate' && modelRequiresDesktop('image.translate')
    if (!handoff && !confirmedRequestId && platformBlocked('image.translate')) return
    const token = epoch
    const targets = [...ids]
    saving.value = true; notice.value = ''
    try {
      if (!confirmedRequestId && !await options.save()) { notice.value = '保存草稿失败，尚未开始处理。'; return }
      if (token !== epoch) return
      const requestId = confirmedRequestId || `draft_images_${crypto.randomUUID()}`
      if (handoff) {
        await launchDesktop({ state: { workflow: {
          draft: draft.value, draftContext: options.productContext.value, draftTab: 'images',
          draftImageAction: { action: 'translate', imageIds: targets, prompt, translationRequestId: requestId },
        } } })
        awaitDesktop(requestId)
        return
      }
      processingBefore = snapshotDraftImages(draft.value)
      processingLabel = `${operation === 'translate' ? '翻译图片' : 'AI 修改'} ${targets.length} 张`
      pending.value = requestId
      remember(draft.value.draftId, pending.value)
      future.value = []
      const result = await withAiConversation(processingLabel, id =>
        processDraftImages(draft.value, operation, targets, prompt, pending.value, id))
      if (token === epoch) applyState(result)
    } catch (error) {
      if (token !== epoch) return
      const status = (error as { response?: { status?: number }; status?: number }).response?.status ?? (error as { status?: number }).status
      if (status && status >= 400 && status < 500) {
        pending.value = ''; remember(draft.value.draftId, ''); processingBefore = null
        notice.value = error instanceof Error ? error.message : '提交未成功，请重新读取草稿。'
        checking.value = true
      } else notice.value = '提交结果尚未确认，正在查询原任务…'
    } finally {
      if (token === epoch) { saving.value = false; if (!awaitingDesktop.value) clearTimeout(timer); if (busy.value) timer = setTimeout(() => void poll(token), 1000) }
    }
  }

  async function planSet(
    ids: string[],
    count: number | undefined,
    prompt: string,
    skuIds: string[] = [],
    planOptions: PlanDraftImageSetOptions = {},
  ) {
    if (busy.value || (!ids.length && !skuIds.length && !planOptions.skuVisualSpecs?.length)) return
    const token = epoch
    saving.value = true; notice.value = ''
    try {
      if (!await options.save()) { notice.value = '保存草稿失败，尚未组装套图方案。'; return }
      if (token !== epoch) return
      const result = await planDraftImageSet(draft.value, ids, count, prompt, skuIds, planOptions)
      if (token === epoch) {
        if (result.skuInspection !== undefined) setSkuInspection(result.skuInspection ?? null)
        return result
      }
    } catch (error) {
      if (token === epoch) notice.value = error instanceof Error ? error.message : '套图方案组装失败，请核对参考素材和规格描述。'
    } finally { if (token === epoch) saving.value = false }
  }

  async function resumeImageSet(action: DesktopImageSetAction) {
    if (!hasLocalOperations() || !active.value || batch.value?.conversation_id === action.requestId) return
    if (busy.value) {
      notice.value = '草稿已有操作进行中，本次套图尚未提交。'
      return
    }
    if (!action.plan && action.baseRequestId && batch.value?.conversation_id !== action.baseRequestId) {
      await poll()
      if (!active.value || batch.value?.conversation_id === action.requestId) return
      if (busy.value) {
        notice.value = '草稿已有操作进行中，本次套图尚未提交。'
        return
      }
    }
    if (draft.value.updatedAt !== action.updatedAt) {
      notice.value = '草稿已更新，请核对套图方案后重新生成。'
      return
    }
    if (action.plan) {
      return generateSet(action.plan, action.updatedAt, undefined, action.requestId)
    }
    if (!action.baseRequestId || !action.retryPageIds?.length) return
    if (!batch.value?.image_set || batch.value.conversation_id !== action.baseRequestId) {
      notice.value = '套图任务已更新，请重新读取最新结果。'
      return
    }
    return generateSet(undefined, action.updatedAt, action.retryPageIds, action.requestId)
  }

  async function generateSet(plan?: ImageSetPlan, updatedAt = draft.value.updatedAt, retryPageIds?: string[], confirmedRequestId?: string) {
    if (busy.value) return
    const handoff = !confirmedRequestId && modelRequiresDesktop('image.translate')
    if (!handoff && !confirmedRequestId && platformBlocked('image.translate')) return
    const base = batch.value
    if (!plan && (!base?.image_set || !retryPageIds?.length)) return
    const token = epoch
    saving.value = true; notice.value = ''
    try {
      const requestId = confirmedRequestId || `draft_image_set_${crypto.randomUUID()}`
      if (handoff) {
        const action: DesktopImageSetAction = plan
          ? { requestId, updatedAt, plan: clone(plan) }
          : { requestId, updatedAt, baseRequestId: base!.conversation_id, retryPageIds: [...retryPageIds!] }
        await launchDesktop({ state: { workflow: {
          draft: draft.value, draftContext: options.productContext.value, draftTab: 'images',
          draftImageSetAction: action,
        } } })
        awaitDesktop(requestId)
        return
      }
      pending.value = requestId
      remember(draft.value.draftId, pending.value)
      const result = await withAiConversation('AI 生成套图', id =>
        generateDraftImageSet(draft.value, pending.value, {
          plan, updatedAt, baseRequestId: plan ? undefined : base!.conversation_id, retryPageIds,
        }, id))
      if (token === epoch) applyState(result)
    } catch (error) {
      if (token !== epoch) return
      const status = (error as { response?: { status?: number }; status?: number }).response?.status ?? (error as { status?: number }).status
      if (status && status >= 400 && status < 500) {
        pending.value = ''; remember(draft.value.draftId, '')
        notice.value = error instanceof Error ? error.message : '套图提交失败，请重新读取草稿。'
        checking.value = true
      } else notice.value = '套图提交结果尚未确认，正在查询原任务…'
    } finally {
      if (token === epoch) { saving.value = false; if (!awaitingDesktop.value) clearTimeout(timer); if (busy.value) timer = setTimeout(() => void poll(token), 1000) }
    }
  }

  async function commit(label: string, change: (copy: DraftDetail) => void, direction?: 'undo' | 'redo') {
    if (busy.value) return
    const token = epoch
    const before = snapshotDraftImages(draft.value)
    const beforeSkuBindingSig = JSON.stringify(skuBindingState())
    const next = clone(draft.value)
    change(next)
    if (signature(before) === signature(snapshotDraftImages(next))) return
    saving.value = true; notice.value = ''
    let skuBindingChanged = false
    try {
      const payload = options.prepareSave ? options.prepareSave(next) : next
      const result = await saveDraft(payload)
      if (token !== epoch) return
      accept(result)
      skuBindingChanged = JSON.stringify(skuBindingState()) !== beforeSkuBindingSig
      if (skuBindingChanged) clearSkuInspection()
      if (direction === 'undo') future.value.push(past.value.pop()!)
      else if (direction === 'redo') past.value.push(future.value.pop()!)
      else record(label, before)
      if (!batch.value?.image_set) batch.value = null
      notice.value = `${direction === 'undo' ? '已撤销：' : direction === 'redo' ? '已重做：' : '已保存：'}${label}`
    } catch (error) {
      if (token !== epoch) return
      notice.value = error instanceof Error ? error.message : '保存失败，请重试。'
      // 回执丢失时重新读取真实状态；不把本地历史游标当作已保存事实。
      try {
        const result = await fetchDraftImageState(draft.value.draftId)
        if (token === epoch) {
          acceptRefresh(result)
          if ('skuInspection' in result && result.skuInspection !== undefined) setSkuInspection(result.skuInspection ?? null)
          past.value = []; future.value = []; notice.value += ' 已重新读取草稿，请核对图片。'
        }
      } catch { if (token === epoch) { checking.value = true; notice.value = '保存结果待确认，正在重新读取…' } }
    } finally {
      if (token === epoch) {
        saving.value = false
        clearTimeout(timer)
        if (busy.value) timer = setTimeout(() => void poll(token), 1000)
        else if (skuBindingChanged && !awaitingDesktop.value && hasUnboundSelectedSku()) void fetchMissingSkuInspection(token)
      }
    }
  }
  const normalize = (copy: DraftDetail) => { copy.images = copy.images.map((image, order) => ({ ...image, order, role: order === 0 ? 'main' : image.role === 'main' ? 'detail' : image.role })) }
  async function add(ids: string[]) {
    await commit(`添加 ${ids.length} 张共用图`, copy => {
      for (const id of ids) if (!copy.images.some(image => image.assetId === id)) copy.images.push({ assetId: id, role: 'detail', order: copy.images.length })
      normalize(copy)
    })
  }
  async function upload(files: File[]) {
    if (busy.value || !files.length) return
    const token = epoch
    saving.value = true
    try {
      const uploads = await Promise.all(files.map(async file => ({ filename: file.name, data_url: await readFile(file) })))
      if (token !== epoch) return
      const result = await uploadImages(options.productContext.value, uploads)
      if (token !== epoch) return
      options.accept(result)
      const uploadedIds = result.raw?.uploaded_image_ids
      if (!Array.isArray(uploadedIds) || !uploadedIds.every(id => typeof id === 'string')) throw new Error('图片已上传，但未确认添加范围，请从素材中选择。')
      const ids = uploadedIds as string[]
      saving.value = false
      await add(ids)
    } catch (error) { if (token === epoch) notice.value = error instanceof Error ? error.message : '上传失败。' }
    finally { if (token === epoch) saving.value = false }
  }
  // 确认和恢复原图只提交草稿版本，先保存本地修改，避免被返回的整份草稿覆盖。
  async function prepareImageAction(token: number) {
    if (options.hasUnsavedChanges?.() && !await options.save()) {
      if (token === epoch) notice.value = '保存草稿失败，尚未更改图片。'
      return false
    }
    return token === epoch
  }
  async function confirmKeep() {
    if (busy.value || !draft.value.draftId || !draft.value.images.length) return
    const token = epoch
    saving.value = true; notice.value = ''
    try {
      if (!await prepareImageAction(token)) return
      const result = await confirmKeepDraftImages(draft.value)
      if (token !== epoch) return
      accept(result)
      notice.value = '已确认保留当前图片（草稿图片状态已标记为完成）。'
    } catch (error) {
      if (token !== epoch) return
      notice.value = error instanceof Error ? error.message : '确认保留图片失败，请重试。'
    } finally {
      if (token === epoch) saving.value = false
    }
  }
  async function resetOriginal() {
    if (busy.value || !draft.value.draftId) return
    const token = epoch
    saving.value = true; notice.value = ''
    try {
      if (!await prepareImageAction(token)) return
      const result = await resetDraftImages(draft.value)
      if (token !== epoch) return
      accept(result)
      if ('skuInspection' in result && result.skuInspection !== undefined) {
        setSkuInspection(result.skuInspection ?? null)
      }
      batch.value = result.batch ?? null
      observedBatch = ''
      checkedMissingAssets.clear()
      pending.value = ''
      remember(draft.value.draftId, '')
      past.value = []
      future.value = []
      notice.value = '已恢复为初始原图，已生成素材仍保留在商品素材池中。'
    } catch (error) {
      if (token !== epoch) return
      notice.value = error instanceof Error ? error.message : '恢复原图失败，请重试。'
    } finally {
      if (token === epoch) saving.value = false
    }
  }
  return {
    busy, saving, checking, batch, skuInspection, notice, undoLabel, redoLabel, start, resumeTranslation, resumeImageSet, add, upload, confirmKeep, resetOriginal, planSet, generateSet,
    applySet: (refs: DraftImageRef[], skuPageKeys: string[] = []) => {
      const current = batch.value
      if (!current?.image_set || (!refs.length && !skuPageKeys.length)) return
      const successful = new Map(current.items.filter(item => item.status === 'success').map(item => [item.source_id, item.result_asset_ids || []]))
      const available = new Set(current.image_set.pages.filter(page => page.scope !== 'sku').flatMap(page => successful.get(page.key) || []))
      if (refs.some(ref => !available.has(ref.assetId))) return
      const skuChanges: Array<{ assetId: string; skuIds: string[] }> = []
      for (const key of new Set(skuPageKeys)) {
        const page = current.image_set.pages.find(page => page.key === key && page.scope === 'sku')
        const assetId = successful.get(key)?.[0]
        if (!page?.sku_ids?.length || !assetId) { notice.value = '所选 SKU 图片尚不可采用，请重新读取生成结果。'; return }
        if (page.sku_ids.some(id => !draft.value.skuItems.some(row => row.sku_id === id && row.selected))) {
          notice.value = '部分 SKU 已取消勾选或移出当前草稿，尚未采用图片，请重新选择规格并规划。'
          return
        }
        skuChanges.push({ assetId, skuIds: page.sku_ids })
      }
      return commit(`采用套图 ${refs.length + skuChanges.length} 张`, copy => {
        if (refs.length) { copy.images = clone(refs); normalize(copy) }
        for (const change of skuChanges) for (const id of change.skuIds) {
          const row = copy.skuItems.find(row => row.sku_id === id)!
          row.overrides.image_asset_id = change.assetId
        }
      })
    },
    remove: (ids: string[]) => commit(`移出 ${ids.length} 张共用图`, copy => { copy.images = copy.images.filter(image => !ids.includes(image.assetId)); normalize(copy) }),
    reorder: (ids: string[]) => commit('调整共用图顺序', copy => { const refs = new Map(copy.images.map(image => [image.assetId, image])); copy.images = ids.map(id => refs.get(id)!).filter(Boolean); normalize(copy) }),
    undo: () => { const operation = past.value.at(-1); if (operation) return commit(operation.label, copy => restoreDraftImages(copy, operation.before), 'undo') },
    redo: () => { const operation = future.value.at(-1); if (operation) return commit(operation.label, copy => restoreDraftImages(copy, operation.after), 'redo') },
  }
}
export type DraftImageWorkbenchController = ReturnType<typeof useDraftImageWorkbench>
