<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  PhArrowLeft,
  PhArrowRight,
  PhCheck,
  PhFilmStrip,
  PhMusicNotes,
  PhPause,
  PhPlay,
  PhSpeakerHigh,
  PhSpeakerSlash,
  PhX,
} from '@phosphor-icons/vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import VideoSlideImage from './VideoSlideImage.vue'
import VideoBgmPicker from './VideoBgmPicker.vue'
import type { VideoProjectView } from '@/api/videoTasks'
import type { ImageAsset } from '@/types/workflow'
import { handleImageFallback, imageFallbackUrl, imagePreviewUrl, imageSourceLabel } from '@/utils/draftImages'
import type {
  ComposeAspectRatio,
  ComposeFitMode,
  ComposeImagesVideoRequest,
  SlideCrop,
  ComposeMotion,
  ComposeTransition,
  VideoBgmItem,
  VideoSubtitleBgStyle,
} from '@/api/productVideos'

const props = defineProps<{
  open: boolean
  productId: string
  images: ImageAsset[]
  initialImageIds?: string[]
  projectView?: VideoProjectView
  defaultTitle?: string
  builtinBgms: VideoBgmItem[]
  historyBgms: VideoBgmItem[]
  bgmId: string
  defaultBgmId: string
  bgmLoading: boolean
  bgmUploading: boolean
  bgmUploadLabel: string
  bgmRemovingId: string
  bgmError: string
}>()

const emit = defineEmits<{
  close: []
  submit: [request: ComposeImagesVideoRequest]
  'update:bgmId': [id: string]
  uploadBgm: [files: File[]]
  removeBgm: [item: VideoBgmItem]
}>()

const MAX_IMAGES = 12

const bgmPickerRef = ref<InstanceType<typeof VideoBgmPicker> | null>(null)
const selectedIds = ref<string[]>([])
const crops = ref(new Map<string, SlideCrop>())
const filterLang = ref('all')
const aspectRatio = ref<ComposeAspectRatio>('1:1')
const secondsPerImage = ref(3)
const motion = ref<ComposeMotion>('ken_burns')
const transition = ref<ComposeTransition>('fade')
const fitMode = ref<ComposeFitMode>('blur_fill')
const audioMode = ref<'mute' | 'replace_bgm'>('replace_bgm')
const userChangedAudio = ref(false)
const subtitleText = ref('')
const subtitleBgStyle = ref<VideoSubtitleBgStyle>('bar')
const filename = ref('')
const localError = ref('')

// 实时动态幻灯片 + 配乐同步预览状态
const isPlaying = ref(false)
const previewTime = ref(0)
let rafId: number | null = null
let lastTickMs = 0
let bgmAudio: HTMLAudioElement | null = null
let loadedBgmSrc = ''

const imageMap = computed(() => new Map(props.images.map(item => [item.id, item])))
const unavailableIds = computed(() => new Set(props.projectView?.missing_images.map(
  position => props.projectView?.project.images[position - 1]?.id,
)))
const orderedImages = computed(() => selectedIds.value.map(id => unavailableIds.value.has(id) ? undefined : imageMap.value.get(id)))
const missing = computed(() => orderedImages.value.flatMap((image, index) => image ? [] : [index + 1]))
const selectionError = computed(() => {
  if (missing.value.length) return '第 ' + missing.value.join('、') + ' 张图片缺失或已变化，请移出或重新选择'
  if (selectedIds.value.length > MAX_IMAGES) return '已超过 12 张上限，请移出多余图片'
  if (new Set(selectedIds.value).size !== selectedIds.value.length) return '重复选图，请移出重复项'
  if (audioMode.value === 'replace_bgm' && props.projectView?.missing_music
      && effectiveBgmId.value === props.projectView.project.options.bgm_id) return '原配乐失效，请重新选曲'
  return ''
})
const selectedImages = computed(() =>
  orderedImages.value.filter((item): item is ImageAsset => Boolean(item)),
)
const languageOptions = computed(() => {
  const langs = new Set<string>()
  for (const img of props.images) {
    langs.add(img.targetLanguage || 'original')
  }
  return [...langs]
})
const visiblePoolImages = computed(() => {
  if (filterLang.value === 'all') return props.images
  return props.images.filter(img => (img.targetLanguage || 'original') === filterLang.value)
})

