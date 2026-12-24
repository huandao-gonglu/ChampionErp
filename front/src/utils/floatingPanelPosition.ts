import type { CSSProperties } from 'vue'

type Size = { width: number; height: number }
type Bounds = Size & { left: number; top: number }
type Side = 'top' | 'bottom' | 'left' | 'right'
export type ResizeEdge = 'n' | 's' | 'w' | 'e' | 'nw' | 'ne' | 'sw' | 'se'

export const DEFAULT_PANEL_SIZE = { width: 400, height: 560 }
export const MIN_PANEL_SIZE = { width: 360, height: 320 }
const margin = 20
const gap = 12

/** 位置和缩放均按实际面板计算，额外的透明间距保证从按钮移入面板时悬停不中断。 */
function placement(anchor: Bounds, side: Side, bounds: Bounds) {
  const vertical = side === 'top' || side === 'bottom'
  // 提示线放在远离气泡的角，默认就能沿这个方向向外扩大。
  const above = bounds.top + bounds.height / 2 < anchor.top + anchor.height / 2
  const left = bounds.left + bounds.width / 2 < anchor.left + anchor.width / 2
  const grip: ResizeEdge = above ? (left ? 'nw' : 'ne') : (left ? 'sw' : 'se')
  const style: CSSProperties = {
    left: `${bounds.left - anchor.left - (side === 'right' ? gap : 0)}px`,
    top: `${bounds.top - anchor.top - (side === 'bottom' ? gap : 0)}px`,
    width: `${bounds.width + (vertical ? 0 : gap)}px`,
    height: `${bounds.height + (vertical ? gap : 0)}px`,
    boxSizing: 'border-box',
    paddingBottom: side === 'top' ? `${gap}px` : undefined,
    paddingTop: side === 'bottom' ? `${gap}px` : undefined,
    paddingRight: side === 'left' ? `${gap}px` : undefined,
    paddingLeft: side === 'right' ? `${gap}px` : undefined,
  }
  return { side, bounds, style, grip }
}

export function floatingPanelPosition(anchor: Bounds, viewport: Size, preferred: Size = DEFAULT_PANEL_SIZE) {
  let width = Math.min(preferred.width, Math.max(0, viewport.width - margin * 2))
  let height = Math.min(preferred.height, Math.max(0, viewport.height - margin * 2))
  const space = {
    top: anchor.top - margin - gap,
    bottom: viewport.height - anchor.top - anchor.height - margin - gap,
    left: anchor.left - margin - gap,
    right: viewport.width - anchor.left - anchor.width - margin - gap,
  }
  const vertical = space.top >= space.bottom ? 'top' : 'bottom'
  const horizontal = space.left >= space.right ? 'left' : 'right'
  const side = space.top >= height ? 'top'
    : space.bottom >= height ? 'bottom'
      : space.left >= width ? 'left'
        : space.right >= width ? 'right'
          : space[horizontal] >= MIN_PANEL_SIZE.width && space[horizontal] * height > space[vertical] * width
            ? horizontal : vertical
  if (side === 'top' || side === 'bottom') height = Math.min(height, Math.max(0, space[side]))
  else width = Math.min(width, Math.max(0, space[side]))
  const clamp = (value: number, maximum: number) => Math.max(margin, Math.min(value, maximum))
  let left = clamp(anchor.left + anchor.width - width, viewport.width - width - margin)
  let top = clamp(anchor.top + anchor.height - height, viewport.height - height - margin)
  if (side === 'top') top = anchor.top - height - gap
  if (side === 'bottom') top = anchor.top + anchor.height + gap
  if (side === 'left') left = anchor.left - width - gap
  if (side === 'right') left = anchor.left + anchor.width + gap
  return placement(anchor, side, { left, top, width, height })
}

/** 一次手势固定展开方向和对边，避免拖过临界尺寸时面板翻到按钮另一边。 */
export function resizeFloatingPanel(
  initial: ReturnType<typeof floatingPanelPosition>, anchor: Bounds, viewport: Size,
  edge: ResizeEdge, dx: number, dy: number,
) {
  const { side, bounds } = initial
  let { left, top } = bounds
  let right = left + bounds.width
  let bottom = top + bounds.height
  const minWidth = Math.min(MIN_PANEL_SIZE.width, bounds.width)
  const minHeight = Math.min(MIN_PANEL_SIZE.height, bounds.height)
  const minX = side === 'right' ? anchor.left + anchor.width + gap : margin
  const maxX = side === 'left' ? anchor.left - gap : viewport.width - margin
  const minY = side === 'bottom' ? anchor.top + anchor.height + gap : margin
  const maxY = side === 'top' ? anchor.top - gap : viewport.height - margin
  if (edge.includes('w')) left = Math.max(minX, Math.min(left + dx, right - minWidth))
  if (edge.includes('e')) right = Math.min(maxX, Math.max(right + dx, left + minWidth))
  if (edge.includes('n')) top = Math.max(minY, Math.min(top + dy, bottom - minHeight))
  if (edge.includes('s')) bottom = Math.min(maxY, Math.max(bottom + dy, top + minHeight))
  const next = placement(anchor, side, { left, top, width: right - left, height: bottom - top })
  return { ...next, grip: initial.grip }
}
