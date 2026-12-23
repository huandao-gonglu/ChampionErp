<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import {
  PhDownloadSimple,
  PhFilmStrip,
  PhMusicNotes,
  PhPlay,
  PhSpinnerGap,
  PhUploadSimple,
  PhWarningCircle,
  PhX,
} from '@phosphor-icons/vue'
import {
  composeImagesVideo,
  importSourceVideo,
  loadVideoBgmLibrary,
  removeVideo,
  removeVideoBgm,
  reprocessPoolVideo,
  uploadVideoBgm,
  videoUpload,
  type ComposeImagesVideoRequest,
  type VideoAudioMode,
  type VideoBgmItem,
  type VideoPoolResult,
} from '@/api/productVideos'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { clearSubmittedVideoDraft } from '@/composables/useVideoEditHistory'
import { sourceVideoPositionLabel } from '@/utils/draftVideos'
import VideoBgmPicker from './VideoBgmPicker.vue'
import VideoComposeDialog from './VideoComposeDialog.vue'
import VideoEditDialog, { type VideoEditSubmitPayload } from './VideoEditDialog.vue'
import type { BackendSourceVideoAsset, BackendVideoAsset, ImageAsset } from '@/types/workflow'

const props = defineProps<{
  productId: string
  sourceVideos?: BackendSourceVideoAsset[]
  images?: ImageAsset[]
  productTitle?: string
  loading: boolean
}>()
const emit = defineEmits<{ poolChange: [value: VideoPoolResult] }>()
const adding = ref(false)
const preview = ref<BackendVideoAsset | null>(null)
const previewSource = ref<BackendSourceVideoAsset | null>(null)
const importingSourceTarget = ref<BackendSourceVideoAsset | null>(null)
const sourceOptionAudioMode = ref<VideoAudioMode>('keep')
const sourceOptionBgmId = ref('')
const picker = ref<HTMLInputElement>()
const error = ref('')
const notice = ref('')
const progress = ref<number | null>(null)
const uploadingFilename = ref('')
const canResume = ref(false)
const removing = ref(false)

export interface VideoTaskProgress {
  progress: number
  label: string
}

const sourceImportTasks = reactive<Record<string, VideoTaskProgress>>({})
const sourceImportErrors = reactive<Record<string, string>>({})
const reprocessTasks = reactive<Record<string, VideoTaskProgress>>({})
const videoActionErrors = reactive<Record<string, string>>({})
const composeTasks = reactive<Record<string, VideoTaskProgress>>({})
const taskTimers = new Map<string, ReturnType<typeof setInterval>>()

const uploadAudioMode = ref<VideoAudioMode>('keep')
const uploadBgmId = ref('')
const sourceAudioModes = reactive<Record<string, VideoAudioMode>>({})
const sourceBgmIds = reactive<Record<string, string>>({})
const playingSources = reactive<Record<string, boolean>>({})

const bgmLoaded = ref(false)
const bgmLoading = ref(false)
const bgmUploading = ref(false)
const bgmUploadLabel = ref('')
const bgmRemovingId = ref('')
const bgmError = ref('')
const builtinBgms = ref<VideoBgmItem[]>([])
const historyBgms = ref<VideoBgmItem[]>([])

type BgmPickerTarget = { kind: 'upload' } | { kind: 'source'; url: string }
const bgmPickerTarget = ref<BgmPickerTarget | null>(null)

const editingAsset = ref<BackendVideoAsset | null>(null)
const editBgmId = ref('')
const composingOpen = ref(false)
const composeInitialImageIds = ref<string[]>([])
const composeBgmId = ref('')

let controller: AbortController | undefined
let send: ReturnType<typeof videoUpload> | undefined
let disposed = false
onBeforeUnmount(() => {
  disposed = true
  controller?.abort()
  for (const timer of taskTimers.values()) clearInterval(timer)
  taskTimers.clear()
})

function startTaskProgress(
  store: Record<string, VideoTaskProgress>,
  key: string,
  timerKey: string,
  phases: { early: string; middle: string; late: string },
) {
  const existing = taskTimers.get(timerKey)
  if (existing) clearInterval(existing)
  store[key] = { progress: 12, label: phases.early }
  const timer = setInterval(() => {
    const task = store[key]
    if (!task) {
      clearInterval(timer)
      taskTimers.delete(timerKey)
      return
    }
    if (task.progress < 40) {
      task.progress = Math.min(42, task.progress + 9)
    } else if (task.progress < 78) {
      task.progress = Math.min(80, task.progress + 4)
      task.label = phases.middle
    } else if (task.progress < 92) {
      task.progress = Math.min(92, task.progress + 1.5)
      task.label = phases.late
    }
  }, 450)
  taskTimers.set(timerKey, timer)
}

function stopTaskProgress(store: Record<string, VideoTaskProgress>, key: string, timerKey: string) {
  const timer = taskTimers.get(timerKey)
  if (timer) {
    clearInterval(timer)
    taskTimers.delete(timerKey)
  }
  delete store[key]
}

