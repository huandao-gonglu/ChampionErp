/** 播放预览只读取缩小的当前帧及近期原始帧。所有坐标均为预览像素。 */
interface Rect { x: number, y: number, w: number, h: number }
interface Frame { width: number, height: number, data: Uint8ClampedArray }
interface Sample { rect: Rect, image: Frame, time: number, result: Uint8ClampedArray }
export type PreviewHistory = Map<string, Sample[]>

function luma(src: Frame, x: number, y: number) {
  const i = (y * src.width + x) * 4
  return (src.data[i]! + 2 * src.data[i + 1]! + src.data[i + 2]!) / 4
}

// 字幕两条反向长直边须同时出现，框内还要存在反色笔画。
function findPlate(src: Frame, box: Rect): Rect | undefined {
  const { x, y, w, h } = box
  if (h < 8 || w < 1.4 * h) return
  const left = Math.max(0, x - Math.round(w / 10))
  const right = Math.min(src.width, x + w + Math.round(w / 10))
  const top = Math.max(1, y - Math.round(h / 3))
  const bottom = Math.min(src.height - 1, y + h + Math.round(h / 3))
  const mid = y + h / 2
  for (const light of [true, false]) {
    let a = 0, b = 0, ca = 0, cb = 0
    const edge = (i: number, j: number, step: number) => {
      const inside = luma(src, i, j + step)
      const outside = luma(src, i, j - step)
      return light ? inside > 218 && inside - outside > 18 : inside < 45 && outside - inside > 18
    }
    for (let j = top; j < bottom; j++) {
      let score = 0
      for (let i = left; i < right; i++) if (edge(i, j, j < mid ? 1 : -1)) score++
      if (j < mid && score > ca) { ca = score; a = j }
      if (j >= mid && score > cb) { cb = score; b = j }
    }
    if (b - a < Math.max(6, h / 4) || b - a > 1.45 * h || Math.min(ca, cb) < w * 0.32) continue
    let x0 = right, x1 = left, ink = 0, flat = 0, count = 0, run = 0
    for (let i = left; i < right; i++) {
      if (edge(i, a, 1) && edge(i, b, -1)) {
        count++
        if (++run >= 3) { x0 = Math.min(x0, i - 2); x1 = i + 1 }
      } else run = 0
    }
    if (count < w * 0.32 || x1 <= x0) continue
    // 底条边缘与白线重叠时，根据两端笔画与白底的共同覆盖范围补足缺边。
    const inset = Math.round((b - a) / 5)
    const edgeStart = x0, edgeEnd = x1
    for (let i = left; i < right; i++) {
      if (i >= edgeStart && i < edgeEnd) continue
      let solid = 0, letters = 0
      for (let j = a + 1; j < b; j++) {
        const v = luma(src, i, j)
        if (light ? v < 75 : v > 185) letters++
        if (light ? v > 228 : v < 35) solid++
      }
      if (edgeEnd - edgeStart < w * 0.82 && letters > 0.075 * (b - a) && solid > (b - a) * 0.3) {
        x0 = Math.min(x0, i - inset)
        x1 = Math.max(x1, i + inset)
      }
    }
    // 居中字幕的一端弱化时用另一端校准，最多外扩底条高度的三分之一。
    const correction = x + x + w - x0 - x1
    if (Math.abs(correction) <= (b - a) / 3) {
      if (correction < 0) x0 += correction
      else x1 += correction
    }
    x0 = Math.max(0, x0)
    x1 = Math.min(src.width, x1)
    for (let i = x0; i < x1; i++) {
      for (let j = a + 1; j < b; j++) {
        const v = luma(src, i, j)
        if (light ? v < 100 : v > 150) ink++
        if (light ? v > 218 : v < 45) flat++
      }
    }
    const area = (b - a - 1) * (x1 - x0)
    if (ink < 0.025 * area || flat < 0.35 * area) continue
    const pad = Math.max(3, Math.min(8, Math.round((b - a) * 0.11)))
    x0 = Math.max(0, x0 - pad)
    x1 = Math.min(src.width, x1 + pad)
    a = Math.max(0, a - pad)
    b = Math.min(src.height, b + pad)
    return { x: x0, y: a, w: x1 - x0, h: b - a }
  }
}

