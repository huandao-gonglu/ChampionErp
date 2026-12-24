/**
 * 基于浏览器本地 PP-OCRv6 Tiny 引擎逐帧识别视频硬字幕，聚类外接矩形并合并连续时间轴。
 * 完全本地运行，零额外 API 费用。
 */
import { createReader } from '@/ocr/engine'
import { MAX_VIDEO_SUBTITLES } from './videoTimeline'
import type { BackendOcrLine } from '@/types/workflow.generated'

export interface NormalizedRect {
  x: number
  y: number
  w: number
  h: number
}

export interface DetectedSubtitleSegment {
  sourceText: string
  startSec: number
  endSec: number
  x: number
  y: number
  w: number
  h: number
  confidence: number
}

export interface VideoOcrProgress {
  phase: 'loading' | 'scanning'
  done: number
  total: number
}

export interface FrameTextCluster {
  text: string
  normText: string
  score: number
  x: number
  y: number
  w: number
  h: number
}

export interface FrameSample {
  timeSec: number
  clusters: FrameTextCluster[]
}

const CJK_RE = /[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/
const PUNCT_SPACE_RE = /[\s\p{P}\p{S}]+/gu
export const VIDEO_OCR_VERSION = 'pp-ocrv6-tiny-video-1'

export class SubtitleOverflow extends Error {
  constructor(readonly segments: DetectedSubtitleSegment[]) {
    super(`识别到 ${segments.length} 段中文字幕，超过 ${MAX_VIDEO_SUBTITLES} 段上限。请缩小识别区域后重试。`)
  }
}

export function normalizeSubtitleKey(text: string): string {
  return String(text || '')
    .trim()
    .toLowerCase()
    .replace(PUNCT_SPACE_RE, '')
}

/** 计算两段文本的字符级 Sørensen–Dice 相似度，用于抑制相邻帧 OCR 1~2 字抖动。 */
export function textSimilarity(a: string, b: string): number {
  const na = normalizeSubtitleKey(a)
  const nb = normalizeSubtitleKey(b)
  if (!na || !nb) return 0
  if (na === nb) return 1
  if (na.length === 1 || nb.length === 1) {
    return na.includes(nb) || nb.includes(na) ? 0.8 : 0
  }
  const bigrams = (s: string) => {
    const counts = new Map<string, number>()
    for (let i = 0; i < s.length - 1; i++) {
      const g = s.slice(i, i + 2)
      counts.set(g, (counts.get(g) || 0) + 1)
    }
    return counts
  }
  const ba = bigrams(na)
  const bb = bigrams(nb)
  let overlap = 0
  for (const [gram, countA] of ba) {
    const countB = bb.get(gram) || 0
    overlap += Math.min(countA, countB)
  }
  return (2 * overlap) / (na.length - 1 + nb.length - 1)
}

function clamp01(v: number) {
  return Math.max(0, Math.min(1, v))
}

function round4(v: number) {
  return Number(v.toFixed(4))
}

function polyToNormalizedRect(
  poly: number[][],
  canvasW: number,
  canvasH: number,
  roi: NormalizedRect,
): NormalizedRect | null {
  if (!poly.length || canvasW <= 0 || canvasH <= 0) return null
  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  for (const pt of poly) {
    const px = pt[0]
    const py = pt[1]
    if (typeof px !== 'number' || typeof py !== 'number') continue
    if (px < minX) minX = px
    if (py < minY) minY = py
    if (px > maxX) maxX = px
    if (py > maxY) maxY = py
  }
  if (!Number.isFinite(minX) || maxX <= minX || maxY <= minY) return null
  const lx1 = clamp01(minX / canvasW)
  const ly1 = clamp01(minY / canvasH)
  const lx2 = clamp01(maxX / canvasW)
  const ly2 = clamp01(maxY / canvasH)
  const x = clamp01(roi.x + lx1 * roi.w)
  const y = clamp01(roi.y + ly1 * roi.h)
  const w = clamp01(roi.x + lx2 * roi.w) - x
  const h = clamp01(roi.y + ly2 * roi.h) - y
  if (w < 0.015 || h < 0.012) return null
  return { x, y, w, h }
}

/**
 * 从单帧 OCR 结果中过滤中文字幕行，并将同一视觉区域的多行字幕聚合成外接矩形块。
 */
export function extractFrameClusters(
  lines: BackendOcrLine[],
  canvasW: number,
  canvasH: number,
  roi: NormalizedRect = { x: 0, y: 0, w: 1, h: 1 },
  options: { cjkOnly?: boolean; minScore?: number } = {},
): FrameTextCluster[] {
  const cjkOnly = options.cjkOnly ?? true
  const minScore = options.minScore ?? 0.55

  const cjkBoxes: Array<{ text: string; score: number; rect: NormalizedRect }> = []
  const latinBoxes: Array<{ text: string; score: number; rect: NormalizedRect }> = []
  for (const line of lines) {
    const text = String(line.text || '').trim()
    if (!text) continue
    if ((line.score ?? 1) < minScore) continue
    const rect = polyToNormalizedRect(line.poly || [], canvasW, canvasH, roi)
    if (!rect) continue
    // 剔除高度超过画面 28% 的异常巨框（多为商品轮廓/花纹误检，不可能是单行字幕）
    if (rect.h > 0.28) continue
    if (!cjkOnly || CJK_RE.test(text)) {
      cjkBoxes.push({ text, score: Number(line.score ?? 0.9), rect })
    } else if (rect.h <= 0.16 && text.length <= 24) {
      latinBoxes.push({ text, score: Number(line.score ?? 0.9), rect })
    }
  }
  if (!cjkBoxes.length) return []

  // 按从上到下、从左到右排序，便于同句多行字幕按阅读顺序拼接
  cjkBoxes.sort((a, b) => {
    const dy = a.rect.y - b.rect.y
    if (Math.abs(dy) > Math.min(a.rect.h, b.rect.h) * 0.6) return dy
    return a.rect.x - b.rect.x
  })

  const groups: Array<{
    items: typeof cjkBoxes
    x1: number
    y1: number
    x2: number
    y2: number
    maxLineH: number
  }> = []

  for (const box of cjkBoxes) {
    const bx1 = box.rect.x
    const by1 = box.rect.y
    const bx2 = bx1 + box.rect.w
    const by2 = by1 + box.rect.h

    let matched: (typeof groups)[number] | undefined
    for (const g of groups) {
      const vertGap = Math.max(0, by1 - g.y2, g.y1 - by2)
      const horizOverlap = Math.min(bx2, g.x2) - Math.max(bx1, g.x1)
      const horizGap = Math.max(0, bx1 - g.x2, g.x1 - bx2)
      const minH = Math.min(box.rect.h, g.maxLineH)
      const sameRow = Math.abs((by1 + by2) / 2 - (g.y1 + g.y2) / 2) <= minH * 0.65
      const stackedClose = vertGap <= minH * 1.35 && horizOverlap > -0.08
      if ((sameRow && horizGap <= 0.14) || stackedClose) {
        matched = g
        break
      }
    }

    if (matched) {
      matched.items.push(box)
      matched.x1 = Math.min(matched.x1, bx1)
      matched.y1 = Math.min(matched.y1, by1)
      matched.x2 = Math.max(matched.x2, bx2)
      matched.y2 = Math.max(matched.y2, by2)
      matched.maxLineH = Math.max(matched.maxLineH, box.rect.h)
    } else {
      groups.push({ items: [box], x1: bx1, y1: by1, x2: bx2, y2: by2, maxLineH: box.rect.h })
    }
  }

  // 仅将与已识别中文字幕「严格同行、字高相近、水平紧邻」的英文/数字前缀后缀（如 TPE、304、100%）吸附并入字幕框；
  // 绝不允许商品本体上的误检大框纵向并入字幕框。
  for (const token of latinBoxes) {
    const tx1 = token.rect.x
    const ty1 = token.rect.y
    const tx2 = tx1 + token.rect.w
    const ty2 = ty1 + token.rect.h
    const tCy = (ty1 + ty2) / 2
    for (const g of groups) {
      const rowNeighbor = g.items.find((item) => {
        const iCy = item.rect.y + item.rect.h / 2
        const heightRatio = token.rect.h / Math.max(0.005, item.rect.h)
        if (heightRatio < 0.4 || heightRatio > 1.55) return false
        if (Math.abs(tCy - iCy) > item.rect.h * 0.55) return false
        const hGap = Math.max(0, tx1 - (item.rect.x + item.rect.w), item.rect.x - tx2)
        return hGap <= 0.08
      })
      if (rowNeighbor) {
        g.items.push(token)
        g.x1 = Math.min(g.x1, tx1)
        g.y1 = Math.min(g.y1, ty1)
        g.x2 = Math.max(g.x2, tx2)
        g.y2 = Math.max(g.y2, ty2)
        break
      }
    }
  }

  return groups.map((g) => {
    // 同行空格拼，换行用 \n 拼
    const rows: Array<typeof cjkBoxes> = []
    for (const item of g.items) {
      const cy = item.rect.y + item.rect.h / 2
      const row = rows.find(r => Math.abs((r[0]!.rect.y + r[0]!.rect.h / 2) - cy) <= Math.max(item.rect.h, r[0]!.rect.h) * 0.6)
      if (row) row.push(item)
      else rows.push([item])
    }
    const text = rows
      .map(row => row.sort((a, b) => a.rect.x - b.rect.x).map(i => i.text).join(' '))
      .join('\n')
      .trim()
    const score = g.items.reduce((sum, i) => sum + i.score, 0) / g.items.length
    // 四周外扩适度背景边距，确保精准笔画抠除与跨帧对齐外圈校验完整包住原中文字笔画与描边
    const padX = Math.min(0.036, Math.max(0.02, (g.x2 - g.x1) * 0.08))
    const padY = Math.min(0.032, Math.max(0.018, (g.y2 - g.y1) * 0.28))
    const x1 = clamp01(g.x1 - padX)
    const y1 = clamp01(g.y1 - padY)
    const x2 = clamp01(g.x2 + padX)
    const y2 = clamp01(g.y2 + padY)
    return {
      text,
      normText: normalizeSubtitleKey(text),
      score,
      x: round4(x1),
      y: round4(y1),
      w: round4(Math.max(0.1, x2 - x1)),
      h: round4(Math.max(0.05, y2 - y1)),
    }
  }).filter(item => item.normText.length > 0 && (!cjkOnly || CJK_RE.test(item.text)))
}

function spatiallyClose(a: NormalizedRect, b: NormalizedRect): boolean {
  const cyA = a.y + a.h / 2
  const cyB = b.y + b.h / 2
  if (Math.abs(cyA - cyB) > Math.max(0.12, Math.max(a.h, b.h) * 1.4)) return false
  const overlapX = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x)
  return overlapX > -0.15
}