function importPhaseLabels(mode: VideoAudioMode) {
  if (mode === 'mute') {
    return { early: '正在下载源视频…', middle: '正在静音并转码…', late: '正在校验并生成封面…' }
  }
  if (mode === 'replace_bgm') {
    return { early: '正在下载源视频…', middle: '正在配乐并转码…', late: '正在校验并生成封面…' }
  }
  return { early: '正在下载源视频…', middle: '正在按标准转码…', late: '正在校验并生成封面…' }
}

function reprocessPhaseLabels(mode: VideoAudioMode, hasVisual: boolean) {
  if (hasVisual) {
    return {
      early: '正在准备原视频与图层…',
      middle: '正在渲染画面打码/裁剪/字幕…',
      late: '正在校验并保存新视频…',
    }
  }
  if (mode === 'mute') {
    return { early: '正在准备视频…', middle: '正在无损静音…', late: '正在校验并保存…' }
  }
  if (mode === 'mix_bgm') {
    return { early: '正在准备视频…', middle: '正在混音原声与背景音乐…', late: '正在校验并保存…' }
  }
  return { early: '正在准备视频…', middle: '正在替换背景音乐…', late: '正在校验并保存…' }
}

const uploading = computed(() => progress.value !== null)
const hasActiveImports = computed(() => Object.keys(sourceImportTasks).length > 0)
const hasActiveReprocess = computed(() => Object.keys(reprocessTasks).length > 0)
const activeComposeList = computed(() => Object.values(composeTasks))
const composing = computed(() => activeComposeList.value.length > 0)
const uploadControlBusy = computed(() => props.loading || uploading.value || removing.value)
const busy = computed(() =>
  props.loading || uploading.value || removing.value || hasActiveImports.value || hasActiveReprocess.value || composing.value
)
const availableImages = computed(() => props.images || [])
const collectedVideos = computed(() => (props.sourceVideos || []).filter(item => !!item?.url))
const allBgms = computed(() => [...builtinBgms.value, ...historyBgms.value])
const bgmNameMap = computed(() => new Map(allBgms.value.map(item => [item.id, item.name])))
const defaultBgmId = computed(() => builtinBgms.value[0]?.id || historyBgms.value[0]?.id || '')
const pickerSelectedBgmId = computed(() => {
  if (!bgmPickerTarget.value) return ''
  return bgmPickerTarget.value.kind === 'upload' ? uploadBgmId.value : bgmIdFor(bgmPickerTarget.value.url)
})

function bgmLabel(id: string) {
  if (!id) return '选择背景音乐'
  return bgmNameMap.value.get(id) || '选择背景音乐'
}

function audioModeFor(url: string): VideoAudioMode {
  return sourceAudioModes[url] || 'keep'
}

function bgmIdFor(url: string): string {
  return sourceBgmIds[url] || defaultBgmId.value
}

async function ensureBgmLibrary(force = false) {
  if ((bgmLoaded.value && !force) || bgmLoading.value) return
  bgmLoading.value = true
  bgmError.value = ''
  try {
    const data = await loadVideoBgmLibrary()
    if (disposed) return
    builtinBgms.value = data.builtin || []
    historyBgms.value = data.history || []
    bgmLoaded.value = true
    if (!uploadBgmId.value && defaultBgmId.value) uploadBgmId.value = defaultBgmId.value
    if (!editBgmId.value && defaultBgmId.value) editBgmId.value = defaultBgmId.value
    if (!composeBgmId.value && defaultBgmId.value) composeBgmId.value = defaultBgmId.value
    if (!sourceOptionBgmId.value && defaultBgmId.value) sourceOptionBgmId.value = defaultBgmId.value
  } catch (e) {
    if (!disposed) bgmError.value = (e as Error).message || '加载背景音乐失败'
  } finally {
    if (!disposed) bgmLoading.value = false
  }
}

function syncBgmLibrary(data: { builtin?: VideoBgmItem[]; history?: VideoBgmItem[]; bgm_id?: string }) {
  builtinBgms.value = data.builtin || []
  historyBgms.value = data.history || []
  bgmLoaded.value = true
  const validIds = new Set(allBgms.value.map(item => item.id))
  if (uploadBgmId.value && !validIds.has(uploadBgmId.value)) uploadBgmId.value = defaultBgmId.value
  if (editBgmId.value && !validIds.has(editBgmId.value)) editBgmId.value = defaultBgmId.value
  if (composeBgmId.value && !validIds.has(composeBgmId.value)) composeBgmId.value = defaultBgmId.value
  if (sourceOptionBgmId.value && !validIds.has(sourceOptionBgmId.value)) sourceOptionBgmId.value = defaultBgmId.value
  for (const key of Object.keys(sourceBgmIds)) {
    if (sourceBgmIds[key] && !validIds.has(sourceBgmIds[key]!)) {
      sourceBgmIds[key] = defaultBgmId.value
    }
  }
}

function handleUploadAudioModeChange(value: string) {
  uploadAudioMode.value = value === 'mute' || value === 'replace_bgm' ? value : 'keep'
  if (uploadAudioMode.value === 'replace_bgm') {
    void ensureBgmLibrary()
  }
}

