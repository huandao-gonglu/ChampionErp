import type { BackendVideoAsset } from '@/types/workflow'
import { apiClient } from './client'
import { completedVideo, type VideoCorrection, type VideoObserver } from './videoTasks'

export type VideoAudioMode = 'keep' | 'mute' | 'replace_bgm' | 'mix_bgm'
export type VideoMaskStyle = 'inpaint' | 'blur' | 'mosaic' | 'solid' | 'delogo'
export type VideoSubtitleEraseMode = 'blur' | 'inpaint' | 'mosaic' | 'solid' | 'delogo' | 'none'
export type VideoSubtitlePosition = 'bottom' | 'center' | 'top'
export type VideoSubtitleFontSize = 'small' | 'medium' | 'large'
export type VideoSubtitleBgStyle = 'bar' | 'solid_bar' | 'outline'
export type ComposeAspectRatio = '1:1' | '9:16' | '16:9'
export type ComposeTransition = 'fade' | 'slideleft' | 'wipeleft' | 'none'
export type ComposeMotion = 'ken_burns' | 'zoom_in' | 'static'
export type ComposeFitMode = 'blur_fill' | 'white_pad' | 'cover'

export interface VideoMaskItem {
  x: number
  y: number
  w: number
  h: number
  style: VideoMaskStyle
  strength?: number
  color?: string
  opacity?: number
  start_sec?: number | null
  end_sec?: number | null
}

export interface VideoCropConfig {
  top?: number
  bottom?: number
  left?: number
  right?: number
}

export interface VideoSubtitleItem {
  text: string
  position?: VideoSubtitlePosition
  x?: number
  y?: number | null
  w?: number
  h?: number
  font_size?: VideoSubtitleFontSize
  bg_style?: VideoSubtitleBgStyle
  erase_mode?: VideoSubtitleEraseMode
  text_color?: string
  bg_color?: string
  bg_opacity?: number
  start_sec?: number | null
  end_sec?: number | null
}

/** 原视频中保留的帧，含起点、不含终点。 */
export interface VideoSegment {
  start_frame: number
  end_frame: number
}

export interface VideoReprocessVisualOptions {
  parent_id?: string
  corrections?: VideoCorrection[]
  scan_task_id?: string
  segments?: VideoSegment[]
  masks?: VideoMaskItem[]
  crop?: VideoCropConfig | null
  subtitles?: VideoSubtitleItem[]
}

export interface SlideCrop {
  image_id: string
  x: number
  y: number
  w: number
  h: number
}

export interface ComposeImagesVideoRequest {
  parent_id?: string
  product_id: string
  image_ids: string[]
  image_crops?: SlideCrop[]
  aspect_ratio?: ComposeAspectRatio
  seconds_per_image?: number
  transition?: ComposeTransition
  motion?: ComposeMotion
  fit_mode?: ComposeFitMode
  audio_mode?: 'mute' | 'replace_bgm'
  bgm_id?: string
  title_overlay?: string
  subtitles?: VideoSubtitleItem[]
  filename?: string
}

export interface VideoPoolResult {
  video_pool: BackendVideoAsset[]
  updated_at: string
  video_id?: string
}

export interface VideoBgmItem {
  id: string
  name: string
  source: 'builtin' | 'history'
  removable: boolean
  duration: number
  size_bytes: number
  created_at: string
}

export interface VideoBgmLibraryResult {
  builtin: VideoBgmItem[]
  history: VideoBgmItem[]
  items: VideoBgmItem[]
  bgm_id?: string
  item?: VideoBgmItem
}

const chunkBytes = 5 * 1024 * 1024
const maxBgmBytes = 20 * 1024 * 1024
const allowedBgmPattern = /\.(mp3|m4a|wav|aac|ogg|flac)$/i

function usesBgm(mode?: VideoAudioMode) {
  return mode === 'replace_bgm' || mode === 'mix_bgm'
}

