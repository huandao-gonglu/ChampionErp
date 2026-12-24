import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch, type Ref } from 'vue'
import { businessStorageKey } from '@/utils/accountTransport'
import {
  DEFAULT_PANEL_SIZE, MIN_PANEL_SIZE, floatingPanelPosition, resizeFloatingPanel, type ResizeEdge,
} from '@/utils/floatingPanelPosition'

type Panel = ReturnType<typeof floatingPanelPosition>
type Pointer = { id: number; x: number; y: number; target: HTMLElement } & (
  | { kind: 'move'; right: number; bottom: number }
  | { kind: 'resize'; edge: ResizeEdge; initial: Panel }
)
type Snap = { x?: 'left' | 'right'; y?: 'top' | 'bottom' }

function savedSize(key: string) {
  try {
    const size = JSON.parse(localStorage.getItem(key) ?? 'null')
    if (Number.isFinite(size?.width) && Number.isFinite(size?.height)
      && size.width >= MIN_PANEL_SIZE.width && size.height >= MIN_PANEL_SIZE.height) {
      return { width: Number(size.width), height: Number(size.height) }
    }
  } catch { /* 本机存储不可用时沿用默认尺寸。 */ }
  return DEFAULT_PANEL_SIZE
}

export function useFloatingDrag(element: Ref<HTMLElement | null>, sidebarWidth: Ref<number>) {
  const sizeKey = businessStorageKey('ai-floating-panel-size')
  const preferred = ref(savedSize(sizeKey))
  const resizedPanel = shallowRef<Panel>()
  const right = ref(20)
  const bottom = ref(20)
  const dragging = ref(false)
  const resizing = ref(false)
  const viewport = ref({ width: window.innerWidth, height: window.innerHeight })
  const size = ref({ width: 56, height: 56 })
  let pointer: Pointer | null = null
  let suppressClick = false
  const detached = ref(false)
  const dockTarget = computed(() => viewport.value.width >= 768 ? Math.max(0, sidebarWidth.value - 24) : 0)
  const dockWidth = computed(() => detached.value ? 0 : dockTarget.value)
  const overDock = ref(false)
  const snap = ref<Snap>({})
  const snapped = computed(() => !dockWidth.value && Boolean(snap.value.x || snap.value.y))
  const anchor = computed(() => {
    const { width, height } = viewport.value
    if (dockWidth.value) return { left: 12, top: height - 52, width: dockWidth.value, height: 40 }
    const maxX = width - size.value.width
    const maxY = height - size.value.height
    return {
      left: snap.value.x === 'left' ? 0 : snap.value.x === 'right' ? maxX : maxX - right.value,
      top: snap.value.y === 'top' ? 0 : snap.value.y === 'bottom' ? maxY : maxY - bottom.value,
      ...size.value,
    }
  })
  const style = computed(() => dockWidth.value
    ? { left: '12px', bottom: '12px', width: dockWidth.value + 'px', height: '40px' }
    : {
        right: viewport.value.width - anchor.value.left - anchor.value.width + 'px',
        bottom: viewport.value.height - anchor.value.top - anchor.value.height + 'px',
      })
  const panel = computed(() => resizedPanel.value ?? floatingPanelPosition(anchor.value, viewport.value, preferred.value))

  function clampPosition() {
    right.value = Math.max(20, Math.min(right.value, viewport.value.width - size.value.width - 20))
    bottom.value = Math.max(20, Math.min(bottom.value, viewport.value.height - size.value.height - 20))
  }

  function measure() {
    const rect = element.value?.getBoundingClientRect()
    if (!rect) return
    if (viewport.value.width !== window.innerWidth || viewport.value.height !== window.innerHeight) {
      viewport.value = { width: window.innerWidth, height: window.innerHeight }
    }
    if (!dockWidth.value && rect.width && rect.height && (size.value.width !== rect.width || size.value.height !== rect.height)) {
      size.value = { width: rect.width, height: rect.height }
    }
    clampPosition()
  }

  function nearDock(event: PointerEvent) {
    // 原按钮与窗口之间有 12 px 留白。保留最左下角，方便有侧栏时也能半隐藏。
    if (event.clientX < 12 && event.clientY > viewport.value.height - 12) return false
    return dockTarget.value > 0 && event.clientX <= sidebarWidth.value + 12 && event.clientY >= viewport.value.height - 88
  }

  function move(event: PointerEvent) {
    if (!pointer || event.pointerId !== pointer.id) return
    const dx = event.clientX - pointer.x
    const dy = event.clientY - pointer.y
    if (pointer.kind === 'resize') {
      event.preventDefault()
      resizedPanel.value = resizeFloatingPanel(pointer.initial, anchor.value, viewport.value, pointer.edge, dx, dy)
      return
    }
    if (!dragging.value && Math.hypot(dx, dy) < 6) return
    if (!dragging.value) {
      if (dockWidth.value) {
        pointer.right = viewport.value.width - pointer.x - size.value.width / 2
        pointer.bottom = viewport.value.height - pointer.y - size.value.height / 2
        detached.value = true
      }
      snap.value = {}
      dragging.value = true
      suppressClick = true
      pointer.target.setPointerCapture?.(pointer.id)
      if (document.activeElement === pointer.target) pointer.target.blur()
    }
    event.preventDefault()
    overDock.value = nearDock(event)
    right.value = pointer.right - dx
    bottom.value = pointer.bottom - dy
    clampPosition()
  }

  function drop(event: PointerEvent, drag: Extract<Pointer, { kind: 'move' }>) {
    // 释放点或气泡本身贴边都可以吸附，拖到原按钮区域时优先停靠。
    detached.value = !nearDock(event)
    if (!detached.value) return
    const right = drag.right - (event.clientX - drag.x)
    const bottom = drag.bottom - (event.clientY - drag.y)
    const { width, height } = viewport.value
    const left = width - right - size.value.width
    const top = height - bottom - size.value.height
    snap.value = {
      x: Math.min(left, event.clientX) <= 12 ? 'left' : Math.min(right, width - event.clientX) <= 12 ? 'right' : undefined,
      y: Math.min(top, event.clientY) <= 12 ? 'top' : Math.min(bottom, height - event.clientY) <= 12 ? 'bottom' : undefined,
    }
  }

  function saveSize(initial: Panel) {
    const bounds = resizedPanel.value?.bounds
    if (!bounds) return
    // 单独拖动一条边时，不把另一方向因屏幕变小而临时收窄的尺寸存入偏好。
    preferred.value = {
      width: bounds.width === initial.bounds.width ? preferred.value.width : Math.max(MIN_PANEL_SIZE.width, bounds.width),
      height: bounds.height === initial.bounds.height ? preferred.value.height : Math.max(MIN_PANEL_SIZE.height, bounds.height),
    }
    try { localStorage.setItem(sizeKey, JSON.stringify(preferred.value)) } catch { /* 当前窗口仍保留尺寸。 */ }
  }

  function resetSize() {
    if (pointer) return
    preferred.value = DEFAULT_PANEL_SIZE
    resizedPanel.value = undefined
    try { localStorage.removeItem(sizeKey) } catch { /* 当前窗口仍恢复默认尺寸。 */ }
  }

  function finish(event?: PointerEvent) {
    if (!pointer || (event && event.pointerId !== pointer.id)) return
    const previous = pointer
    pointer = null
    if (previous.kind === 'resize') {
      if (event?.type === 'pointerup') saveSize(previous.initial)
      else resizedPanel.value = previous.initial
    } else if (dragging.value && event?.type === 'pointerup') {
      drop(event, previous)
    }
    dragging.value = resizing.value = overDock.value = false
    if (previous.target.hasPointerCapture?.(previous.id)) previous.target.releasePointerCapture(previous.id)
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', finish)
    window.removeEventListener('pointercancel', finish)
    window.removeEventListener('blur', cancel)
  }

  function cancel() { finish() }

  function start(event: PointerEvent, edge?: ResizeEdge, revealOnly = false) {
    if (!event.isPrimary || event.button !== 0 || pointer) return
    suppressClick = revealOnly
    const target = event.currentTarget as HTMLElement
    const origin = { id: event.pointerId, x: event.clientX, y: event.clientY, target }
    if (edge) {
      event.preventDefault()
      pointer = { ...origin, kind: 'resize', edge, initial: panel.value }
      resizing.value = true
      target.setPointerCapture?.(event.pointerId)
    } else {
      pointer = {
        ...origin, kind: 'move',
        right: viewport.value.width - anchor.value.left - anchor.value.width,
        bottom: viewport.value.height - anchor.value.top - anchor.value.height,
      }
    }
    window.addEventListener('pointermove', move, { passive: false })
    window.addEventListener('pointerup', finish)
    window.addEventListener('pointercancel', finish)
    window.addEventListener('blur', cancel)
  }

  function handleClick(event: MouseEvent) {
    if (!suppressClick || event.detail === 0) return
    suppressClick = false
    event.preventDefault()
    event.stopImmediatePropagation()
  }

  function clearPanelPosition() {
    if (resizing.value) cancel()
    resizedPanel.value = undefined
  }
  watch(anchor, clearPanelPosition, { flush: 'sync' })
  const observer = new ResizeObserver(measure)
  watch(element, (current) => {
    observer.disconnect()
    if (current) {
      observer.observe(current)
      measure()
    } else finish()
  }, { flush: 'post' })
  onMounted(() => window.addEventListener('resize', measure))
  onBeforeUnmount(() => {
    finish()
    observer.disconnect()
    window.removeEventListener('resize', measure)
  })

  return {
    style, panel, dockWidth, dockTarget, overDock, snap, snapped, dragging, resizing,
    start, handleClick, cancel, resetSize, clearPanelPosition,
  }
}