function setSourceAudioMode(url: string, value: string) {
  const next: VideoAudioMode = value === 'mute' || value === 'replace_bgm' ? value : 'keep'
  sourceAudioModes[url] = next
  if (next === 'replace_bgm') {
    void ensureBgmLibrary().then(() => {
      if (!sourceBgmIds[url] && defaultBgmId.value) sourceBgmIds[url] = defaultBgmId.value
    })
  }
}

function openBgmPicker(target: BgmPickerTarget) {
  bgmError.value = ''
  bgmPickerTarget.value = target
  void ensureBgmLibrary()
}

function selectBgmFromPicker(id: string) {
  const target = bgmPickerTarget.value
  if (!target) return
  if (target.kind === 'upload') uploadBgmId.value = id
  else {
    sourceBgmIds[target.url] = id
    delete sourceImportErrors[target.url]
  }
}

async function handleBgmUpload(files: File[], applyTo: 'picker' | 'edit' | 'compose' | 'sourceOption') {
  if (!files.length) return
  bgmUploading.value = true
  bgmUploadLabel.value = ''
  bgmError.value = ''
  const failed: string[] = []
  let lastBgmId = ''
  try {
    for (let index = 0; index < files.length; index++) {
      const file = files[index]!
      if (disposed) return
      bgmUploadLabel.value = files.length > 1 ? `上传音频 ${index + 1} / ${files.length}…` : '上传音频中…'
      try {
        const result = await uploadVideoBgm(file)
        if (disposed) return
        syncBgmLibrary(result)
        if (result.bgm_id) lastBgmId = result.bgm_id
      } catch (e) {
        if (disposed) return
        failed.push(`${file.name}：${(e as Error).message || '上传失败'}`)
      }
    }
    if (lastBgmId) {
      if (applyTo === 'edit') editBgmId.value = lastBgmId
      else if (applyTo === 'compose') composeBgmId.value = lastBgmId
      else if (applyTo === 'sourceOption') sourceOptionBgmId.value = lastBgmId
      else selectBgmFromPicker(lastBgmId)
    }
    if (failed.length) {
      bgmError.value = failed.length === 1 && !lastBgmId
        ? failed[0]!.replace(/^[^：]+：/, '')
        : `以下 ${failed.length} 首上传失败：${failed.join('；')}`
    }
  } finally {
    if (!disposed) {
      bgmUploading.value = false
      bgmUploadLabel.value = ''
    }
  }
}

async function handleBgmRemove(item: VideoBgmItem) {
  bgmRemovingId.value = item.id
  bgmError.value = ''
  try {
    const result = await removeVideoBgm(item.id)
    if (disposed) return
    syncBgmLibrary(result)
  } catch (e) {
    if (!disposed) bgmError.value = (e as Error).message || '删除历史音频失败'
  } finally {
    if (!disposed) bgmRemovingId.value = ''
  }
}

function positionLabel(position?: string) {
  return sourceVideoPositionLabel(position)
}

// 素材写入与草稿勾选分开，去重命中已有视频也不改变发布选择。
function applyImportedResult(result: VideoPoolResult) {
  emit('poolChange', result)
  const video = result.video_pool.find(item => item.id === result.video_id)
  notice.value = video ? `「${video.filename}」已保存到素材池` : '视频已保存到素材池'
}

function openAdd(file?: File) {
  if (props.loading) return
  if (!canResume.value && !uploading.value) error.value = notice.value = ''
  adding.value = true
  if (file) choose(file)
}

function closeAdd() {
  adding.value = false
  for (const url of Object.keys(playingSources)) delete playingSources[url]
}

function play(item: BackendVideoAsset) {
  preview.value = item
}

function playSource(item: BackendSourceVideoAsset) {
  if (!item?.url || sourceImportTasks[item.url]) return
  previewSource.value = item
}

function closePreviewSource() {
  previewSource.value = null
}

function openSourceImporter(item: BackendSourceVideoAsset) {
  if (!item?.url || props.loading || sourceImportTasks[item.url]) return
  if (canResume.value) { openAdd(); return }
  delete sourceImportErrors[item.url]
  notice.value = bgmError.value = ''
  importingSourceTarget.value = item
  sourceOptionAudioMode.value = audioModeFor(item.url)
  sourceOptionBgmId.value = sourceBgmIds[item.url] || defaultBgmId.value
  void ensureBgmLibrary()
}

function closeSourceImporter() {
  importingSourceTarget.value = null
}

async function runSourceImport(url: string, mode: VideoAudioMode, bgmId: string) {
  if (!url || !props.productId || sourceImportTasks[url]) return
  const timerKey = `import:${url}`
  delete sourceImportErrors[url]
  startTaskProgress(sourceImportTasks, url, timerKey, importPhaseLabels(mode))
  notice.value = ''
  try {
    const result = await importSourceVideo(props.productId, url, mode, bgmId)
    if (disposed) return
    delete sourceImportErrors[url]
    applyImportedResult(result)
  } catch (e) {
    if (!disposed) sourceImportErrors[url] = (e as Error).message || '导入采集视频失败'
  } finally {
    stopTaskProgress(sourceImportTasks, url, timerKey)
  }
}