export function videoUpload(file: File, productId: string, audioMode: VideoAudioMode = 'keep', bgmId = '') {
  if (!/\.mp4$/i.test(file.name) || !file.size || file.size > 100_000_000) throw new Error('请选择不超过 100 MB 的 MP4 视频')
  if (usesBgm(audioMode) && !bgmId.trim()) throw new Error('请先选择背景音乐')
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
  let offset = 0
  let registered: (VideoPoolResult & { task_id?: string }) | undefined
  return async (signal: AbortSignal, progress: (n: number) => void, onTask?: VideoObserver['onTask']): Promise<VideoPoolResult> => {
    if (registered) return completedVideo(productId, registered, { signal, onTask })
    let restarted = false
    while (offset < file.size) {
      const end = Math.min(file.size, offset + chunkBytes)
      const headers: Record<string, string> = {
        'Content-Type': 'video/mp4',
        'X-Video-Product-Id': encodeURIComponent(productId),
        'X-Video-Filename': encodeURIComponent(file.name),
        'X-Video-Upload-Id': id,
        'X-Video-Size-Bytes': String(file.size),
        'X-Video-Offset': String(offset),
        'X-Video-Audio-Mode': audioMode,
      }
      if (usesBgm(audioMode) && bgmId.trim()) {
        headers['X-Video-Bgm-Id'] = encodeURIComponent(bgmId.trim())
      }
      const result = await apiClient.post<VideoPoolResult & { offset?: number, task_id?: string }>(
        '/api/video-pool/upload', file.slice(offset, end, 'video/mp4'), {
          signal,
          headers,
          onUploadProgress: event => progress(Math.min(99, Math.floor(100 * (offset + event.loaded) / file.size))),
        },
      ).catch((error) => {
        // 最后一片已落库但回执丢失时，重新提交文件由服务端按内容去重。
        if (!restarted && offset && error.raw?.error_code === 'VIDEO_UPLOAD_EXPIRED') {
          restarted = true
          offset = 0
          return null
        }
        throw error
      })
      if (!result) continue
      const { data } = result
      if (end === file.size && (data.video_id || data.task_id)) {
        registered = data
        return completedVideo(productId, registered, { signal, onTask })
      }
      if (end === file.size || data.offset !== end) throw new Error('视频上传未完成，请重新选择文件')
      offset = end
    }
    throw new Error('未收到视频上传结果')
  }
}

export async function importSourceVideo(productId: string, sourceUrl: string, audioMode: VideoAudioMode = 'keep', bgmId = '', observer?: VideoObserver) {
  if (usesBgm(audioMode) && !bgmId.trim()) throw new Error('请先选择背景音乐')
  const payload: Record<string, string> = {
    product_id: productId,
    source_url: sourceUrl,
    audio_mode: audioMode,
  }
  if (usesBgm(audioMode) && bgmId.trim()) payload.bgm_id = bgmId.trim()
  return completedVideo(productId, (await apiClient.post<VideoPoolResult>('/api/video-pool/import-source', payload)).data, observer)
}

function hasEffectiveCrop(crop?: VideoCropConfig | null): boolean {
  if (!crop) return false
  return Math.max(crop.top ?? 0, crop.bottom ?? 0, crop.left ?? 0, crop.right ?? 0) >= 0.001
}

export async function reprocessPoolVideo(
  productId: string,
  videoId: string,
  audioMode: VideoAudioMode,
  bgmId = '',
  visual?: VideoReprocessVisualOptions,
  observer?: VideoObserver,
) {
  if (usesBgm(audioMode) && !bgmId.trim()) throw new Error('请先选择背景音乐')
  const masks = (visual?.masks || []).filter(m => m.w >= 0.01 && m.h >= 0.01)
  const crop = hasEffectiveCrop(visual?.crop) ? visual?.crop : undefined
  const subtitles = (visual?.subtitles || []).filter(s => s.text.trim().length > 0)
  if (audioMode === 'keep' && !visual?.segments?.length && !masks.length && !crop && !subtitles.length) {
    throw new Error('请至少选择一项音频或画面处理（剪辑、打码、裁剪或字幕）')
  }
  const payload: Record<string, unknown> = {
    product_id: productId,
    video_id: videoId,
    audio_mode: audioMode,
  }
  if (usesBgm(audioMode) && bgmId.trim()) payload.bgm_id = bgmId.trim()
  if (visual?.parent_id) payload.parent_id = visual.parent_id
  if (visual?.scan_task_id) payload.scan_task_id = visual.scan_task_id
  if (visual?.corrections?.length) payload.corrections = visual.corrections
  if (masks.length) payload.masks = masks
  if (visual?.segments?.length) payload.segments = visual.segments
  if (crop) payload.crop = crop
  if (subtitles.length) payload.subtitles = subtitles
  return completedVideo(productId, (await apiClient.post<VideoPoolResult>('/api/video-pool/reprocess', payload)).data, observer)
}

