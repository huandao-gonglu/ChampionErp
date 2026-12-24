import type { BackendVideoAsset } from '@/types/workflow'
import type { DetectedSubtitleSegment, NormalizedRect } from '@/utils/videoSubtitleOcr'
import type { ComposeImagesVideoRequest, VideoAudioMode, VideoPoolResult, VideoReprocessVisualOptions } from './productVideos'
import { apiClient } from './client'

export interface VideoTask {
  task_id: string
  status: string
  step: string
  progress?: number
  preset?: string
  draft_id?: string
  source_ref?: string
  source_name?: string
  bgm_name?: string
  recognized_count?: number
  processed_count?: number
  reused?: boolean
  image_count?: number
  image_batch_id?: string
  reason?: string
  selection_reason?: string
  adoption?: string
  adopted_sku_ids?: string[]
  pause_after_step?: boolean
  project_id?: string
  video_id?: string
  review_points?: { time: number, reason: string, position?: number }[]
}

export interface VideoCorrection {
  source_text: string
  translated_to?: string
  mask_index?: number | null
  subtitle_index?: number | null
}

interface OcrTrack {
  segments: DetectedSubtitleSegment[]
  trusted: number[]
  excluded: number[]
  status: string
  count: number
}

export interface VideoProjectView {
  project_id: string
  missing_images: number[]
  missing_music: boolean
  source?: BackendVideoAsset
  project: {
    options: VideoReprocessVisualOptions & Omit<ComposeImagesVideoRequest, 'audio_mode'> & { audio_mode: VideoAudioMode }
    preset: string
    roi?: NormalizedRect
    target_language: string
    images: { id: string, sha256: string }[]
    ocr: Partial<OcrTrack>
    corrections: VideoCorrection[]
    translations: string[]
    quality: { passed: boolean, review_points?: VideoTask['review_points'] }
  }
}

interface TaskList {
  items: VideoTask[]
  more: boolean
  connected: boolean
  pool_revision?: string
  pool_update?: VideoPoolResult
}

interface ManualReceipt extends VideoPoolResult {
  task_id?: string
  task?: VideoTask
}

export const taskLabels: Record<string, string> = {
  registering: '正在登记', waiting_images: '等待本轮套图', waiting_result: '等待已有任务结果', awaiting_selection: '等待选材',
  waiting_desktop: '等待桌面客户端', preparing: '正在准备素材', recognizing: '正在识别字幕', translating: '正在翻译',
  rendering: '本机制作中', finalizing: '正在核对回执', paused: '已暂停', completed: '已完成',
  review: '待检查', no_subtitles: '未检测到字幕', skipped: '已跳过', failed: '制作失败',
  cancelled: '已取消', unknown: '结果待核对',
}
export const finalStates = new Set(['completed', 'failed', 'review', 'cancelled', 'unknown', 'no_subtitles', 'skipped'])

export async function videoTasks(productId: string, offset = 0, limit = 15, poolRevision?: string) {
  return (await apiClient.get<TaskList>('/api/business-queries/video.tasks', {
    params: { product_id: productId, offset, limit, pool_revision: poolRevision },
  })).data
}

export async function videoProject(productId: string, projectId: string) {
  return (await apiClient.get<VideoProjectView>('/api/business-queries/video.project', {
    params: { product_id: productId, project_id: projectId },
  })).data
}

export async function videoControl(productId: string, taskId: string, action: 'cancel' | 'pause' | 'resume') {
  return (await apiClient.post('/api/video-pool/control', { product_id: productId, task_id: taskId, action })).data
}

export async function readVideoTask(productId: string, taskId: string, signal?: AbortSignal) {
  return (await apiClient.get<TaskList & VideoPoolResult & { ocr?: OcrTrack }>('/api/business-queries/video.tasks', {
    params: { product_id: productId, task_id: taskId }, signal,
  })).data
}

export interface VideoObserver {
  signal?: AbortSignal
  onTask?: (task: VideoTask) => void
}

async function pollVideo(productId: string, taskId: string, signal?: AbortSignal, update?: (task: VideoTask) => void) {
  window.dispatchEvent(new CustomEvent('video-registered', { detail: productId }))
  for (;;) {
    signal?.throwIfAborted()
    const data = await readVideoTask(productId, taskId, signal)
    signal?.throwIfAborted()
    const task = data.items[0]
    if (!task || task.task_id !== taskId) throw new Error('该视频任务已不可用')
    update?.(task)
    if (finalStates.has(task.status)) {
      if (['failed', 'unknown', 'cancelled'].includes(task.status)) throw new Error(task.reason || taskLabels[task.status])
      return { data, task }
    }
    await new Promise(resolve => window.setTimeout(resolve, 1600))
  }
}

export async function completedVideo(productId: string, response: ManualReceipt, { signal, onTask }: VideoObserver = {}): Promise<VideoPoolResult> {
  signal?.throwIfAborted()
  if (response.task) onTask?.(response.task)
  if (response.video_id && response.video_pool) {
    if (response.task_id) window.dispatchEvent(new CustomEvent('video-registered', { detail: productId }))
    return response
  }
  if (!response.task_id) throw new Error('未收到视频任务回执')
  const { data, task } = await pollVideo(productId, response.task_id, signal, onTask)
  if (!data.video_id || !data.video_pool) throw new Error(task.reason || '未生成成片，请查看视频任务')
  return data
}

export async function scanDesktopSubtitles(productId: string, videoId: string, options: {
  roi?: NormalizedRect
  signal: AbortSignal
  onProgress: (label: string) => void
  onTrack: (id: string, review: string) => void
}): Promise<DetectedSubtitleSegment[]> {
  const { data: { task_id: id } } = await apiClient.post<{ task_id: string }>('/api/video-pool/scan', {
    product_id: productId, video_id: videoId, roi: options.roi,
  })
  const cancel = () => { void videoControl(productId, id, 'cancel').catch(() => {}) }
  if (options.signal.aborted) { cancel(); return [] }
  options.signal.addEventListener('abort', cancel, { once: true })
  try {
    const { data, task } = await pollVideo(productId, id, options.signal, row => {
      options.onProgress((taskLabels[row.status] || '处理中') + (row.progress ? ' · ' + row.progress + '%' : ''))
    })
    const track = data.ocr
    if (!track || track.status === 'overflow') throw new Error(task.reason || '缺少完整的字幕识别轨道')
    options.onTrack(id, track.status === 'review' ? task.reason || '请检查字幕位置' : '')
    return track.segments.filter((_, index) => !track.excluded.includes(index))
  } finally {
    options.signal.removeEventListener('abort', cancel)
  }
}