const effectiveBgmId = computed(() => props.bgmId || props.defaultBgmId)
const activeBgmItem = computed(() => {
  const id = effectiveBgmId.value
  if (!id) return null
  return [...props.builtinBgms, ...props.historyBgms].find(item => item.id === id) || null
})

// 与桌面 slide_timing 一致，按整帧计算每个镜头和重叠区间。
const fps = 25
const slideFrames = computed(() => Math.round((Number(secondsPerImage.value) || 3) * fps))
const overlapFrames = computed(() => selectedImages.value.length >= 2 && transition.value !== 'none' ? Math.floor(fps / 2) : 0)
const estimatedDuration = computed(() => {
  const n = selectedImages.value.length
  return (n * slideFrames.value - (n - 1) * overlapFrames.value) / fps
})

const previewStageStyle = computed(() => {
  const ratio = aspectRatio.value === '9:16' ? 9 / 16 : aspectRatio.value === '16:9' ? 16 / 9 : 1
  const maxH = 260
  return {
    aspectRatio: String(ratio),
    maxHeight: `${maxH}px`,
    maxWidth: `${Math.round(maxH * ratio)}px`,
  }
})

const previewAudioBadge = computed(() => {
  if (audioMode.value === 'mute') return '预览音频：已静音'
  return activeBgmItem.value ? `预览音频：${activeBgmItem.value.name}` : '预览音频：请选择背景音乐'
})

const previewFrame = computed(() => {
  const imgs = selectedImages.value
  if (!imgs.length) return null
  const frame = Math.max(0, Math.min(estimatedDuration.value * fps - 1, previewTime.value * fps))
  const step = slideFrames.value - overlapFrames.value
  const currentIndex = Math.min(imgs.length - 1, Math.floor(frame / step))
  const local = frame - currentIndex * step
  // 转场从新图的第一帧开始，前后两张图在重叠区间各自继续运镜。
  const blending = currentIndex > 0 && local < overlapFrames.value
  const indexes = blending ? [currentIndex - 1, currentIndex] : [currentIndex]
  return {
    currentIndex,
    layers: indexes.map(index => ({
      image: imgs[index]!,
      transform: motionTransform(index, (frame - index * step) / (slideFrames.value - 1)),
      style: blending ? transitionStyle(index === currentIndex, local / overlapFrames.value) : undefined,
    })),
  }
})

function motionTransform(index: number, progress: number): string {
  if (motion.value === 'static') return 'scale(1)'
  const p = Math.max(0, Math.min(1, progress))
  const direction = motion.value === 'zoom_in' ? 0 : index % 4
  if (direction === 0) return `scale(${(1 + 0.05 * p).toFixed(4)})`
  if (direction === 1) return `scale(${(1.05 - 0.05 * p).toFixed(4)})`
  // 桌面取景框向右或下移动，预览中的整张底图相应向左或上移动。
  const axis = direction === 2 ? 'X' : 'Y'
  return `translate${axis}(${(1.4 - 2.8 * p).toFixed(3)}%) scale(1.028)`
}

function transitionStyle(incoming: boolean, progress: number) {
  if (transition.value === 'slideleft') {
    return { transform: `translateX(${((Number(incoming) - progress) * 100).toFixed(2)}%)` }
  }
  if (!incoming) return
  if (transition.value === 'wipeleft') {
    return { clipPath: `inset(0 0 0 ${((1 - progress) * 100).toFixed(2)}%)` }
  }
  return { opacity: progress.toFixed(3) }
}

function stopSyncBgm(clearSrc = false) {
  if (!bgmAudio) return
  bgmAudio.pause()
  if (clearSrc) {
    bgmAudio.src = ''
    loadedBgmSrc = ''
  }
}

function ensureSyncBgmAudio(id: string): HTMLAudioElement | null {
  if (!id) {
    stopSyncBgm(true)
    return null
  }
  const url = '/file?bgm=' + encodeURIComponent(id)
  if (!bgmAudio) {
    bgmAudio = new Audio()
    bgmAudio.loop = true
    bgmAudio.preload = 'auto'
    bgmAudio.addEventListener('loadedmetadata', () => {
      if (isPlaying.value && audioMode.value === 'replace_bgm') {
        syncBgmPosition(previewTime.value)
      }
    })
  }
  if (loadedBgmSrc !== url) {
    bgmAudio.pause()
    bgmAudio.src = url
    bgmAudio.load()
    loadedBgmSrc = url
  }
  return bgmAudio
}