function matchEdges(src: Frame, rect: Rect, side: boolean) {
  const { x, y, w, h } = rect
  const length = side ? h : w
  const distance = side ? w : h
  const depth = Math.min(4, side ? x : y, side ? src.width - x - w : src.height - y - h)
  if (depth < 2) return
  const margin = Math.min(side ? y : x, side ? src.height - y - h : src.width - x - w,
    Math.floor(Math.min(length * 0.8, distance * 1.2)))
  const size = length + 2 * margin
  const band = (end: boolean) => {
    const values = new Float32Array(size * 3)
    for (let j = 0; j < size; j++) {
      for (let k = 0; k < depth; k++) {
        const offset = end ? distance + k : -k - 1
        const i = 4 * ((y + (side ? j - margin : offset)) * src.width + x + (side ? offset : j - margin))
        for (let c = 0; c < 3; c++) values[3*j+c] = values[3*j+c]! + src.data[i+c]! / depth
      }
    }
    const smoothed = new Float32Array(size * 3)
    for (let i = 0; i < size; i++) {
      const l = Math.max(0, i - 2), r = Math.min(size - 1, i + 2)
      for (let j = l; j <= r; j++) {
        for (let c = 0; c < 3; c++) smoothed[3*i+c] = smoothed[3*i+c]! + values[3*j+c]! / (r - l + 1)
      }
    }
    return smoothed
  }
  const first = band(false), last = band(true)
  let cost = Infinity, zero = Infinity, shift = 0
  for (let s = -margin; s <= margin; s++) {
    let error = 0, samples = 0
    for (let i = 0; i < length; i += Math.max(1, Math.floor(length / 100))) {
      const a = (margin + i - Math.floor(s / 2)) * 3
      const b = a + 3 * s
      let diff = 0
      for (let c = 0; c < 3; c++) diff += Math.abs(first[a+c]! - last[b+c]!)
      error += Math.min(65, diff / 3)
      samples++
    }
    const score = error / samples + 1.5 * Math.abs(s) / Math.max(1, margin)
    if (s === 0) zero = score
    if (score < cost) { cost = score; shift = s }
  }
  if (cost > (side ? 24 : 14) || zero < cost + 1.2) { cost = zero; shift = 0 }
  return { first, last, cost, margin, size, shift, side }
}

type Axis = NonNullable<ReturnType<typeof matchEdges>>
function crossesPlate(vertical: Axis, side: Axis) {
  let common = 0
  const n = vertical.size - 2 * vertical.margin
  const mid = Math.floor(side.size / 2) * 3
  for (let i = 0; i < n; i++) {
    let hits = 0
    for (let c = 0; c < 3; c++) {
      const baseline = (side.first[mid+c]! + side.last[mid+c]!) / 2
      const j = (vertical.margin + i) * 3 + c
      const a = vertical.first[j]! - baseline, b = vertical.last[j]! - baseline
      if (a * b > 0 && Math.min(Math.abs(a), Math.abs(b)) > 46) hits++
    }
    if (hits >= 2) common++
  }
  return common > n * 0.18
}

function fill(rect: Rect, axis: Axis) {
  const { w, h } = rect
  const data = new Uint8ClampedArray(w * h * 4)
  const feather = Math.max(1, Math.min(3, Math.floor(h / 20)))
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const t = axis.side ? (x + 0.5) / w : (y + 0.5) / h
      const a = axis.margin + (axis.side ? y : x) - Math.round(t * axis.shift)
      const b = a + axis.shift
      const i = 4 * (y * w + x)
      const weight = a < 0 || a >= axis.size ? 1 : b < 0 || b >= axis.size ? 0 : t
      for (let c = 0; c < 3; c++) {
        data[i+c] = (axis.first[3*a+c] ?? 0) * (1 - weight) + (axis.last[3*b+c] ?? 0) * weight
      }
      data[i+3] = 255 * Math.min(1, Math.min(x + 1, w - x, y + 1, h - y) / (feather + 1))
    }
  }
  return data
}

