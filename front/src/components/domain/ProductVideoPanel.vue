<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import {
  PhDownloadSimple,
  PhMusicNotes,
  PhPlay,
  PhUploadSimple,
} from '@phosphor-icons/vue'
import {
  importSourceVideo,
  loadVideoBgmLibrary,
  removeVideo,
  removeVideoBgm,
  reprocessPoolVideo,
  uploadVideoBgm,
  videoUpload,
  type VideoAudioMode,
  type VideoBgmItem,
  type VideoPoolResult,
} from '@/api/productVideos'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import VideoBgmPicker from './VideoBgmPicker.vue'
import type { BackendSourceVideoAsset, BackendVideoAsset } from '@/types/workflow'

const props = defineProps<{
  productId: string
  sourceVideos?: BackendSourceVideoAsset[]
  loading: boolean
}>()
const emit = defineEmits<{ poolChange: [value: VideoPoolResult] }>()
const adding = ref(false)
const preview = ref<BackendVideoAsset | null>(null)
const picker = ref<HTMLInputElement>()
const error = ref('')
const notice = ref('')
const progress = ref<number | null>(null)
const canResume = ref(false)
const removing = ref(false)
const importingUrl = ref('')
const reprocessingId = ref('')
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
const editAudioMode = ref<'mute' | 'replace_bgm'>('replace_bgm')
const editBgmId = ref('')

let controller: AbortController | undefined
let send: ReturnType<typeof videoUpload> | undefined
let disposed = false
onBeforeUnmount(() => {
  disposed = true
  controller?.abort()
})
const busy = computed(() =>
  props.loading || progress.value !== null || removing.value || !!importingUrl.value || !!reprocessingId.value
)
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
  else sourceBgmIds[target.url] = id
}

async function handleBgmUpload(files: File[], applyTo: 'picker' | 'edit') {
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
  if (position === 'main') return '主图视频'
  if (position === 'detail') return '详情视频'
  return '源视频'
}

// 素材写入与草稿勾选分开，去重命中已有视频也不改变发布选择。
function applyImportedResult(result: VideoPoolResult) {
  emit('poolChange', result)
  const video = result.video_pool.find(item => item.id === result.video_id)
  notice.value = video ? `「${video.filename}」已保存到素材池` : '视频已保存到素材池'
}

