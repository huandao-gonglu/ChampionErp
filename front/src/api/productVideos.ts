import type { BackendVideoAsset } from '@/types/workflow'
import { apiClient } from './client'

export interface VideoPoolResult {
  video_pool: BackendVideoAsset[]
  updated_at: string
  video_id?: string
}

const chunkBytes = 5 * 1024 * 1024

export function videoUpload(file: File, productId: string) {
  if (!/\.mp4$/i.test(file.name) || !file.size || file.size > 100_000_000) throw new Error('请选择不超过 100 MB 的 MP4 视频')
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
  let offset = 0
  return async (signal: AbortSignal, progress: (n: number) => void): Promise<VideoPoolResult> => {
    let restarted = false
    while (offset < file.size) {
      const end = Math.min(file.size, offset + chunkBytes)
      const result = await apiClient.post<VideoPoolResult & { offset?: number }>(
        '/api/video-pool/upload', file.slice(offset, end, 'video/mp4'), {
          signal,
          headers: {
            'Content-Type': 'video/mp4',
            'X-Video-Product-Id': encodeURIComponent(productId),
            'X-Video-Filename': encodeURIComponent(file.name),
            'X-Video-Upload-Id': id,
            'X-Video-Size-Bytes': String(file.size),
            'X-Video-Offset': String(offset),
          },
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

export async function removeVideo(productId: string, id: string) {
  return (await apiClient.post<VideoPoolResult>('/api/video-pool/remove', { product_id: productId, video_id: id })).data
}
