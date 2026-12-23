<script setup lang="ts">
import { computed, ref } from 'vue'
import type { TimelineClip } from '@/utils/videoTimeline'

type Track = 'subtitle' | 'mask'
interface Clip {
  uid: string
  start_sec?: number | null
  end_sec?: number | null
  text?: string
  sourceText?: string
}

const props = defineProps<{
  duration: number
  fps: number
  currentTime: number
  videoClips: TimelineClip[]
  videoIndex: number
  subtitles: Clip[]
  masks: Clip[]
  selectedSub: string
  selectedMask: string
  disabled: boolean
}>()
const emit = defineEmits<{
  select: [track: Track, uid: string]
  seek: [time: number]
  trim: [track: Track, uid: string, side: 'start_sec' | 'end_sec', seconds: number]
  moveMask: [uid: string, start: number, end: number]
  pause: []
}>()

const length = computed(() => Math.max(0.001, props.duration))
const drag = ref<{
  track: Track
  uid: string
  side: 'start_sec' | 'end_sec' | 'move'
  span: number
  pointer: number
  originX: number
  width: number
  original: number
  min: number
  max: number
  value: number
} | null>(null)
let suppressClick = false

function clock(t: number) {
  const s = Math.floor(t)
  return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0')
}
function percent(t: number) {
  return Math.min(100, Math.max(0, t * 100 / length.value)) + '%'
}

function buildTrack(key: Track, items: Clip[], selected: string) {
  const clips = items.map((item, i) => {
    const adjusting = drag.value?.uid === item.uid ? drag.value : null
    const start = adjusting && adjusting.side !== 'end_sec' ? adjusting.value : item.start_sec ?? 0
    const end = adjusting?.side === 'move' ? adjusting.value + adjusting.span
      : adjusting?.side === 'end_sec' ? adjusting.value : item.end_sec ?? length.value
    const canMove = key === 'mask' && end - start < length.value - 0.001 && end > start && !props.disabled
    return {
      ...item, start, end, canMove, index: i + 1, lane: 0,
      label: (key === 'mask' ? '打码 ' : '字幕 ') + (i + 1) + ' · ' + start.toFixed(3) + ' – ' + end.toFixed(3) + ' 秒',
    }
  }).sort((a, b) => a.start - b.start)
  // 有重叠的打码或双行字幕需要分开显示，避免最上层挡住下层的拖点。
  const ends: number[] = []
  for (const clip of clips) {
    const lane = ends.findIndex(end => end <= clip.start)
    clip.lane = lane < 0 ? ends.length : lane
    ends[clip.lane] = clip.end
  }
  return { key, clips, selected, height: Math.max(1, ends.length) * 27 }
}

const tracks = computed(() => [
  buildTrack('subtitle', props.subtitles, props.selectedSub),
  buildTrack('mask', props.masks, props.selectedMask),
])

function startTrim(event: PointerEvent, track: Track, clip: ReturnType<typeof buildTrack>['clips'][number], side: 'start_sec' | 'end_sec' | 'move') {
  suppressClick = false
  if (props.disabled || event.button !== 0 || drag.value || (side === 'move' && !clip.canMove)) return
  const handle = event.currentTarget as HTMLElement
  const width = handle.closest('[data-track]')?.getBoundingClientRect().width
  if (!width) return
  const start = side !== 'end_sec'
  const span = clip.end - clip.start
  const original = start ? clip.start : clip.end
  const frame = 1 / props.fps
  handle.setPointerCapture?.(event.pointerId)
  emit('pause')
  drag.value = {
    pointer: event.pointerId, track, uid: clip.uid, side, originX: event.clientX, width,
    original, value: original, min: start ? 0 : Math.min(length.value, clip.start + frame),
    span, max: side === 'move' ? length.value - span : start ? Math.max(0, clip.end - frame) : length.value,
  }
}
function moveTrim(e: PointerEvent) {
  const d = drag.value
  if (!d || d.pointer !== e.pointerId) return
  if (d.side === 'move' && Math.abs(e.clientX - d.originX) < 3 && !suppressClick) return
  suppressClick = true
  const t = d.original + (e.clientX - d.originX) * length.value / d.width
  const snapped = Math.floor(Math.round(t * props.fps) * 1000 / props.fps) / 1000
  d.value = Number(Math.max(d.min, Math.min(d.max, snapped)).toFixed(3))
}
function finishTrim(e: PointerEvent) {
  const d = drag.value
  if (!d || d.pointer !== e.pointerId) return
  drag.value = null
  if (d.value === d.original || props.disabled) return
  if (d.side === 'move') emit('moveMask', d.uid, d.value, Number((d.value + d.span).toFixed(3)))
  else emit('trim', d.track, d.uid, d.side, d.value)
}
function selectItem(e: MouseEvent, track: Track, uid: string) {
  if (!suppressClick || e.detail === 0) emit('select', track, uid)
  suppressClick = false
}
function selectVideo(e: MouseEvent, clip: TimelineClip) {
  const rect = (e.currentTarget as HTMLElement).getBoundingClientRect()
  const ratio = rect.width && e.detail ? (e.clientX - rect.left) / rect.width : 0.5
  const local = Math.min(clip.length - 1, Math.max(0, Math.floor(ratio * clip.length)))
  emit('pause')
  emit('seek', (clip.offset + local + 0.5) / props.fps)
}
function seek(e: MouseEvent) {
  const rect = (e.currentTarget as HTMLElement).getBoundingClientRect()
  if (rect.width) emit('seek', length.value * (e.clientX - rect.left) / rect.width)
}
</script>

