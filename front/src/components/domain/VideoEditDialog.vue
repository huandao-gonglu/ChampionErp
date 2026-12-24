<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch, type CSSProperties } from 'vue'
import {
  PhCaretDown,
  PhArrowCounterClockwise,
  PhArrowClockwise,
  PhSkipBack,
  PhSkipForward,
  PhScissors,
  PhFilmStrip,
  PhSubtitles,
  PhLink,
  PhLinkBreak,
  PhCornersOut,
  PhEraser,
  PhMusicNotes,
  PhPause,
  PhPlay,
  PhPlus,
  PhSparkle,
  PhSpeakerHigh,
  PhSpeakerSlash,
  PhSpinnerGap,
  PhTranslate,
  PhTrash,
  PhX,
} from '@phosphor-icons/vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { useVideoEditHistory, type VideoDraftReceipt } from '@/composables/useVideoEditHistory'
import VideoEditTimeline from './VideoEditTimeline.vue'
import VideoSubtitleLayer from './VideoSubtitleLayer.vue'
import VideoBgmPicker from './VideoBgmPicker.vue'
import { scanDesktopSubtitles, type VideoCorrection, type VideoProjectView } from '@/api/videoTasks'
import { hasLocalOperations } from '@/utils/desktop'
import { translateText } from '@/api/workflow/translation'
import type { NormalizedRect } from '@/utils/videoSubtitleOcr'
import { renderInpaintPreviewCanvas, type PreviewInpaintBox } from '@/utils/videoInpaintPreview'
import {
  MAX_VIDEO_SEGMENTS, MAX_VIDEO_SUBTITLES, outputClip, placeSegments, projectSpan, removeInterval,
  toEditedTime, toSourceTime, validSegments,
} from '@/utils/videoTimeline'
import type { BackendVideoAsset } from '@/types/workflow'
import type {
  VideoAudioMode,
  VideoBgmItem,
  VideoCropConfig,
  VideoMaskItem,
  VideoMaskStyle,
  VideoReprocessVisualOptions,
  VideoSegment,
  VideoSubtitleBgStyle,
  VideoSubtitleEraseMode,
  VideoSubtitleItem,
} from '@/api/productVideos'

type DrawTool = 'none' | 'mask' | 'roi'
type ResizeHandle = 'n' | 's' | 'w' | 'e' | 'nw' | 'ne' | 'sw' | 'se'
type OperationKey = 'crop' | 'mask' | 'mute' | 'bgm' | 'subtitles'

interface RectBox {
  x: number
  y: number
  w: number
  h: number
}

interface EditableMask extends VideoMaskItem {
  uid: string
}

interface EditableSubtitle extends VideoSubtitleItem {
  uid: string
  sourceText?: string
  translatedTo?: string
  eraseBox?: RectBox
  x: number
  y: number
  w: number
  h: number
}

interface ActiveOperationChip {
  key: OperationKey
  label: string
}

export interface VideoEditSubmitPayload {
  receipt: VideoDraftReceipt
  audioMode: VideoAudioMode
  bgmId: string
  visual: VideoReprocessVisualOptions
}

const props = defineProps<{
  productId: string
  asset: BackendVideoAsset | null
  projectView?: VideoProjectView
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
  submit: [payload: VideoEditSubmitPayload]
  'update:bgmId': [id: string]
  uploadBgm: [files: File[]]
  removeBgm: [item: VideoBgmItem]
}>()

const MAX_MASKS = 60
const MIN_CROP_SIZE = 0.2
const MIN_BOX_W = 0.04
const MIN_BOX_H = 0.04
const MIN_SUB_W = 0.1
const MIN_SUB_H = 0.05
const MIX_BGM_VOLUME = 0.25

const TARGET_LANGUAGES = [
  { code: 'ru', label: '俄语' },
  { code: 'es', label: '西语' },
  { code: 'en', label: '英语' },
  { code: 'pt', label: '葡语' },
  { code: 'fr', label: '法语' },
  { code: 'de', label: '德语' },
]

const videoEl = ref<HTMLVideoElement | null>(null)
const inpaintCanvasEl = ref<HTMLCanvasElement | null>(null)
const stageEl = ref<HTMLDivElement | null>(null)
const bgmPickerRef = ref<InstanceType<typeof VideoBgmPicker> | null>(null)
const isPlaying = ref(false)
const currentTime = ref(0)
const sourceDuration = ref(0)
const segments = ref<VideoSegment[]>([])
const mediaAspect = ref(1)

// 单画布直操状态：裁剪常驻四边，打码与限定区按需切换画笔，所有修改自然叠加
const drawTool = ref<DrawTool>('none')
const origAudioOn = ref(true)
const selectedBgmId = ref('')
const bgmPickerOpen = ref(false)
const pendingBgmUpload = ref(false)
const opsExpanded = ref(false)

const defaultMaskStyle = ref<VideoMaskStyle>('inpaint')
const defaultSubtitleEraseMode = ref<VideoSubtitleEraseMode>('blur')
const defaultSubtitleBgStyle = ref<VideoSubtitleBgStyle>('outline')
const showTranslatedSubtitles = ref(true)
const masks = ref<EditableMask[]>([])
const selectedMaskUid = ref('')
const cropBox = reactive<RectBox>({ x: 0, y: 0, w: 1, h: 1 })
const subtitles = ref<EditableSubtitle[]>([])
const selectedSubUid = ref('')
const scanTaskId = ref('')
const scanRoi = ref<NormalizedRect | null>(null)
const targetLanguage = ref('ru')
const autoSubRunning = ref(false)
const autoSubStatus = ref('')
const autoSubError = ref('')
const localError = ref('')

let autoSubAbort: AbortController | null = null
let bgmAudio: HTMLAudioElement | null = null
let loadedBgmSrc = ''
let inpaintRafId = 0
let inpaintVfcId = 0
let cutTimer: ReturnType<typeof setTimeout> | undefined

type VideoFrameCapable = HTMLVideoElement & {
  requestVideoFrameCallback?: (cb: (now: number, meta: { mediaTime: number }) => void) => number
  cancelVideoFrameCallback?: (handle: number) => void
}

let seq = 1
const nextUid = (prefix: string) => `${prefix}-${seq++}`

type DragState =
  | {
      kind: 'create'
      target: 'mask' | 'scan_roi'
      pointerId: number
      startX: number
      startY: number
      curX: number
      curY: number
    }
  | {
      kind: 'move'
      target: 'mask' | 'subtitle' | 'scan_roi'
      uid?: string
      pointerId: number
      startX: number
      startY: number
      origin: RectBox
    }
  | {
      kind: 'resize'
      target: 'mask' | 'crop' | 'subtitle' | 'scan_roi'
      uid?: string
      handle: ResizeHandle
      pointerId: number
      startX: number
      startY: number
      origin: RectBox
    }

const dragState = ref<DragState | null>(null)

const RESIZE_HANDLES: { id: ResizeHandle; cls: string; label: string }[] = [
  { id: 'nw', cls: '-left-1.5 -top-1.5 size-3 cursor-nwse-resize', label: '左上角' },
  { id: 'ne', cls: '-right-1.5 -top-1.5 size-3 cursor-nesw-resize', label: '右上角' },
  { id: 'sw', cls: '-bottom-1.5 -left-1.5 size-3 cursor-nesw-resize', label: '左下角' },
  { id: 'se', cls: '-bottom-1.5 -right-1.5 size-3 cursor-nwse-resize', label: '右下角' },
  { id: 'n', cls: '-top-1.5 left-1/2 h-2.5 w-6 -translate-x-1/2 cursor-ns-resize', label: '上边' },
  { id: 's', cls: '-bottom-1.5 left-1/2 h-2.5 w-6 -translate-x-1/2 cursor-ns-resize', label: '下边' },
  { id: 'w', cls: '-left-1.5 top-1/2 h-6 w-2.5 -translate-y-1/2 cursor-ew-resize', label: '左边' },
  { id: 'e', cls: '-right-1.5 top-1/2 h-6 w-2.5 -translate-y-1/2 cursor-ew-resize', label: '右边' },
]

const previewMode = ref<'edit' | 'clean' | 'original'>('edit')
const originalPreview = computed(() => previewMode.value === 'original')
const fps = computed(() => props.asset?.fps || 30)
const sourceFrames = computed(() => Math.max(1, Math.round(sourceDuration.value * fps.value)))
const videoClips = computed(() => placeSegments(segments.value.length
  ? segments.value
  : [{ start_frame: 0, end_frame: sourceFrames.value }]))
const frameCount = computed(() => videoClips.value.reduce((n, c) => n + c.length, 0))
const hasCuts = computed(() => frameCount.value < sourceFrames.value)
const duration = computed(() => hasCuts.value ? frameCount.value / fps.value : sourceDuration.value)
const playheadFrame = computed(() => Math.min(frameCount.value - 1, Math.floor(currentTime.value * fps.value + 1e-6)))
const videoIndex = computed(() => outputClip(videoClips.value, playheadFrame.value))
const splitDisabledReason = computed(() => {
  if (videoClips.value.length >= MAX_VIDEO_SEGMENTS) return `最多分割为 ${MAX_VIDEO_SEGMENTS} 段`
  if (currentTime.value >= duration.value || playheadFrame.value === videoClips.value[videoIndex.value]?.offset) {
    return '请先将播放头移到片段内部'
  }
  return ''
})
const inspector = ref<HTMLElement | null>(null)
const bgmSection = ref<HTMLElement | null>(null)
const editEraseUid = ref('')
const languageName = computed(() => TARGET_LANGUAGES.find(lang => lang.code === targetLanguage.value)?.label)
const languageChanged = computed(() => showTranslatedSubtitles.value && subtitles.value.some(s =>
  s.sourceText && s.translatedTo !== targetLanguage.value && s.text.trim()))
const missingTranslation = computed(() => showTranslatedSubtitles.value
  ? subtitles.value.findIndex(s => !s.text.trim() || (s.sourceText && s.text.trim() === s.sourceText.trim()))
  : -1)
function timeIssue(items: (EditableMask | EditableSubtitle)[], unit: string) {
  for (const [i, item] of items.entries()) {
    const start = item.start_sec ?? 0
    const end = item.end_sec ?? duration.value
    if (duration.value > 0 && (start >= duration.value || end > duration.value + 0.001)) {
      return `第 ${i + 1} ${unit}的时间超出视频时长`
    }
    if ((item.end_sec != null || duration.value > 0) && end <= start) {
      return `第 ${i + 1} ${unit}的结束时间必须大于开始时间`
    }
  }
  return ''
}
const invalidTime = computed(() => timeIssue(subtitles.value, '条字幕') || timeIssue(masks.value, '个打码区域'))
const submissionIssue = computed(() => {
  if (invalidTime.value) return invalidTime.value
  if (missingTranslation.value >= 0) return `第 ${missingTranslation.value + 1} 条缺少译文，请补充译文或选择「仅去除原字幕」`
  if (languageChanged.value) return `现有字幕尚未切换为${languageName.value}，请重新翻译`
  if (props.projectView?.missing_music && selectedBgmId.value && selectedBgmId.value === props.projectView.project.options.bgm_id) {
    return '原配乐已变化，请换曲或移除配乐'
  }
  if (selectedBgmId.value && !activeBgmItem.value && !props.bgmLoading) return '原配乐不可用，请换曲或移除配乐'
  if (subtitles.value.some(s => s.text.length > 200) && showTranslatedSubtitles.value) return '单条字幕最多 200 字，请缩短译文'
  const eraseCount = subtitles.value.filter(s =>
    (!showTranslatedSubtitles.value || s.eraseBox) && s.erase_mode !== 'none').length
  if (masks.value.length + eraseCount > MAX_MASKS) return `打码和独立遮挡区域合计最多 ${MAX_MASKS} 个`
  return ''
})

function snapshot() {
  return {
    segments: segments.value.length ? segments.value : undefined,
    crop: { ...cropBox }, masks: masks.value, subtitles: subtitles.value,
    originalAudio: origAudioOn.value, music: selectedBgmId.value,
    translated: showTranslatedSubtitles.value, language: targetLanguage.value,
    maskStyle: defaultMaskStyle.value, erase: defaultSubtitleEraseMode.value,
    background: defaultSubtitleBgStyle.value, roi: scanRoi.value, scanTaskId: scanTaskId.value,
  }
}
function restore(state: ReturnType<typeof snapshot>) {
  if (!Array.isArray(state.masks) || !Array.isArray(state.subtitles) || !state.crop ||
    !validSegments(state.segments ?? [], sourceFrames.value) ||
    !state.subtitles.every(s => typeof s?.text === 'string' && typeof s.uid === 'string') ||
    !state.masks.every(m => typeof m?.uid === 'string')) throw new Error('编辑草稿格式无效')
  const sourceTime = playbackSourceTime(currentTime.value)
  const timelineChanged = JSON.stringify(segments.value) !== JSON.stringify(state.segments ?? [])
  segments.value = state.segments ?? []
  if (timelineChanged) {
    pausePreview()
    jumpToTime(hasCuts.value ? toEditedTime(videoClips.value, sourceTime, fps.value) : sourceTime)
  }
  Object.assign(cropBox, state.crop)
  masks.value = state.masks
  subtitles.value = state.subtitles
  origAudioOn.value = state.originalAudio
  selectedBgmId.value = state.music
  showTranslatedSubtitles.value = state.translated
  targetLanguage.value = state.language
  defaultMaskStyle.value = state.maskStyle
  defaultSubtitleEraseMode.value = state.erase
  defaultSubtitleBgStyle.value = state.background
  scanRoi.value = state.roi
  scanTaskId.value = state.scanTaskId || ''
  for (const item of [...state.masks, ...state.subtitles]) {
    seq = Math.max(seq, (Number(item.uid.split('-').at(-1)) || 0) + 1)
  }
  if (!state.subtitles.some(s => s.uid === selectedSubUid.value)) selectedSubUid.value = state.subtitles[0]?.uid || ''
  if (!state.masks.some(m => m.uid === selectedMaskUid.value)) selectedMaskUid.value = state.masks[0]?.uid || ''
  editEraseUid.value = ''
  drawTool.value = 'none'
  autoSubError.value = ''
  localError.value = ''
}

const history = useVideoEditHistory(snapshot, restore, () => !!dragState.value)
const { canUndo, canRedo, status: draftStatus } = history
function historyStep(redo = false) {
  if (autoSubRunning.value || props.bgmUploading) return
  if (redo) history.redo()
  else history.undo()
}
function handleShortcut(e: KeyboardEvent) {
  if (e.target instanceof HTMLElement && e.target.matches('input, textarea, select, [contenteditable]')) return
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
    e.preventDefault()
    historyStep(e.shiftKey)
  } else if (!e.ctrlKey && !e.metaKey && ['ArrowLeft', 'ArrowRight'].includes(e.key)) {
    e.preventDefault()
    stepFrame(e.key === 'ArrowLeft' ? -1 : 1)
  }
}