async function confirmSourceImporter() {
  const target = importingSourceTarget.value
  const url = target?.url || ''
  if (!target || !url || props.loading || !props.productId || sourceImportTasks[url]) return
  const mode = sourceOptionAudioMode.value
  const bgmId = mode === 'replace_bgm' ? (sourceOptionBgmId.value || defaultBgmId.value) : ''
  if (mode === 'replace_bgm' && !bgmId) {
    bgmError.value = '请先选择或上传背景音乐'
    return
  }
  sourceAudioModes[url] = mode
  if (bgmId) sourceBgmIds[url] = bgmId
  bgmError.value = ''
  // 立即关闭弹窗，由网格卡片蒙层展示下载与转码进度，不阻挡其他操作。
  importingSourceTarget.value = null
  if (previewSource.value?.url === url) previewSource.value = null
  await runSourceImport(url, mode, bgmId)
}

function sourceImportTask(url?: string) {
  return url ? sourceImportTasks[url] : undefined
}

function sourceImportError(url?: string) {
  return url ? (sourceImportErrors[url] || '') : ''
}

function clearSourceImportError(url?: string) {
  if (url) delete sourceImportErrors[url]
}

function reprocessTask(videoId?: string) {
  return videoId ? reprocessTasks[videoId] : undefined
}

function videoError(videoId?: string) {
  return videoId ? (videoActionErrors[videoId] || '') : ''
}

function clearVideoError(videoId?: string) {
  if (videoId) delete videoActionErrors[videoId]
}

defineExpose({
  openAdd,
  openComposeImages,
  play,
  playSource,
  openSourceImporter,
  importSource,
  openAudioEditor,
  remove,
  busy,
  composing,
  uploadControlBusy,
  canResume,
  sourceImportTask,
  sourceImportError,
  clearSourceImportError,
  reprocessTask,
  videoError,
  clearVideoError,
})

async function upload() {
  if (uploadControlBusy.value || !props.productId || !send) return
  controller = new AbortController()
  error.value = notice.value = ''
  canResume.value = false
  progress.value = 0
  try {
    const result = await send(controller.signal, n => { progress.value = n })
    if (disposed) return
    applyImportedResult(result)
    send = undefined
    uploadingFilename.value = ''
  } catch (e) {
    canResume.value = controller.signal.aborted || !(e as { status?: number }).status
    if (!canResume.value) {
      send = undefined
      uploadingFilename.value = ''
    }
    error.value = controller.signal.aborted ? '上传已暂停' : (e as Error).message
  } finally {
    progress.value = null
  }
}

function cancel() {
  canResume.value = false
  error.value = ''
  send = undefined
  uploadingFilename.value = ''
}

function choose(file?: File) {
  if (picker.value) picker.value.value = ''
  if (!file || uploadControlBusy.value || !props.productId || canResume.value) return
  notice.value = ''
  const selectedBgm = uploadAudioMode.value === 'replace_bgm' ? (uploadBgmId.value || defaultBgmId.value) : ''
  try {
    send = videoUpload(file, props.productId, uploadAudioMode.value, selectedBgm)
    uploadingFilename.value = file.name
    void upload()
  } catch (e) {
    uploadingFilename.value = ''
    error.value = (e as Error).message
  }
}

async function importSource(item: BackendSourceVideoAsset) {
  const url = item.url || ''
  if (!url || props.loading || !props.productId || sourceImportTasks[url]) return
  const mode = audioModeFor(url)
  const bgmId = mode === 'replace_bgm' ? bgmIdFor(url) : ''
  if (mode === 'replace_bgm' && !bgmId) {
    sourceImportErrors[url] = '请先选择背景音乐'
    openBgmPicker({ kind: 'source', url })
    return
  }
  if (previewSource.value?.url === url) previewSource.value = null
  await runSourceImport(url, mode, bgmId)
}

function openAudioEditor(item: BackendVideoAsset) {
  if (props.loading || reprocessTasks[item.id]) return
  if (canResume.value) { openAdd(); return }
  delete videoActionErrors[item.id]
  notice.value = ''
  editingAsset.value = item
  bgmError.value = ''
  void ensureBgmLibrary()
}

function closeAudioEditor() {
  editingAsset.value = null
}

async function confirmVideoEdit(payload: VideoEditSubmitPayload) {
  const target = editingAsset.value
  if (!target || props.loading || !props.productId || reprocessTasks[target.id]) return
  const { audioMode: mode, bgmId, visual } = payload
  if ((mode === 'replace_bgm' || mode === 'mix_bgm') && !bgmId) {
    bgmError.value = '请先选择或上传背景音乐'
    return
  }
  const hasVisual = Boolean(
    visual.segments?.length
    || (visual.masks && visual.masks.length)
    || visual.crop
    || (visual.subtitles && visual.subtitles.length),
  )
  bgmError.value = ''
  // 立即关闭弹窗，由对应视频卡片蒙层展示处理进度，不阻挡其他操作。
  editingAsset.value = null
  delete videoActionErrors[target.id]
  const timerKey = `reprocess:${target.id}`
  startTaskProgress(reprocessTasks, target.id, timerKey, reprocessPhaseLabels(mode, hasVisual))
  notice.value = ''
  try {
    const result = await reprocessPoolVideo(props.productId, target.id, mode, bgmId, visual)
    clearSubmittedVideoDraft(payload.receipt)
    if (disposed) return
    delete videoActionErrors[target.id]
    applyImportedResult(result)
  } catch (e) {
    if (!disposed) videoActionErrors[target.id] = (e as Error).message || '处理视频失败'
  } finally {
    stopTaskProgress(reprocessTasks, target.id, timerKey)
  }
}