// 在有纹理的边缘跟踪移动方向。只有邻帧中落在字幕外且背景相符的像素才能参与预览。
function borrow(src: Frame, rect: Rect, prev: Sample, pixels: Uint8ClampedArray) {
  const { x, y, w, h } = rect
  const patch = Math.min(7, Math.max(4, Math.floor(h / 6)))
  const radius = Math.min(32, Math.max(10, h))
  for (const cy of [y - patch - 1, y + h + patch + 1]) {
    if (cy < patch || cy + patch >= src.height) continue
    for (let cx = x + patch; cx < x + w - patch; cx += Math.max(2 * patch, Math.ceil(w / 6))) {
      let sum = 0, squares = 0
      const dots: number[] = []
      for (let j = -patch; j < patch; j += 2) {
        for (let i = -patch; i < patch; i += 2) {
          const v = luma(src, cx + i, cy + j)
          dots.push(v)
          sum += v
          squares += v * v
        }
      }
      if (squares / dots.length - (sum / dots.length) ** 2 < 100) continue
      let best = dots.length * 12, dx = 0, dy = 0
      const search = (ox: number, oy: number, limit: number, step: number) => {
        for (let sy = oy - limit; sy <= oy + limit; sy += step) {
          const my = cy + sy
          if (my < patch || my + patch >= src.height) continue
          for (let sx = ox - limit; sx <= ox + limit; sx += step) {
            const mx = cx + sx
            if (mx < patch || mx + patch >= src.width) continue
            const r = prev.rect
            if (mx + patch > r.x && mx - patch < r.x + r.w && my + patch > r.y && my - patch < r.y + r.h) continue
            let error = 0, k = 0
            for (let j = -patch; j < patch && error < best; j += 2) {
              for (let i = -patch; i < patch; i += 2) {
                error += Math.abs(dots[k++]! - luma(prev.image, mx + i, my + j))
              }
            }
            if (error < best) { best = error; dx = sx; dy = sy }
          }
        }
      }
      search(0, 0, radius, 3)
      search(dx, dy, 2, 1)
      if (!dx && !dy) continue
      for (let j = Math.max(y, cy - 3 * patch); j < Math.min(y + h, cy + 3 * patch); j++) {
        for (let i = Math.max(x, cx - 2 * patch); i < Math.min(x + w, cx + 2 * patch); i++) {
          const sx = i + dx, sy = j + dy, r = prev.rect
          if (sx < 0 || sy < 0 || sx >= src.width || sy >= src.height) continue
          if (sx >= r.x && sx < r.x + r.w && sy >= r.y && sy < r.y + r.h) continue
          const a = 4 * ((j - y) * w + i - x), b = 4 * (sy * src.width + sx)
          let max = 0
          for (let c = 0; c < 3; c++) max = Math.max(max, Math.abs(pixels[a+c]! - prev.image.data[b+c]!))
          if (max <= 24) for (let c = 0; c < 3; c++) pixels[a+c] = prev.image.data[b+c]!
        }
      }
    }
  }
}

function sceneChanged(a: Frame, b: Frame) {
  if (a.width !== b.width || a.height !== b.height) return true
  let diff = 0, samples = 0
  for (let i = 0; i < a.data.length; i += 4 * 157) {
    for (let c = 0; c < 3; c++) diff += Math.abs(a.data[i+c]! - b.data[i+c]!)
    samples++
  }
  return diff > 32 * samples * 3
}

export function samplePlate(src: Frame, box: Rect, time: number, history: PreviewHistory, key: string) {
  let recent = history.get(key) ?? []
  const prev = recent.at(-1)
  if (prev && (time < prev.time || time - prev.time > 0.15 || sceneChanged(src, prev.image))) recent = []
  let rect = findPlate(src, box)
  if (!rect) { history.delete(key); return }
  const last = recent.at(-1)
  if (last && Math.abs(last.rect.y - rect.y) <= 2 && Math.abs(last.rect.h - rect.h) <= 3 &&
      rect.x >= last.rect.x - 1 && rect.x + rect.w <= last.rect.x + last.rect.w + 1 &&
      last.rect.w - rect.w < box.w * 0.15) rect = last.rect
  const vertical = matchEdges(src, rect, false)
  const side = matchEdges(src, rect, true)
  const axis = side && (!vertical || (side.cost < 24 && side.cost + 1 < vertical.cost && !crossesPlate(vertical, side)))
    ? side : vertical
  if (!axis) return
  const result = fill(rect, axis)
  if (last && time > last.time) {
    borrow(src, rect, recent[0]!, result)
    if (rect === last.rect) {
      for (let i = 0; i < result.length; i += 4) {
        let delta = 0
        for (let c = 0; c < 3; c++) delta = Math.max(delta, Math.abs(last.result[i+c]! - result[i+c]!))
        if (delta < 14) for (let c = 0; c < 3; c++) result[i+c] = last.result[i+c]! * 0.35 + result[i+c]! * 0.65
      }
    }
  }
  if (time === last?.time) recent.pop()
  history.set(key, [...recent.slice(-3), { image: src, rect, time, result }])
  return { rect, result }
}