function pausePreview() {
  if (videoEl.value && !videoEl.value.paused) videoEl.value.pause()
  stopSyncBgm(false)
}
function stepFrame(delta: number) {
  pausePreview()
  const last = Math.max(0, Math.round(duration.value * fps.value) - 1)
  const frame = Math.min(last, Math.floor(currentTime.value * fps.value + 0.00001))
  const next = Math.max(0, Math.min(last, frame + delta))
  // 取帧中点，避免浏览器把边界上的小数时间定位到前一帧。
  jumpToTime((next + 0.5) / fps.value)
}

function splitVideo() {
  if (autoSubRunning.value || splitDisabledReason.value) return
  pausePreview()
  const index = videoIndex.value
  const clip = videoClips.value[index]!
  const frame = playheadFrame.value
  const at = clip.start_frame + frame - clip.offset
  const next = videoClips.value.map(({ start_frame, end_frame }) => ({ start_frame, end_frame }))
  next.splice(index, 1, { start_frame: clip.start_frame, end_frame: at }, { start_frame: at, end_frame: clip.end_frame })
  segments.value = next
  jumpToTime(frame / fps.value)
}

function deleteVideoClip() {
  if (autoSubRunning.value || videoClips.value.length < 2 || invalidTime.value) return
  pausePreview()
  const index = videoIndex.value
  const removed = videoClips.value[index]!
  masks.value = removeInterval(masks.value, fps.value, frameCount.value, removed)
  subtitles.value = removeInterval(subtitles.value, fps.value, frameCount.value, removed)
  if (!masks.value.some(m => m.uid === selectedMaskUid.value)) selectedMaskUid.value = masks.value[0]?.uid || ''
  if (!subtitles.value.some(s => s.uid === selectedSubUid.value)) selectedSubUid.value = subtitles.value[0]?.uid || ''
  segments.value = videoClips.value.filter((_, i) => i !== index)
    .map(({ start_frame, end_frame }) => ({ start_frame, end_frame }))
  jumpToTime(Math.min(removed.offset, frameCount.value - 0.5) / fps.value)
}

function moveMask(uid: string, start: number, end: number) {
  const mask = masks.value.find(item => item.uid === uid)
  if (!mask) return
  mask.start_sec = start
  mask.end_sec = end
  selectClip('mask', uid)
}

function scrollToItem(uid: string) {
  void nextTick(() => {
    const el = Array.from(inspector.value?.querySelectorAll<HTMLElement>('[data-edit-id]') ?? [])
      .find(item => item.dataset.editId === uid)
    el?.scrollIntoView?.({ block: 'nearest' })
  })
}

function selectClip(track: 'subtitle' | 'mask', uid: string) {
  const item = (track === 'subtitle' ? subtitles.value : masks.value).find(row => row.uid === uid)
  if (!item) return
  pausePreview()
  bgmPickerOpen.value = false
  if (track === 'subtitle') selectedSubUid.value = uid
  else selectedMaskUid.value = uid
  jumpIntoRange(item.start_sec, item.end_sec)
  scrollToItem(uid)
}

function focusSubtitle(sub: EditableSubtitle) {
  pausePreview()
  selectedSubUid.value = sub.uid
  if (!isTimeActive(sub.start_sec, sub.end_sec)) jumpIntoRange(sub.start_sec, sub.end_sec)
}
function trimClip(track: 'subtitle' | 'mask', uid: string, side: 'start_sec' | 'end_sec', seconds: number) {
  const item = (track === 'subtitle' ? subtitles.value : masks.value).find(row => row.uid === uid)
  if (!item) return
  item[side] = seconds
  selectClip(track, uid)
  jumpToTime(Math.max(0, seconds + (side === 'start_sec' ? 0.5 : -0.5) / fps.value))
}

const currentSubtitle = computed(() => subtitles.value.find(s => isTimeActive(s.start_sec, s.end_sec)))
watch(() => currentSubtitle.value?.uid, uid => {
  if (uid && isPlaying.value && !bgmPickerOpen.value && !inspector.value?.contains(document.activeElement)) {
    scrollToItem(uid)
  }
})
watch(bgmPickerOpen, open => {
  if (open) void nextTick(() => bgmSection.value?.scrollIntoView?.({ block: 'start' }))
})
function toggleLink(sub: EditableSubtitle) {
  if (sub.eraseBox) {
    delete sub.eraseBox
  } else {
    sub.eraseBox = { x: sub.x, y: sub.y, w: sub.w, h: sub.h }
  }
  editEraseUid.value = ''
  previewMode.value = 'edit'
  selectClip('subtitle', sub.uid)
}
function setText(sub: EditableSubtitle, e: Event) {
  sub.text = (e.target as HTMLTextAreaElement).value
  sub.translatedTo = targetLanguage.value
}
function editingErase(sub: EditableSubtitle) {
  return !!sub.eraseBox && sub.erase_mode !== 'none' && (!showTranslatedSubtitles.value || editEraseUid.value === sub.uid)
}
function subtitleRect(sub: EditableSubtitle) {
  return editingErase(sub) ? sub.eraseBox! : sub
}

const allBgmItems = computed(() => [...props.builtinBgms, ...props.historyBgms])
const activeBgmItem = computed(() => {
  const id = selectedBgmId.value
  if (!id) return null
  return allBgmItems.value.find(item => item.id === id) || null
})

const audioMode = computed<VideoAudioMode>(() => {
  const hasBgm = Boolean(selectedBgmId.value)
  if (origAudioOn.value && hasBgm) return 'mix_bgm'
  if (!origAudioOn.value && hasBgm) return 'replace_bgm'
  if (!origAudioOn.value && !hasBgm) return 'mute'
  return 'keep'
})

const usesBgmAudio = computed(() => audioMode.value === 'replace_bgm' || audioMode.value === 'mix_bgm')