function syncBgmPosition(sec: number) {
  if (!bgmAudio) return
  const safeTime = Math.max(0, Number.isFinite(sec) ? sec : 0)
  const bgmDur = bgmAudio.duration
  const target = Number.isFinite(bgmDur) && bgmDur > 0 ? safeTime % bgmDur : safeTime
  try {
    if (Math.abs((bgmAudio.currentTime || 0) - target) > 0.12) {
      bgmAudio.currentTime = target
    }
  } catch {
    // 音频元数据未就绪时忽略
  }
}

function cancelPreviewLoop() {
  if (rafId !== null) {
    cancelAnimationFrame(rafId)
    rafId = null
  }
}

function stopPreview(clearBgm = false) {
  cancelPreviewLoop()
  isPlaying.value = false
  stopSyncBgm(clearBgm)
  bgmPickerRef.value?.stopPreview()
}

function stepPreview(nowMs: number) {
  if (!isPlaying.value) return
  const dt = lastTickMs ? Math.min(0.1, Math.max(0, (nowMs - lastTickMs) / 1000)) : 0
  lastTickMs = nowMs
  const total = estimatedDuration.value
  if (total <= 0) {
    stopPreview(false)
    return
  }
  const nextT = previewTime.value + dt
  if (nextT >= total) {
    previewTime.value = total
    stopPreview(false)
    return
  }
  previewTime.value = nextT
  rafId = requestAnimationFrame(stepPreview)
}

function togglePreviewPlay() {
  if (!selectedImages.value.length) return
  if (isPlaying.value) {
    stopPreview(false)
    return
  }
  if (previewTime.value >= estimatedDuration.value - 0.05) {
    previewTime.value = 0
  }
  bgmPickerRef.value?.stopPreview()
  if (audioMode.value === 'replace_bgm' && effectiveBgmId.value) {
    const audio = ensureSyncBgmAudio(effectiveBgmId.value)
    if (audio) {
      syncBgmPosition(previewTime.value)
      void audio.play().catch(() => {})
    }
  } else {
    stopSyncBgm(false)
  }
  isPlaying.value = true
  lastTickMs = performance.now()
  rafId = requestAnimationFrame(stepPreview)
}

function seekPreview(event: Event) {
  const val = Number((event.target as HTMLInputElement).value)
  previewTime.value = Math.max(0, Math.min(estimatedDuration.value, val))
  if (audioMode.value === 'replace_bgm') {
    syncBgmPosition(previewTime.value)
  }
}

function handleBgmPickerPreviewStart() {
  cancelPreviewLoop()
  isPlaying.value = false
  stopSyncBgm(false)
}

function formatSec(value: number) {
  const safe = Math.max(0, Number.isFinite(value) ? value : 0)
  const mins = Math.floor(safe / 60)
  const secs = (safe % 60).toFixed(1).padStart(4, '0')
  return `${String(mins).padStart(2, '0')}:${secs}`
}

const canSubmit = computed(() => {
  if (!props.open || !props.productId || props.bgmUploading) return false
  if (!selectedImages.value.length || selectionError.value) return false
  if (audioMode.value === 'replace_bgm' && !effectiveBgmId.value) return false
  return true
})

function pickDefaultImages(): string[] {
  const explicit = [...(props.initialImageIds || [])]
  if (explicit.length) return explicit
  // 优先自动带入已翻译/AI处理过的目标语言图片，其次按顺序取前 5 张。
  const translated = props.images.filter(item => item.targetLanguage && item.targetLanguage !== 'original')
  const source = translated.length ? translated : props.images
  return source.slice(0, 5).map(item => item.id)
}

