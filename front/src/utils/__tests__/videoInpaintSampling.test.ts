import { describe, expect, it } from 'vitest'
import { samplePlate, type PreviewHistory } from '../videoInpaintSampling'

const box = { x: 35, y: 50, w: 170, h: 60 }
const width = 240, height = 160

function scene(foreground = false, panel = true) {
  const data = new Uint8ClampedArray(width * height * 4)
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      let color = [82, 182, 244]
      if (!foreground && y >= 63 + x * 0.13) color = [215, 217, 206]
      if (foreground && x >= 82 && x < 160) color = [28, 46, 56]
      if (panel && x >= 45 && x < 195 && y >= 64 && y < 96) {
        const ink = y > 70 && y < 90 && x % 12 < 4
        color = ink ? [0, 0, 0] : [255, 255, 255]
      }
      data.set([...color, 255], 4 * (y * width + x))
    }
  }
  return { width, height, data }
}

describe('智能补齐预览', () => {
  it('沿白底两侧的斜线续接跑道，保留底条外的画面', () => {
    const frame = scene()
    const output = samplePlate(frame, box, 0, new Map(), '取样')!
    const { rect, result } = output
    expect(rect.h).toBeLessThan(box.h)
    const truth = scene(false, false)
    let errors = 0
    for (let y = 64; y < 96; y++) {
      for (let x = 45; x < 195; x++) {
        const offset = ((y - rect.y) * rect.w + x - rect.x) * 4
        expect(result[offset + 3]).toBe(255)
        errors += Math.abs(result[offset]! - truth.data[(y * width + x) * 4]!)
      }
    }
    expect(errors / (150 * 32)).toBeLessThan(12)
    expect(frame.data).toEqual(scene().data)
  })

  it('同一深色主体贯穿上下边缘时不能被两侧的背景切断', () => {
    const { result, rect } = samplePlate(scene(true), box, 0, new Map(), '取样')!
    const offset = ((80 - rect.y) * rect.w + 120 - rect.x) * 4
    expect([...result.slice(offset, offset + 3)]).toEqual([28, 46, 56])
  })

  it('只保存近期原帧，跳转、倒放、切镜和底条消失后释放前序采样', () => {
    const history: PreviewHistory = new Map()
    for (let i = 0; i < 7; i++) samplePlate(scene(), box, i / 30, history, '取样')
    expect(history.get('取样')).toHaveLength(4)
    samplePlate(scene(), box, 1, history, '取样')
    expect(history.get('取样')).toHaveLength(1)
    samplePlate(scene(), box, 0, history, '取样')
    expect(history.get('取样')).toHaveLength(1)
    samplePlate(scene(true), box, 0.033, history, '取样')
    expect(history.get('取样')).toHaveLength(1)
    expect(samplePlate(scene(false, false), box, 0.067, history, '取样')).toBeUndefined()
    expect(history.size).toBe(0)
  })
})