function bgmUrlFor(id: string) {
  return id ? '/file?bgm=' + encodeURIComponent(id) : ''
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
  const url = bgmUrlFor(id)
  if (!url) {
    stopSyncBgm(true)
    return null
  }
  if (!bgmAudio) {
    bgmAudio = new Audio()
    bgmAudio.loop = true
    bgmAudio.preload = 'auto'
    bgmAudio.addEventListener('loadedmetadata', () => {
      if (isPlaying.value && usesBgmAudio.value) {
        syncBgmPosition(currentTime.value)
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

function syncBgmPosition(videoSeconds: number) {
  if (!bgmAudio) return
  const safeTime = Math.max(0, Number.isFinite(videoSeconds) ? videoSeconds : 0)
  const bgmDur = bgmAudio.duration
  const target = Number.isFinite(bgmDur) && bgmDur > 0 ? safeTime % bgmDur : safeTime
  try {
    if (Math.abs((bgmAudio.currentTime || 0) - target) > 0.12) {
      bgmAudio.currentTime = target
    }
  } catch {
    // 音频元数据未就绪时忽略，待 loadedmetadata 补齐对齐。
  }
}

function syncPlaybackAudio(playing: boolean, timeSec = currentTime.value) {
  const el = videoEl.value
  if (el) {
    el.muted = !originalPreview.value && !origAudioOn.value
  }
  if (originalPreview.value || !playing || !props.asset || !usesBgmAudio.value || !selectedBgmId.value) {
    stopSyncBgm(false)
    return
  }
  bgmPickerRef.value?.stopPreview()
  const audio = ensureSyncBgmAudio(selectedBgmId.value)
  if (!audio) return
  try {
    audio.volume = audioMode.value === 'mix_bgm' ? MIX_BGM_VOLUME : 1
  } catch {
    // 部分无头环境 volume 为只读属性，安全忽略。
  }
  syncBgmPosition(timeSec)
  void audio.play().catch(() => {})
}

function cancelAutoSubtitle() {
  if (autoSubAbort) {
    autoSubAbort.abort()
    autoSubAbort = null
  }
  autoSubRunning.value = false
  autoSubStatus.value = ''
}

function stopInpaintRaf() {
  clearCutTimer()
  if (inpaintRafId) {
    cancelAnimationFrame(inpaintRafId)
    inpaintRafId = 0
  }
  if (inpaintVfcId) {
    const v = videoEl.value as VideoFrameCapable | null
    v?.cancelVideoFrameCallback?.(inpaintVfcId)
    inpaintVfcId = 0
  }
}

function stopAllPlayback(clearBgm = false) {
  stopInpaintRaf()
  cancelAutoSubtitle()
  if (videoEl.value && !videoEl.value.paused) {
    videoEl.value.pause()
  }
  isPlaying.value = false
  stopSyncBgm(clearBgm)
  bgmPickerRef.value?.stopPreview()
}

function resetCrop() {
  cropBox.x = 0
  cropBox.y = 0
  cropBox.w = 1
  cropBox.h = 1
}

function resetAllEdits() {
  scanTaskId.value = ''
  if (segments.value.length) {
    pausePreview()
    segments.value = []
    jumpToTime(0)
  }
  editEraseUid.value = ''
  previewMode.value = 'edit'
  targetLanguage.value = 'ru'
  drawTool.value = 'none'
  origAudioOn.value = true
  selectedBgmId.value = ''
  bgmPickerOpen.value = false
  pendingBgmUpload.value = false
  defaultMaskStyle.value = 'inpaint'
  defaultSubtitleEraseMode.value = 'blur'
  defaultSubtitleBgStyle.value = 'outline'
  showTranslatedSubtitles.value = true
  masks.value = []
  selectedMaskUid.value = ''
  resetCrop()
  subtitles.value = []
  selectedSubUid.value = ''
  scanRoi.value = null
  autoSubError.value = ''
  localError.value = ''
  dragState.value = null
  opsExpanded.value = false
  stopSyncBgm(false)
}

function resetEditor(asset: BackendVideoAsset | null) {
  stopAllPlayback(true)
  currentTime.value = 0
  sourceDuration.value = Math.max(0, Number(asset?.duration || 0))
  mediaAspect.value = asset && asset.width > 0 && asset.height > 0 ? asset.width / asset.height : 1
  resetAllEdits()
}

function loadSavedProject(view: VideoProjectView) {
  const { options, ocr, corrections, target_language, preset } = view.project
  const region = options.crop || {}
  const x = region.left || 0
  const y = region.top || 0
  Object.assign(cropBox, { x, y, w: 1 - x - (region.right || 0), h: 1 - y - (region.bottom || 0) })
  segments.value = options.segments || []
  origAudioOn.value = ['keep', 'mix_bgm'].includes(options.audio_mode)
  selectedBgmId.value = options.bgm_id || ''
  targetLanguage.value = TARGET_LANGUAGES.find(row => row.code === target_language || row.label === target_language)?.code
    || (target_language || 'ru').split('-')[0]!
  scanRoi.value = view.project.roi || null
  const detected = ocr.segments || []
  const trusted = (ocr.trusted || []).map(i => detected[i]!)
  const linked = new Set(corrections.map(row => row.mask_index).filter(n => n != null))
  const autoErase = preset === 'clean' && trusted.length && options.masks?.length === trusted.length
  const remainingMasks = (options.masks || []).filter((_, i) => !linked.has(i) && !autoErase)
  masks.value = remainingMasks.map(row => ({ ...row, uid: nextUid('mask') }))
  subtitles.value = (options.subtitles || []).map((row, i) => {
    const correction = corrections.find(entry => entry.subtitle_index === i)
    const mask = correction?.mask_index != null ? options.masks?.[correction.mask_index] : undefined
    return { ...row, uid: nextUid('sub'), x: row.x ?? 0.08, y: row.y ?? 0.78, w: row.w ?? 0.84, h: row.h ?? 0.14,
      sourceText: correction?.source_text ?? (preset === 'translate' ? trusted[i]?.sourceText : undefined),
      translatedTo: correction?.translated_to || targetLanguage.value,
      eraseBox: mask && { x: mask.x, y: mask.y, w: mask.w, h: mask.h }, erase_mode: mask?.style || row.erase_mode }
  })
  for (const [index, mask] of (options.masks || []).entries()) {
    const change = corrections.find(row => row.mask_index === index && row.subtitle_index == null)
    if (autoErase || change) {
      subtitles.value.push({ uid: nextUid('sub'), text: '', sourceText: change?.source_text || trusted[index]?.sourceText,
        x: mask.x, y: mask.y, w: mask.w, h: mask.h, erase_mode: mask.style,
        start_sec: mask.start_sec, end_sec: mask.end_sec, bg_style: 'outline', font_size: 'medium' })
    }
  }
  if (!subtitles.value.length && !masks.value.length && !view.project.quality.passed) {
    subtitles.value = detected.filter((_, i) => !ocr.excluded?.includes(i)).map(row => ({
      uid: nextUid('sub'), text: '', sourceText: row.sourceText, start_sec: row.startSec, end_sec: row.endSec,
      x: row.x, y: row.y, w: row.w, h: row.h, erase_mode: 'inpaint', bg_style: 'outline', font_size: 'medium',
    }))
    autoSubError.value = view.project.quality.review_points?.[0]?.reason || '请检查识别结果'
  }
  showTranslatedSubtitles.value = !!options.subtitles?.length || preset === 'translate'
  selectedSubUid.value = subtitles.value[0]?.uid || ''
  selectedMaskUid.value = masks.value[0]?.uid || ''
  defaultSubtitleEraseMode.value = subtitles.value[0]?.erase_mode || 'inpaint'
  defaultSubtitleBgStyle.value = subtitles.value[0]?.bg_style || 'outline'
  if (view.missing_music) localError.value = '原配乐已失效，请重新选曲'
}

watch([() => props.productId, () => props.asset?.id, () => props.projectView?.project_id], ([productId, id, key]) => {
  resetEditor(props.asset)
  if (id && props.projectView) loadSavedProject(props.projectView)
  history.begin(productId, id && key ? id + ':' + key : id || '')
}, { immediate: true })

// 同步删除当前选中历史音源后的回退逻辑
watch(allBgmItems, (items, oldItems) => {
  if (!selectedBgmId.value) return
  if (oldItems.some(item => item.id === selectedBgmId.value) && !items.some(item => item.id === selectedBgmId.value)) {
    localError.value = '原配乐不可用，请选择新曲目或移除配乐'
  }
})

// 上传新音频完成后自动选中到背景音乐轨
watch(() => props.bgmId, (nextId) => {
  if (!props.asset || !nextId) return
  if (pendingBgmUpload.value) {
    pendingBgmUpload.value = false
    handleSelectBgm(nextId)
  }
})

watch(() => props.bgmUploading, (uploading) => {
  if (!uploading && pendingBgmUpload.value) {
    pendingBgmUpload.value = false
    if (props.bgmId) handleSelectBgm(props.bgmId)
  }
})

function handleSelectBgm(id: string) {
  if (!id) return
  const wasEmpty = !selectedBgmId.value
  selectedBgmId.value = id
  // 首次配乐默认关闭原视频中文解说声；用户可随时点小喇叭重新打开原声混音
  if (wasEmpty) {
    origAudioOn.value = false
  }
  emit('update:bgmId', id)
}

function handleClearBgm() {
  selectedBgmId.value = ''
  bgmPickerOpen.value = false
  bgmPickerRef.value?.stopPreview()
  stopSyncBgm(false)
}

function handleUploadBgm(files: File[]) {
  pendingBgmUpload.value = true
  emit('uploadBgm', files)
}

function toggleOriginalAudio() {
  origAudioOn.value = !origAudioOn.value
}

// 顶部打码方式下拉与当前选中手动打码框联动
const activeMask = computed(() => {
  if (selectedMaskUid.value) {
    const found = masks.value.find(m => m.uid === selectedMaskUid.value)
    if (found) return found
  }
  return masks.value.length === 1 ? masks.value[0]! : null
})

const toolbarMaskStyle = computed<VideoMaskStyle>({
  get() {
    return activeMask.value ? activeMask.value.style : defaultMaskStyle.value
  },
  set(nextStyle: VideoMaskStyle) {
    defaultMaskStyle.value = nextStyle
    if (activeMask.value) {
      activeMask.value.style = nextStyle
    }
  },
})

watch([origAudioOn, selectedBgmId, originalPreview], () => {
  if (!props.asset) return
  if (!originalPreview.value && usesBgmAudio.value && selectedBgmId.value) {
    ensureSyncBgmAudio(selectedBgmId.value)
  } else {
    stopSyncBgm(false)
  }
  syncPlaybackAudio(isPlaying.value, currentTime.value)
})

function setSubtitleMode(translate: boolean) {
  if (autoSubRunning.value || translate === showTranslatedSubtitles.value) return
  showTranslatedSubtitles.value = translate
  editEraseUid.value = ''
  autoSubError.value = ''
  if (translate) return
  // 仅去除时必须有遮罩。与模式切换一起记录，撤销时同时恢复原来的“不遮挡”设置。
  if (defaultSubtitleEraseMode.value === 'none') defaultSubtitleEraseMode.value = 'blur'
  for (const sub of subtitles.value) {
    if (!sub.erase_mode || sub.erase_mode === 'none') sub.erase_mode = defaultSubtitleEraseMode.value
  }
}

onBeforeUnmount(() => {
  stopAllPlayback(true)
})

const cropMargins = computed(() => ({
  top: Number(Math.max(0, cropBox.y).toFixed(4)),
  bottom: Number(Math.max(0, 1 - cropBox.y - cropBox.h).toFixed(4)),
  left: Number(Math.max(0, cropBox.x).toFixed(4)),
  right: Number(Math.max(0, 1 - cropBox.x - cropBox.w).toFixed(4)),
}))

const hasCrop = computed(() =>
  Math.max(cropMargins.value.top, cropMargins.value.bottom, cropMargins.value.left, cropMargins.value.right) >= 0.005,
)

const croppedPixelSize = computed(() => {
  const w = props.asset?.width || 1080
  const h = props.asset?.height || 1080
  return {
    w: Math.max(32, Math.floor(Math.round(w * cropBox.w) / 2) * 2),
    h: Math.max(32, Math.floor(Math.round(h * cropBox.h) / 2) * 2),
  }
})

const cropPercentLabel = computed(() => {
  const wPct = Math.round(cropBox.w * 100)
  const hPct = Math.round(cropBox.h * 100)
  return `${wPct}%×${hPct}%`
})

const validSubtitles = computed(() => subtitles.value.filter(item => item.text.trim().length > 0))
const effectivePureEraseSubtitles = computed(() =>
  subtitles.value.filter(item => (item.erase_mode || defaultSubtitleEraseMode.value) !== 'none'),
)
const hasEffectiveSubtitles = computed(() =>
  showTranslatedSubtitles.value ? validSubtitles.value.length > 0 : effectivePureEraseSubtitles.value.length > 0,
)
const hasSourceSubtitles = computed(() => subtitles.value.some(item => Boolean(item.sourceText?.trim())))
const timelineSubtitles = computed(() => showTranslatedSubtitles.value ? subtitles.value
  : subtitles.value.map(({ uid, start_sec, end_sec, sourceText }) => ({ uid, start_sec, end_sec, text: sourceText })))
// 仅去除模式识别的原文可直接补译。已手填的同语种译文保留。
const pendingSources = computed(() => subtitles.value.filter(sub =>
  sub.sourceText && !sub.translatedTo && !sub.text.trim()))
const canTranslatePending = computed(() =>
  showTranslatedSubtitles.value && !languageChanged.value && pendingSources.value.length > 0)
const scanLabel = computed(() => {
  if (showTranslatedSubtitles.value) return subtitles.value.length ? '重新识别翻译' : '提取并翻译字幕'
  return subtitles.value.length ? '重新识别并去除字幕' : '自动识别并去除字幕'
})
const hasVisualChange = computed(() => hasCuts.value || masks.value.length > 0 || hasCrop.value || hasEffectiveSubtitles.value)

const activeOperations = computed<ActiveOperationChip[]>(() => {
  const ops: ActiveOperationChip[] = []
  if (hasCrop.value) {
    ops.push({ key: 'crop', label: `裁剪 ${cropPercentLabel.value}` })
  }
  if (masks.value.length) {
    ops.push({ key: 'mask', label: `手动打码(${masks.value.length})` })
  }
  if (!origAudioOn.value) {
    ops.push({ key: 'mute', label: '关闭原声' })
  }
  if (selectedBgmId.value) {
    const bgmTitle = activeBgmItem.value?.name || '已选曲目'
    ops.push({ key: 'bgm', label: `背景音乐 · ${bgmTitle}` })
  }
  if (subtitles.value.length) {
    ops.push({
      key: 'subtitles',
      label: showTranslatedSubtitles.value
        ? `翻译字幕(${subtitles.value.length})`
        : `仅去除原字幕(${subtitles.value.length})`,
    })
  }
  return ops
})

// 首次添加操作时自动展开「操作」折叠区，方便直观查看与删减
watch(() => activeOperations.value.length, (nextLen, prevLen) => {
  if (nextLen > 0 && prevLen === 0) {
    opsExpanded.value = true
  } else if (nextLen === 0) {
    opsExpanded.value = false
  }
})

function removeOperation(key: OperationKey) {
  if (key === 'crop') {
    resetCrop()
    return
  }
  if (key === 'mask') {
    masks.value = []
    selectedMaskUid.value = ''
    if (drawTool.value === 'mask') drawTool.value = 'none'
    return
  }
  if (key === 'mute') {
    origAudioOn.value = true
    return
  }
  if (key === 'bgm') {
    handleClearBgm()
    return
  }
  if (key === 'subtitles') {
    subtitles.value = []
    selectedSubUid.value = ''
    editEraseUid.value = ''
    autoSubError.value = ''
  }
}

// 暂停态显示极简外边裁剪手柄与活动图层；播放态自动隐身所有手柄呈现干净成片预览
const isPlaybackPreview = computed(() => isPlaying.value || previewMode.value !== 'edit')
const showCroppedViewport = computed(() => isPlaybackPreview.value && !originalPreview.value && hasCrop.value)

const canSubmit = computed(() => {
  if (!props.asset || props.bgmUploading || autoSubRunning.value || submissionIssue.value) return false
  if (usesBgmAudio.value && (!selectedBgmId.value || !activeBgmItem.value)) return false
  if (audioMode.value === 'keep' && !hasVisualChange.value) return false
  return true
})

const viewportBoxStyle = computed(() => {
  const baseRatio = mediaAspect.value || 1
  const ratio = showCroppedViewport.value
    ? (baseRatio * cropBox.w) / Math.max(0.05, cropBox.h)
    : baseRatio
  return { aspectRatio: String(ratio), width: `min(100%, ${ratio * 100}cqh)` }
})

const stageTransformStyle = computed(() => {
  if (!showCroppedViewport.value) {
    return { left: '0%', top: '0%', width: '100%', height: '100%' }
  }
  const w = Math.max(0.05, cropBox.w)
  const h = Math.max(0.05, cropBox.h)
  return {
    left: `${-(cropBox.x / w) * 100}%`,
    top: `${-(cropBox.y / h) * 100}%`,
    width: `${(1 / w) * 100}%`,
    height: `${(1 / h) * 100}%`,
  }
})

const audioStatusHint = computed(() => {
  if (audioMode.value === 'mix_bgm') return '原声 + 配乐混音（配乐自动压低铺底）'
  if (audioMode.value === 'replace_bgm') return '已静音原声，仅保留背景音乐'
  if (audioMode.value === 'mute') return '纯静音输出（无音轨）'
  return '保留视频原声 · 点小喇叭可静音'
})

const creatingDraftBox = computed(() => {
  const d = dragState.value
  if (!d || d.kind !== 'create') return null
  return {
    target: d.target,
    x: Math.min(d.startX, d.curX),
    y: Math.min(d.startY, d.curY),
    w: Math.abs(d.curX - d.startX),
    h: Math.abs(d.curY - d.startY),
  }
})

function clamp01(value: number) {
  return Math.max(0, Math.min(1, value))
}

function round4(value: number) {
  return Number(value.toFixed(4))
}

function applyRectResize(
  origin: RectBox,
  handle: ResizeHandle,
  dx: number,
  dy: number,
  minW: number,
  minH: number,
): RectBox {
  let left = origin.x
  let top = origin.y
  let right = origin.x + origin.w
  let bottom = origin.y + origin.h

  if (handle.includes('w')) left = Math.max(0, Math.min(right - minW, origin.x + dx))
  if (handle.includes('e')) right = Math.min(1, Math.max(left + minW, origin.x + origin.w + dx))
  if (handle.includes('n')) top = Math.max(0, Math.min(bottom - minH, origin.y + dy))
  if (handle.includes('s')) bottom = Math.min(1, Math.max(top + minH, origin.y + origin.h + dy))

  return {
    x: round4(left),
    y: round4(top),
    w: round4(right - left),
    h: round4(bottom - top),
  }
}

function formatSec(value: number) {
  const ms = Math.max(0, Math.round(value * 1000) || 0)
  return String(Math.floor(ms / 60000)).padStart(2, '0') + ':' + ((ms % 60000) / 1000).toFixed(3).padStart(6, '0')
}

function isTimeActive(startSec?: number | null, endSec?: number | null) {
  const t = currentTime.value
  if (startSec != null && t < startSec) return false
  if (endSec != null && t >= endSec) return false
  return true
}

function playbackSourceTime(seconds: number) {
  if (!hasCuts.value) return seconds
  const time = Math.min(seconds, (frameCount.value - 0.5) / fps.value)
  return toSourceTime(videoClips.value, time, fps.value)
}

function clearCutTimer() {
  clearTimeout(cutTimer)
  cutTimer = undefined
}

// 在最后一帧显示期间预约跳转。若浏览器节流，逐帧回调也检查是否进入了删除区。
function updatePlayhead(source: number) {
  if (!hasCuts.value) {
    currentTime.value = source
    return
  }
  const el = videoEl.value
  if (!el || el.seeking) return
  const frame = source * fps.value
  const clips = videoClips.value
  const i = clips.findIndex(c => frame < c.end_frame - 1e-5)
  const clip = clips[i]
  if (!clip) {
    if (isPlaying.value) {
      pausePreview()
      jumpToTime(duration.value)
    }
    return
  }
  if (frame < clip.start_frame - 1e-4) {
    jumpToTime(clip.offset / fps.value)
    return
  }
  currentTime.value = toEditedTime(clips, source, fps.value)
  if (!isPlaying.value || cutTimer !== undefined || clip.end_frame === sourceFrames.value) return
  const next = clips[i + 1]
  if (next?.start_frame === clip.end_frame) return
  const remaining = clip.end_frame / fps.value - el.currentTime
  if (remaining > 0.1) return
  cutTimer = setTimeout(() => {
    cutTimer = undefined
    if (el.paused || el.seeking || !isPlaying.value) return
    if (el.currentTime < (clip.end_frame - 1) / fps.value) return
    if (!next) pausePreview()
    jumpToTime(next ? next.offset / fps.value : duration.value)
  }, Math.max(0, (remaining - 0.35 / fps.value) * 1000))
}

function jumpToTime(sec?: number | null) {
  clearCutTimer()
  const target = Math.min(duration.value, Math.max(0, Number(sec ?? 0)))
  currentTime.value = target
  if (videoEl.value) {
    videoEl.value.currentTime = playbackSourceTime(target)
  }
  if (usesBgmAudio.value) {
    syncBgmPosition(target)
  }
  void nextTick(() => refreshInpaintPreview())
}

function jumpIntoRange(startSec?: number | null, endSec?: number | null) {
  const start = Math.max(0, Number(startSec ?? 0))
  const pad = endSec != null && endSec > start
    ? Math.min(0.12, (endSec - start) * 0.25)
    : 0.08
  const maxSafe = duration.value > 0 ? Math.max(0, duration.value - 0.001) : start + pad
  jumpToTime(Math.min(maxSafe, start + pad))
}

function togglePlay() {
  const el = videoEl.value
  if (!el) return
  if (el.paused) {
    if (el.ended || (duration.value > 0 && el.currentTime >= duration.value - 0.05)) {
      jumpToTime(0)
    }
    el.muted = !originalPreview.value && !origAudioOn.value
    bgmPickerRef.value?.stopPreview()
    if (!originalPreview.value && usesBgmAudio.value && selectedBgmId.value) {
      const audio = ensureSyncBgmAudio(selectedBgmId.value)
      if (audio) {
        try {
          audio.volume = audioMode.value === 'mix_bgm' ? MIX_BGM_VOLUME : 1
        } catch {
          // 忽略只读 volume
        }
        syncBgmPosition(currentTime.value)
        void audio.play().catch(() => {})
      }
    }
    refreshInpaintPreview()
    void el.play().catch(() => {
      stopSyncBgm(false)
    })
  } else {
    el.pause()
    stopSyncBgm(false)
  }
}

function handleVideoPlay() {
  isPlaying.value = true
  if (videoEl.value) {
    updatePlayhead(videoEl.value.currentTime || 0)
  }
  syncPlaybackAudio(true, currentTime.value)
  refreshInpaintPreview()
  startInpaintRaf()
}

function handleVideoPause() {
  isPlaying.value = false
  stopInpaintRaf()
  stopSyncBgm(false)
  refreshInpaintPreview()
}

function handleTimeUpdate() {
  // 播放中由逐帧回调更新，避免低频 timeupdate 提前切换到下一句。
  if (isPlaying.value) return
  updatePlayhead(videoEl.value?.currentTime || 0)
  refreshInpaintPreview()
}

function handleVideoEnded() {
  isPlaying.value = false
  stopInpaintRaf()
  stopSyncBgm(false)
  currentTime.value = duration.value
  refreshInpaintPreview()
}

function handleBgmPickerPreviewStart() {
  if (videoEl.value && !videoEl.value.paused) {
    videoEl.value.pause()
  }
  isPlaying.value = false
  stopSyncBgm(false)
}

function handleMetadata() {
  const el = videoEl.value
  if (!el) return
  el.muted = !originalPreview.value && !origAudioOn.value
  if (el.videoWidth > 0 && el.videoHeight > 0) {
    mediaAspect.value = el.videoWidth / el.videoHeight
  }
  if (!sourceDuration.value && Number.isFinite(el.duration) && el.duration > 0) {
    sourceDuration.value = el.duration
  }
  if (hasCuts.value) jumpToTime(currentTime.value)
}

function seekTo(event: Event) {
  const val = Number((event.target as HTMLInputElement).value)
  jumpToTime(val)
}

function toggleManualMaskTool() {
  pausePreview()
  previewMode.value = 'edit'
  drawTool.value = drawTool.value === 'mask' ? 'none' : 'mask'
}

function toggleScanRoiTool() {
  pausePreview()
  previewMode.value = 'edit'
  if (scanRoi.value) {
    scanRoi.value = null
    if (drawTool.value === 'roi') drawTool.value = 'none'
    return
  }
  drawTool.value = drawTool.value === 'roi' ? 'none' : 'roi'
}

function stageCoords(event: PointerEvent): { x: number; y: number } | null {
  const el = stageEl.value
  if (!el) return null
  const rect = el.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return null
  return {
    x: clamp01((event.clientX - rect.left) / rect.width),
    y: clamp01((event.clientY - rect.top) / rect.height),
  }
}

function startStageCreate(event: PointerEvent) {
  if (event.button !== 0) return
  if (isPlaybackPreview.value) {
    togglePlay()
    return
  }
  if (drawTool.value === 'none') return
  const pt = stageCoords(event)
  if (!pt) return

  if (drawTool.value === 'mask') {
    if (masks.value.length >= MAX_MASKS) {
      localError.value = `最多添加 ${MAX_MASKS} 个打码遮罩区域`
      return
    }
    event.stopPropagation()
    stageEl.value?.setPointerCapture?.(event.pointerId)
    dragState.value = {
      kind: 'create',
      target: 'mask',
      pointerId: event.pointerId,
      startX: pt.x,
      startY: pt.y,
      curX: pt.x,
      curY: pt.y,
    }
    return
  }

  event.stopPropagation()
  stageEl.value?.setPointerCapture?.(event.pointerId)
  dragState.value = {
    kind: 'create',
    target: 'scan_roi',
    pointerId: event.pointerId,
    startX: pt.x,
    startY: pt.y,
    curX: pt.x,
    curY: pt.y,
  }
}

function startMoveBox(
  target: 'mask' | 'subtitle' | 'scan_roi',
  origin: RectBox,
  event: PointerEvent,
  uid?: string,
) {
  if (event.button !== 0 || isPlaybackPreview.value) return
  const pt = stageCoords(event)
  if (!pt) return
  event.stopPropagation()
  if (target === 'mask' && uid) {
    selectedMaskUid.value = uid
  } else if (target === 'subtitle' && uid) {
    selectedSubUid.value = uid
  }
  if (uid) scrollToItem(uid)
  stageEl.value?.setPointerCapture?.(event.pointerId)
  dragState.value = {
    kind: 'move',
    target,
    uid,
    pointerId: event.pointerId,
    startX: pt.x,
    startY: pt.y,
    origin: { ...origin },
  }
}

function startResizeBox(
  target: 'mask' | 'crop' | 'subtitle' | 'scan_roi',
  origin: RectBox,
  handle: ResizeHandle,
  event: PointerEvent,
  uid?: string,
) {
  if (event.button !== 0 || isPlaybackPreview.value) return
  const pt = stageCoords(event)
  if (!pt) return
  event.stopPropagation()
  if (target === 'mask' && uid) {
    selectedMaskUid.value = uid
  } else if (target === 'subtitle' && uid) {
    selectedSubUid.value = uid
  }
  if (uid) scrollToItem(uid)
  stageEl.value?.setPointerCapture?.(event.pointerId)
  dragState.value = {
    kind: 'resize',
    target,
    uid,
    handle,
    pointerId: event.pointerId,
    startX: pt.x,
    startY: pt.y,
    origin: { ...origin },
  }
}

function assignTargetRect(target: 'mask' | 'crop' | 'subtitle' | 'scan_roi', next: RectBox, uid?: string) {
  if (target === 'crop') {
    cropBox.x = next.x
    cropBox.y = next.y
    cropBox.w = next.w
    cropBox.h = next.h
    return
  }
  if (target === 'scan_roi') {
    scanRoi.value = { ...next }
    return
  }
  if (target === 'mask' && uid) {
    const item = masks.value.find(m => m.uid === uid)
    if (item) {
      item.x = next.x
      item.y = next.y
      item.w = next.w
      item.h = next.h
    }
    return
  }
  if (target === 'subtitle' && uid) {
    const item = subtitles.value.find(s => s.uid === uid)
    if (item) Object.assign(subtitleRect(item), next)
  }
}

function handleStagePointerMove(event: PointerEvent) {
  const d = dragState.value
  if (!d || d.pointerId !== event.pointerId) return
  const pt = stageCoords(event)
  if (!pt) return

  if (d.kind === 'create') {
    d.curX = pt.x
    d.curY = pt.y
    return
  }

  const dx = pt.x - d.startX
  const dy = pt.y - d.startY
  if (d.kind === 'move') {
    const next: RectBox = {
      x: round4(Math.max(0, Math.min(1 - d.origin.w, d.origin.x + dx))),
      y: round4(Math.max(0, Math.min(1 - d.origin.h, d.origin.y + dy))),
      w: d.origin.w,
      h: d.origin.h,
    }
    assignTargetRect(d.target, next, d.uid)
    return
  }

  const minW = d.target === 'crop' ? MIN_CROP_SIZE : d.target === 'subtitle' || d.target === 'scan_roi' ? MIN_SUB_W : MIN_BOX_W
  const minH = d.target === 'crop' ? MIN_CROP_SIZE : d.target === 'subtitle' || d.target === 'scan_roi' ? MIN_SUB_H : MIN_BOX_H
  const resized = applyRectResize(d.origin, d.handle, dx, dy, minW, minH)
  assignTargetRect(d.target, resized, d.uid)
}

function handleStagePointerUp(event: PointerEvent) {
  const d = dragState.value
  if (!d || d.pointerId !== event.pointerId) return
  stageEl.value?.releasePointerCapture?.(event.pointerId)
  if (d.kind === 'create') {
    const x = Math.min(d.startX, d.curX)
    const y = Math.min(d.startY, d.curY)
    const w = Math.abs(d.curX - d.startX)
    const h = Math.abs(d.curY - d.startY)
    if (d.target === 'mask' && w >= 0.025 && h >= 0.025 && masks.value.length < MAX_MASKS) {
      createMaskAt({ x: round4(x), y: round4(y), w: round4(w), h: round4(h) })
    } else if (d.target === 'scan_roi' && w >= 0.06 && h >= 0.04) {
      scanRoi.value = { x: round4(x), y: round4(y), w: round4(w), h: round4(h) }
      drawTool.value = 'none'
    }
  }
  dragState.value = null
}

function cancelStageDrag(event: PointerEvent) {
  const d = dragState.value
  if (!d || d.pointerId !== event.pointerId) return
  if (d.kind !== 'create') assignTargetRect(d.target, d.origin, d.uid)
  dragState.value = null
}

function createMaskAt(rect: RectBox) {
  localError.value = ''
  const uid = nextUid('mask')
  masks.value.push({
    uid,
    x: rect.x,
    y: rect.y,
    w: rect.w,
    h: rect.h,
    style: defaultMaskStyle.value,
    strength: 2,
    color: '#000000',
    opacity: 0.82,
    start_sec: null,
    end_sec: null,
  })
  selectedMaskUid.value = uid
  scrollToItem(uid)
}

function removeMask(uid: string) {
  masks.value = masks.value.filter(item => item.uid !== uid)
  if (selectedMaskUid.value === uid) {
    selectedMaskUid.value = masks.value[0]?.uid || ''
  }
}

function createSubtitleAt(rect?: RectBox) {
  if (subtitles.value.length >= MAX_VIDEO_SUBTITLES) {
    localError.value = `最多添加 ${MAX_VIDEO_SUBTITLES} 条字幕`
    return
  }
  localError.value = ''
  autoSubError.value = ''
  previewMode.value = 'edit'
  showTranslatedSubtitles.value = true
  const uid = nextUid('sub')
  const offset = Math.min(0.24, subtitles.value.length * 0.04)
  const box = rect ?? {
    x: round4(cropBox.x + cropBox.w * 0.08),
    y: round4(Math.max(cropBox.y + 0.04, cropBox.y + cropBox.h * 0.78 - offset)),
    w: round4(Math.max(MIN_SUB_W, cropBox.w * 0.84)),
    h: round4(Math.max(MIN_SUB_H, Math.min(0.14, cropBox.h * 0.14))),
  }
  subtitles.value.push({
    uid,
    text: '',
    x: box.x,
    y: box.y,
    w: box.w,
    h: box.h,
    font_size: 'medium',
    bg_style: defaultSubtitleBgStyle.value,
    erase_mode: 'none',
    text_color: '#FFFFFF',
    bg_color: '#000000',
    bg_opacity: 0.72,
    start_sec: null,
    end_sec: null,
  })
  selectedSubUid.value = uid
  void nextTick(() => {
    const input = inspector.value?.querySelector<HTMLTextAreaElement>(`textarea[data-sub-uid="${uid}"]`)
    input?.focus()
  })
}

function removeSubtitle(uid: string) {
  subtitles.value = subtitles.value.filter(item => item.uid !== uid)
  if (selectedSubUid.value === uid) {
    selectedSubUid.value = subtitles.value[0]?.uid || ''
  }
}

const toolbarSubtitleBgStyle = computed<VideoSubtitleBgStyle>({
  get() {
    return defaultSubtitleBgStyle.value
  },
  set(nextStyle: VideoSubtitleBgStyle) {
    defaultSubtitleBgStyle.value = nextStyle
    for (const sub of subtitles.value) {
      sub.bg_style = nextStyle
      sub.bg_opacity = nextStyle === 'solid_bar' ? 0.94 : 0.72
    }
  },
})

const toolbarSubtitleEraseMode = computed<VideoSubtitleEraseMode>({
  get() {
    return defaultSubtitleEraseMode.value
  },
  set(nextMode: VideoSubtitleEraseMode) {
    defaultSubtitleEraseMode.value = nextMode
    if (subtitles.value.length) {
      for (const sub of subtitles.value) {
        sub.erase_mode = nextMode
      }
    }
  },
})

async function runSubtitleScan() {
  if (!props.asset || autoSubRunning.value) return
  const translate = showTranslatedSubtitles.value
  pausePreview()
  cancelAutoSubtitle()
  autoSubError.value = ''
  localError.value = ''
  drawTool.value = 'none'
  autoSubRunning.value = true
  autoSubStatus.value = '正在加载本机字幕识别引擎…'
  const controller = new AbortController()
  autoSubAbort = controller

  try {
    let scanId = ''
    let review = ''
    const scanned = await scanDesktopSubtitles(props.productId, props.asset.id, {
      roi: scanRoi.value || undefined,
      signal: controller.signal,
      onProgress: text => { autoSubStatus.value = text },
      onTrack: (id, reason) => { scanId = id; review = reason },
    })
    if (controller.signal.aborted) return
    // 识别输入来自原片，两种模式都只处理剪辑后保留的时段。
    const segments = hasCuts.value ? scanned.flatMap(item => {
      const span = projectSpan(videoClips.value, fps.value, item.startSec, item.endSec)
      return span ? [{ ...item, ...span }] : []
    }) : scanned
    if (!segments.length) {
      autoSubError.value = scanRoi.value
        ? '在划定区域内未识别到中文字幕，请调整限定区或清除限定区后全画面重试。'
        : '未在视频帧中检测到明显的中文字幕。'
      return
    }

    let translatedMap: Record<string, string> = {}
    if (translate) {
      autoSubStatus.value = `已识别 ${segments.length} 段中文字幕，正在自动翻译…`
      const payload = Object.fromEntries(segments.map((seg, idx) => [`sub_${idx}`, seg.sourceText]))
      try {
        translatedMap = await translateText(targetLanguage.value, payload)
      } catch (translateErr) {
        if (controller.signal.aborted) return
        autoSubError.value = `已识别 ${segments.length} 段字幕，但自动翻译失败：${(translateErr as Error).message || '请检查翻译模型配置'}`
      }
      if (controller.signal.aborted) return

      // 重新识别失败时保留已有人工校对结果；首次识别允许用户补译或只去除原字。
      if (subtitles.value.length && segments.some((seg, i) => {
        const translated = translatedMap[`sub_${i}`]?.trim()
        return !translated || translated === seg.sourceText.trim()
      })) {
        autoSubError.value ||= '部分字幕未翻译，已保留原有编辑'
        return
      }
    }
    scanTaskId.value = scanId
    autoSubError.value ||= review
    subtitles.value = segments.map((seg, idx) => ({
      uid: nextUid('sub'),
      sourceText: seg.sourceText,
      text: translatedMap[`sub_${idx}`]?.trim() || '',
      translatedTo: translate ? targetLanguage.value : undefined,
      x: seg.x,
      y: seg.y,
      w: seg.w,
      h: seg.h,
      font_size: 'medium',
      bg_style: defaultSubtitleBgStyle.value,
      erase_mode: defaultSubtitleEraseMode.value,
      text_color: '#FFFFFF',
      bg_color: '#000000',
      bg_opacity: defaultSubtitleBgStyle.value === 'solid_bar' ? 0.94 : 0.72,
      start_sec: seg.startSec,
      end_sec: seg.endSec,
    }))
    selectedSubUid.value = subtitles.value[0]?.uid || ''
    editEraseUid.value = ''
    previewMode.value = 'edit'
    bgmPickerOpen.value = false
    scanRoi.value = null
    if (subtitles.value[0]) {
      jumpIntoRange(subtitles.value[0].start_sec, subtitles.value[0].end_sec)
    }
  } catch (err) {
    if (!controller.signal.aborted) {
      autoSubError.value = (err as Error).message || '自动识别字幕失败，请重试'
    }
  } finally {
    if (autoSubAbort === controller) {
      autoSubAbort = null
      autoSubRunning.value = false
      autoSubStatus.value = ''
    }
  }
}

async function translateExistingSubtitles() {
  if (!showTranslatedSubtitles.value || autoSubRunning.value || !hasSourceSubtitles.value) return
  autoSubError.value = ''
  autoSubRunning.value = true
  autoSubStatus.value = '正在翻译已识别字幕…'
  const controller = new AbortController()
  autoSubAbort = controller
  try {
    const source = canTranslatePending.value ? pendingSources.value : subtitles.value.filter(s => s.sourceText)
    const content = Object.fromEntries(source.map((s, idx) => [`sub_${idx}`, s.sourceText!]))
    const translated = await translateText(targetLanguage.value, content)
    if (controller.signal.aborted) return
    const texts = source.map((s, idx) => translated[`sub_${idx}`]?.trim() || '')
    if (texts.some((text, i) => !text || text === source[i]!.sourceText?.trim())) {
      autoSubError.value = '部分字幕未翻译，已保留现有译文'
      return
    }
    source.forEach((s, idx) => {
      s.text = texts[idx]!
      s.translatedTo = targetLanguage.value
    })
  } catch (err) {
    if (!controller.signal.aborted) autoSubError.value = (err as Error).message || '翻译失败，请稍后重试'
  } finally {
    if (autoSubAbort === controller) {
      autoSubAbort = null
      autoSubRunning.value = false
      autoSubStatus.value = ''
    }
  }
}

function parseOptionalNumber(raw: string): number | null {
  const trimmed = raw.trim()
  if (!trimmed) return null
  const num = Number(trimmed)
  return Number.isFinite(num) && num >= 0 ? Number(num.toFixed(3)) : null
}

const activeInpaintPreviewBoxes = computed<PreviewInpaintBox[]>(() => {
  const result: PreviewInpaintBox[] = []
  if (originalPreview.value) return result
  for (const m of masks.value) {
    if ((m.style === 'inpaint' || m.style === 'mosaic') && isTimeActive(m.start_sec, m.end_sec)) {
      const mosaicBlock = m.style === 'mosaic' ? (m.strength === 1 ? 12 : m.strength === 3 ? 32 : 20) : undefined
      result.push({ x: m.x, y: m.y, w: m.w, h: m.h, mosaicBlock })
    }
  }
  for (const s of subtitles.value) {
    if ((s.erase_mode === 'inpaint' || s.erase_mode === 'mosaic') && isTimeActive(s.start_sec, s.end_sec)) {
      const rect = s.eraseBox ?? s
      result.push({ x: rect.x, y: rect.y, w: rect.w, h: rect.h, mosaicBlock: s.erase_mode === 'mosaic' ? 20 : undefined })
    }
  }
  return result
})

function refreshInpaintPreview() {
  if (!hasLocalOperations()) return
  const clip = hasCuts.value ? videoClips.value[videoIndex.value] : undefined
  renderInpaintPreviewCanvas(inpaintCanvasEl.value, videoEl.value, activeInpaintPreviewBoxes.value, clip?.start_frame)
}

function startInpaintRaf() {
  stopInpaintRaf()
  if (!isPlaying.value) return
  const v = videoEl.value as VideoFrameCapable | null
  if (v && typeof v.requestVideoFrameCallback === 'function') {
    const onFrame = (_now: number, meta: { mediaTime: number }) => {
      if (!isPlaying.value) {
        inpaintVfcId = 0
        return
      }
      updatePlayhead(Number.isFinite(meta.mediaTime) ? meta.mediaTime : (v.currentTime || 0))
      inpaintVfcId = v.requestVideoFrameCallback!(onFrame)
    }
    inpaintVfcId = v.requestVideoFrameCallback(onFrame)
    return
  }
  if (typeof requestAnimationFrame === 'undefined') return
  const step = () => {
    if (!isPlaying.value) {
      inpaintRafId = 0
      return
    }
    if (videoEl.value) {
      updatePlayhead(videoEl.value.currentTime || 0)
    }
    inpaintRafId = requestAnimationFrame(step)
  }
  inpaintRafId = requestAnimationFrame(step)
}

// 取样区域依赖当前帧时间。合并时间、位置和样式变化，每帧只重绘一次。
watch(activeInpaintPreviewBoxes, refreshInpaintPreview, { flush: 'post' })

function maskPreviewStyle(mask: VideoMaskItem): CSSProperties {
  const base = rectStyle(mask)
  const active = isTimeActive(mask.start_sec, mask.end_sec)
  if (!active) {
    return { ...base, display: 'none' }
  }
  if (mask.style === 'solid') {
    const hex = (mask.color || '#000000').replace('#', '')
    const r = Number.parseInt(hex.slice(0, 2), 16) || 0
    const g = Number.parseInt(hex.slice(2, 4), 16) || 0
    const b = Number.parseInt(hex.slice(4, 6), 16) || 0
    return { ...base, backgroundColor: `rgba(${r}, ${g}, ${b}, ${mask.opacity ?? 0.85})` }
  }
  if (mask.style === 'inpaint' || mask.style === 'mosaic') {
    return {
      ...base,
      backgroundColor: isPlaybackPreview.value ? 'transparent' : 'rgba(16, 185, 129, 0.08)',
    }
  }
  if (mask.style === 'blur') {
    const sigma = mask.strength === 3 ? 28 : mask.strength === 1 ? 10 : 18
    return { ...base, backdropFilter: `blur(${sigma * 100 / (props.asset?.width || 1080)}cqw)` }
  }
  return {
    ...base,
    backdropFilter: 'blur(8px) saturate(1.15)',
    backgroundColor: isPlaybackPreview.value ? 'rgba(255,255,255,0.08)' : 'rgba(16, 185, 129, 0.28)',
    borderStyle: isPlaybackPreview.value ? 'none' : 'dashed',
  }
}

function rectStyle(rect: RectBox): CSSProperties {
  return { left: rect.x * 100 + '%', top: rect.y * 100 + '%', width: rect.w * 100 + '%', height: rect.h * 100 + '%' }
}
function subtitleBoxStyle(sub: EditableSubtitle): CSSProperties {
  if (!isTimeActive(sub.start_sec, sub.end_sec)) return { display: 'none' }
  return rectStyle(subtitleRect(sub))
}

function subtitleEraseStyle(sub: EditableSubtitle): CSSProperties {
  const rect = sub.eraseBox ?? sub
  if (!sub.erase_mode || sub.erase_mode === 'none') return {}
  return maskPreviewStyle({
    ...rect, style: sub.erase_mode, color: '#000000', opacity: 0.92,
    start_sec: sub.start_sec, end_sec: sub.end_sec,
  })
}

function maskStyleLabel(style: VideoMaskStyle) {
  return { inpaint: '无痕补齐', blur: '高斯模糊', mosaic: '马赛克', solid: '纯色遮罩', delogo: '去水印' }[style]
}

function eraseModeLabel(mode?: VideoSubtitleEraseMode) {
  return {
    blur: '羽化高斯模糊',
    mosaic: '马赛克',
    solid: '纯色遮罩',
    inpaint: '智能无痕补齐',
    delogo: '简易去水印',
    none: '不遮挡',
  }[mode || 'none']
}

function handleSubmit() {
  if (!props.asset || !canSubmit.value) return
  localError.value = ''

  const mode = audioMode.value
  const chosenBgm = usesBgmAudio.value ? selectedBgmId.value : ''

  stopAllPlayback(true)

  const cleanedMasks: VideoMaskItem[] = masks.value.map(m => ({
    x: m.x,
    y: m.y,
    w: m.w,
    h: m.h,
    style: m.style,
    strength: m.strength,
    color: m.color,
    opacity: m.opacity,
    start_sec: m.start_sec ?? null,
    end_sec: m.end_sec ?? null,
  }))

  const corrections: VideoCorrection[] = []
  for (const sub of subtitles.value) {
    if (!sub.sourceText) continue
    const subtitleIndex = showTranslatedSubtitles.value ? validSubtitles.value.indexOf(sub) : -1
    if (subtitleIndex >= 0) {
      corrections.push({ source_text: sub.sourceText, translated_to: sub.translatedTo, subtitle_index: subtitleIndex })
    }
  }
  // 分离后原字遮挡独立提交为同一时段的遮罩。联动时仍由字幕本身执行遮挡。
  for (const s of subtitles.value) {
    if (showTranslatedSubtitles.value && !s.eraseBox) continue
    const style = s.erase_mode || defaultSubtitleEraseMode.value
    if (style === 'none') continue
    const { x, y, w, h } = s.eraseBox ?? s
    if (s.sourceText) {
      const index = showTranslatedSubtitles.value ? validSubtitles.value.indexOf(s) : -1
      const linked = index >= 0 ? corrections.find(row => row.subtitle_index === index) : undefined
      if (linked) linked.mask_index = cleanedMasks.length
      else corrections.push({ source_text: s.sourceText, mask_index: cleanedMasks.length })
    }
    cleanedMasks.push({
      x, y, w, h, style, strength: 2, color: '#000000', opacity: style === 'solid' ? 0.92 : 0.82,
      start_sec: s.start_sec ?? null, end_sec: s.end_sec ?? null,
    })
  }
  const cleanedSubtitles: VideoSubtitleItem[] = showTranslatedSubtitles.value
    ? validSubtitles.value.map(s => ({
      text: s.text.trim(), x: s.x, y: s.y, w: s.w, h: s.h,
      font_size: s.font_size, bg_style: s.bg_style,
      erase_mode: s.eraseBox ? 'none' : s.erase_mode || 'none',
      text_color: s.text_color, bg_color: s.bg_color,
      bg_opacity: s.bg_style === 'solid_bar' ? 0.94 : (s.bg_opacity ?? 0.72),
      start_sec: s.start_sec ?? null, end_sec: s.end_sec ?? null,
    }))
    : []

  const cleanedCrop: VideoCropConfig | null = hasCrop.value
    ? { ...cropMargins.value }
    : null

  emit('submit', {
    receipt: history.receipt(),
    audioMode: mode,
    bgmId: chosenBgm,
    visual: {
      parent_id: props.projectView?.project_id,
      scan_task_id: scanTaskId.value || undefined,
      corrections,
      segments: hasCuts.value ? segments.value : undefined,
      masks: cleanedMasks.length ? cleanedMasks : undefined,
      crop: cleanedCrop,
      subtitles: cleanedSubtitles.length ? cleanedSubtitles : undefined,
    },
  })
}
</script>

<template>
  <WorkspaceDialog
    :open="!!asset"
    :title="'编辑视频' + (asset ? ' · ' + asset.filename : '')"
    variant="drawer"
    width="1160px"
    class="video-editor-drawer"
    :modal="false"
    :close-disabled="bgmUploading"
    @keydown="handleShortcut"
    @close="stopAllPlayback(true); emit('close')"
  >
    <template #header="{ titleId }">
      <div class="flex min-w-0 flex-1 items-center gap-2.5">
        <PhFilmStrip :size="20" class="shrink-0 text-primary-600 dark:text-primary-400" />
        <h3 :id="titleId" class="shrink-0 text-base font-semibold">编辑视频</h3>
        <span :title="asset?.filename" class="muted mr-2 min-w-0 truncate text-xs">{{ asset?.filename }}</span>
        <span v-if="draftStatus" class="muted ml-auto min-w-0 truncate text-xs" :title="draftStatus" role="status">{{ draftStatus }}</span>
        <div class="flex shrink-0 items-center gap-1">
          <button class="btn btn-ghost btn-sm" type="button" :disabled="!canUndo || autoSubRunning || bgmUploading" title="撤销 (⌘/Ctrl Z)" aria-label="撤销" @click="historyStep()"><PhArrowCounterClockwise :size="17" /></button>
          <button class="btn btn-ghost btn-sm" type="button" :disabled="!canRedo || autoSubRunning || bgmUploading" title="重做 (⌘/Ctrl Shift Z)" aria-label="重做" @click="historyStep(true)"><PhArrowClockwise :size="17" /></button>
        </div>
      </div>
    </template>
    <template #close><PhX :size="18" /></template>
    <div v-if="asset" data-testid="video-edit-dialog" class="video-editor">
      <section class="preview-panel">
        <div class="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
          <div class="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              data-testid="btn-manual-mask"
              :aria-pressed="drawTool === 'mask'"
              class="btn btn-xs transition"
              :class="drawTool === 'mask'
                ? 'border-amber-500 bg-amber-500/20 font-semibold text-amber-900 dark:border-amber-400 dark:text-amber-200'
                : masks.length
                  ? 'border-amber-400/70 bg-amber-50/80 text-amber-900 dark:border-amber-500/50 dark:bg-amber-500/10 dark:text-amber-200'
                  : 'btn-outline'"
              @click="toggleManualMaskTool"
            >
              <PhEraser :size="13" />
              <span>{{ drawTool === 'mask' ? '在画面内拖框' : masks.length ? `手动打码 (${masks.length})` : '手动打码' }}</span>
            </button>
            <select
              v-if="drawTool === 'mask' || activeMask"
              v-model="toolbarMaskStyle"
              data-testid="toolbar-mask-style"
              aria-label="手动打码样式"
              class="input !w-auto !py-0.5 text-xs"
            >
              <option value="inpaint">打码：智能无痕补齐</option>
              <option value="blur">打码：羽化高斯模糊</option>
              <option value="mosaic">打码：马赛克</option>
              <option value="solid">打码：纯色遮罩</option>
              <option value="delogo">打码：简易去水印</option>
            </select>
          </div>
          <div class="flex gap-0.5 rounded-md bg-accent-100 p-0.5 dark:bg-dark-800" role="group" aria-label="画面模式">
            <button
              v-for="mode in (['edit', 'clean', 'original'] as const)" :key="mode" type="button"
              class="mode-button" :aria-pressed="previewMode === mode"
              :data-testid="'preview-' + mode" @click="previewMode = mode; drawTool = 'none'"
            >
              {{ mode === 'edit' ? '编辑' : mode === 'clean' ? '纯净预览' : '原片' }}
            </button>
          </div>
        </div>
        <div class="screen">
          <div
            data-testid="video-edit-viewport"
            class="relative w-full bg-black"
            :class="showCroppedViewport ? 'overflow-hidden' : 'overflow-visible'"
            :style="viewportBoxStyle"
          >
            <div
              ref="stageEl"
              data-testid="video-edit-stage"
              class="video-stage absolute select-none bg-black"
              :class="[
                showCroppedViewport ? 'overflow-hidden' : 'overflow-visible',
                isPlaybackPreview ? 'cursor-pointer' : drawTool !== 'none' ? 'cursor-crosshair' : 'cursor-default',
              ]"
              :style="stageTransformStyle"
              @pointerdown="startStageCreate"
              @pointermove="handleStagePointerMove"
              @pointerup="handleStagePointerUp"
              @pointercancel="cancelStageDrag"
            >
              <!-- 视频画面与裁切外围暗罩 -->
              <div class="relative h-full w-full overflow-hidden">
                <video
                  ref="videoEl"
                  class="pointer-events-none block h-full w-full object-fill"
                  playsinline
                  preload="metadata"
                  :muted="!originalPreview && !origAudioOn"
                  :src="'/file?video=' + asset.id"
                  :poster="'/file?video=' + asset.id + '&poster=1'"
                  @loadedmetadata="handleMetadata"
                  @loadeddata="refreshInpaintPreview"
                  @seeked="refreshInpaintPreview"
                  @timeupdate="handleTimeUpdate"
                  @play="handleVideoPlay"
                  @pause="handleVideoPause"
                  @ended="handleVideoEnded"
                />
                <canvas
                  v-show="!originalPreview"
                  ref="inpaintCanvasEl"
                  data-testid="video-inpaint-preview-canvas"
                  class="pointer-events-none absolute inset-0 z-[5] h-full w-full"
                />

                <!-- 被裁掉的四边暗罩（未裁剪时高度/宽度为 0，画面内部完全干净） -->
                <template v-if="!originalPreview && !showCroppedViewport && hasCrop">
                  <div class="pointer-events-none absolute inset-x-0 top-0 z-[8] bg-black/65" :style="{ height: `${cropBox.y * 100}%` }" />
                  <div class="pointer-events-none absolute inset-x-0 bottom-0 z-[8] bg-black/65" :style="{ height: `${Math.max(0, 1 - cropBox.y - cropBox.h) * 100}%` }" />
                  <div
                    class="pointer-events-none absolute left-0 z-[8] bg-black/65"
                    :style="{ top: `${cropBox.y * 100}%`, height: `${cropBox.h * 100}%`, width: `${cropBox.x * 100}%` }"
                  />
                  <div
                    class="pointer-events-none absolute right-0 z-[8] bg-black/65"
                    :style="{ top: `${cropBox.y * 100}%`, height: `${cropBox.h * 100}%`, width: `${Math.max(0, 1 - cropBox.x - cropBox.w) * 100}%` }"
                  />
                </template>
              </div>

              <!-- 字幕自动识别限定扫描区 -->
              <div
                v-if="!isPlaybackPreview && scanRoi"
                data-testid="video-scan-roi-box"
                class="absolute z-[25] cursor-move border-2 border-dashed border-emerald-400 bg-emerald-500/15"
                :style="{
                  left: `${scanRoi.x * 100}%`,
                  top: `${scanRoi.y * 100}%`,
                  width: `${scanRoi.w * 100}%`,
                  height: `${scanRoi.h * 100}%`,
                }"
                @pointerdown="startMoveBox('scan_roi', scanRoi, $event)"
              >
                <span class="pointer-events-none absolute left-1 top-1 rounded bg-emerald-700/90 px-1 py-0.5 text-[10px] leading-none text-white">
                  仅识别框内字幕
                </span>
                <button
                  type="button"
                  class="remove-layer absolute z-30 grid size-5 place-items-center rounded-full bg-rose-600 text-white shadow hover:bg-rose-700"
                  aria-label="清除字幕识别区域"
                  @pointerdown.stop
                  @click.stop="scanRoi = null"
                >
                  <PhX :size="11" />
                </button>
                <span
                  v-for="h in RESIZE_HANDLES"
                  :key="h.id"
                  class="absolute z-30 rounded-[2px] border border-white bg-emerald-500 shadow"
                  :class="h.cls"
                  :aria-label="`调整识别区域${h.label}`"
                  @pointerdown="startResizeBox('scan_roi', scanRoi, h.id, $event)"
                />
              </div>

              <template v-if="!originalPreview">
                <!-- 手动打码 -->
                <div
                  v-for="(mask, idx) in masks"
                  :key="mask.uid"
                  data-testid="video-mask-box"
                  :data-mask-style="mask.style"
                  class="absolute"
                  :class="[
                    isPlaybackPreview
                      ? 'pointer-events-none z-10 border-0'
                      : selectedMaskUid === mask.uid
                        ? 'z-20 cursor-move border-2 border-primary-400 shadow-[0_0_0_1px_rgba(0,0,0,0.65)]'
                        : 'z-10 cursor-move border-2 border-amber-300/90',
                  ]"
                  :style="maskPreviewStyle(mask)"
                  @pointerdown="startMoveBox('mask', mask, $event, mask.uid)"
                >
                  <span
                    v-if="!isPlaybackPreview"
                    class="pointer-events-none absolute left-1 top-1 rounded bg-black/70 px-1 py-0.5 text-[10px] leading-none text-white"
                  >
                    #{{ idx + 1 }} {{ maskStyleLabel(mask.style) }}
                  </span>
                  <template v-if="!isPlaybackPreview">
                    <button
                      type="button"
                      class="remove-layer absolute z-30 grid size-5 place-items-center rounded-full bg-rose-600 text-white shadow hover:bg-rose-700"
                      :aria-label="`删除打码区域 ${idx + 1}`"
                      @pointerdown.stop
                      @click.stop="removeMask(mask.uid)"
                    >
                      <PhX :size="11" />
                    </button>
                    <template v-if="selectedMaskUid === mask.uid">
                      <span
                        v-for="h in RESIZE_HANDLES"
                        :key="h.id"
                        :data-testid="`mask-handle-${h.id}`"
                        class="absolute z-30 rounded-[2px] border border-white bg-primary-500 shadow"
                        :class="h.cls"
                        :aria-label="`拖动打码区域 ${idx + 1} ${h.label}`"
                        @pointerdown="startResizeBox('mask', mask, h.id, $event, mask.uid)"
                      />
                    </template>
                  </template>
                </div>

                <!-- 先渲染所有原字遮罩，再叠加译文，最后显示可拖动的编辑边框。 -->
                <template v-for="sub in subtitles" :key="'erase-' + sub.uid">
                  <div
                    v-if="isTimeActive(sub.start_sec, sub.end_sec) && sub.erase_mode !== 'none'"
                    class="pointer-events-none absolute z-10" :style="subtitleEraseStyle(sub)"
                    data-testid="subtitle-erase-layer"
                  />
                </template>
                <template v-for="sub in subtitles" :key="'text-' + sub.uid">
                  <VideoSubtitleLayer
                    v-if="showTranslatedSubtitles && isTimeActive(sub.start_sec, sub.end_sec)"
                    :sub="sub" :aspect="mediaAspect" :crop="showCroppedViewport ? cropBox : null"
                    :editing="!isPlaybackPreview"
                  />
                </template>
                <div
                  v-for="(sub, idx) in subtitles"
                  :key="sub.uid"
                  data-testid="video-subtitle-box"
                  class="absolute flex items-center justify-center"
                  :class="[
                    editingErase(sub) ? 'border-dashed' : '',
                    isPlaybackPreview
                      ? 'pointer-events-none z-20 border-0'
                      : selectedSubUid === sub.uid
                        ? 'z-20 cursor-move border-2 border-sky-400 shadow-[0_0_0_1px_rgba(0,0,0,0.65)]'
                        : 'z-10 cursor-move border-2 border-sky-300/75',
                  ]"
                  :style="subtitleBoxStyle(sub)"
                  @pointerdown="startMoveBox('subtitle', subtitleRect(sub), $event, sub.uid)"
                >
                  <span
                    v-if="!showTranslatedSubtitles && !isPlaybackPreview"
                    data-testid="video-subtitle-erase-badge"
                    class="pointer-events-none rounded bg-black/70 px-1.5 py-0.5 text-[10px] leading-none text-white"
                  >
                    #{{ idx + 1 }} {{ eraseModeLabel(sub.erase_mode) }}
                  </span>
                  <template v-if="!isPlaybackPreview">
                    <button
                      type="button"
                      class="remove-layer absolute z-30 grid size-5 place-items-center rounded-full bg-rose-600 text-white shadow hover:bg-rose-700"
                      :aria-label="`移除字幕框 ${idx + 1}`"
                      @pointerdown.stop
                      @click.stop="removeSubtitle(sub.uid)"
                    >
                      <PhX :size="11" />
                    </button>
                    <template v-if="selectedSubUid === sub.uid">
                      <span
                        v-for="h in RESIZE_HANDLES"
                        :key="h.id"
                        :data-testid="`subtitle-handle-${h.id}`"
                        class="absolute z-30 rounded-[2px] border border-white bg-sky-500 shadow"
                        :class="h.cls"
                        :aria-label="`拖动字幕 ${idx + 1} ${h.label}`"
                        @pointerdown="startResizeBox('subtitle', subtitleRect(sub), h.id, $event, sub.uid)"
                      />
                    </template>
                  </template>
                </div>
              </template>

              <!-- 常驻极简外周裁剪框：框内零文字、零网格、不拦截内部点击，仅四边/四角手柄可直接拖拽裁剪；播放时自动隐藏 -->
              <div
                v-if="!isPlaybackPreview"
                data-testid="video-crop-box"
                class="pointer-events-none absolute z-30 border border-white/65 shadow-[0_0_0_1px_rgba(0,0,0,0.45)]"
                :style="{
                  left: `${cropBox.x * 100}%`,
                  top: `${cropBox.y * 100}%`,
                  width: `${cropBox.w * 100}%`,
                  height: `${cropBox.h * 100}%`,
                }"
              >
                <span
                  data-testid="crop-handle-n"
                  aria-label="拖动裁剪框上边"
                  class="group pointer-events-auto absolute inset-x-3 -top-2 flex h-4 cursor-ns-resize items-center justify-center"
                  @pointerdown="startResizeBox('crop', cropBox, 'n', $event)"
                >
                  <span class="h-1 w-9 rounded-full bg-white/85 shadow transition-all group-hover:w-12 group-hover:bg-primary-400" />
                </span>
                <span
                  data-testid="crop-handle-s"
                  aria-label="拖动裁剪框下边"
                  class="group pointer-events-auto absolute inset-x-3 -bottom-2 flex h-4 cursor-ns-resize items-center justify-center"
                  @pointerdown="startResizeBox('crop', cropBox, 's', $event)"
                >
                  <span class="h-1 w-9 rounded-full bg-white/85 shadow transition-all group-hover:w-12 group-hover:bg-primary-400" />
                </span>
                <span
                  data-testid="crop-handle-w"
                  aria-label="拖动裁剪框左边"
                  class="group pointer-events-auto absolute inset-y-3 -left-2 flex w-4 cursor-ew-resize items-center justify-center"
                  @pointerdown="startResizeBox('crop', cropBox, 'w', $event)"
                >
                  <span class="h-9 w-1 rounded-full bg-white/85 shadow transition-all group-hover:h-12 group-hover:bg-primary-400" />
                </span>
                <span
                  data-testid="crop-handle-e"
                  aria-label="拖动裁剪框右边"
                  class="group pointer-events-auto absolute inset-y-3 -right-2 flex w-4 cursor-ew-resize items-center justify-center"
                  @pointerdown="startResizeBox('crop', cropBox, 'e', $event)"
                >
                  <span class="h-9 w-1 rounded-full bg-white/85 shadow transition-all group-hover:h-12 group-hover:bg-primary-400" />
                </span>
                <span
                  data-testid="crop-handle-nw"
                  aria-label="拖动裁剪框左上角"
                  class="pointer-events-auto absolute -left-1.5 -top-1.5 size-3.5 cursor-nwse-resize border-l-[2.5px] border-t-[2.5px] border-white hover:border-primary-400"
                  @pointerdown="startResizeBox('crop', cropBox, 'nw', $event)"
                />
                <span
                  data-testid="crop-handle-ne"
                  aria-label="拖动裁剪框右上角"
                  class="pointer-events-auto absolute -right-1.5 -top-1.5 size-3.5 cursor-nesw-resize border-r-[2.5px] border-t-[2.5px] border-white hover:border-primary-400"
                  @pointerdown="startResizeBox('crop', cropBox, 'ne', $event)"
                />
                <span
                  data-testid="crop-handle-sw"
                  aria-label="拖动裁剪框左下角"
                  class="pointer-events-auto absolute -bottom-1.5 -left-1.5 size-3.5 cursor-nesw-resize border-b-[2.5px] border-l-[2.5px] border-white hover:border-primary-400"
                  @pointerdown="startResizeBox('crop', cropBox, 'sw', $event)"
                />
                <span
                  data-testid="crop-handle-se"
                  aria-label="拖动裁剪框右下角"
                  class="pointer-events-auto absolute -bottom-1.5 -right-1.5 size-3.5 cursor-nwse-resize border-b-[2.5px] border-r-[2.5px] border-white hover:border-primary-400"
                  @pointerdown="startResizeBox('crop', cropBox, 'se', $event)"
                />
              </div>

              <!-- 正在拖拽新建的矩形示意 -->
              <div
                v-if="creatingDraftBox"
                class="pointer-events-none absolute z-30 border-2 border-dashed"
                :class="creatingDraftBox.target === 'scan_roi'
                  ? 'border-emerald-400 bg-emerald-500/20'
                  : 'border-amber-400 bg-amber-500/20'"
                :style="{
                  left: `${creatingDraftBox.x * 100}%`,
                  top: `${creatingDraftBox.y * 100}%`,
                  width: `${creatingDraftBox.w * 100}%`,
                  height: `${creatingDraftBox.h * 100}%`,
                }"
              />
            </div>
          </div>
        </div>
        <div class="mt-2 flex flex-wrap items-center gap-2 text-xs">
          <button class="btn btn-ghost btn-xs" type="button" aria-label="上一帧" title="上一帧（←）" @click="stepFrame(-1)"><PhSkipBack :size="15" weight="fill" /></button>
          <button type="button" class="btn btn-outline btn-xs" :aria-label="isPlaying ? '暂停预览' : '播放预览'" @click="togglePlay">
            <PhPause v-if="isPlaying" :size="15" weight="fill" />
            <PhPlay v-else :size="15" weight="fill" />
          </button>
          <button class="btn btn-ghost btn-xs" type="button" aria-label="下一帧" title="下一帧（→）" @click="stepFrame(1)"><PhSkipForward :size="15" weight="fill" /></button>
          <span class="shrink-0 tabular-nums">{{ formatSec(currentTime) }} <span class="muted">/ {{ formatSec(duration) }}</span></span>
          <div class="flex items-center gap-1">
            <button
              type="button" class="btn btn-outline btn-xs" :disabled="autoSubRunning || !!splitDisabledReason"
              :title="splitDisabledReason || '在当前帧之前分割视频'" data-testid="video-split" @click="splitVideo"
            >
              <PhScissors :size="14" />分割
            </button>
            <button
              type="button" class="btn btn-outline btn-xs enabled:hover:text-rose-600"
              :disabled="autoSubRunning || videoClips.length < 2 || !!invalidTime"
              :title="videoClips.length < 2 ? '请先分割视频，至少保留一段' : invalidTime || '移除选中片段，自动接合其余画面与原声'"
              data-testid="video-delete-clip" @click="deleteVideoClip"
            >
              <PhTrash :size="14" />{{ videoClips.length > 1 ? '删除第 ' + (videoIndex + 1) + ' 段' : '删除片段' }}
            </button>
          </div>
          <span data-testid="video-output-dims" class="muted ml-auto shrink-0 tabular-nums">
            <template v-if="!originalPreview && hasCrop">裁剪框 {{ croppedPixelSize.w }}×{{ croppedPixelSize.h }}</template>
            <template v-else>{{ asset.width }}×{{ asset.height }}</template>
          </span>
        </div>
      </section>

      <aside ref="inspector" class="editor-inspector" aria-label="视频编辑属性">
        <section v-if="bgmPickerOpen" ref="bgmSection" class="mb-3 rounded-lg border border-accent-200 p-3 dark:border-dark-700">
          <div class="mb-2 flex items-center justify-between">
            <h4 class="font-semibold">选择背景音乐</h4>
            <button type="button" class="btn btn-ghost btn-xs" @click="bgmPickerOpen = false">收起</button>
          </div>
          <VideoBgmPicker
            ref="bgmPickerRef"
            :builtin="builtinBgms"
            :history="historyBgms"
            :selected-id="selectedBgmId"
            :loading="bgmLoading"
            :uploading="bgmUploading"
            :upload-label="bgmUploadLabel"
            :removing-id="bgmRemovingId"
            :error="bgmError"
            @select="handleSelectBgm"
            @upload="handleUploadBgm"
            @remove="item => emit('removeBgm', item)"
            @preview-start="handleBgmPickerPreviewStart"
          />
        </section>
        <section class="mb-3">
          <div class="mb-2.5 flex items-center gap-2">
            <PhSubtitles :size="18" />
            <h4 class="text-sm font-semibold">字幕处理</h4>
            <span v-if="subtitles.length" class="muted">{{ subtitles.length }} 段</span>
          </div>
          <div
            class="mb-2 grid grid-cols-2 gap-0.5 rounded-md bg-accent-100 p-0.5 dark:bg-dark-800"
            role="group" aria-label="字幕处理模式"
          >
            <button
              class="mode-button" type="button" :aria-pressed="showTranslatedSubtitles"
              :disabled="autoSubRunning" @click="setSubtitleMode(true)"
            >
              翻译并替换
            </button>
            <button
              class="mode-button" type="button" :aria-pressed="!showTranslatedSubtitles"
              :disabled="autoSubRunning" @click="setSubtitleMode(false)"
            >
              仅去除原字幕
            </button>
          </div>
          <div class="subtitle-tools">
            <select
              v-if="showTranslatedSubtitles"
              v-model="targetLanguage"
              aria-label="字幕翻译目标语言"
              class="input min-w-0 !py-0.5 text-xs"
              :disabled="autoSubRunning"
            >
              <option v-for="lang in TARGET_LANGUAGES" :key="lang.code" :value="lang.code">{{ lang.label }}</option>
            </select>
            <select
              v-model="toolbarSubtitleEraseMode"
              data-testid="subtitle-erase-mode-select"
              aria-label="原字幕遮挡方式"
              class="input min-w-0 !py-0.5 text-xs"
              :disabled="autoSubRunning"
            >
              <option value="blur">原字：羽化高斯模糊</option>
              <option value="mosaic">原字：马赛克</option>
              <option value="solid">原字：纯色遮罩</option>
              <option value="inpaint">原字：智能无痕补齐</option>
              <option value="delogo">原字：简易去水印</option>
              <option v-if="showTranslatedSubtitles" value="none">原字：不遮挡</option>
            </select>
            <button
              type="button"
              data-testid="btn-scan-roi"
              :aria-pressed="drawTool === 'roi' || !!scanRoi"
              class="btn btn-xs transition"
              :class="drawTool === 'roi' || scanRoi
                ? 'border-primary-500 bg-primary-500/15 font-medium text-primary-800 dark:text-primary-200'
                : 'btn-outline'"
              :disabled="autoSubRunning"
              title="框选字幕所在范围，避免误识别商品包装文字"
              @click="toggleScanRoiTool"
            >
              <PhCornersOut :size="13" />
              <span>{{ scanRoi ? '取消框选' : drawTool === 'roi' ? '拖框限定中' : '框选识别区' }}</span>
            </button>
            <button
              type="button"
              data-testid="auto-detect-subtitles-btn"
              class="btn btn-xs"
              :class="[showTranslatedSubtitles ? '' : 'col-span-2', canTranslatePending ? 'btn-outline' : 'btn-primary']"
              :disabled="autoSubRunning"
              @click="runSubtitleScan"
            >
              <PhSpinnerGap v-if="autoSubRunning" :size="13" class="animate-spin" />
              <PhSparkle v-else :size="13" weight="fill" />
              <span>{{ scanLabel }}</span>
            </button>
            <button
              v-if="canTranslatePending && !autoSubRunning" type="button"
              class="btn btn-primary btn-xs col-span-2" @click="translateExistingSubtitles"
            >
              <PhTranslate :size="13" />翻译已识别字幕
            </button>
            <button
              v-if="autoSubRunning"
              type="button"
              class="btn btn-outline btn-xs col-span-2"
              @click="cancelAutoSubtitle"
            >
              取消
            </button>
          </div>
          <div
            v-if="autoSubRunning"
            role="status"
            aria-live="polite"
            class="mb-2 flex items-center gap-2 rounded-md bg-primary-50 px-2.5 py-1.5 text-xs text-primary-800 dark:bg-primary-500/15 dark:text-primary-200"
          >
            <PhSpinnerGap :size="13" class="shrink-0 animate-spin" />
            <span>{{ autoSubStatus }}</span>
          </div>
          <p v-if="autoSubError" role="alert" class="mb-2 text-xs text-red-600 dark:text-red-400">
            {{ autoSubError }}
          </p>
          <div v-if="!subtitles.length && !autoSubRunning" class="mt-3 rounded-md border border-dashed border-accent-300 px-4 py-5 text-center leading-6 dark:border-dark-600">
            <p class="muted">可框选识别区域，避开包装和商品文字</p>
            <button v-if="showTranslatedSubtitles" type="button" class="btn btn-ghost btn-xs mt-1" @click="createSubtitleAt()"><PhPlus :size="13" />手动添加字幕</button>
          </div>
        </section>
        <fieldset class="grid min-w-0 gap-3" :disabled="autoSubRunning">
          <!-- 两种处理模式共用字幕时段与位置。 -->
          <section v-if="subtitles.length" data-testid="video-subtitles-section" class="rounded-lg border border-accent-200 p-3 dark:border-dark-700">
            <div class="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
              <span class="font-semibold text-accent-900 dark:text-white">{{ showTranslatedSubtitles ? '字幕校对' : '去除区域' }}</span>
              <div class="flex flex-wrap items-center gap-1.5">
                <select
                  v-if="showTranslatedSubtitles"
                  v-model="toolbarSubtitleBgStyle"
                  aria-label="统一新字样式"
                  class="input !w-auto !py-0.5 text-xs"
                >
                  <option value="outline">新字：无底描边</option>
                  <option value="bar">新字：半透明底</option>
                  <option value="solid_bar">新字：实黑底</option>
                </select>
                <button
                  v-if="showTranslatedSubtitles && !autoSubRunning && hasSourceSubtitles && !canTranslatePending"
                  type="button"
                  class="btn btn-outline btn-xs"
                  @click="translateExistingSubtitles"
                >
                  <PhTranslate :size="12" />{{ languageChanged ? "翻译为" + languageName : "重翻" }}
                </button>
                <button
                  v-if="showTranslatedSubtitles && !autoSubRunning"
                  type="button"
                  class="btn btn-outline btn-xs"
                  :disabled="subtitles.length >= MAX_VIDEO_SUBTITLES"
                  @click="createSubtitleAt()"
                >
                  <PhPlus :size="12" />补一条
                </button>
                <button
                  type="button"
                  class="btn btn-ghost btn-xs text-rose-600 dark:text-rose-400"
                  @click="removeOperation('subtitles')"
                >
                  {{ showTranslatedSubtitles ? '清空字幕' : '清空区域' }}
                </button>
              </div>
            </div>

            <div class="grid gap-2">
              <div
                v-for="(sub, idx) in subtitles"
                :key="sub.uid"
                data-testid="video-subtitle-item"
                :data-edit-id="sub.uid"
                :data-current="isTimeActive(sub.start_sec, sub.end_sec)"
                class="rounded-md border p-2 text-xs"
                :class="selectedSubUid === sub.uid ? 'border-sky-400 bg-sky-50/40 dark:border-sky-500/50 dark:bg-sky-500/10' : 'border-accent-200 dark:border-dark-700'"
                @click="selectClip('subtitle', sub.uid)"
              >
                <div class="mb-1 flex flex-wrap items-center justify-between gap-1.5">
                  <button
                    type="button"
                    class="rounded bg-accent-100 px-1.5 py-0.5 text-[11px] font-medium tabular-nums text-accent-700 hover:bg-primary-100 dark:bg-dark-700 dark:text-accent-200"
                    @click.stop="selectClip('subtitle', sub.uid)"
                  >
                    #{{ idx + 1 }} · {{ sub.start_sec != null ? formatSec(sub.start_sec) : '全程' }} – {{ sub.end_sec != null ? formatSec(sub.end_sec) : '结尾' }}
                  </button>
                  <span v-if="sub.sourceText" class="muted order-last min-w-0 basis-full break-words" :title="'识别原文：' + sub.sourceText">
                    原文：{{ sub.sourceText }}
                  </span>
                  <button type="button" class="btn btn-ghost btn-xs text-rose-600" :aria-label="`删除字幕 ${idx + 1}`" @click.stop="removeSubtitle(sub.uid)">
                    <PhTrash :size="13" />
                  </button>
                </div>
                <textarea
                  v-if="showTranslatedSubtitles"
                  :value="sub.text"
                  :data-sub-uid="sub.uid"
                  rows="2"
                  maxlength="200"
                  class="input min-h-[42px] w-full !py-1 text-xs"
                  :aria-label="`第 ${idx + 1} 条字幕文本`"
                  placeholder="输入要替换显示的外语字幕文案"
                  @input="setText(sub, $event)"
                  @focus="focusSubtitle(sub)"
                  @click.stop
                />
                <div v-show="selectedSubUid === sub.uid" class="mt-1.5 flex flex-wrap items-center gap-1.5" @click.stop>
                  <div v-if="showTranslatedSubtitles && sub.erase_mode !== 'none'" class="flex w-full flex-wrap items-center gap-1.5">
                    <button
                      type="button" class="btn btn-outline btn-xs" :aria-pressed="!sub.eraseBox"
                      :aria-label="sub.eraseBox ? '联动原字与译文' : '分开移动原字遮罩和译文'"
                      :title="sub.eraseBox ? '将原字遮罩移至译文位置，恢复联动' : '固定原字遮罩，单独拖动译文'"
                      data-testid="toggle-subtitle-link" @click="toggleLink(sub)"
                    >
                      <PhLinkBreak v-if="sub.eraseBox" :size="13" /><PhLink v-else :size="13" />
                      {{ sub.eraseBox ? '已分开' : '位置联动' }}
                    </button>
                    <template v-if="sub.eraseBox">
                      <button
                        v-for="layer in (['译文', '原字遮罩'] as const)" :key="layer" type="button"
                        class="mode-button" :aria-pressed="editingErase(sub) === (layer === '原字遮罩')"
                        @click="selectClip('subtitle', sub.uid); previewMode = 'edit'; editEraseUid = layer === '原字遮罩' ? sub.uid : ''"
                      >
                        移动{{ layer }}
                      </button>
                    </template>
                  </div>
                  <select v-model="sub.erase_mode" :aria-label="`第 ${idx + 1} 条原字消除方式`" class="input !w-auto !py-0.5 text-xs">
                    <option value="blur">原字：羽化高斯模糊</option>
                    <option value="mosaic">原字：马赛克</option>
                    <option value="solid">原字：纯色遮罩</option>
                    <option value="inpaint">原字：智能无痕补齐</option>
                    <option value="delogo">原字：简易去水印</option>
                    <option v-if="showTranslatedSubtitles" value="none">原字：不遮挡</option>
                  </select>
                  <template v-if="showTranslatedSubtitles">
                    <select v-model="sub.bg_style" :aria-label="`第 ${idx + 1} 条字幕样式`" class="input !w-auto !py-0.5 text-xs">
                      <option value="outline">新字：描边无底（自然）</option>
                      <option value="bar">新字：半透明底框</option>
                      <option value="solid_bar">新字：实黑底框</option>
                    </select>
                    <select v-model="sub.font_size" :aria-label="`第 ${idx + 1} 条字幕字号`" class="input !w-auto !py-0.5 text-xs">
                      <option value="small">小号</option>
                      <option value="medium">中号</option>
                      <option value="large">大号</option>
                    </select>
                  </template>
                  <input
                    type="number"
                    min="0"
                    step="0.001"
                    placeholder="开始秒"
                    class="input !w-20 !py-0.5 text-xs"
                    :aria-label="`第 ${idx + 1} 条字幕开始秒`"
                    :value="sub.start_sec ?? ''"
                    @input="sub.start_sec = parseOptionalNumber(($event.target as HTMLInputElement).value)"
                  />
                  <span class="muted">-</span>
                  <input
                    type="number"
                    min="0"
                    step="0.001"
                    placeholder="结束秒"
                    class="input !w-20 !py-0.5 text-xs"
                    :aria-label="`第 ${idx + 1} 条字幕结束秒`"
                    :value="sub.end_sec ?? ''"
                    @input="sub.end_sec = parseOptionalNumber(($event.target as HTMLInputElement).value)"
                  />
                </div>
              </div>
            </div>
          </section>
          <!-- 4. 手动打码明细（仅添加后按需显示） -->
          <section v-if="masks.length" class="rounded-lg border border-accent-200 p-3 dark:border-dark-700">
            <div class="mb-2 flex items-center justify-between gap-2 text-xs">
              <span class="font-semibold text-accent-900 dark:text-white">手动打码区域（{{ masks.length }} / {{ MAX_MASKS }}）</span>
              <button
                type="button"
                class="btn btn-ghost btn-xs text-rose-600 dark:text-rose-400"
                @click="removeOperation('mask')"
              >
                清除全部
              </button>
            </div>
            <div class="grid gap-2">
              <div
                v-for="(mask, idx) in masks"
                :key="mask.uid"
                :data-edit-id="mask.uid"
                class="rounded-md border p-2 text-xs"
                :class="selectedMaskUid === mask.uid ? 'border-primary-400 bg-primary-50/40 dark:border-primary-500/50 dark:bg-primary-500/10' : 'border-accent-200 dark:border-dark-700'"
                @click="selectClip('mask', mask.uid)"
              >
                <div class="flex flex-wrap items-center gap-1.5">
                  <span class="font-semibold">#{{ idx + 1 }}</span>
                  <select v-model="mask.style" :aria-label="`打码区域 ${idx + 1} 样式`" class="input !w-auto !py-0.5 text-xs">
                    <option value="inpaint">智能无痕补齐（跨帧+笔画）</option>
                    <option value="blur">羽化高斯模糊</option>
                    <option value="mosaic">马赛克</option>
                    <option value="solid">纯色遮罩</option>
                    <option value="delogo">简易去水印</option>
                  </select>
                  <select
                    v-if="mask.style === 'inpaint' || mask.style === 'blur' || mask.style === 'mosaic'"
                    v-model.number="mask.strength"
                    :aria-label="`打码区域 ${idx + 1} 强度`"
                    class="input !w-auto !py-0.5 text-xs"
                  >
                    <option :value="1">轻度</option>
                    <option :value="2">中度</option>
                    <option :value="3">强力</option>
                  </select>
                  <template v-if="mask.style === 'solid'">
                    <input v-model="mask.color" type="color" class="h-6 w-8 cursor-pointer rounded border border-accent-200 bg-transparent p-0.5" :aria-label="`遮罩区域 ${idx + 1} 颜色`" />
                    <label class="inline-flex items-center gap-1">
                      <span class="muted">不透明</span>
                      <input
                        type="number"
                        min="10"
                        max="100"
                        step="5"
                        class="input !w-14 !py-0.5 text-xs"
                        :value="Math.round((mask.opacity ?? 0.82) * 100)"
                        @input="mask.opacity = Math.max(0.1, Math.min(1, Number(($event.target as HTMLInputElement).value || 80) / 100))"
                      />%
                    </label>
                  </template>
                  <button type="button" class="btn btn-ghost btn-xs ml-auto text-rose-600" :aria-label="`移除打码区域 ${idx + 1}`" @click.stop="removeMask(mask.uid)">
                    <PhTrash :size="13" />
                  </button>
                </div>
                <div class="mt-1.5 flex flex-wrap items-center gap-1.5" @click.stop>
                  <span class="muted">生效时段（秒）</span>
                  <input
                    type="number"
                    min="0"
                    step="0.001"
                    placeholder="全程"
                    class="input !w-20 !py-0.5 text-xs"
                    :aria-label="`打码区域 ${idx + 1} 开始秒`"
                    :value="mask.start_sec ?? ''"
                    @input="mask.start_sec = parseOptionalNumber(($event.target as HTMLInputElement).value)"
                  />
                  <span class="muted">至</span>
                  <input
                    type="number"
                    min="0"
                    step="0.001"
                    placeholder="结尾"
                    class="input !w-20 !py-0.5 text-xs"
                    :aria-label="`打码区域 ${idx + 1} 结束秒`"
                    :value="mask.end_sec ?? ''"
                    @input="mask.end_sec = parseOptionalNumber(($event.target as HTMLInputElement).value)"
                  />
                  <button type="button" class="btn btn-outline btn-xs" @click.stop="mask.start_sec = Number(currentTime.toFixed(3))">设为开始</button>
                  <button type="button" class="btn btn-outline btn-xs" @click.stop="mask.end_sec = Number(currentTime.toFixed(3))">设为结束</button>
                </div>
                <p v-if="mask.uid === selectedMaskUid" class="muted mt-2">
                  拖动画面中的框调整位置。拖时间轴两端调整时长，拖中间平移时段。
                </p>
              </div>
            </div>
          </section>
          <!-- 3. 可折叠「操作」区（展示所有已叠加操作泡泡，泡泡右上角 × 可单独删除对应操作） -->
          <section data-testid="video-operations-section" class="overflow-hidden rounded-lg border border-accent-200 dark:border-dark-700">
            <button
              type="button"
              data-testid="btn-ops-toggle"
              :aria-expanded="opsExpanded"
              class="flex w-full items-center justify-between gap-2 bg-accent-50/60 px-3 py-2 text-left text-xs transition hover:bg-accent-100/70 dark:bg-dark-900/50 dark:hover:bg-dark-800/80"
              @click="opsExpanded = !opsExpanded"
            >
              <div class="flex min-w-0 items-center gap-1.5">
                <PhCaretDown
                  :size="13"
                  class="shrink-0 text-accent-500 transition-transform duration-150"
                  :class="opsExpanded ? 'rotate-0' : '-rotate-90'"
                />
                <span class="font-semibold text-accent-900 dark:text-white">操作</span>
                <span
                  data-testid="ops-count-badge"
                  class="rounded-full border border-accent-200 bg-white px-1.5 py-0.5 text-[11px] leading-none tabular-nums text-accent-600 dark:border-dark-700 dark:bg-dark-800 dark:text-accent-300"
                >
                  {{ activeOperations.length }}
                </span>
              </div>
              <span class="muted min-w-0 truncate">
                <template v-if="!activeOperations.length">暂无操作</template>
                <template v-else-if="opsExpanded">点击泡泡右上角 × 可单独删除该操作</template>
                <template v-else>{{ activeOperations.map(o => o.label).join(' · ') }}</template>
              </span>
            </button>

            <div
              v-show="opsExpanded"
              data-testid="video-operations-body"
              class="border-t border-accent-200 bg-white px-3 pb-3 pt-2.5 text-xs dark:border-dark-700 dark:bg-dark-900/30"
            >
              <div v-if="activeOperations.length" class="flex flex-wrap items-center gap-2.5">
                <span
                  v-for="op in activeOperations"
                  :key="op.key"
                  data-testid="video-op-pill"
                  :data-op-key="op.key"
                  class="relative inline-flex select-none items-center rounded-full border border-accent-200 bg-accent-50 px-3 py-1 font-medium text-accent-900 dark:border-dark-600 dark:bg-dark-800 dark:text-accent-100"
                >
                  <span>{{ op.label }}</span>
                  <button
                    type="button"
                    :data-testid="`remove-op-${op.key}`"
                    :aria-label="`删除${op.label}`"
                    :title="`删除${op.label}`"
                    class="absolute -right-1.5 -top-1.5 flex size-4 items-center justify-center rounded-full border border-accent-300 bg-white text-accent-500 shadow-sm transition hover:border-rose-600 hover:bg-rose-600 hover:text-white dark:border-dark-500 dark:bg-dark-900 dark:text-dark-300 dark:hover:border-rose-500 dark:hover:bg-rose-600 dark:hover:text-white"
                    @click="removeOperation(op.key)"
                  >
                    <PhX :size="9" weight="bold" />
                  </button>
                </span>
              </div>
              <p v-else class="muted">
                尚未添加任何编辑操作（直接拖动视频四边裁剪、点击音轨或提取字幕即可）
              </p>
            </div>
          </section>
        </fieldset>
      </aside>

      <section class="timeline-panel">
        <input
          type="range" class="editor-scrubber" min="0" :max="Math.max(0.1, duration)" step="0.001"
          :value="currentTime" aria-label="视频预览进度" @input="seekTo"
        />
        <VideoEditTimeline
          :current-time="currentTime" :duration="duration" :fps="fps" :subtitles="timelineSubtitles" :masks="masks"
          :video-clips="videoClips" :video-index="videoIndex"
          :selected-sub="selectedSubUid" :selected-mask="selectedMaskUid" :disabled="autoSubRunning"
          @pause="pausePreview" @move-mask="moveMask"
          @seek="jumpToTime" @select="selectClip" @trim="trimClip"
        />
        <div class="audio-line">
          <button
            type="button" data-testid="btn-toggle-orig-audio" class="btn btn-outline btn-xs shrink-0"
            :aria-pressed="origAudioOn" :aria-label="origAudioOn ? '关闭视频原声' : '开启视频原声'"
            @click="toggleOriginalAudio"
          >
            <PhSpeakerHigh v-if="origAudioOn" :size="16" class="text-primary-600 dark:text-primary-400" />
            <PhSpeakerSlash v-else :size="16" />{{ origAudioOn ? '原声开启' : '原声静音' }}
          </button>
          <button
            v-if="!selectedBgmId" type="button" data-testid="btn-open-bgm-picker" class="btn btn-outline btn-xs shrink-0"
            @click="bgmPickerOpen = !bgmPickerOpen"
          >
            <PhMusicNotes :size="15" />{{ bgmPickerOpen ? '收起曲库' : '添加背景音乐' }}
          </button>
          <div v-else data-testid="bgm-active-slot" class="flex min-w-0 items-center gap-2 rounded-md bg-primary-50 pl-2 text-primary-800 dark:bg-primary-900/40 dark:text-primary-200">
            <PhMusicNotes :size="15" class="shrink-0" />
            <span class="truncate" :title="activeBgmItem?.name">{{ activeBgmItem?.name || '已选配乐' }}</span>
            <button class="btn btn-ghost btn-xs shrink-0" type="button" data-testid="btn-change-bgm" @click="bgmPickerOpen = !bgmPickerOpen">{{ bgmPickerOpen ? '收起' : '换曲' }}</button>
            <button class="btn btn-ghost btn-xs shrink-0" type="button" aria-label="移除背景音乐" data-testid="btn-clear-bgm" @click="handleClearBgm"><PhX :size="14" /></button>
          </div>
          <span data-testid="audio-status-hint" class="muted ml-auto hidden shrink-0 sm:inline">{{ originalPreview ? '正在对比原片音画' : audioStatusHint }}</span>
        </div>
      </section>
    </div>

    <template #footer>
      <div class="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <div class="min-w-0 flex-1 text-xs">
          <p v-if="localError || submissionIssue || (bgmError && !bgmPickerOpen)" role="alert" class="text-rose-600 dark:text-rose-400">
            {{ localError || submissionIssue || bgmError }}
          </p>
          <div v-else data-testid="video-edit-footer-status" class="muted truncate">
            <span v-if="hasCuts">已剪去 {{ (sourceDuration - duration).toFixed(2) }} 秒 · </span>
            <span v-else-if="segments.length">已分割，选择片段后可删除 · </span>
            {{ subtitles.length ? (showTranslatedSubtitles ? languageName + '字幕' : '去字幕') + ' ' + subtitles.length + ' 段 · ' : '' }}{{ masks.length ? '打码 ' + masks.length + ' 处 · ' : '' }}{{ selectedBgmId ? '已配乐 · ' : '' }}保留原视频
          </div>
        </div>
        <div class="flex shrink-0 items-center gap-2">
          <button v-if="activeOperations.length || segments.length" type="button" data-testid="btn-reset-all-ops" class="btn btn-ghost btn-sm" :disabled="autoSubRunning || bgmUploading" @click="resetAllEdits">重置全部</button>
          <button type="button" class="btn btn-outline btn-sm" :disabled="bgmUploading" @click="stopAllPlayback(true); emit('close')">关闭</button>
          <button type="button" class="btn btn-primary btn-sm" :disabled="!canSubmit" @click="handleSubmit">生成新视频</button>
        </div>
      </div>
    </template>
  </WorkspaceDialog>
