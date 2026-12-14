import { apiClient } from './client'
import type { BackendImageBatchSnapshot, BackendImageBatchState } from '@/types/workflow.generated'

export type ImageBatchSnapshot = BackendImageBatchSnapshot
export type ImageBatchState = BackendImageBatchState

export async function fetchImageBatchState(conversationId: string): Promise<ImageBatchState> {
  const { data } = await apiClient.get<ImageBatchState>(
    `/api/v1/ai-work/conversations/${encodeURIComponent(conversationId)}/image-batch`,
  )
  if (!data.ok) throw new Error('读取图片进度失败')
  return data
}

export async function fetchImageBatch(conversationId: string): Promise<ImageBatchSnapshot | null> {
  return (await fetchImageBatchState(conversationId)).image_batch
}
