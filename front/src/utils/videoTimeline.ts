import type { VideoSegment } from '@/api/productVideos'

export const MAX_VIDEO_SEGMENTS = 60
export const MAX_VIDEO_SUBTITLES = 60

export interface TimelineClip extends VideoSegment {
  offset: number
  length: number
}

/** 剪辑点始终按帧保存，只有播放器及字幕/遮罩接口使用秒。 */
export function placeSegments(ranges: VideoSegment[]): TimelineClip[] {
  let offset = 0
  return ranges.map(({ start_frame, end_frame }) => {
    const length = end_frame - start_frame
    const clip = { start_frame, end_frame, length, offset }
    offset += length
    return clip
  })
}

export function validSegments(items: VideoSegment[], frames: number) {
  return Array.isArray(items) && items.length <= MAX_VIDEO_SEGMENTS && items.every((item, i) =>
    Number.isInteger(item?.start_frame) && Number.isInteger(item?.end_frame) &&
    item.start_frame >= (items[i - 1]?.end_frame ?? 0) && item.end_frame > item.start_frame && item.end_frame <= frames)
}

export function outputClip(clips: TimelineClip[], frame: number) {
  return clips.findIndex(c => frame < c.offset + c.length - 1e-6)
}

export function toSourceTime(clips: TimelineClip[], seconds: number, fps: number) {
  const clip = clips[outputClip(clips, seconds * fps)]
  return clip ? seconds + (clip.start_frame - clip.offset) / fps : clips[clips.length - 1]!.end_frame / fps
}

/** 原片中被移除的时间都映射到接缝，跨接缝的区间自动收短。 */
export function toEditedTime(clips: TimelineClip[], seconds: number, fps: number) {
  const source = seconds * fps
  let frames = 0
  for (const clip of clips) {
    if (source < clip.start_frame) break
    frames = clip.offset + Math.min(clip.length, source - clip.start_frame)
  }
  return frames / fps
}

export function projectSpan(clips: TimelineClip[], fps: number, start: number, end: number) {
  // 识别结果向下取整到毫秒。先还原贴近帧边界的时刻，避免切口留下 1 毫秒的残段。
  const boundary = (seconds: number) => {
    const nearest = Math.round(seconds * fps) / fps
    const time = Math.abs(nearest - seconds) < 0.001 ? nearest : seconds
    return Math.floor(toEditedTime(clips, time, fps) * 1000 + 1e-6) / 1000
  }
  const startSec = boundary(start)
  const endSec = boundary(end)
  return endSec > startSec ? { startSec, endSec } : null
}

export function removeInterval<T extends { start_sec?: number | null, end_sec?: number | null }>(
  items: T[], fps: number, frames: number, removed: TimelineClip,
): T[] {
  const remaining = placeSegments([
    { start_frame: 0, end_frame: removed.offset },
    { start_frame: removed.offset + removed.length, end_frame: frames },
  ].filter(c => c.end_frame > c.start_frame))
  return items.flatMap(item => {
    const span = projectSpan(remaining, fps, item.start_sec ?? 0, item.end_sec ?? frames / fps)
    if (!span) return []
    return [{
      ...item,
      start_sec: item.start_sec == null ? null : span.startSec,
      end_sec: item.end_sec == null ? null : span.endSec,
    }]
  })
}
