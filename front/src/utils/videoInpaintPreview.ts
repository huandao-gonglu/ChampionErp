import { samplePlate, type PreviewHistory } from './videoInpaintSampling'

export interface PreviewInpaintBox {
  x: number
  y: number
  w: number
  h: number
  mosaicBlock?: number
}

let scratchCanvas: HTMLCanvasElement | null = null
const histories = new WeakMap<HTMLCanvasElement, PreviewHistory>()

function getScratchCanvas(w: number, h: number): HTMLCanvasElement | null {
  if (typeof document === 'undefined') return null
  if (!scratchCanvas) scratchCanvas = document.createElement('canvas')
  if (scratchCanvas.width !== w) scratchCanvas.width = w
  if (scratchCanvas.height !== h) scratchCanvas.height = h
  return scratchCanvas
}

function pingpong(d: number, span: number): number {
  if (span <= 1) return 0
  const period = 2 * (span - 1)
  const r = d % period
  return r < span ? r : period - r
}

/**
 * 在预览叠层 Canvas 上对当前激活的 `inpaint` 区域实时做背景纹理擦除预览。
 * 在无 Canvas 上下文（如 jsdom 单测）或视频帧未就绪时静默跳过。
 */
export function renderInpaintPreviewCanvas(
  canvas: HTMLCanvasElement | null,
  video: HTMLVideoElement | null,
  boxes: PreviewInpaintBox[],
  clipStart = 0,
): void {
  if (!canvas || (!boxes.length && !canvas.hasAttribute('width'))) return
  let ctx: CanvasRenderingContext2D | null = null
  try {
    ctx = canvas.getContext('2d')
  } catch {
    return
  }
  if (!ctx) return

  if (!video || !boxes.length || video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
    histories.delete(canvas)
    if (canvas.width > 0 && canvas.height > 0) {
      ctx.clearRect(0, 0, canvas.width, canvas.height)
    }
    return
  }

  const vw = video.videoWidth
  const vh = video.videoHeight
  const hasInpaint = boxes.some(box => !box.mosaicBlock)
  const scale = Math.min(1, (hasInpaint ? 640 : 420) / Math.max(vw, vh))
  const cw = Math.max(32, Math.round(vw * scale))
  const ch = Math.max(32, Math.round(vh * scale))
  if (canvas.width !== cw || canvas.height !== ch) {
    canvas.width = cw
    canvas.height = ch
  }
  ctx.clearRect(0, 0, cw, ch)

  const scratch = getScratchCanvas(cw, ch)
  if (!scratch) return
  let sctx: CanvasRenderingContext2D | null = null
  try {
    sctx = scratch.getContext('2d', { willReadFrequently: true })
  } catch {
    return
  }
  if (!sctx) return

  try {
    sctx.drawImage(video, 0, 0, cw, ch)
  } catch {
    return
  }

  // 马赛克会复用临时画布左上角，须在所有纹理采样完成后执行。
  const ordered = [...boxes].sort((a, b) => Number(!!a.mosaicBlock) - Number(!!b.mosaicBlock))
  // 相同视频和选区的最近四帧按画布隔离；拖动、跳转和切回原片均不能复用旧区域。
  const history: PreviewHistory = histories.get(canvas) ?? new Map()
  const active = new Set<string>()
  let frame: ImageData | undefined
  if (hasInpaint) {
    try { frame = sctx.getImageData(0, 0, cw, ch) } catch { return }
  }
  histories.set(canvas, history)
  for (const box of ordered) {
    if (box.mosaicBlock) {
      // 与导出端一样按原视频像素确定格数，缩小采样后用最近邻放大。
      const cols = Math.max(2, Math.floor(box.w * vw / box.mosaicBlock))
      const rows = Math.max(2, Math.floor(box.h * vh / box.mosaicBlock))
      ctx.save()
      ctx.imageSmoothingEnabled = false
      sctx.drawImage(video, box.x * vw, box.y * vh, box.w * vw, box.h * vh, 0, 0, cols, rows)
      ctx.drawImage(scratch, 0, 0, cols, rows, box.x * cw, box.y * ch, box.w * cw, box.h * ch)
      ctx.restore()
      continue
    }
    if (frame) {
      const key = [video.currentSrc || video.src, clipStart, box.x, box.y, box.w, box.h].join(',')
      active.add(key)
      const sampled = samplePlate(frame, {
        x: Math.round(box.x * cw), y: Math.round(box.y * ch),
        w: Math.round(box.w * cw), h: Math.round(box.h * ch),
      }, video.currentTime, history, key)
      if (sampled) {
        const { rect, result } = sampled
        const patch = ctx.createImageData(rect.w, rect.h)
        patch.data.set(result)
        ctx.putImageData(patch, rect.x, rect.y)
        continue
      }
    }
    // 仅适度微扩吃掉字幕底条 1~2px 暗边，并严格设上限防止大块区域溢画到框外
    const padX = Math.min(10, Math.max(4, Math.round(box.w * cw * 0.04)))
    const padY = Math.min(6, Math.max(2, Math.round(box.h * ch * 0.1)))
    const bx0 = Math.max(0, Math.round(box.x * cw) - padX)
    const by0 = Math.max(0, Math.round(box.y * ch) - padY)
    const bx1 = Math.min(cw, Math.round((box.x + box.w) * cw) + padX)
    const by1 = Math.min(ch, Math.round((box.y + box.h) * ch) + padY)
    const bw = bx1 - bx0
    const bh = by1 - by0
    if (bw < 6 || bh < 6) continue

    const bandH = Math.max(6, Math.min(14, Math.round(bh * 0.45)))
    const sy0 = Math.max(0, by0 - bandH)
    const sy1 = Math.min(ch, by1 + bandH)
    const sh = sy1 - sy0

    let imgData: ImageData
    try {
      imgData = sctx.getImageData(bx0, sy0, bw, sh)
    } catch {
      return
    }
    const src = imgData.data
    const out = new Uint8ClampedArray(src)
    const topAvail = by0 - sy0
    const botAvail = sy1 - by1

    // 1. 计算每列上下干净带的平均色，并在水平方向做 9px 窗口平滑消除竖纹
    const rawTop = new Float32Array(bw * 3)
    const rawBot = new Float32Array(bw * 3)
    const rawStd = new Float32Array(bw)

    for (let x = 0; x < bw; x++) {
      let tr = 0, tg = 0, tb = 0, tc = 0
      let br = 0, bg = 0, bb = 0, bc = 0
      if (topAvail >= 2) {
        const yStart = Math.max(0, topAvail - 8)
        for (let y = yStart; y < topAvail; y++) {
          const p = (y * bw + x) * 4
          tr += src[p]!; tg += src[p + 1]!; tb += src[p + 2]!
          tc++
        }
      }
      if (botAvail >= 2) {
        const yEnd = Math.min(sh, (by1 - sy0) + 8)
        for (let y = by1 - sy0; y < yEnd; y++) {
          const p = (y * bw + x) * 4
          br += src[p]!; bg += src[p + 1]!; bb += src[p + 2]!
          bc++
        }
      }
      if (tc === 0 && bc === 0) continue
      const mtr = tc ? tr / tc : br / bc
      const mtg = tc ? tg / tc : bg / bc
      const mtb = tc ? tb / tc : bb / bc
      const mbr = bc ? br / bc : mtr
      const mbg = bc ? bg / bc : mtg
      const mbb = bc ? bb / bc : mtb
      rawTop[x * 3] = mtr; rawTop[x * 3 + 1] = mtg; rawTop[x * 3 + 2] = mtb
      rawBot[x * 3] = mbr; rawBot[x * 3 + 1] = mbg; rawBot[x * 3 + 2] = mbb

      // 估算背景纹理波动幅度，平滑蓝底/纯色不叠颗粒，雪地/水泥保留颗粒感
      let varSum = 0
      let varCnt = 0
      if (tc > 0) {
        const yStart = Math.max(0, topAvail - 8)
        for (let y = yStart; y < topAvail; y++) {
          const p = (y * bw + x) * 4
          const dl = (src[p]! - mtr) * 0.3 + (src[p + 1]! - mtg) * 0.59 + (src[p + 2]! - mtb) * 0.11
          varSum += dl * dl
          varCnt++
        }
      }
      if (bc > 0) {
        const yEnd = Math.min(sh, (by1 - sy0) + 8)
        for (let y = by1 - sy0; y < yEnd; y++) {
          const p = (y * bw + x) * 4
          const dl = (src[p]! - mbr) * 0.3 + (src[p + 1]! - mbg) * 0.59 + (src[p + 2]! - mbb) * 0.11
          varSum += dl * dl
          varCnt++
        }
      }
      rawStd[x] = varCnt > 0 ? Math.sqrt(varSum / varCnt) : 0
    }

    const smTop = new Float32Array(bw * 3)
    const smBot = new Float32Array(bw * 3)
    const halfK = 5
    for (let x = 0; x < bw; x++) {
      const x0 = Math.max(0, x - halfK)
      const x1 = Math.min(bw - 1, x + halfK)
      const cnt = x1 - x0 + 1
      let r1 = 0, g1 = 0, b1 = 0, r2 = 0, g2 = 0, b2 = 0
      for (let k = x0; k <= x1; k++) {
        r1 += rawTop[k * 3]!; g1 += rawTop[k * 3 + 1]!; b1 += rawTop[k * 3 + 2]!
        r2 += rawBot[k * 3]!; g2 += rawBot[k * 3 + 1]!; b2 += rawBot[k * 3 + 2]!
      }
      smTop[x * 3] = r1 / cnt; smTop[x * 3 + 1] = g1 / cnt; smTop[x * 3 + 2] = b1 / cnt
      smBot[x * 3] = r2 / cnt; smBot[x * 3 + 1] = g2 / cnt; smBot[x * 3 + 2] = b2 / cnt
    }

    // 2. 逐像素填充（平滑垂直过渡色 + 2D 镜像零均值纹理 + 柔边羽化；大高框自动衰减重复纹理避免搓衣板条纹）
    const ry0 = by0 - sy0
    const ry1 = by1 - sy0
    const feather = Math.max(2, Math.min(6, Math.round(Math.min(bw, bh) * 0.12)))
    const heightDamp = bh <= 36 ? 1 : Math.max(0.12, 36 / bh)
    for (let y = ry0; y < ry1; y++) {
      const t = (y - ry0 + 1) / (bh + 1)
      const dyEdge = Math.min(y - ry0, ry1 - 1 - y)
      const ay = dyEdge < feather ? (dyEdge + 1) / (feather + 1) : 1
      const topSrcY = topAvail >= 3 ? topAvail - 1 - pingpong(y - ry0, Math.min(topAvail, 10)) : -1
      const botSrcY = botAvail >= 3 ? ry1 + pingpong(ry1 - 1 - y, Math.min(botAvail, 10)) : -1

      for (let x = 0; x < bw; x++) {
        const dxEdge = Math.min(x, bw - 1 - x)
        const ax = dxEdge < feather ? (dxEdge + 1) / (feather + 1) : 1
        const alpha = ay * ax

        const tr = smTop[x * 3]!, tg = smTop[x * 3 + 1]!, tb = smTop[x * 3 + 2]!
        const br = smBot[x * 3]!, bg = smBot[x * 3 + 1]!, bb = smBot[x * 3 + 2]!
        let fr = tr * (1 - t) + br * t
        let fg = tg * (1 - t) + bg * t
        let fb = tb * (1 - t) + bb * t

        const texW = Math.max(0, Math.min(0.82, (rawStd[x]! - 4) / 14)) * heightDamp
        if (texW > 0.02) {
          let hr = 0, hg = 0, hb = 0
          if (topSrcY >= 0 && botSrcY >= 0) {
            const pt = (topSrcY * bw + x) * 4
            const pb = (botSrcY * bw + x) * 4
            hr = (src[pt]! - rawTop[x * 3]!) * (1 - t) + (src[pb]! - rawBot[x * 3]!) * t
            hg = (src[pt + 1]! - rawTop[x * 3 + 1]!) * (1 - t) + (src[pb + 1]! - rawBot[x * 3 + 1]!) * t
            hb = (src[pt + 2]! - rawTop[x * 3 + 2]!) * (1 - t) + (src[pb + 2]! - rawBot[x * 3 + 2]!) * t
          } else if (botSrcY >= 0) {
            const pb = (botSrcY * bw + x) * 4
            hr = src[pb]! - rawBot[x * 3]!; hg = src[pb + 1]! - rawBot[x * 3 + 1]!; hb = src[pb + 2]! - rawBot[x * 3 + 2]!
          } else if (topSrcY >= 0) {
            const pt = (topSrcY * bw + x) * 4
            hr = src[pt]! - rawTop[x * 3]!; hg = src[pt + 1]! - rawTop[x * 3 + 1]!; hb = src[pt + 2]! - rawTop[x * 3 + 2]!
          }
          fr += hr * texW
          fg += hg * texW
          fb += hb * texW
        }

        const idx = (y * bw + x) * 4
        out[idx] = Math.max(0, Math.min(255, Math.round(src[idx]! * (1 - alpha) + fr * alpha)))
        out[idx + 1] = Math.max(0, Math.min(255, Math.round(src[idx + 1]! * (1 - alpha) + fg * alpha)))
        out[idx + 2] = Math.max(0, Math.min(255, Math.round(src[idx + 2]! * (1 - alpha) + fb * alpha)))
        out[idx + 3] = Math.round(255 * alpha)
      }
    }

    // 仅把擦除的中心带写回叠层 Canvas（上下干净采样带设透明，绝不覆盖原视频清晰区）
    const patch = ctx.createImageData(bw, bh)
    for (let y = 0; y < bh; y++) {
      const srcRow = (ry0 + y) * bw * 4
      const dstRow = y * bw * 4
      patch.data.set(out.subarray(srcRow, srcRow + bw * 4), dstRow)
    }
    ctx.putImageData(patch, bx0, by0)
  }
  for (const key of history.keys()) if (!active.has(key)) history.delete(key)
}