</template>

<style>
/* 抽屉由 WorkspaceDialog 传送至 body，外层样式只针对本编辑器。 */
dialog.video-editor-drawer > [data-workspace-dialog-body] {
  display: flex;
  padding: 0;
  overflow: hidden;
}
dialog.video-editor-drawer > header,
dialog.video-editor-drawer > footer {
  padding-block: 10px;
}
@media (max-height: 590px), (max-width: 820px) and (max-height: 720px) {
  dialog.video-editor-drawer > [data-workspace-dialog-body] { display: block; overflow-y: auto; }
}
</style>

<style scoped>
.video-editor {
  width: 100%;
  display: grid;
  grid-template-columns: minmax(0, 1fr) clamp(386px, 38vw, 460px);
  grid-template-rows: minmax(0, 1fr) auto;
  font-size: 12px;
}
.preview-panel {
  @apply flex min-h-0 min-w-0 flex-col bg-accent-50 p-3.5 dark:bg-dark-950;
}
.screen {
  @apply flex min-h-0 min-w-0 flex-1 items-center justify-center rounded-lg bg-black p-3;
  container-type: size;
}
.video-stage {
  container-type: size;
  touch-action: none;
}
.editor-inspector {
  @apply min-h-0 min-w-0 overflow-y-auto overscroll-contain border-l border-accent-200 p-3.5 dark:border-dark-700;
  scroll-padding-block: 14px;
  scrollbar-gutter: stable;
}
.editor-inspector [data-current='true'] {
  box-shadow: inset 3px 0 #0284c7;
}
.subtitle-tools { @apply mb-2 grid grid-cols-2 items-center gap-1.5; }
.mode-button {
  @apply whitespace-nowrap rounded px-2 py-1 text-xs text-accent-600 hover:text-accent-950 dark:text-accent-300 dark:hover:text-white;
}
.mode-button[aria-pressed='true'] {
  @apply bg-white font-medium text-primary-700 shadow-sm dark:bg-dark-700 dark:text-primary-300;
}
.timeline-panel { @apply col-span-full min-w-0 border-t border-accent-200 px-4 pb-2.5 pt-1 dark:border-dark-700; }
.editor-scrubber {
  display: block;
  width: calc(100% - 56px);
  margin-left: 56px;
  height: 14px;
  accent-color: rgb(var(--color-primary-600));
  cursor: pointer;
}
.audio-line { @apply mt-2 flex min-w-0 items-center gap-2 border-t border-accent-200 pt-2 dark:border-dark-700; }
.remove-layer { top: -24px; right: 10px; }
@media (max-width: 820px) {
  .video-editor { grid-template-columns: 1fr; grid-template-rows: minmax(0, 1.2fr) minmax(0, 1fr) auto; }
  .editor-inspector { border-left: none; border-top: 1px solid rgb(var(--color-accent-400) / 35%); }
  .preview-panel, .editor-inspector { padding: 8px 12px; }
  .timeline-panel { padding: 2px 12px 6px; }
}
@media (max-height: 590px), (max-width: 820px) and (max-height: 720px) {
  .video-editor { min-height: 580px; }
  .preview-panel { min-height: 300px; }
  .editor-inspector { max-height: 420px; }
}
</style>