function openComposeImages(initialImageIds?: string[]) {
  if (props.loading || !props.productId) return
  if (canResume.value) { openAdd(); return }
  error.value = notice.value = bgmError.value = ''
  composeInitialImageIds.value = [...(initialImageIds || [])]
  adding.value = false
  composingOpen.value = true
  void ensureBgmLibrary()
}

function closeComposeImages() {
  composingOpen.value = false
}

let composeSeq = 1
async function confirmComposeImages(request: ComposeImagesVideoRequest) {
  if (props.loading || !props.productId) return
  composingOpen.value = false
  const key = `compose-${composeSeq++}`
  const timerKey = `compose:${key}`
  startTaskProgress(composeTasks, key, timerKey, {
    early: '正在读取所选商品图片…',
    middle: '正在合成动效转场视频…',
    late: '正在校验并保存至素材池…',
  })
  error.value = notice.value = ''
  try {
    const result = await composeImagesVideo(request)
    if (disposed) return
    applyImportedResult(result)
  } catch (e) {
    if (!disposed) error.value = (e as Error).message || '图集合成视频失败'
  } finally {
    stopTaskProgress(composeTasks, key, timerKey)
  }
}

async function remove(item: BackendVideoAsset) {
  if (uploadControlBusy.value || canResume.value || !props.productId || reprocessTasks[item.id]) return
  if (!window.confirm('确定从商品素材池移除「' + item.filename + '」？')) return
  removing.value = true
  delete videoActionErrors[item.id]
  notice.value = ''
  try {
    const result = await removeVideo(props.productId, item.id)
    if (!disposed) {
      delete videoActionErrors[item.id]
      emit('poolChange', result)
    }
  } catch (e) {
    if (!disposed) videoActionErrors[item.id] = (e as Error).message || '移除视频失败'
  } finally {
    removing.value = false
  }
}
</script>