/** 仅在同位置的前后采样均为原句时容忍中间的错字，数字和型号变化仍按换句处理。 */
function isIsolatedOcrError(original: string, current: FrameTextCluster, next?: FrameSample): boolean {
  const text = current.normText
  if (Math.max(original.length, text.length) < 4 || Math.abs(original.length - text.length) > 1) return false
  if (original.replace(/\p{Script=Han}/gu, '') !== text.replace(/\p{Script=Han}/gu, '')) return false
  if (!next?.clusters.some(c => c.normText === original && spatiallyClose(current, c))) return false
  if (textSimilarity(original, text) >= 0.7) return true

  // 短句中间错一个字会同时破坏两个相邻字对，单独检查一次替换、漏字或多字。
  let i = 0
  while (i < original.length && original[i] === text[i]) i++
  if (original.length === text.length) return original.slice(i + 1) === text.slice(i + 1)
  return original.length > text.length
    ? original.slice(i + 1) === text.slice(i)
    : original.slice(i) === text.slice(i + 1)
}

/** 每段只续接相邻采样。换句后再次出现的原句必须独立成段，避免回头截断已合并的时间轴。 */
export function mergeOcrTimeline(
  samples: FrameSample[],
  stepSec: number,
  totalDuration: number,
  maxSegments = MAX_VIDEO_SUBTITLES,
): DetectedSubtitleSegment[] {
  interface Track {
    normText: string
    sourceText: string
    startSec: number
    endSec: number
    x1: number
    y1: number
    x2: number
    y2: number
    scoreSum: number
    frameCount: number
  }

  const tracks: Track[] = []
  let active: Track[] = []
  for (const [index, sample] of samples.entries()) {
    const next = samples[index + 1]
    const endSec = Math.min(totalDuration, next?.timeSec ?? sample.timeSec + stepSec)
    const continued: Track[] = []
    for (const cluster of sample.clusters) {
      const nearby = active.filter(track => spatiallyClose({
        x: track.x1, y: track.y1, w: track.x2 - track.x1, h: track.y2 - track.y1,
      }, cluster))
      const track = nearby.find(t => t.normText === cluster.normText)
        ?? nearby.find(t => isIsolatedOcrError(t.normText, cluster, next))
      if (track) {
        active.splice(active.indexOf(track), 1)
        track.endSec = endSec
        track.frameCount++
        track.scoreSum += cluster.score
        track.x1 = Math.min(track.x1, cluster.x)
        track.y1 = Math.min(track.y1, cluster.y)
        track.x2 = Math.max(track.x2, cluster.x + cluster.w)
        track.y2 = Math.max(track.y2, cluster.y + cluster.h)
        if (track.normText === cluster.normText && cluster.text.length > track.sourceText.length) {
          track.sourceText = cluster.text
        }
        continued.push(track)
      } else {
        const created: Track = {
          normText: cluster.normText,
          sourceText: cluster.text,
          startSec: sample.timeSec,
          endSec,
          x1: cluster.x,
          y1: cluster.y,
          x2: cluster.x + cluster.w,
          y2: cluster.y + cluster.h,
          scoreSum: cluster.score,
          frameCount: 1,
        }
        tracks.push(created)
        continued.push(created)
      }
    }
    active = continued
  }

  const segments: DetectedSubtitleSegment[] = []
  for (const track of tracks) {
    const avgScore = track.scoreSum / track.frameCount
    if (samples.length >= 6 && track.frameCount === 1 && track.sourceText.length <= 2 && avgScore < 0.78) continue
    const startSec = Number(track.startSec.toFixed(3))
    const endSec = Number(track.endSec.toFixed(3))
    if (endSec <= startSec) continue
    segments.push({
      sourceText: track.sourceText,
      startSec,
      endSec,
      x: round4(clamp01(track.x1)),
      y: round4(clamp01(track.y1)),
      w: round4(Math.min(1 - track.x1, Math.max(0.1, clamp01(track.x2) - clamp01(track.x1)))),
      h: round4(Math.min(1 - track.y1, Math.max(0.05, clamp01(track.y2) - clamp01(track.y1)))),
      confidence: Number(avgScore.toFixed(3)),
    })
  }
  // 二分定位换句时，一次噪声会产生多个密集样本。仅折叠被同一句包围、同位置、低置信度的单个汉字误识。
  for (let i = 1; i + 1 < segments.length; i++) {
    const before = segments[i - 1]!
    const middle = segments[i]!
    const after = segments[i + 1]!
    if (middle.endSec - middle.startSec > 0.36 || middle.startSec !== before.endSec
      || middle.endSec !== after.startSec || before.sourceText !== after.sourceText
      || middle.confidence + 0.03 >= Math.min(before.confidence, after.confidence)
      || middle.sourceText.length < 4 || middle.sourceText.length !== before.sourceText.length
      || !spatiallyClose(before, middle) || !spatiallyClose(after, middle)) continue
    const diff = [...middle.sourceText].filter((char, idx) => char !== before.sourceText[idx])
    if (diff.length !== 1 || !CJK_RE.test(diff[0]!)
      || middle.sourceText.replace(/\p{Script=Han}/gu, '') !== before.sourceText.replace(/\p{Script=Han}/gu, '')) continue
    const rows = [before, middle, after]
    const x = Math.min(...rows.map(row => row.x))
    const y = Math.min(...rows.map(row => row.y))
    segments.splice(i - 1, 3, { ...before, x, y, endSec: after.endSec,
      w: round4(Math.max(...rows.map(row => row.x + row.w)) - x),
      h: round4(Math.max(...rows.map(row => row.y + row.h)) - y),
      confidence: Number((rows.reduce((sum, row) => sum + row.confidence * (row.endSec - row.startSec), 0)
        / (after.endSec - before.startSec)).toFixed(3)) })
    i--
  }
  if (segments.length > maxSegments) throw new SubtitleOverflow(segments)
  return segments
}

