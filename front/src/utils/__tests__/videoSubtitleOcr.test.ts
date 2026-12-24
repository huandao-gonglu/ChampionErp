import { describe, expect, it } from 'vitest'
import { extractFrameClusters, mergeOcrTimeline, scanSubtitleTimeline, textSimilarity } from '../videoSubtitleOcr'

function subtitle(text: string, x = 0.2, w = 0.6) {
  return { text, normText: text, score: 0.96, x, y: 0.74, w, h: 0.1 }
}

describe('视频硬字幕 OCR 提取与时间轴聚类', () => {
  it('按 ROI 过滤中文并聚合同句多行字幕，同行紧邻英文型号并入字幕框，跳过独立英文/低置信噪点', () => {
    const lines = [
      // 底部两行中文字幕，垂直紧邻，且左边有紧邻英文材质前缀 TPE，应一并纳入同一擦除与翻译块
      { text: 'TPE', score: 0.93, poly: [[50, 300], [92, 300], [92, 330], [50, 330]] },
      { text: '三档风速调节', score: 0.94, poly: [[100, 300], [300, 300], [300, 330], [100, 330]] },
      { text: '超长续航12小时', score: 0.92, poly: [[90, 340], [310, 340], [310, 370], [90, 370]] },
      // 商品轮廓误检的上方巨大非中文框（如黑色冰爪被误识为符号），绝不得纵向吞并到底部字幕框中
      { text: 'X8', score: 0.81, poly: [[60, 80], [340, 80], [340, 290], [60, 290]] },
      // 独立纯英文产品 Logo，应过滤
      { text: 'MINI FAN PRO', score: 0.96, poly: [[150, 80], [250, 80], [250, 100], [150, 100]] },
      // 低置信误识别，应过滤
      { text: '糊字', score: 0.31, poly: [[20, 20], [60, 20], [60, 40], [20, 40]] },
    ]
    // 假设 ROI 是原画幅的下半区域 (y=0.5..1.0)，canvas 为 400x400
    const clusters = extractFrameClusters(lines, 400, 400, { x: 0, y: 0.5, w: 1, h: 0.5 })
    expect(clusters).toHaveLength(1)
    expect(clusters[0]!.text).toBe('TPE 三档风速调节\n超长续航12小时')
    // x=50/400=0.125（包含左侧 TPE），避免只擦中文把 TPE 留在画面上
    expect(clusters[0]!.x).toBeLessThan(0.12)
    // y=300/400=0.75 在下半 ROI 映射为 0.5 + 0.75*0.5 = 0.875（略微外扩 padding）
    expect(clusters[0]!.y).toBeGreaterThan(0.84)
    expect(clusters[0]!.y).toBeLessThan(0.88)
    expect(clusters[0]!.w).toBeGreaterThan(0.6)
  })

  it('跨帧合并相同及 1 字抖动字幕，保留精确起止时间并分离上下独立字幕轨', () => {
    expect(textSimilarity('三档风速超长续航', '三档风速超长续行')).toBeGreaterThan(0.72)

    const samples = [
      {
        timeSec: 0.5,
        clusters: [
          { text: '源头工厂直供', normText: '源头工厂直供', score: 0.95, x: 0.2, y: 0.08, w: 0.6, h: 0.1 },
          { text: '三档风速超长续航', normText: '三档风速超长续航', score: 0.93, x: 0.1, y: 0.8, w: 0.8, h: 0.12 },
        ],
      },
      {
        timeSec: 1.0,
        clusters: [
          { text: '源头工厂直供', normText: '源头工厂直供', score: 0.96, x: 0.2, y: 0.08, w: 0.6, h: 0.1 },
          // 模拟单帧 OCR 1 字抖动，应归入同一条字幕
          { text: '三档风速超长续行', normText: '三档风速超长续行', score: 0.82, x: 0.1, y: 0.8, w: 0.8, h: 0.12 },
        ],
      },
      {
        timeSec: 1.5,
        clusters: [
          { text: '三档风速超长续航', normText: '三档风速超长续航', score: 0.95, x: 0.1, y: 0.8, w: 0.8, h: 0.12 },
        ],
      },
      {
        timeSec: 2.0,
        clusters: [
          { text: '静音低噪不扰眠', normText: '静音低噪不扰眠', score: 0.94, x: 0.12, y: 0.8, w: 0.76, h: 0.12 },
        ],
      },
      {
        timeSec: 2.5,
        clusters: [
          { text: '静音低噪不扰眠', normText: '静音低噪不扰眠', score: 0.95, x: 0.12, y: 0.8, w: 0.76, h: 0.12 },
        ],
      },
      {
        timeSec: 3.0,
        clusters: [
          // 单帧极短低置信噪点应被过滤
          { text: '电', normText: '电', score: 0.62, x: 0.4, y: 0.5, w: 0.1, h: 0.05 },
        ],
      },
    ]

    const segments = mergeOcrTimeline(samples, 0.5, 4.0)
    expect(segments).toHaveLength(3)
    expect(segments[0]).toMatchObject({ sourceText: '源头工厂直供', startSec: 0.5, endSec: 1.5 })
    expect(segments[1]).toMatchObject({ sourceText: '三档风速超长续航', startSec: 0.5, endSec: 2.0 })
    expect(segments[2]).toMatchObject({ sourceText: '静音低噪不扰眠', startSec: 2.0, endSec: 3.0 })
  })

  it('边界精修后同纵带相邻字幕严格首尾衔接且不重叠', () => {
    const samples = [
      { timeSec: 14.5, clusters: [{ text: '适合多种场合', normText: '适合多种场合', score: 0.95, x: 0.2, y: 0.74, w: 0.6, h: 0.08 }] },
      { timeSec: 14.9, clusters: [{ text: '适合多种场合', normText: '适合多种场合', score: 0.94, x: 0.2, y: 0.74, w: 0.6, h: 0.08 }] },
      // 前一条的结束时间等于换句时间
      { timeSec: 15.1, clusters: [{ text: '脚底圆环设计抓力强', normText: '脚底圆环设计抓力强', score: 0.96, x: 0.05, y: 0.74, w: 0.9, h: 0.08 }] },
      { timeSec: 15.5, clusters: [{ text: '脚底圆环设计抓力强', normText: '脚底圆环设计抓力强', score: 0.95, x: 0.05, y: 0.74, w: 0.9, h: 0.08 }] },
    ]
    const segments = mergeOcrTimeline(samples, 0.7, 20.0)
    expect(segments).toHaveLength(2)
    expect(segments[0]).toMatchObject({ sourceText: '适合多种场合', startSec: 14.5, endSec: 15.1 })
    expect(segments[1]).toMatchObject({ sourceText: '脚底圆环设计抓力强', startSec: 15.1, endSec: 16.2 })
  })

  it.each(['适合会种场合', '适合种场合'])('单帧误读为“%s”时保留正确文案和后续整段时间', (typo) => {
    const samples = [10.77, 11.21, 11.27, 11.32, 11.72, 12.17, 12.62].map(timeSec => ({
      timeSec,
      clusters: [timeSec === 11.27 ? subtitle(typo, 0.1, 0.8) : subtitle('适合多种场合')],
    }))
    const segments = mergeOcrTimeline(samples, 0.45, 13)
    expect(segments).toEqual([
      expect.objectContaining({ sourceText: '适合多种场合', startSec: 10.77, endSec: 13, x: 0.1, w: 0.8 }),
    ])
  })

  it('短暂换句、规格数字变化后原句再次出现时，前后各自成段', () => {
    const texts = ['适合多种场合', '安心出行', '适合多种场合', '续航时间12小时', '续航时间18小时', '续航时间12小时']
    const samples = texts.map((text, i) => ({ timeSec: i * 0.05, clusters: [subtitle(text)] }))
    const segments = mergeOcrTimeline(samples, 0.45, 0.3)
    expect(segments.map(s => s.sourceText)).toEqual(texts)
    expect(segments.map(s => s.endSec)).toEqual([0.05, 0.1, 0.15, 0.2, 0.25, 0.3])
  })

  it('按冰爪视频的真实帧号对齐首尾和换句，原字由正确宽度的框逐帧覆盖', async () => {
    const starts = [5, 83, 190, 322, 465, 567, 660, 764]
    const texts = ['不锈钢冰爪防滑鞋套', '有它在哪都不用怕滑了', '优选材质韧性足弹性强', '适合多种场合',
      '脚底圆环设计抓力强', '雪中徒步也不滑', 'TPE柔软性好不易断裂', '安心出行']
    const indexAt = (frame: number) => frame >= 821 ? -1 : starts.filter(n => n <= frame).length - 1
    const sampled = new Set<number>()
    const segments = await scanSubtitleTimeline(27.701, 30, async (t) => {
      const frame = Math.floor(t * 30)
      expect(sampled.has(frame)).toBe(false)
      sampled.add(frame)
      const index = indexAt(frame)
      if (index < 0) return []
      if (frame === 338) return [subtitle('适合会种场合')]
      return [index === 6 ? subtitle(texts[index]!, 0, 1) : subtitle(texts[index]!)]
    })
    expect(sampled.has(338)).toBe(true)
    expect(sampled.size).toBeLessThan(130)
    expect(segments.map(s => s.sourceText)).toEqual(texts)
    for (let frame = 0; frame < 831; frame++) {
      const active = segments.filter(s => frame / 30 >= s.startSec && frame / 30 < s.endSec)
      const index = indexAt(frame)
      expect(active.map(s => s.sourceText), '帧号 ' + frame).toEqual(index < 0 ? [] : [texts[index]])
      if (index === 6) expect(active[0]).toMatchObject({ x: 0, w: 1 })
    }
  })

  it.each([25, 24000 / 1001, 30000 / 1001])('按素材帧率 %s 定位，毫秒取整不会推迟一帧', async (fps) => {
    const segments = await scanSubtitleTimeline(4, fps, async t =>
      [subtitle(t * fps < 41 ? '安心出行' : '雪中徒步也不滑')])
    expect(segments).toHaveLength(2)
    expect(segments[0]!.endSec).toBe(segments[1]!.startSec)
    expect(segments[1]!.startSec).toBeGreaterThan(40 / fps)
    expect(segments[1]!.startSec).toBeLessThanOrEqual(41 / fps)
  })

  it('同一句中仅一帧完全漏识别时续接，连续空帧仍保留真实空白', async () => {
    const segments = await scanSubtitleTimeline(2, 30, async t => {
      const frame = Math.floor(t * 30)
      if (frame === 14 || (frame >= 40 && frame < 43)) return []
      return [subtitle('适合多种场合')]
    })
    expect(segments.map(s => [s.startSec, s.endSec])).toEqual([[0, 1.333], [1.433, 2]])
  })
})

it('密集采样时合并被相同原句包围的低分错字，型号变化保持独立', () => {
  const samples = (a: string, b: string) => [a, b, b, a].map((text, index) => ({
    timeSec: index * 0.1, clusters: [{ ...subtitle(text), score: text === a ? 0.96 : 0.88 }],
  }))
  expect(mergeOcrTimeline(samples('适合多种场合', '适合会种场合'), 0.1, 0.4)).toHaveLength(1)
  expect(mergeOcrTimeline(samples('适合 1 号', '适合 2 号'), 0.1, 0.4)).toHaveLength(3)
})

it('先报告完整的第 61 段和总数，禁止截断后返回成功', () => {
  const samples = Array.from({ length: 63 }, (_, index) => ({ timeSec: index, clusters: [subtitle('第' + index + '款')] }))
  expect(() => mergeOcrTimeline(samples, 1, 63)).toThrow('识别到 63 段')
})