function openAdd(file?: File) {
  if (busy.value) return
  if (!canResume.value) error.value = notice.value = ''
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

defineExpose({ openAdd, play, openAudioEditor, remove, busy, canResume })

async function upload() {
  if (busy.value || !props.productId || !send) return
  controller = new AbortController()
  error.value = notice.value = ''
  canResume.value = false
  progress.value = 0
  try {
    const result = await send(controller.signal, n => { progress.value = n })
    if (disposed) return
    applyImportedResult(result)
    send = undefined
  } catch (e) {
    canResume.value = controller.signal.aborted || !(e as { status?: number }).status
    if (!canResume.value) send = undefined
    error.value = controller.signal.aborted ? '上传已暂停' : (e as Error).message
  } finally {
    progress.value = null
  }
}

function cancel() {
  canResume.value = false
  error.value = ''
  send = undefined
}

function choose(file?: File) {
  if (picker.value) picker.value.value = ''
  if (!file || busy.value || !props.productId || canResume.value) return
  notice.value = ''
  const selectedBgm = uploadAudioMode.value === 'replace_bgm' ? (uploadBgmId.value || defaultBgmId.value) : ''
  try {
    send = videoUpload(file, props.productId, uploadAudioMode.value, selectedBgm)
    void upload()
  } catch (e) {
    error.value = (e as Error).message
  }
}

async function importSource(item: BackendSourceVideoAsset) {
  const url = item.url || ''
  if (!url || busy.value || !props.productId || canResume.value) return
  const mode = audioModeFor(url)
  const bgmId = mode === 'replace_bgm' ? bgmIdFor(url) : ''
  if (mode === 'replace_bgm' && !bgmId) {
    error.value = '请先选择背景音乐'
    openBgmPicker({ kind: 'source', url })
    return
  }
  importingUrl.value = url
  error.value = notice.value = ''
  try {
    const result = await importSourceVideo(props.productId, url, mode, bgmId)
    if (disposed) return
    applyImportedResult(result)
  } catch (e) {
    if (!disposed) error.value = (e as Error).message
  } finally {
    if (!disposed) importingUrl.value = ''
  }
}

function openAudioEditor(item: BackendVideoAsset) {
  if (busy.value) return
  if (canResume.value) { openAdd(); return }
  error.value = notice.value = ''
  editingAsset.value = item
  editAudioMode.value = 'replace_bgm'
  bgmError.value = ''
  void ensureBgmLibrary()
}

function closeAudioEditor() {
  if (reprocessingId.value) return
  editingAsset.value = null
}

async function confirmAudioEdit() {
  const target = editingAsset.value
  if (!target || busy.value || !props.productId) return
  const mode = editAudioMode.value
  const bgmId = mode === 'replace_bgm' ? (editBgmId.value || defaultBgmId.value) : ''
  if (mode === 'replace_bgm' && !bgmId) {
    bgmError.value = '请先选择或上传背景音乐'
    return
  }
  reprocessingId.value = target.id
  error.value = notice.value = bgmError.value = ''
  try {
    const result = await reprocessPoolVideo(props.productId, target.id, mode, bgmId)
    if (disposed) return
    editingAsset.value = null
    applyImportedResult(result)
  } catch (e) {
    if (!disposed) bgmError.value = (e as Error).message || '处理音频失败'
  } finally {
    if (!disposed) reprocessingId.value = ''
  }
}

async function remove(item: BackendVideoAsset) {
  if (busy.value || canResume.value || !props.productId) return
  if (!window.confirm('确定从商品素材池移除「' + item.filename + '」？')) return
  removing.value = true
  error.value = notice.value = ''
  try {
    const result = await removeVideo(props.productId, item.id)
    if (!disposed) emit('poolChange', result)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    removing.value = false
  }
}
</script>

<template>
  <p v-if="!adding && (notice || error)" :role="error ? 'alert' : 'status'" class="break-all text-xs" :class="error ? 'text-danger-600' : 'muted'">
    {{ error || notice }}
  </p>
  <WorkspaceDialog :open="adding" title="添加视频" width="680px" :close-disabled="busy" @close="closeAdd">
    <div v-if="adding" class="grid gap-3" @dragover.prevent @drop.stop.prevent="choose($event.dataTransfer?.files[0])">
      <p class="text-sm">上传和导入只保存到商品素材池。请在 Yandex 草稿中勾选要发布的视频。</p>
      <div class="flex flex-wrap items-center gap-2">
        <select
          :value="uploadAudioMode"
          class="input !w-auto !py-1 text-xs"
          aria-label="上传视频音频处理"
          :disabled="busy || canResume"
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
          :disabled="busy || canResume"
          @click="openBgmPicker({ kind: 'upload' })"
        >
          <PhMusicNotes :size="14" />
          <span class="truncate">{{ bgmLabel(uploadBgmId || defaultBgmId) }}</span>
        </button>
        <input ref="picker" class="hidden" type="file" accept=".mp4,video/mp4" @change="choose(($event.target as HTMLInputElement).files?.[0])">
        <button class="btn btn-outline btn-sm" type="button" :disabled="busy || canResume || !productId" @click="picker?.click()">
          <PhUploadSimple :size="16" />上传视频
        </button>
      </div>
      <div class="text-xs text-accent-600 dark:text-dark-300">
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
          <span class="text-xs text-accent-600 dark:text-dark-300">可先播放确认内容，再选择保留原声、静音或替换背景音乐导入素材池</span>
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
                :aria-label="'播放预览 ' + (item.title || '采集视频 ' + (idx + 1))"
                @click="playingSources[item.url!] = true"
              >
                <img
                  :src="item.cover_url"
                  :alt="item.title || '采集视频封面'"
                  referrerpolicy="no-referrer"
                  class="h-full w-full object-contain opacity-90 transition group-hover:opacity-100"
                >
                <span class="absolute inline-flex items-center gap-1 rounded-full bg-black/70 px-3 py-1.5 text-xs font-medium text-white">
                  <PhPlay :size="14" weight="fill" />播放预览
                </span>
              </button>
            </div>
            <div class="mt-2 flex items-center gap-1.5">
              <span class="shrink-0 rounded bg-accent-100 px-1.5 py-0.5 text-[11px] text-accent-700 dark:bg-dark-700 dark:text-dark-200">{{ positionLabel(item.position) }}</span>
              <p class="truncate text-sm font-medium" :title="item.title || item.url">{{ item.title || '采集视频 ' + (idx + 1) }}</p>
            </div>
            <div class="mt-2 flex flex-wrap items-center gap-2">
              <select
                :value="audioModeFor(item.url!)"
                class="input !w-auto !py-1 text-xs"
                :aria-label="'源视频音频处理 ' + (idx + 1)"
                :disabled="busy || canResume"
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
                :disabled="busy || canResume"
                @click="openBgmPicker({ kind: 'source', url: item.url! })"
              >
                <PhMusicNotes :size="13" />
                <span class="truncate">{{ bgmLabel(bgmIdFor(item.url!)) }}</span>
              </button>
              <button
                type="button"
                class="btn btn-outline btn-sm"
                :disabled="busy || canResume || !productId"
                @click="importSource(item)"
              >
                <PhDownloadSimple :size="14" />{{ importingUrl === item.url ? '转码导入中…' : '导入素材池' }}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
    <template #footer>
      <button class="btn btn-primary btn-sm" type="button" :disabled="busy" @click="closeAdd">完成</button>
    </template>
  </WorkspaceDialog>

  <WorkspaceDialog :open="!!preview" :title="preview?.filename || '视频预览'" width="680px" @close="preview = null">
    <template v-if="preview">
      <video class="max-h-[65dvh] w-full rounded-md bg-black" controls playsinline autoplay :src="'/file?video=' + preview.id" :aria-label="preview.filename" />
      <p class="muted mt-2 text-xs">{{ preview.width }} × {{ preview.height }} · {{ Math.ceil(preview.duration) }} 秒 · {{ (preview.size_bytes / 1e6).toFixed(1) }} MB</p>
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

  <WorkspaceDialog
    :open="!!editingAsset"
    :title="'处理视频音频' + (editingAsset ? ' · ' + editingAsset.filename : '')"
    width="680px"
    :close-disabled="!!reprocessingId || bgmUploading"
    @close="closeAudioEditor"
  >
    <div class="grid gap-4">
      <div class="flex flex-wrap items-center gap-4 text-sm">
        <label class="inline-flex cursor-pointer items-center gap-1.5">
          <input v-model="editAudioMode" type="radio" value="replace_bgm" :disabled="!!reprocessingId">
          <span>静音并配背景音乐</span>
        </label>
        <label class="inline-flex cursor-pointer items-center gap-1.5">
          <input v-model="editAudioMode" type="radio" value="mute" :disabled="!!reprocessingId">
          <span>仅静音去原声</span>
        </label>
      </div>
      <VideoBgmPicker
        v-if="!!editingAsset && editAudioMode === 'replace_bgm'"
        :builtin="builtinBgms"
        :history="historyBgms"
        :selected-id="editBgmId || defaultBgmId"
        :loading="bgmLoading"
        :uploading="bgmUploading"
        :upload-label="bgmUploadLabel"
        :removing-id="bgmRemovingId"
        :error="bgmError"
        :disabled="!!reprocessingId"
        @select="id => { editBgmId = id }"
        @upload="files => handleBgmUpload(files, 'edit')"
        @remove="handleBgmRemove"
      />
      <p v-else-if="bgmError" role="alert" class="text-xs text-red-600 dark:text-red-400">{{ bgmError }}</p>
      <p class="text-xs text-accent-600 dark:text-dark-300">
        视频画面无损保留，会生成新版本加入商品素材池，不会覆盖原视频。
      </p>
    </div>
    <template #footer>
      <button type="button" class="btn btn-outline btn-sm" :disabled="!!reprocessingId" @click="closeAudioEditor">取消</button>
      <button
        type="button"
        class="btn btn-primary btn-sm"
        :disabled="!!reprocessingId || bgmUploading || (editAudioMode === 'replace_bgm' && !(editBgmId || defaultBgmId))"
        @click="confirmAudioEdit"
      >
        {{ reprocessingId ? '正在处理音频…' : '生成新视频' }}
      </button>
    </template>
  </WorkspaceDialog>
</template>
