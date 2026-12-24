import type { DetectedSubtitleSegment } from '@/utils/videoSubtitleOcr'

export interface VideoIssue {
  time: number
  reason: string
}

export function classifySubtitles(segments: DetectedSubtitleSegment[], duration: number, issues: VideoIssue[]) {
  const trusted: number[] = []
  const excluded: number[] = []
  for (const [index, segment] of segments.entries()) {
    const { startSec, endSec, sourceText, x, y, w, h, confidence } = segment
    const span = endSec - startSec
    const center = y + h / 2
    const similar = segments.filter((other) =>
      Math.abs(other.y + other.h / 2 - center) <= Math.max(0.055, h * 0.8)
      && other.sourceText !== sourceText
      && (other.startSec >= endSec || other.endSec <= startSec))
    const staticText = span > duration * 0.78 && !similar.length
    const contact = /(?:微信|扫码|淘宝|电话|联系|客服|品牌|型号[:：]|二维码|1[3-9]\d{9}|www\.|@)/i.test(sourceText)
    if (contact || (staticText && (center < 0.3 || Math.abs(x + w / 2 - 0.5) > 0.25))) {
      excluded.push(index)
      continue
    }
    let reason = ''
    if (w * h > 0.22 || h > 0.27) reason = '文字区域过大'
    else if (staticText || !similar.length) reason = '无法区分固定包装字和讲解字幕'
    else if (confidence < 0.72 || span < 0.095) reason = '识别置信度低或时段过短'
    else if (Math.abs(x + w / 2 - 0.5) > 0.29 || center < 0.18) reason = '疑似画面边角标识'
    if (reason) issues.push({ time: startSec, reason })
    else trusted.push(index)
  }
  if (excluded.length && !trusted.length && !issues.length) {
    issues.push({ time: segments[excluded[0]!]!.startSec, reason: '只识别到静态文字或联系方式，请核对原片' })
  }
  return { trusted, excluded }
}
