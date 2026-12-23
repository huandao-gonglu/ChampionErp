<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useResizeObserver } from '@vueuse/core'
import type { VideoSubtitleItem } from '@/api/productVideos'

interface Rect {
  x: number
  y: number
  w: number
  h: number
}
const props = defineProps<{
  sub: VideoSubtitleItem & Rect
  crop: Rect | null
  aspect: number
  editing: boolean
}>()

const layer = ref<HTMLElement | null>(null)
const letters = ref<HTMLElement | null>(null)
const outline = computed(() => props.sub.bg_style === 'outline')
const text = computed(() => props.sub.text.trim() || (props.editing ? '待填写译文' : ''))

// 与导出端保持同一坐标系。先求裁剪交集，再按保留画面的短边排版。
const layout = computed(() => {
  const sub = props.sub
  const frame = props.crop ?? { x: 0, y: 0, w: 1, h: 1 }
  const left = Math.max(frame.x, sub.x)
  const top = Math.max(frame.y, sub.y)
  const width = Math.min(frame.x + frame.w, sub.x + sub.w) - left
  const height = Math.min(frame.y + frame.h, sub.y + sub.h) - top
  if (width < frame.w * 0.02 || height < frame.h * 0.02) return null
  const short = Math.min(frame.w, frame.h / props.aspect)
  const font = { small: 0.036, medium: 0.048, large: 0.062 }[sub.font_size || 'medium']
  const w = outline.value ? Math.min(frame.w * 0.92, Math.max(width, frame.w * 0.84)) : width
  const h = outline.value ? Math.min(frame.h * 0.94, Math.max(height, short * 0.16 * props.aspect)) : height
  const x = outline.value
    ? Math.max(frame.x + frame.w * 0.04, Math.min(frame.x + frame.w * 0.96 - w, left + (width - w) / 2))
    : left
  const y = outline.value
    ? Math.max(frame.y + frame.h * 0.03, Math.min(frame.y + frame.h * 0.97 - h, top + (height - h) / 2))
    : top
  const opacity = sub.bg_style === 'solid_bar' ? 0.94 : sub.bg_opacity ?? 0.72
  return {
    left: x * 100 + '%', top: y * 100 + '%', width: w * 100 + '%', height: h * 100 + '%',
    fontSize: 100 * short * font + 'cqw', color: sub.text_color || '#fff',
    backgroundColor: outline.value ? 'transparent' : `rgba(0,0,0,${opacity})`,
  }
})

function fitText() {
  const box = layer.value
  const span = letters.value
  if (!box || !span || !box.clientHeight) return
  // 仅在文案、画幅或字号改变时测量。长译文按导出端的比例逐步缩小。
  span.style.fontSize = ''
  for (let i = 1; i <= 9 && span.scrollHeight > box.clientHeight; i++) {
    span.style.fontSize = Math.pow(0.86, i) + 'em'
  }
}
useResizeObserver(layer, fitText)
watch([text, layout], fitText, { flush: 'post' })
</script>

<template>
  <div v-if="layout" ref="layer" class="translated-layer" :class="{ outlined: outline, rounded: sub.bg_style === 'bar' }" :style="layout">
    <span ref="letters" data-testid="video-subtitle-preview">{{ text }}</span>
  </div>
</template>

<style scoped>
.translated-layer {
  position: absolute;
  z-index: 21;
  display: flex;
  align-items: center;
  justify-content: center;
  padding-inline: 2%;
  text-align: center;
  pointer-events: none;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.22;
}
.outlined {
  -webkit-text-stroke: 0.15em #0f0f0f;
  paint-order: stroke fill;
  text-shadow: 0.05em 0.05em 0.06em rgb(0 0 0 / 60%);
}
</style>
