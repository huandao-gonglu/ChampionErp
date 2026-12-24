import { describe, expect, it } from 'vitest'
import { floatingPanelPosition, resizeFloatingPanel, type ResizeEdge } from '../floatingPanelPosition'

describe('AI 浮窗自适应位置', () => {
  const viewport = { width: 1440, height: 960 }
  const anchor = { left: 820, top: 850, width: 56, height: 56 }
  const initial = floatingPanelPosition(anchor, viewport)

  it.each<ResizeEdge>(['n', 's', 'e', 'w', 'nw', 'ne', 'sw', 'se'])('从 %s 拖动时仅改变所选边，保持对边和展开方向', edge => {
    const start = initial.bounds
    const { bounds, side } = resizeFloatingPanel(initial, anchor, viewport, edge, 25, -40)
    expect(side).toBe('top')
    expect(bounds.left).toBe(start.left + (edge.includes('w') ? 25 : 0))
    expect(bounds.top).toBe(start.top - (edge.includes('n') ? 40 : 0))
    expect(bounds.left + bounds.width).toBe(start.left + start.width + (edge.includes('e') ? 25 : 0))
    expect(bounds.top + bounds.height).toBe(start.top + start.height - (edge.includes('s') ? 40 : 0))
  })

  it('缩放限制在可用空间，不能覆盖气泡、越界或翻转面板', () => {
    expect(resizeFloatingPanel(initial, anchor, viewport, 'nw', 3000, 3000).bounds).toMatchObject({ width: 360, height: 320 })
    expect(resizeFloatingPanel(initial, anchor, viewport, 'nw', -3000, -3000).bounds).toMatchObject({ left: 20, top: 20 })
    const { bounds } = resizeFloatingPanel(initial, anchor, viewport, 'se', 3000, 3000)
    expect(bounds.left + bounds.width).toBe(viewport.width - 20)
    expect(bounds.top + bounds.height).toBe(anchor.top - 12)
    const leftAnchor = { ...anchor, left: 0, top: 400 }
    const rightPanel = floatingPanelPosition(leftAnchor, viewport)
    expect(rightPanel.side).toBe('right')
    expect(resizeFloatingPanel(rightPanel, leftAnchor, viewport, 'w', -3000, 0).bounds.left).toBe(68)
  })

  it.each([
    [20, 20, 'bottom'],
    [1204, 20, 'bottom'],
    [20, 724, 'top'],
    [1204, 724, 'top'],
    [20, 350, 'right'],
    [1204, 350, 'left'],
  ])('气泡位于 (%i, %i) 时选择 %s', (left, top, side) => {
    const result = floatingPanelPosition({ left: Number(left), top: Number(top), width: 56, height: 56 }, { width: 1280, height: 800 })
    expect(result.side).toBe(side)
  })

  it.each([[1280, 800], [768, 1024], [360, 640], [640, 360]])('在 %i × %i 视口各区域中不越界、不覆盖气泡', (width, height) => {
    for (const left of [20, (width - 56) / 2, width - 76]) {
      for (const top of [20, (height - 56) / 2, height - 76]) {
        const { style } = floatingPanelPosition({ left, top, width: 56, height: 56 }, { width, height })
        const x = left + Number.parseFloat(String(style.left))
        const y = top + Number.parseFloat(String(style.top))
        const right = x + Number.parseFloat(String(style.width))
        const bottom = y + Number.parseFloat(String(style.height))
        expect(x).toBeGreaterThanOrEqual(20)
        expect(y).toBeGreaterThanOrEqual(20)
        expect(right).toBeLessThanOrEqual(width - 20)
        expect(bottom).toBeLessThanOrEqual(height - 20)
        expect(right <= left || x >= left + 56 || bottom <= top || y >= top + 56).toBe(true)
      }
    }
  })
})