export async function composeImagesVideo(request: ComposeImagesVideoRequest, observer?: VideoObserver) {
  if (!request.image_ids.length) throw new Error('请至少选择 1 张商品图片')
  if (request.image_ids.length > 12) throw new Error('最多选择 12 张商品图片')
  if (new Set(request.image_ids).size !== request.image_ids.length) throw new Error('所选商品图片重复')
  if (request.audio_mode === 'replace_bgm' && !request.bgm_id?.trim()) {
    throw new Error('请先选择背景音乐')
  }
  const payload: Record<string, unknown> = {
    product_id: request.product_id,
    image_ids: request.image_ids,
  }
  if (request.parent_id) payload.parent_id = request.parent_id
  if (request.image_crops?.length) payload.image_crops = request.image_crops
  if (request.aspect_ratio) payload.aspect_ratio = request.aspect_ratio
  if (request.seconds_per_image !== undefined) payload.seconds_per_image = request.seconds_per_image
  if (request.transition) payload.transition = request.transition
  if (request.motion) payload.motion = request.motion
  if (request.fit_mode) payload.fit_mode = request.fit_mode
  if (request.audio_mode) payload.audio_mode = request.audio_mode
  if (request.audio_mode === 'replace_bgm' && request.bgm_id?.trim()) payload.bgm_id = request.bgm_id.trim()
  if (request.title_overlay?.trim()) payload.title_overlay = request.title_overlay.trim()
  if (request.subtitles?.length) {
    const cleaned = request.subtitles.filter(item => item.text.trim().length > 0)
    if (cleaned.length) payload.subtitles = cleaned
  }
  if (request.filename?.trim()) payload.filename = request.filename.trim()
  return completedVideo(request.product_id, (await apiClient.post<VideoPoolResult>('/api/video-pool/compose-images', payload)).data, observer)
}

export async function removeVideo(productId: string, id: string) {
  return (await apiClient.post<VideoPoolResult>('/api/video-pool/remove', { product_id: productId, video_id: id })).data
}

export async function loadVideoBgmLibrary() {
  return (await apiClient.get<VideoBgmLibraryResult>('/api/business-queries/video.bgm_library')).data
}

async function uploadBgmTo(endpoint: string, file: File) {
  if (!allowedBgmPattern.test(file.name) || !file.size || file.size > maxBgmBytes) {
    throw new Error('请选择不超过 20 MB 的 MP3 / M4A / WAV / AAC / OGG / FLAC 音频')
  }
  return (await apiClient.post<VideoBgmLibraryResult>(endpoint, file, {
    headers: {
      'Content-Type': file.type && file.type.startsWith('audio/') ? file.type : 'application/octet-stream',
      'X-Bgm-Filename': encodeURIComponent(file.name),
    },
  })).data
}

export async function uploadVideoBgm(file: File) {
  return uploadBgmTo('/api/video-bgm/upload', file)
}

export async function removeVideoBgm(bgmId: string) {
  return (await apiClient.post<VideoBgmLibraryResult>('/api/video-bgm/remove', { bgm_id: bgmId })).data
}

export async function uploadBuiltinVideoBgm(file: File) {
  return uploadBgmTo('/api/video-bgm/builtin/upload', file)
}

export async function removeBuiltinVideoBgm(bgmId: string) {
  return (await apiClient.post<VideoBgmLibraryResult>('/api/video-bgm/builtin/remove', { bgm_id: bgmId })).data
}
