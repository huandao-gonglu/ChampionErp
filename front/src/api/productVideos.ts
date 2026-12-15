import type { BackendVideoAsset } from '@/types/workflow'
import { apiClient } from './client'

export type VideoAudioMode = 'keep' | 'mute' | 'replace_bgm'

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

export function videoUpload(file: File, productId: string, audioMode: VideoAudioMode = 'keep', bgmId = '') {
  if (!/\.mp4$/i.test(file.name) || !file.size || file.size > 100_000_000) throw new Error('请选择不超过 100 MB 的 MP4 视频')
  if (audioMode === 'replace_bgm' && !bgmId.trim()) throw new Error('请先选择背景音乐')
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
  let offset = 0
  return async (signal: AbortSignal, progress: (n: number) => void): Promise<VideoPoolResult> => {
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
      if (audioMode === 'replace_bgm' && bgmId.trim()) {
        headers['X-Video-Bgm-Id'] = encodeURIComponent(bgmId.trim())
      }
      const result = await apiClient.post<VideoPoolResult & { offset?: number }>(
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
      if (end === file.size && data.video_id && data.video_pool) return data
      if (end === file.size || data.offset !== end) throw new Error('视频上传未完成，请重新选择文件')
      offset = end
    }
    throw new Error('未收到视频上传结果')
  }
}

export async function importSourceVideo(productId: string, sourceUrl: string, audioMode: VideoAudioMode = 'keep', bgmId = '') {
  if (audioMode === 'replace_bgm' && !bgmId.trim()) throw new Error('请先选择背景音乐')
  const payload: Record<string, string> = {
    product_id: productId,
    source_url: sourceUrl,
    audio_mode: audioMode,
  }
  if (audioMode === 'replace_bgm' && bgmId.trim()) payload.bgm_id = bgmId.trim()
  return (await apiClient.post<VideoPoolResult>('/api/video-pool/import-source', payload)).data
}

export async function reprocessPoolVideo(productId: string, videoId: string, audioMode: 'mute' | 'replace_bgm', bgmId = '') {
  if (audioMode === 'replace_bgm' && !bgmId.trim()) throw new Error('请先选择背景音乐')
  const payload: Record<string, string> = {
    product_id: productId,
    video_id: videoId,
    audio_mode: audioMode,
  }
  if (audioMode === 'replace_bgm' && bgmId.trim()) payload.bgm_id = bgmId.trim()
  return (await apiClient.post<VideoPoolResult>('/api/video-pool/reprocess', payload)).data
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