/** 在帧中心读取画面，按该帧起点生成 [开始, 结束) 区间，和 FFmpeg 的帧时间比较保持一致。 */
export async function scanSubtitleTimeline(
  duration: number,
  fps: number,
  readFrame: (timeSec: number) => Promise<FrameTextCluster[]>,
  onProgress?: (progress: VideoOcrProgress) => void,
  onUnresolved?: (timeSec: number) => void,
): Promise<DetectedSubtitleSegment[]> {
  if (!Number.isFinite(fps) || fps <= 0) throw new Error('无法读取视频帧率')
  const stepSec = duration <= 40 ? 0.45 : duration <= 90 ? 0.7 : Math.max(1, duration / 90)
  const lastFrame = Math.max(0, Math.round(duration * fps) - 1)
  const frames = new Set<number>()
  for (let i = 0; i * stepSec < duration; i++) {
    frames.add(Math.min(lastFrame, Math.round(i * stepSec * fps)))
  }
  frames.add(lastFrame)

  const samples = new Map<number, FrameSample>()
  const signatures = new Map<number, string>()
  const probe = async (frame: number) => {
    const clusters = await readFrame((frame + 0.5) / fps)
    // 后端时间精度为毫秒，向上舍入会让首帧仍套用上一句的窄遮罩。
    const timeSec = Math.floor(frame * 1000 / fps) / 1000
    samples.set(frame, { timeSec, clusters })
    signatures.set(frame, clusters.map(c => c.normText).sort().join('|'))
  }

  for (const frame of frames) {
    onProgress?.({ phase: 'scanning', done: samples.size, total: frames.size })
    await probe(frame)
  }

  // 只在文字变化处二分至相邻帧。按轮次分配探测次数，避免画面噪点导致整片逐帧识别。
  const rounds = Math.ceil(Math.log2(Math.max(2, Math.ceil(stepSec * fps))))
  const maxProbes = frames.size + MAX_VIDEO_SUBTITLES * rounds
  while (samples.size < maxProbes) {
    const keys = [...samples.keys()].sort((a, b) => a - b)
    const pending: number[] = []
    for (let i = 1; i < keys.length; i++) {
      const left = keys[i - 1]!
      const right = keys[i]!
      if (right - left > 1 && signatures.get(left) !== signatures.get(right)) {
        pending.push(Math.floor((left + right) / 2))
      }
    }
    if (!pending.length) break
    const total = Math.min(maxProbes, samples.size + pending.length)
    for (const frame of pending) {
      if (samples.size >= total) break
      onProgress?.({ phase: 'scanning', done: samples.size, total })
      await probe(frame)
    }
  }
  onProgress?.({ phase: 'scanning', done: samples.size, total: samples.size })

  const keys = [...samples.keys()].sort((a, b) => a - b)
  for (let i = 1; i < keys.length; i++) {
    const left = keys[i - 1]!
    const right = keys[i]!
    if (right - left > 1 && signatures.get(left) !== signatures.get(right)) onUnresolved?.(left / fps)
  }

  // 仅跳过被同位置、同文案两帧夹住的单个空帧，不能跨过真实换句或连续空帧。
  for (const [frame, sample] of samples) {
    if (sample.clusters.length) continue
    const before = samples.get(frame - 1)?.clusters
    const after = samples.get(frame + 1)?.clusters
    if (!before?.length || before.length !== after?.length) continue
    if (before.every(a => after.some(b => a.normText === b.normText && spatiallyClose(a, b)))) {
      samples.delete(frame)
    }
  }
  return mergeOcrTimeline([...samples.values()].sort((a, b) => a.timeSec - b.timeSec), stepSec, duration)
}