<template>
  <div v-if="!adding && progress !== null" role="status" class="flex flex-wrap items-center gap-2 rounded-lg border border-accent-200 bg-accent-50/80 px-3 py-1.5 text-xs dark:border-dark-700 dark:bg-dark-900/60">
    <PhSpinnerGap :size="14" class="animate-spin text-primary-600 dark:text-primary-400" aria-hidden="true" />
    <span>正在上传{{ uploadingFilename ? `「${uploadingFilename}」` : '视频' }}：{{ progress === 99 ? '转码并校验中…' : progress + '%' }}</span>
    <progress class="w-32" :value="progress" max="100" />
    <button type="button" class="btn btn-outline btn-xs" @click="controller?.abort()">暂停</button>
  </div>
  <div
    v-for="(task, idx) in activeComposeList"
    :key="'compose-status-' + idx"
    data-testid="video-compose-progress"
    role="status"
    aria-live="polite"
    class="flex flex-wrap items-center gap-2 rounded-lg border border-primary-200 bg-primary-50/70 px-3 py-1.5 text-xs text-primary-900 dark:border-primary-500/30 dark:bg-primary-500/10 dark:text-primary-100"
  >
    <PhSpinnerGap :size="14" class="animate-spin text-primary-600 dark:text-primary-400" aria-hidden="true" />
    <span>{{ task.label }}</span>
    <progress class="w-32" :value="Math.round(task.progress)" max="100" />
    <span class="tabular-nums">{{ Math.round(task.progress) }}%</span>
  </div>
  <p v-if="!adding && (notice || error)" :role="error ? 'alert' : 'status'" class="break-all text-xs" :class="error ? 'text-danger-600' : 'muted'">
    {{ error || notice }}
  </p>
  <WorkspaceDialog :open="adding" title="添加视频" width="680px" @close="closeAdd">
    <div v-if="adding" class="grid gap-3" @dragover.prevent @drop.stop.prevent="choose($event.dataTransfer?.files[0])">
      <p class="text-sm">上传和导入只保存到商品素材池。请在 Yandex 草稿中勾选要发布的视频。</p>
      <div class="flex flex-wrap items-center gap-2">
        <select
          :value="uploadAudioMode"
          class="input !w-auto !py-1 text-xs"
          aria-label="上传视频音频处理"
          :disabled="uploadControlBusy || canResume"
          @change="handleUploadAudioModeChange(($event.target as HTMLSelectElement).value)"
        >
          <option value="keep">保留原声</option>
          <option value="mute">静音去原声</option>
          <option value="replace_bgm">静音并配背景音乐</option>
        </select>
        <button
          v-if="uploadAudioMode === 'replace_bgm'"
          type="button"
          class="btn btn-outline btn-sm max-w-[180px]"
          aria-label="选择上传背景音乐"
          :disabled="uploadControlBusy || canResume"
          @click="openBgmPicker({ kind: 'upload' })"
        >
          <PhMusicNotes :size="14" />
          <span class="truncate">{{ bgmLabel(uploadBgmId || defaultBgmId) }}</span>
        </button>
        <input ref="picker" class="hidden" type="file" accept=".mp4,video/mp4" @change="choose(($event.target as HTMLInputElement).files?.[0])">
        <button class="btn btn-outline btn-sm" type="button" :disabled="uploadControlBusy || canResume || !productId" @click="picker?.click()">
          <PhUploadSimple :size="16" />上传视频
        </button>
        <button
          v-if="availableImages.length"
          class="btn btn-outline btn-sm"
          type="button"
          :disabled="uploadControlBusy || canResume || !productId"
          @click="openComposeImages()"
        >
          <PhFilmStrip :size="16" />图集合成视频
        </button>
      </div>
      <div class="text-xs text-accent-600 dark:text-accent-300">
        可拖入 MP4（最大 100 MB、最长 20 分钟），分辨率、帧率或编码不达标时会自动转为平台标准（H.264、长边 1080–1920 像素、20–30 帧/秒）。
      </div>
      <div v-if="progress !== null" class="flex items-center gap-2 text-sm">
        <progress class="w-40" :value="progress" max="100" />{{ progress === 99 ? '正在转码并校验视频' : progress + '%' }}
        <button type="button" class="btn btn-outline btn-sm" @click="controller?.abort()">暂停</button>
      </div>
      <div v-if="error" role="alert" class="flex items-center gap-2 text-sm text-red-600 dark:text-red-400">
        {{ error }}
        <button v-if="canResume" class="btn btn-outline btn-sm" type="button" @click="upload()">继续上传</button>
        <button v-if="canResume" class="btn btn-outline btn-sm" type="button" @click="cancel">取消</button>
      </div>
      <p v-if="notice" role="status" class="break-all text-xs">{{ notice }}</p>

      <div v-if="collectedVideos.length" class="grid gap-2 rounded-lg border border-dashed border-accent-200 p-3 dark:border-dark-700" data-testid="source-videos-section">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h3 class="text-sm font-medium">采集到的源视频 · {{ collectedVideos.length }}</h3>
          <span class="text-xs text-accent-600 dark:text-accent-300">可先播放确认内容，再选择保留原声、静音或替换背景音乐导入素材池</span>
        </div>
        <div class="grid gap-3 sm:grid-cols-2">
          <div
            v-for="(item, idx) in collectedVideos"
            :key="item.url"
            class="min-w-0 rounded-lg border border-accent-200 p-2 dark:border-dark-700"
            data-testid="source-video-card"
          >
            <div class="relative aspect-video w-full overflow-hidden rounded-md bg-black">
              <video
                v-if="playingSources[item.url!] || !item.cover_url"
                class="h-full w-full object-contain"
                controls
                playsinline
                :autoplay="!!playingSources[item.url!]"
                :preload="playingSources[item.url!] ? 'auto' : 'metadata'"
                referrerpolicy="no-referrer"
                :aria-label="item.title || '采集视频 ' + (idx + 1)"
                :src="item.url"
                :poster="item.cover_url || undefined"
              />
              <button
                v-else
                type="button"
                class="group relative flex h-full w-full items-center justify-center"
                :disabled="!!sourceImportTasks[item.url!]"
                :aria-label="'播放预览 ' + (item.title || '采集视频 ' + (idx + 1))"
                @click="playingSources[item.url!] = true"
              >
                <img
                  :src="item.cover_url"
                  :alt="item.title || '采集视频封面'"
                  referrerpolicy="no-referrer"
                  class="h-full w-full object-contain opacity-90 transition group-hover:opacity-100"
                >
                <span v-if="!sourceImportTasks[item.url!]" class="absolute inline-flex items-center gap-1 rounded-full bg-black/70 px-3 py-1.5 text-xs font-medium text-white">
                  <PhPlay :size="14" weight="fill" />播放预览
                </span>
              </button>
              <div
                v-if="sourceImportTasks[item.url!]"
                data-testid="source-dialog-progress-overlay"
                role="status"
                aria-live="polite"
                class="absolute inset-0 z-10 flex flex-col items-center justify-center gap-2 bg-black/75 px-4 text-center text-white backdrop-blur-[2px]"
              >
                <PhSpinnerGap :size="20" class="animate-spin text-primary-400" aria-hidden="true" />
                <span class="text-xs font-medium">{{ sourceImportTasks[item.url!]!.label }}</span>
                <div class="h-1.5 w-full max-w-[140px] overflow-hidden rounded-full bg-white/20">
                  <div
                    class="h-full rounded-full bg-primary-400 transition-[width] duration-300 ease-out"
                    :style="{ width: `${Math.round(sourceImportTasks[item.url!]!.progress)}%` }"
                  />
                </div>
                <span class="text-caption tabular-nums text-white/80">{{ Math.round(sourceImportTasks[item.url!]!.progress) }}%</span>
              </div>
            </div>
            <div class="mt-2 flex items-center gap-1.5">
              <span class="shrink-0 rounded bg-accent-100 px-1.5 py-0.5 text-[11px] text-accent-700 dark:bg-dark-700 dark:text-accent-200">{{ positionLabel(item.position) }}</span>
              <p class="truncate text-sm font-medium" :title="item.title || item.url">{{ item.title || '采集视频 ' + (idx + 1) }}</p>
            </div>
            <div class="mt-2 flex flex-wrap items-center gap-2">
              <select
                :value="audioModeFor(item.url!)"
                class="input !w-auto !py-1 text-xs"
                :aria-label="'源视频音频处理 ' + (idx + 1)"
                :disabled="loading || !!sourceImportTasks[item.url!]"
                @change="setSourceAudioMode(item.url!, ($event.target as HTMLSelectElement).value)"
              >
                <option value="keep">保留原声</option>
                <option value="mute">静音去原声</option>
                <option value="replace_bgm">静音并配背景音乐</option>
              </select>
              <button
                v-if="audioModeFor(item.url!) === 'replace_bgm'"
                type="button"
                class="btn btn-outline btn-sm max-w-[160px]"
                :aria-label="'选择源视频背景音乐 ' + (idx + 1)"
                :disabled="loading || !!sourceImportTasks[item.url!]"
                @click="openBgmPicker({ kind: 'source', url: item.url! })"
              >
                <PhMusicNotes :size="13" />
                <span class="truncate">{{ bgmLabel(bgmIdFor(item.url!)) }}</span>
              </button>
              <button
                type="button"
                class="btn btn-outline btn-sm"
                :disabled="loading || !productId || !!sourceImportTasks[item.url!]"
                @click="importSource(item)"
              >
                <PhDownloadSimple :size="14" />{{ sourceImportTasks[item.url!] ? '转码导入中…' : sourceImportErrors[item.url!] ? '重试导入' : '导入素材池' }}
              </button>
            </div>
            <div
              v-if="sourceImportErrors[item.url!] && !sourceImportTasks[item.url!]"
              data-testid="source-dialog-card-error"
              role="alert"
              class="mt-2 flex items-start gap-1.5 rounded-lg border border-danger-200 bg-danger-50/90 px-2 py-1.5 text-caption leading-snug text-danger-700 dark:border-danger-500/30 dark:bg-danger-500/15 dark:text-danger-200"
            >
              <PhWarningCircle :size="14" weight="fill" class="mt-0.5 shrink-0 text-danger-600 dark:text-danger-300" aria-hidden="true" />
              <span class="min-w-0 flex-1 break-words">{{ sourceImportErrors[item.url!] }}</span>
              <button
                type="button"
                aria-label="关闭导入错误提示"
                class="shrink-0 rounded p-0.5 opacity-70 transition hover:opacity-100"
                @click="clearSourceImportError(item.url)"
              >
                <PhX :size="12" aria-hidden="true" />
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
    <template #footer>
      <button class="btn btn-primary btn-sm" type="button" @click="closeAdd">完成</button>
    </template>
  </WorkspaceDialog>

  <WorkspaceDialog :open="!!preview" :title="preview?.filename || '视频预览'" width="680px" @close="preview = null">
    <template v-if="preview">
      <video class="max-h-[65dvh] w-full rounded-md bg-black" controls playsinline autoplay :src="'/file?video=' + preview.id" :aria-label="preview.filename" />
      <p class="muted mt-2 text-xs">{{ preview.width }} × {{ preview.height }} · {{ Math.ceil(preview.duration) }} 秒 · {{ (preview.size_bytes / 1e6).toFixed(1) }} MB</p>
    </template>
  </WorkspaceDialog>

  <WorkspaceDialog
    :open="!!previewSource"
    :title="previewSource?.title || '采集视频预览'"
    width="680px"
    @close="closePreviewSource"
  >
    <template v-if="previewSource?.url">
      <video
        class="max-h-[60dvh] w-full rounded-md bg-black"
        controls
        playsinline
        autoplay
        referrerpolicy="no-referrer"
        :src="previewSource.url"
        :poster="previewSource.cover_url || undefined"
        :aria-label="previewSource.title || '采集视频预览'"
      />
      <div class="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs">
        <span class="muted">{{ positionLabel(previewSource.position) }} · 导入后将在后台按平台标准转码保存至素材池</span>
        <div class="flex flex-wrap items-center gap-2">
          <select
            :value="audioModeFor(previewSource.url)"
            class="input !w-auto !py-1 text-xs"
            aria-label="预览源视频音频处理"
            :disabled="loading"
            @change="setSourceAudioMode(previewSource.url, ($event.target as HTMLSelectElement).value)"
          >
            <option value="keep">保留原声</option>
            <option value="mute">静音去原声</option>
            <option value="replace_bgm">静音并配背景音乐</option>
          </select>
          <button
            v-if="audioModeFor(previewSource.url) === 'replace_bgm'"
            type="button"
            class="btn btn-outline btn-sm max-w-[160px]"
            aria-label="选择预览源视频背景音乐"
            :disabled="loading"
            @click="openBgmPicker({ kind: 'source', url: previewSource.url })"
          >
            <PhMusicNotes :size="13" />
            <span class="truncate">{{ bgmLabel(bgmIdFor(previewSource.url)) }}</span>
          </button>
          <button
            type="button"
            class="btn btn-primary btn-sm"
            :disabled="loading || !productId"
            @click="importSource(previewSource)"
          >
            <PhDownloadSimple :size="14" />导入素材池
          </button>
        </div>
      </div>
      <p v-if="sourceImportErrors[previewSource.url]" role="alert" class="mt-2 text-xs text-red-600 dark:text-red-400">{{ sourceImportErrors[previewSource.url] }}</p>
    </template>
  </WorkspaceDialog>

  <WorkspaceDialog
    :open="!!importingSourceTarget"
    :title="'导入采集视频' + (importingSourceTarget?.title ? ' · ' + importingSourceTarget.title : '')"
    width="680px"
    :close-disabled="bgmUploading"
    @close="closeSourceImporter"
  >
    <div v-if="importingSourceTarget" class="grid gap-4">
      <div class="flex flex-wrap items-center gap-4 text-sm">
        <label class="inline-flex cursor-pointer items-center gap-1.5">
          <input v-model="sourceOptionAudioMode" type="radio" value="keep">
          <span>保留原声</span>
        </label>
        <label class="inline-flex cursor-pointer items-center gap-1.5">
          <input v-model="sourceOptionAudioMode" type="radio" value="mute">
          <span>静音去原声</span>
        </label>
        <label class="inline-flex cursor-pointer items-center gap-1.5">
          <input v-model="sourceOptionAudioMode" type="radio" value="replace_bgm">
          <span>静音并配背景音乐</span>
        </label>
      </div>
      <VideoBgmPicker
        v-if="sourceOptionAudioMode === 'replace_bgm'"
        :builtin="builtinBgms"
        :history="historyBgms"
        :selected-id="sourceOptionBgmId || defaultBgmId"
        :loading="bgmLoading"
        :uploading="bgmUploading"
        :upload-label="bgmUploadLabel"
        :removing-id="bgmRemovingId"
        :error="bgmError"
        @select="id => { sourceOptionBgmId = id }"
        @upload="files => handleBgmUpload(files, 'sourceOption')"
        @remove="handleBgmRemove"
      />
      <p v-else-if="bgmError" role="alert" class="text-xs text-red-600 dark:text-red-400">{{ bgmError }}</p>
      <p class="text-xs text-accent-600 dark:text-accent-300">
        下载后将自动转为平台标准（H.264、长边 1080–1920 像素、20–30 帧/秒）并保存到商品素材池。
      </p>
    </div>
    <template #footer>
      <button type="button" class="btn btn-outline btn-sm" @click="closeSourceImporter">取消</button>
      <button
        type="button"
        class="btn btn-primary btn-sm"
        :disabled="bgmUploading || (sourceOptionAudioMode === 'replace_bgm' && !(sourceOptionBgmId || defaultBgmId))"
        @click="confirmSourceImporter"
      >
        导入素材池
      </button>
    </template>
  </WorkspaceDialog>

  <WorkspaceDialog
    :open="!!bgmPickerTarget"
    title="选择背景音乐"
    width="680px"
    :close-disabled="bgmUploading"
    @close="bgmPickerTarget = null"
  >
    <VideoBgmPicker
      v-if="!!bgmPickerTarget"
      :builtin="builtinBgms"
      :history="historyBgms"
      :selected-id="pickerSelectedBgmId"
      :loading="bgmLoading"
      :uploading="bgmUploading"
      :upload-label="bgmUploadLabel"
      :removing-id="bgmRemovingId"
      :error="bgmError"
      @select="selectBgmFromPicker"
      @upload="files => handleBgmUpload(files, 'picker')"
      @remove="handleBgmRemove"
    />
    <template #footer>
      <button type="button" class="btn btn-primary btn-sm" :disabled="bgmUploading" @click="bgmPickerTarget = null">完成</button>
    </template>
  </WorkspaceDialog>

  <VideoEditDialog
    :product-id="productId"
    :asset="editingAsset"
    :builtin-bgms="builtinBgms"
    :history-bgms="historyBgms"
    :bgm-id="editBgmId"
    :default-bgm-id="defaultBgmId"
    :bgm-loading="bgmLoading"
    :bgm-uploading="bgmUploading"
    :bgm-upload-label="bgmUploadLabel"
    :bgm-removing-id="bgmRemovingId"
    :bgm-error="bgmError"
    @close="closeAudioEditor"
    @update:bgm-id="id => { editBgmId = id }"
    @upload-bgm="files => handleBgmUpload(files, 'edit')"
    @remove-bgm="handleBgmRemove"
    @submit="confirmVideoEdit"
  />

  <VideoComposeDialog
    :open="composingOpen"
    :product-id="productId"
    :images="availableImages"
    :initial-image-ids="composeInitialImageIds"
    :default-title="productTitle"
    :builtin-bgms="builtinBgms"
    :history-bgms="historyBgms"
    :bgm-id="composeBgmId"
    :default-bgm-id="defaultBgmId"
    :bgm-loading="bgmLoading"
    :bgm-uploading="bgmUploading"
    :bgm-upload-label="bgmUploadLabel"
    :bgm-removing-id="bgmRemovingId"
    :bgm-error="bgmError"
    @close="closeComposeImages"
    @update:bgm-id="id => { composeBgmId = id }"
    @upload-bgm="files => handleBgmUpload(files, 'compose')"
    @remove-bgm="handleBgmRemove"
    @submit="confirmComposeImages"
  />
</template>