watch(() => props.open, (isOpen) => {
  stopPreview(true)
  previewTime.value = 0
  if (!isOpen) return
  localError.value = ''
  filterLang.value = 'all'
  selectedIds.value = pickDefaultImages()
  aspectRatio.value = '1:1'
  secondsPerImage.value = 3
  motion.value = 'ken_burns'
  transition.value = 'fade'
  fitMode.value = 'blur_fill'
  userChangedAudio.value = false
  audioMode.value = (!props.bgmLoading && !props.defaultBgmId) ? 'mute' : 'replace_bgm'
  subtitleText.value = ''
  subtitleBgStyle.value = 'bar'
  filename.value = props.defaultTitle ? `${props.defaultTitle}-图集展示` : ''
  const saved = props.projectView?.project.options
  crops.value = new Map(saved?.image_crops?.map(crop => [crop.image_id, crop]))
  if (saved) {
    aspectRatio.value = saved.aspect_ratio || '1:1'
    secondsPerImage.value = saved.seconds_per_image ?? 3
    motion.value = saved.motion || 'ken_burns'
    transition.value = saved.transition || 'fade'
    fitMode.value = saved.fit_mode || 'blur_fill'
    userChangedAudio.value = true
    audioMode.value = saved.audio_mode === 'replace_bgm' ? 'replace_bgm' : 'mute'
    subtitleText.value = saved.subtitles?.[0]?.text || ''
    subtitleBgStyle.value = saved.subtitles?.[0]?.bg_style || 'bar'
    filename.value = saved.filename || ''
  }
}, { immediate: true })

watch(() => props.bgmLoading, (loading) => {
  if (!loading && props.open && !userChangedAudio.value && !effectiveBgmId.value) {
    audioMode.value = 'mute'
  }
})

watch([audioMode, effectiveBgmId], () => {
  if (!props.open) return
  if (audioMode.value === 'replace_bgm' && effectiveBgmId.value) {
    const audio = ensureSyncBgmAudio(effectiveBgmId.value)
    if (isPlaying.value && audio) {
      syncBgmPosition(previewTime.value)
      void audio.play().catch(() => {})
    }
  } else {
    stopSyncBgm(false)
  }
})

watch(estimatedDuration, (nextTotal) => {
  if (previewTime.value > nextTotal) {
    previewTime.value = Math.max(0, nextTotal)
  }
  if (!nextTotal && isPlaying.value) {
    stopPreview(false)
  }
})

onBeforeUnmount(() => {
  stopPreview(true)
})

function toggleImage(id: string) {
  localError.value = ''
  const idx = selectedIds.value.indexOf(id)
  if (idx >= 0) {
    selectedIds.value.splice(idx, 1)
    return
  }
  if (selectedIds.value.length >= MAX_IMAGES) {
    localError.value = `单条视频最多选择 ${MAX_IMAGES} 张图片`
    return
  }
  selectedIds.value.push(id)
}

function moveSelected(index: number, delta: -1 | 1) {
  const target = index + delta
  if (target < 0 || target >= selectedIds.value.length) return
  const next = [...selectedIds.value]
  const [moved] = next.splice(index, 1)
  next.splice(target, 0, moved!)
  selectedIds.value = next
}

function removeSelected(index: number) {
  selectedIds.value = selectedIds.value.filter((_, idx) => idx !== index)
}

function selectTopVisible() {
  localError.value = ''
  selectedIds.value = visiblePoolImages.value.slice(0, 6).map(item => item.id)
}

function handleSubmit() {
  localError.value = ''
  if (selectionError.value) { localError.value = selectionError.value; return }
  const ids = [...selectedIds.value]
  if (!ids.length) {
    localError.value = '请至少选择 1 张商品图片'
    return
  }
  const chosenBgm = audioMode.value === 'replace_bgm' ? effectiveBgmId.value : ''
  if (audioMode.value === 'replace_bgm' && !chosenBgm) {
    localError.value = '请先选择或上传背景音乐，或切换为静音'
    return
  }
  stopPreview(true)
  const trimmedSub = subtitleText.value.trim()
  emit('submit', {
    product_id: props.productId,
    image_ids: ids,
    image_crops: ids.flatMap(id => crops.value.get(id) ?? []),
    parent_id: props.projectView?.project_id,
    aspect_ratio: aspectRatio.value,
    seconds_per_image: secondsPerImage.value,
    transition: transition.value,
    motion: motion.value,
    fit_mode: fitMode.value,
    audio_mode: audioMode.value,
    bgm_id: chosenBgm || undefined,
    subtitles: trimmedSub
      ? [{ ...props.projectView?.project.options.subtitles?.[0], text: trimmedSub, bg_style: subtitleBgStyle.value },
         ...(props.projectView?.project.options.subtitles?.slice(1) || [])]
      : props.projectView?.project.options.subtitles?.slice(1),
    filename: filename.value.trim() || undefined,
  })
}
</script>