function waitForEvent(target: EventTarget, eventName: string, signal: AbortSignal, timeoutMs = 15_000): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(signal.reason || new DOMException('已取消', 'AbortError'))
      return
    }
    const timer = setTimeout(() => {
      cleanup()
      reject(new Error('读取视频帧超时，请重试'))
    }, timeoutMs)
    const onDone = () => {
      cleanup()
      resolve()
    }
    const onErr = () => {
      cleanup()
      reject(new Error('无法解码视频画面，请确认视频可正常播放'))
    }
    const onAbort = () => {
      cleanup()
      reject(signal.reason || new DOMException('已取消', 'AbortError'))
    }
    const cleanup = () => {
      clearTimeout(timer)
      target.removeEventListener(eventName, onDone)
      target.removeEventListener('error', onErr)
      signal.removeEventListener('abort', onAbort)
    }
    target.addEventListener(eventName, onDone, { once: true })
    target.addEventListener('error', onErr, { once: true })
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

async function seekVideo(video: HTMLVideoElement, timeSec: number, signal: AbortSignal): Promise<void> {
  const clamped = Math.max(0, Math.min(Math.max(0, (video.duration || 0) - 0.001), timeSec))
  if (Math.abs((video.currentTime || 0) - clamped) < 0.001 && video.readyState >= 2) {
    return
  }
  const wait = waitForEvent(video, 'seeked', signal, 12_000)
  video.currentTime = clamped
  await wait
}

