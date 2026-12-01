import { apiClient } from './client'
import { normalizeDraftMutation, normalizeProductMutation, type DraftMutationResponse, type ProductMutationResponse } from './workflow/normalizers'
import type { ImageBatchSnapshot } from './imageBatches'
import type { DraftDetail } from '@/types/workflow'
import type {
  BackendDraftSkuImageInspectionPayload,
  BackendImageSetPlanPayload,
  BackendSkuVisualSpecPayload,
} from '@/types/workflow.generated'
import type { DesktopHandoffState } from '@/utils/desktopHandoff'

export type ImageSetPlan = BackendImageSetPlanPayload
export type DraftSkuImageInspection = BackendDraftSkuImageInspectionPayload
export type SkuVisualSpec = BackendSkuVisualSpecPayload
export type ImageSetCommonStrategy = 'redraw_each' | 'preset_slots'

export async function continueImageOperation(action: NonNullable<DesktopHandoffState['imageOperation']>, conversationId: string) {
  await apiClient.post('/api/image-processing/continue', action, { aiConversationId: conversationId })
}

export interface DraftImageState extends ProductMutationResponse {
  batch: ImageBatchSnapshot | null
  skuInspection?: DraftSkuImageInspection | null
}
function state(data: Record<string, unknown>): DraftImageState {
  return {
    ...normalizeProductMutation(data),
    batch: (data.image_batch as ImageBatchSnapshot | null) || null,
    skuInspection: (data.skuInspection as DraftSkuImageInspection | null) || null,
  }
}
export type DraftImagePoll = DraftImageState | ((DraftMutationResponse | { unchanged: true }) & {
  batch: ImageBatchSnapshot | null
  skuInspection?: DraftSkuImageInspection | null
})
export function fetchDraftImageState(draftId: string, requestId?: string): Promise<DraftImageState>
export function fetchDraftImageState(draftId: string, requestId: string, version: string): Promise<DraftImagePoll>
export async function fetchDraftImageState(draftId: string, requestId = '', version = ''): Promise<DraftImagePoll> {
  const { data } = await apiClient.post('/api/draft-images/state', { draft_id: draftId, request_id: requestId,
    ...(version ? { known_updated_at: version } : {}) })
  if (version) {
    const batch: ImageBatchSnapshot | null = data.image_batch ?? null
    if (data.unchanged === true) return { unchanged: true, batch }
    return {
      ...normalizeDraftMutation(data),
      batch,
      skuInspection: (data.skuInspection as DraftSkuImageInspection | null) || null,
    }
  }
  return state(data)
}
export async function confirmKeepDraftImages(draft: DraftDetail): Promise<DraftMutationResponse> {
  const { data } = await apiClient.post('/api/draft-images/confirm-keep', {
    draft_id: draft.draftId,
    updated_at: draft.updatedAt,
  })
  return normalizeDraftMutation(data)
}

export async function resetDraftImages(draft: DraftDetail): Promise<
  DraftMutationResponse & {
    batch: ImageBatchSnapshot | null
    skuInspection?: DraftSkuImageInspection | null
  }
> {
  const { data } = await apiClient.post('/api/draft-images/reset', {
    draft_id: draft.draftId,
    updated_at: draft.updatedAt,
  })
  return {
    ...normalizeDraftMutation(data),
    batch: (data.image_batch as ImageBatchSnapshot | null) || null,
    skuInspection: (data.skuInspection as DraftSkuImageInspection | null) || null,
  }
}

export async function processDraftImages(draft: DraftDetail, operation: 'translate' | 'edit', ids: string[], prompt: string, requestId: string, conversationId?: string) {
  const { data } = await apiClient.post('/api/draft-images/process', {
    product_id: draft.productId, draft_id: draft.draftId, updated_at: draft.updatedAt,
    request_id: requestId, operation, source_image_ids: [...ids], prompt,
  }, { aiConversationId: conversationId })
  return state(data)
}

export interface PlanDraftImageSetOptions {
  presetId?: string
  commonStrategy?: ImageSetCommonStrategy
  skuVisualSpecs?: SkuVisualSpec[]
}

export async function planDraftImageSet(
  draft: DraftDetail,
  ids: string[],
  count: number | undefined,
  prompt: string,
  skuIds: string[] = [],
  options: PlanDraftImageSetOptions = {},
) {
  const { data } = await apiClient.post<{
    ok: boolean
    plan: ImageSetPlan
    updated_at: string
    skuInspection?: DraftSkuImageInspection | null
  }>('/api/draft-images/plan-set', {
    product_id: draft.productId,
    draft_id: draft.draftId,
    updated_at: draft.updatedAt,
    source_image_ids: ids,
    count,
    prompt,
    sku_ids: skuIds,
    ...(options.presetId ? { preset_id: options.presetId } : {}),
    ...(options.commonStrategy ? { common_strategy: options.commonStrategy } : {}),
    ...(options.skuVisualSpecs?.length ? { sku_visual_specs: options.skuVisualSpecs } : {}),
  })
  return data
}

export async function generateDraftImageSet(draft: DraftDetail, requestId: string, options: {
  plan?: ImageSetPlan; updatedAt: string; baseRequestId?: string; retryPageIds?: string[]
}, conversationId?: string) {
  const { data } = await apiClient.post('/api/draft-images/generate-set', {
    product_id: draft.productId, draft_id: draft.draftId, request_id: requestId,
    updated_at: options.updatedAt, plan: options.plan,
    base_request_id: options.baseRequestId, retry_page_ids: options.retryPageIds,
  }, { aiConversationId: conversationId })
  return state(data)
}