<template>
  <WorkspaceDialog
    :open="open"
    title="图集合成动态展示视频"
    variant="drawer"
    width="680px"
    :modal="false"
    :close-disabled="bgmUploading"
    @close="stopPreview(true); emit('close')"
  >
    <div v-if="open" data-testid="video-compose-dialog" class="grid gap-4">
      <!-- 0. 实时动态成片预览（画面动效 + 转场 + 字幕 + 背景音乐同步） -->
      <section class="rounded-lg border border-accent-200 bg-accent-50/60 p-3 dark:border-dark-700 dark:bg-dark-900/50">
        <div class="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
          <span class="font-semibold text-accent-900 dark:text-white">实时效果预览</span>
          <span class="muted tabular-nums">
            {{ aspectRatio }} · {{ selectedImages.length }} 张图 · 预计 {{ estimatedDuration }} 秒
          </span>
        </div>

        <div class="flex min-h-[180px] items-center justify-center rounded-md bg-black/95 p-1.5">
          <div
            v-if="previewFrame"
            data-testid="compose-preview-stage"
            class="relative w-full overflow-hidden bg-black"
            :style="previewStageStyle"
          >
            <div
              v-for="layer in previewFrame.layers"
              :key="layer.image.id"
              class="absolute inset-0 overflow-hidden"
              :class="fitMode === 'white_pad' ? 'bg-white' : 'bg-black'"
              :style="layer.style"
            >
              <div data-testid="compose-motion" class="absolute inset-0" :style="{ transform: layer.transform }">
                <VideoSlideImage
                  v-if="fitMode === 'blur_fill'"
                  :image="layer.image" :crop="crops.get(layer.image.id)" cover
                  class="absolute inset-0 scale-110 brightness-[0.84] blur-[14px]"
                />
                <VideoSlideImage
                  :image="layer.image" :crop="crops.get(layer.image.id)" :cover="fitMode === 'cover'"
                  class="relative" :class="{ 'p-[3%]': fitMode !== 'cover' }"
                />
              </div>
            </div>

            <!-- 卖点字幕预览 -->
            <div
              v-if="subtitleText.trim()"
              data-testid="compose-subtitle-preview"
              class="pointer-events-none absolute inset-x-0 bottom-[7%] flex justify-center"
              :class="subtitleBgStyle === 'solid_bar' ? '' : 'px-3'"
            >
              <span
                class="whitespace-pre-wrap break-words text-center text-xs font-semibold leading-snug text-white"
                :class="subtitleBgStyle === 'solid_bar'
                  ? 'w-full bg-black/90 px-3 py-1.5'
                  : subtitleBgStyle === 'bar'
                    ? 'max-w-[92%] rounded bg-black/70 px-2.5 py-1'
                    : 'max-w-[92%] px-2 py-0.5 [text-shadow:0_1px_3px_rgba(0,0,0,0.95),0_0_2px_rgba(0,0,0,0.95)]'"
              >
                {{ subtitleText.trim() }}
              </span>
            </div>

            <span class="pointer-events-none absolute left-1.5 top-1.5 rounded bg-black/65 px-1.5 py-0.5 text-[10px] tabular-nums text-white">
              {{ previewFrame.currentIndex + 1 }} / {{ selectedImages.length }}
            </span>
          </div>
          <p v-else class="text-xs text-white/60">请先选择商品图片以预览动态效果</p>
        </div>

        <div class="mt-2.5 flex flex-wrap items-center gap-2 text-xs">
          <button
            type="button"
            class="btn btn-outline btn-xs"
            :disabled="!selectedImages.length"
            :aria-label="isPlaying ? '暂停合成预览' : '播放合成预览'"
            @click="togglePreviewPlay"
          >
            <PhPause v-if="isPlaying" :size="13" weight="fill" />
            <PhPlay v-else :size="13" weight="fill" />
            <span>{{ isPlaying ? '暂停' : '播放预览' }}</span>
          </button>
          <input
            type="range"
            class="h-1.5 min-w-[120px] flex-1 accent-primary-600"
            min="0"
            :max="Math.max(0.1, estimatedDuration)"
            :step="1 / fps"
            :value="previewTime"
            :disabled="!selectedImages.length"
            aria-label="合成视频预览进度"
            @input="seekPreview"
          />
          <span class="muted shrink-0 tabular-nums">{{ formatSec(previewTime) }} / {{ formatSec(estimatedDuration) }}</span>
          <span
            data-testid="compose-preview-audio-badge"
            class="inline-flex max-w-[180px] items-center gap-1 rounded bg-accent-200/70 px-1.5 py-0.5 text-[11px] text-accent-700 dark:bg-dark-700 dark:text-accent-200"
            :title="previewAudioBadge"
          >
            <PhSpeakerSlash v-if="audioMode === 'mute'" :size="12" class="shrink-0" />
            <PhSpeakerHigh v-else :size="12" class="shrink-0" />
            <span class="truncate">{{ previewAudioBadge }}</span>
          </span>
        </div>
      </section>

      <!-- 1. 已选图片播放顺序 -->
      <section class="rounded-lg border border-accent-200 p-3 dark:border-dark-700">
        <div class="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
          <div class="flex items-center gap-2">
            <span class="font-semibold text-accent-900 dark:text-white">播放顺序</span>
            <span class="status-badge">{{ selectedImages.length }} / {{ MAX_IMAGES }} 张</span>
          </div>
          <div class="flex items-center gap-1.5">
            <button type="button" class="btn btn-outline btn-xs" :disabled="!visiblePoolImages.length" @click="selectTopVisible">选前 6 张</button>
            <button v-if="selectedImages.length" type="button" class="btn btn-ghost btn-xs text-rose-600" @click="selectedIds = []">清空</button>
          </div>
        </div>

        <p v-if="selectionError" role="alert" class="text-xs text-danger-600">{{ selectionError }}</p>
        <div v-if="selectedIds.length" class="flex gap-2 overflow-x-auto pb-1">
          <div
            v-for="(img, idx) in orderedImages"
            :key="selectedIds[idx] + '-' + idx"
            data-testid="compose-selected-item"
            class="flex w-24 shrink-0 flex-col overflow-hidden rounded-md border border-primary-300 bg-white dark:border-primary-500/40 dark:bg-dark-900"
          >
            <div class="relative aspect-square bg-accent-50 dark:bg-dark-800">
              <span v-if="!img" class="grid h-full place-content-center text-xs text-danger-600">图片不可用</span>
              <VideoSlideImage v-else :image="img" :crop="crops.get(img.id)" class="relative" />
              <button
                v-if="img && crops.has(img.id)" type="button"
                class="absolute bottom-1 left-1 rounded bg-black/70 px-1.5 py-0.5 text-xs text-white"
                :aria-label="`恢复第 ${idx + 1} 张全图`" @click="crops.delete(img.id)"
              >恢复全图</button>
              <span class="absolute left-1 top-1 rounded bg-primary-600 px-1.5 py-0.5 text-[10px] font-semibold text-white">{{ idx + 1 }}</span>
              <button
                type="button"
                class="absolute right-1 top-1 grid size-5 place-items-center rounded-full bg-black/65 text-white hover:bg-rose-600"
                :aria-label="`移出第 ${idx + 1} 张图片`"
                @click="removeSelected(idx)"
              >
                <PhX :size="11" />
              </button>
            </div>
            <div class="flex items-center justify-between px-1 py-1">
              <button type="button" class="btn btn-ghost !p-0.5" :disabled="idx === 0" :aria-label="`前移第 ${idx + 1} 张`" @click="moveSelected(idx, -1)">
                <PhArrowLeft :size="12" />
              </button>
              <span class="muted text-[10px]">{{ secondsPerImage }}s</span>
              <button type="button" class="btn btn-ghost !p-0.5" :disabled="idx === selectedIds.length - 1" :aria-label="`后移第 ${idx + 1} 张`" @click="moveSelected(idx, 1)">
                <PhArrowRight :size="12" />
              </button>
            </div>
          </div>
        </div>
        <p v-else class="muted py-3 text-center text-xs">请在下方点击勾选要合成视频的商品图片（建议 3～6 张已去中文精修图）</p>
      </section>

      <!-- 2. 从商品图片池勾选 -->
      <section class="rounded-lg border border-accent-200 p-3 dark:border-dark-700">
        <div class="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
          <span class="font-semibold text-accent-900 dark:text-white">商品图片池（{{ visiblePoolImages.length }} 张）</span>
          <select
            v-if="languageOptions.length > 1"
            v-model="filterLang"
            aria-label="按图片语言筛选"
            class="input !w-auto !py-0.5 text-xs"
          >
            <option value="all">全部语言</option>
            <option v-for="lang in languageOptions" :key="lang" :value="lang">
              {{ lang === 'original' ? '原图 / 未标注' : lang }}
            </option>
          </select>
        </div>

        <div v-if="visiblePoolImages.length" class="grid max-h-48 grid-cols-4 gap-2 overflow-y-auto sm:grid-cols-6">
          <button
            v-for="img in visiblePoolImages"
            :key="img.id"
            type="button"
            data-testid="compose-pool-image"
            :aria-pressed="selectedIds.includes(img.id)"
            class="group relative overflow-hidden rounded-md border text-left transition"
            :class="selectedIds.includes(img.id) ? 'border-primary-500 ring-2 ring-primary-200 dark:ring-primary-500/35' : 'border-accent-200 hover:border-accent-400 dark:border-dark-700'"
            @click="toggleImage(img.id)"
          >
            <div class="aspect-square bg-accent-50 dark:bg-dark-800">
              <img
                :src="imagePreviewUrl(img)"
                alt=""
                loading="lazy"
                class="h-full w-full object-contain"
                @error="handleImageFallback($event, imageFallbackUrl(img, 'preview'))"
              />
            </div>
            <span
              v-if="selectedIds.includes(img.id)"
              class="absolute right-1 top-1 grid size-5 place-items-center rounded-full bg-primary-600 text-[10px] font-bold text-white"
            >
              <PhCheck :size="11" weight="bold" />
            </span>
            <span class="block truncate px-1 py-0.5 text-[10px] text-accent-600 dark:text-accent-300">
              {{ img.targetLanguage && img.targetLanguage !== 'original' ? img.targetLanguage : imageSourceLabel(img) }}
            </span>
          </button>
        </div>
        <p v-else class="muted py-4 text-center text-xs">当前商品暂无可用图片，请先上传或采集图片。</p>
      </section>

      <!-- 3. 合成参数 -->
      <section class="grid gap-3 rounded-lg border border-accent-200 p-3 text-xs sm:grid-cols-2 dark:border-dark-700">
        <label class="grid gap-1">
          <span class="font-medium">视频画幅</span>
          <select v-model="aspectRatio" aria-label="合成视频画幅" class="input !py-1 text-xs">
            <option value="1:1">1:1 正方形（1080×1080，平台最通用）</option>
            <option value="9:16">9:16 竖屏（1080×1920）</option>
            <option value="16:9">16:9 横屏（1920×1080）</option>
          </select>
        </label>

        <label class="grid gap-1">
          <span class="flex justify-between font-medium"><span>单图展示时长</span><span class="tabular-nums">{{ secondsPerImage }} 秒</span></span>
          <input v-model.number="secondsPerImage" type="range" min="1.5" max="6" step="0.5" aria-label="单图展示时长" class="accent-primary-600" />
        </label>

        <label class="grid gap-1">
          <span class="font-medium">画面适配</span>
          <select v-model="fitMode" aria-label="合成画面适配" class="input !py-1 text-xs">
            <option value="blur_fill">模糊背景填充（完整展示商品不裁切）</option>
            <option value="white_pad">纯白底居中留边（白底图推荐）</option>
            <option value="cover">铺满画布居中裁切</option>
          </select>
        </label>

        <label class="grid gap-1">
          <span class="font-medium">运镜效果</span>
          <select v-model="motion" aria-label="合成运镜效果" class="input !py-1 text-xs">
            <option value="ken_burns">智能推拉摇移（交替运镜）</option>
            <option value="zoom_in">统一缓慢放大</option>
            <option value="static">静止切换（速度最快）</option>
          </select>
        </label>

        <label class="grid gap-1">
          <span class="font-medium">转场方式</span>
          <select v-model="transition" aria-label="合成转场方式" class="input !py-1 text-xs">
            <option value="fade">柔和淡入淡出</option>
            <option value="slideleft">左滑切换</option>
            <option value="wipeleft">平滑擦除</option>
            <option value="none">无转场（直接切图）</option>
          </select>
        </label>

        <label class="grid gap-1">
          <span class="font-medium">视频文件名（可选）</span>
          <input v-model="filename" type="text" maxlength="120" class="input !py-1 text-xs" placeholder="默认按商品名称命名" />
        </label>

        <div class="grid gap-1.5 sm:col-span-2">
          <span class="font-medium">叠加卖点字幕（可选，支持俄语 / 西语 / 英语 / 中文）</span>
          <div class="flex flex-wrap gap-2">
            <input
              v-model="subtitleText"
              type="text"
              maxlength="200"
              aria-label="合成卖点字幕"
              class="input min-w-[200px] flex-1 !py-1 text-xs"
              placeholder="留空则不加字，例如：Быстрая доставка · Высокое качество"
            />
            <select v-model="subtitleBgStyle" aria-label="合成字幕样式" class="input !w-auto !py-1 text-xs">
              <option value="bar">半透明底条</option>
              <option value="solid_bar">实黑底条</option>
              <option value="outline">白字黑描边</option>
            </select>
          </div>
        </div>
      </section>

      <!-- 4. 背景音乐 -->
      <section class="rounded-lg border border-accent-200 p-3 dark:border-dark-700">
        <div class="mb-2 flex items-center justify-between gap-2 text-xs">
          <div class="flex items-center gap-1.5 font-semibold text-accent-900 dark:text-white">
            <PhMusicNotes :size="14" />
            <span>背景音乐</span>
          </div>
          <span class="muted">选中后直接点上方「播放预览」即可同步试听</span>
        </div>
        <div class="flex flex-wrap items-center gap-4 text-xs">
          <label class="inline-flex cursor-pointer items-center gap-1.5">
            <input v-model="audioMode" type="radio" value="replace_bgm" @change="userChangedAudio = true">
            <span>配背景音乐</span>
          </label>
          <label class="inline-flex cursor-pointer items-center gap-1.5">
            <input v-model="audioMode" type="radio" value="mute" @change="userChangedAudio = true">
            <span>静音无声</span>
          </label>
        </div>
        <div v-if="audioMode === 'replace_bgm'" class="mt-2.5">
          <VideoBgmPicker
            ref="bgmPickerRef"
            :builtin="builtinBgms"
            :history="historyBgms"
            :selected-id="effectiveBgmId"
            :loading="bgmLoading"
            :uploading="bgmUploading"
            :upload-label="bgmUploadLabel"
            :removing-id="bgmRemovingId"
            :error="bgmError"
            @select="id => emit('update:bgmId', id)"
            @upload="files => emit('uploadBgm', files)"
            @remove="item => emit('removeBgm', item)"
            @preview-start="handleBgmPickerPreviewStart"
          />
        </div>
        <p v-else-if="bgmError" role="alert" class="mt-2 text-xs text-red-600 dark:text-red-400">{{ bgmError }}</p>
      </section>

      <p v-if="localError" role="alert" class="text-xs text-red-600 dark:text-red-400">{{ localError }}</p>
    </div>

    <template #footer>
      <div class="flex w-full flex-wrap items-center justify-between gap-2">
        <span class="muted text-xs">自动输出 H.264 / 25fps 合规 MP4 并存入商品视频池</span>
        <div class="flex items-center gap-2">
          <button type="button" class="btn btn-outline btn-sm" @click="stopPreview(true); emit('close')">取消</button>
          <button type="button" class="btn btn-primary btn-sm" :disabled="!canSubmit" @click="handleSubmit">
            <PhFilmStrip :size="14" />开始合成视频
          </button>
        </div>
      </div>
    </template>
  </WorkspaceDialog>
</template>