function canvasToBlob(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob)
      else reject(new Error('视频帧采样失败'))
    }, 'image/jpeg', 0.88)
  })
}

/**
 * 在浏览器本地逐帧扫描视频并提取带时间轴与坐标的硬字幕段。
 * 可选传入 `roi` 仅扫描用户划定的字幕区域，避免误识商品包装文字。
 */
export async function scanVideoSubtitles(
  videoSrc: string,
  options: {
    fps: number
    roi?: NormalizedRect
    signal?: AbortSignal
    onProgress?: (progress: VideoOcrProgress) => void
    onUnresolved?: (timeSec: number) => void
    sampleTimes?: number[]
  },
): Promise<DetectedSubtitleSegment[]> {
  const controller = new AbortController()
  const signal = options.signal || controller.signal
  signal.throwIfAborted()

  const roi: NormalizedRect = options.roi || { x: 0, y: 0, w: 1, h: 1 }
  options.onProgress?.({ phase: 'loading', done: 0, total: 1 })

  // 并行加载离屏视频元数据与本地 PP-OCRv6 引擎
  const video = document.createElement('video')
  video.muted = true
  video.playsInline = true
  video.preload = 'auto'
  video.crossOrigin = 'anonymous'
  video.src = videoSrc

  const videoReady = (async () => {
    if (video.readyState < 1) {
      const wait = waitForEvent(video, 'loadedmetadata', signal, 20_000)
      video.load()
      await wait
    }
    if (video.readyState < 2) {
      await waitForEvent(video, 'loadeddata', signal, 20_000)
    }
  })()

  let reader: Awaited<ReturnType<typeof createReader>> | undefined
  try {
    await videoReady
    reader = await createReader(signal)
    const duration = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0
    const vw = video.videoWidth || 0
    const vh = video.videoHeight || 0
    if (!duration || !vw || !vh) {
      throw new Error('未能读取视频时长或分辨率，请先确认视频可播放')
    }

    const sx = Math.round(roi.x * vw)
    const sy = Math.round(roi.y * vh)
    const sw = Math.max(16, Math.round(roi.w * vw))
    const sh = Math.max(16, Math.round(roi.h * vh))
    const scale = Math.min(1, 960 / Math.max(sw, sh))
    const cw = Math.max(16, Math.round(sw * scale))
    const ch = Math.max(16, Math.round(sh * scale))

    const canvas = document.createElement('canvas')
    canvas.width = cw
    canvas.height = ch
    const ctx = canvas.getContext('2d')
    if (!ctx) throw new Error('浏览器不支持画布帧采样')

    const readFrameClusters = async (t: number) => {
      signal.throwIfAborted()
      await seekVideo(video, t, signal)
      ctx.drawImage(video, sx, sy, sw, sh, 0, 0, cw, ch)
      const blob = await canvasToBlob(canvas)
      const lines = await reader!.read(blob)
      return extractFrameClusters(lines, cw, ch, roi, { cjkOnly: true, minScore: 0.55 })
    }

    if (options.sampleTimes) {
      const checks: DetectedSubtitleSegment[] = []
      for (const t of options.sampleTimes) {
        for (const cluster of await readFrameClusters(t)) {
          checks.push({ sourceText: cluster.text, startSec: t, endSec: t + 1 / options.fps,
            x: cluster.x, y: cluster.y, w: cluster.w, h: cluster.h, confidence: cluster.score })
        }
      }
      return checks
    }
    return await scanSubtitleTimeline(duration, options.fps, readFrameClusters, options.onProgress, options.onUnresolved)
  } finally {
    reader?.close()
    video.pause()
    video.src = ''
  }
}