<template>
  <div class="timeline" data-testid="video-timeline">
    <div class="flex h-6 items-center justify-between text-[10px] tabular-nums text-accent-500 dark:text-accent-400">
      <span v-if="drag" class="font-semibold text-primary-600 dark:text-primary-400">{{ drag.value.toFixed(3) }}s</span>
      <span v-else>时间轴</span>
      <div class="absolute inset-x-0 left-14 flex cursor-pointer justify-between" @click="seek">
        <span v-for="i in 6" :key="i">{{ clock((i - 1) * length / 5) }}</span>
      </div>
    </div>
    <div class="mb-0.5 flex items-center gap-2">
      <span class="w-12 shrink-0 text-xs text-accent-600 dark:text-accent-300">视频 {{ videoClips.length }}</span>
      <div class="relative h-7 min-w-0 flex-1" data-track="video">
        <button
          v-for="(clip, i) in videoClips" :key="clip.start_frame" type="button"
          class="video-clip" :aria-pressed="i === videoIndex" :aria-label="`选中视频片段 ${i + 1}`"
          :title="`片段 ${i + 1} · 原片 ${(clip.start_frame / fps).toFixed(3)} – ${(clip.end_frame / fps).toFixed(3)} 秒`"
          :style="{
            left: percent(clip.offset / fps),
            right: i === videoClips.length - 1 ? '0%' : percent(length - (clip.offset + clip.length) / fps),
          }"
          @click="selectVideo($event, clip)"
        >
          {{ i + 1 }} · {{ (clip.length / fps).toFixed(2) }}s
        </button>
        <span class="pointer-events-none absolute inset-y-0 z-10 w-px bg-rose-500" :style="{ left: percent(currentTime) }" />
      </div>
    </div>
    <div class="relative max-h-[108px] overflow-y-auto overscroll-contain">
      <div v-for="row in tracks" :key="row.key" class="flex items-start gap-2 py-0.5">
        <span class="sticky top-0 w-12 shrink-0 text-xs leading-6 text-accent-600 dark:text-accent-300">
          {{ row.key === 'mask' ? '打码' : '字幕' }} {{ row.clips.length }}
        </span>
        <div
          class="track relative flex-1 cursor-pointer rounded bg-accent-100 dark:bg-dark-800"
          :data-track="row.key" :style="{ height: row.height + 'px' }" @click="seek"
        >
          <div
            v-for="clip in row.clips" :key="clip.uid" class="clip"
            :class="{ active: clip.start <= currentTime && currentTime < clip.end, selected: clip.uid === row.selected }"
            :style="{ left: percent(clip.start), width: percent(clip.end - clip.start), top: (27 * clip.lane + 1) + 'px' }"
          >
            <button
              type="button" class="h-full min-w-0 w-full truncate indent-1.5 text-left" :aria-label="clip.label"
              :class="{ movable: clip.canMove }"
              :title="clip.label + (row.key === 'mask' ? (clip.canMove ? ' · 拖动平移，拖两端调时长' : ' · 全程打码，先拖动两端缩短时段') : ' · ' + (clip.text || ''))"
              @pointerdown="startTrim($event, row.key, clip, 'move')" @pointermove="moveTrim"
              @pointerup="finishTrim" @pointercancel="drag = null"
              @click.stop="selectItem($event, row.key, clip.uid)"
            >
              {{ clip.index }} {{ clip.sourceText || clip.text }}
            </button>
            <template v-if="!disabled && (clip.uid === row.selected || clip.uid === drag?.uid || (clip.end - clip.start) / length > 0.05)">
              <span
                v-for="side in (['start_sec', 'end_sec'] as const)" :key="side" class="trim"
                :class="side === 'start_sec' ? 'left-0' : 'right-0'" :data-trim="side"
                :title="side === 'start_sec' ? '拖动调整开始时间' : '拖动调整结束时间'"
                @pointerdown.prevent.stop="startTrim($event, row.key, clip, side)" @pointermove="moveTrim"
                @pointerup="finishTrim" @pointercancel="drag = null" @click.stop
              />
            </template>
          </div>
          <span class="pointer-events-none absolute inset-y-0 z-10 w-px bg-rose-500" :style="{ left: percent(currentTime) }" />
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.timeline { position: relative; }
.video-clip {
  @apply absolute inset-y-0 truncate rounded border border-primary-500/50 bg-primary-500/10 indent-1.5 text-left text-[11px] tabular-nums text-primary-800 dark:text-primary-200;
}
.video-clip[aria-pressed='true'] { @apply border-primary-600 bg-primary-500/25 font-semibold dark:border-primary-400; }
.movable { cursor: grab; touch-action: none; user-select: none; }
.movable:active { cursor: grabbing; }
.track {
  background-image: linear-gradient(90deg, rgb(128 128 128 / 14%) 1px, transparent 1px);
  background-size: 4% 100%;
}
.clip {
  --ink: #0369a1;
  position: absolute;
  display: flex;
  min-width: 2px;
  height: 25px;
  border-radius: var(--radius-xs);
  background: color-mix(in srgb, var(--ink) 15%, transparent);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--ink) 32%, transparent);
  font-size: 11px;
  color: var(--ink);
}
[data-track="mask"] .clip { --ink: #b45309; }
.dark .clip { --ink: #7dd3fc; }
.dark [data-track="mask"] .clip { --ink: #fcd34d; }
.clip.active { background: color-mix(in srgb, var(--ink) 28%, transparent); font-weight: 600; }
.clip.selected { box-shadow: inset 0 0 0 1.5px var(--ink); }
.trim { position: absolute; inset-block: 0; width: min(7px, 24%); cursor: ew-resize; touch-action: none; }
.trim::after { content: ''; display: block; width: 2px; height: 11px; margin: 7px auto; background: currentColor; opacity: 0; }
.clip:hover .trim::after, .clip.selected .trim::after { opacity: 0.85; }
</style>
