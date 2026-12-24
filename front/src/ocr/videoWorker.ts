import { MAX_VIDEO_SUBTITLES } from '@/utils/videoTimeline'
import {
  VIDEO_OCR_VERSION, scanVideoSubtitles, SubtitleOverflow, textSimilarity,
  type DetectedSubtitleSegment, type NormalizedRect,
} from '@/utils/videoSubtitleOcr'
import { classifySubtitles, type VideoIssue } from './videoTrack'

interface ScanInput {
  fps: number
  duration: number
  roi?: NormalizedRect
  verify?: DetectedSubtitleSegment[]
}

declare global {
  interface Window {
    videoRecognition?: {
      listen: (run: (input: ScanInput) => void) => void
      progress: (percent: number) => void
      finish: (result: object) => void
    }
  }
}

const bridge = window.videoRecognition
async function run({ fps, duration, roi, verify }: ScanInput) {
  const issues: VideoIssue[] = []
  let count = 0
  if (verify) {
    const sampleTimes = verify.map(row => (row.startSec + row.endSec) / 2)
    const matches = await scanVideoSubtitles('/input.mp4', { fps, sampleTimes })
    for (const hit of matches) {
      const previous = verify.find(row => hit.startSec >= row.startSec && hit.startSec < row.endSec
        && Math.abs(hit.y - row.y) < row.h && textSimilarity(row.sourceText, hit.sourceText) > 0.45)
      if (previous) issues.push({ time: hit.startSec, reason: '抽查疑似原字残留' })
    }
    return { checks: sampleTimes, issues }
  }
  let segments: DetectedSubtitleSegment[]
  try {
    segments = await scanVideoSubtitles('/input.mp4', {
      fps, roi,
      onProgress: ({ done, total }) => {
        count = done
        bridge?.progress(Math.min(92, 8 + Math.floor(84 * done / total)))
      },
      onUnresolved: time => issues.push({ time, reason: '未精确定位换句帧' }),
    })
  } catch (error) {
    if (!(error instanceof SubtitleOverflow)) throw error
    return { version: VIDEO_OCR_VERSION, status: 'overflow', count: error.segments.length,
      segments: error.segments.slice(0, MAX_VIDEO_SUBTITLES), samples: count, trusted: [], excluded: [],
      issues: [{ time: error.segments[MAX_VIDEO_SUBTITLES]!.startSec, reason: error.message }] }
  }
  const groups = classifySubtitles(segments, duration, issues)
  return { version: VIDEO_OCR_VERSION, segments, count: segments.length, samples: count, ...groups, issues,
    status: issues.length ? 'review' : segments.length ? 'ready' : 'no_subtitles' }
}

bridge?.listen(input => {
  run(input).then(result => bridge.finish({ result }), error => bridge.finish({ error: String(error.message || '视频识别失败') }))
})
