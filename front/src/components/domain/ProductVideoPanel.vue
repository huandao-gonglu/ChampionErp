<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import {
  PhDownloadSimple,
  PhMusicNotes,
  PhPlay,
  PhSlidersHorizontal,
  PhUploadSimple,
  PhVideoCamera,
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
import type { BackendSourceVideoAsset, BackendVideoAsset, DraftDetail, ProductSku } from '@/types/workflow'

const props = defineProps<{
  productId: string
  pool: BackendVideoAsset[]
  sourceVideos?: BackendSourceVideoAsset[]
  draft?: DraftDetail
  skus?: ProductSku[]
  loading: boolean
}>()
const emit = defineEmits<{ poolChange: [value: VideoPoolResult] }>()
const scope = ref('')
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
const names = computed(() => new Map(props.skus?.map(sku => [sku.id, sku.name])))
const row = computed(() => props.draft?.skuItems.find(item => item.sku_id === scope.value))
const shared = computed(() => props.draft?.videoAssetIds ?? [])
const ids = computed(() => row.value?.overrides.video_asset_ids ?? shared.value)
const inheriting = computed(() => !!row.value && row.value.overrides.video_asset_ids === undefined)
const canSelect = computed(() => ids.value.length < 6 || inheriting.value)
const collectedVideos = computed(() => (props.sourceVideos || []).filter(item => !!item?.url))
const allBgms = computed(() => [...builtinBgms.value, ...historyBgms.value])
const bgmNameMap = computed(() => new Map(allBgms.value.map(item => [item.id, item.name])))
const defaultBgmId = computed(() => builtinBgms.value[0]?.id || historyBgms.value[0]?.id || '')
const scopeHint = computed(() => {
  if (!row.value) return '默认用于全部 SKU，可在上方选择单个 SKU 修改。'
  if (inheriting.value) return '当前跟随共用，选用新视频会替换此 SKU 的共用视频。'
  return '仅修改当前 SKU，清空选择后不发布视频。'
})
const ordered = computed(() => {
  const pool = new Map(props.pool.map(item => [item.id, item]))
  return [...ids.value.map(id => pool.get(id)).filter((item): item is BackendVideoAsset => !!item),
    ...props.pool.filter(item => !ids.value.includes(item.id))]
})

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

function setVideos(next?: string[]) {
  if (!props.draft) return
  if (!scope.value) props.draft.videoAssetIds = next ?? []
  else if (row.value) {
    if (next) row.value.overrides.video_asset_ids = next
    else delete row.value.overrides.video_asset_ids
  }
}

function toggle(id: string) {
  notice.value = ''
  if (ids.value.includes(id)) setVideos(ids.value.filter(key => key !== id))
  else if (inheriting.value) setVideos([id])
  else if (ids.value.length < 6) setVideos([...ids.value, id])
}

function move(index: number, delta: number) {
  const next = [...ids.value]
  next.splice(index + delta, 0, ...next.splice(index, 1))
  setVideos(next)
}

function applyImportedResult(result: VideoPoolResult, defaultNotice: string) {
  emit('poolChange', result)
  if (props.draft && result.video_id && !ids.value.includes(result.video_id) && canSelect.value) {
    toggle(result.video_id)
    notice.value = '视频已选中，保存草稿后生效'
  } else {
    notice.value = defaultNotice
  }
}

async function upload() {
  if (busy.value || !props.productId || !send) return
  controller = new AbortController()
  error.value = notice.value = ''
  canResume.value = false
  progress.value = 0
  try {
    const result = await send(controller.signal, n => { progress.value = n })
    if (disposed) return
    applyImportedResult(result, '视频已在商品素材池中')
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
    const msg = mode === 'replace_bgm'
      ? '源视频已配乐并加入商品素材池'
      : mode === 'mute'
        ? '源视频已静音转码并加入商品素材池'
        : '源视频已转码并加入商品素材池'
    applyImportedResult(result, msg)
  } catch (e) {
    if (!disposed) error.value = (e as Error).message
  } finally {
    if (!disposed) importingUrl.value = ''
  }
}

function openAudioEditor(item: BackendVideoAsset) {
  if (busy.value || canResume.value) return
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
    applyImportedResult(result, mode === 'replace_bgm' ? '已生成配乐版视频并加入商品素材池' : '已生成静音版视频并加入商品素材池')
  } catch (e) {
    if (!disposed) bgmError.value = (e as Error).message || '处理音频失败'
  } finally {
    if (!disposed) reprocessingId.value = ''
  }
}

async function remove(item: BackendVideoAsset) {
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
  <section class="card mb-4 grid gap-3" aria-label="商品视频" @dragover.prevent @drop.prevent="choose($event.dataTransfer?.files[0])">
    <div class="flex flex-wrap items-center gap-3">
      <h2 class="card-title flex items-center gap-2"><PhVideoCamera :size="18" />商品视频</h2>
      <template v-if="draft">
        <select v-model="scope" class="input !w-auto max-w-full sm:max-w-xs" aria-label="设置视频的范围" :disabled="busy || canResume">
          <option value="">共用视频 · {{ shared.length }}</option>
          <option v-for="sku in draft.skuItems" :key="sku.sku_id" :value="sku.sku_id">
            {{ names.get(sku.sku_id) }} {{ sku.sku }} · {{ sku.overrides.video_asset_ids === undefined ? '跟随共用' : sku.overrides.video_asset_ids.length ? '专属 ' + sku.overrides.video_asset_ids.length : '不使用' }}
          </option>
        </select>
        <span class="text-sm tabular-nums">已选 {{ ids.length }} / 6</span>
        <button v-if="row" type="button" class="btn btn-outline btn-sm" :disabled="busy || !row.overrides.video_asset_ids" @click="setVideos()">恢复共用</button>
        <button v-if="row" type="button" class="btn btn-outline btn-sm" :disabled="busy || row.overrides.video_asset_ids?.length === 0" @click="setVideos([])">不使用视频</button>
      </template>
      <div class="ml-auto flex flex-wrap items-center gap-2">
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
    </div>
    <div class="text-xs text-accent-600 dark:text-dark-300">
      <p v-if="draft" class="mb-1">{{ scopeHint }}</p>
      <p v-else class="mb-1">上传或导入后可在 Yandex 草稿中选用。</p>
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
    <p v-if="notice" role="status" class="text-xs">{{ notice }}</p>

    <div v-if="collectedVideos.length" class="grid gap-2 rounded-lg border border-dashed border-accent-200 p-3 dark:border-dark-700" data-testid="source-videos-section">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 class="text-sm font-medium">采集到的源视频 · {{ collectedVideos.length }}</h3>
        <span class="text-xs text-accent-600 dark:text-dark-300">可先播放确认内容，再选择保留原声、静音或替换背景音乐导入视频池</span>
      </div>
      <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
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
              <PhDownloadSimple :size="14" />{{ importingUrl === item.url ? '转码导入中…' : '导入视频池' }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <div v-if="ordered.length" class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
      <article v-for="item in ordered" :key="item.id" class="min-w-0 rounded-lg border p-2" :class="ids.includes(item.id) ? 'border-blue-500' : 'border-accent-200 dark:border-dark-700'">
        <video
          class="aspect-video w-full rounded-md bg-black object-contain" controls playsinline preload="none"
          :aria-label="item.filename" :src="'/file?video=' + item.id" :poster="'/file?video=' + item.id + '&poster=1'"
        />
        <p class="mt-2 truncate text-sm font-medium" :title="item.filename">{{ item.filename }}</p>
        <p class="mb-2 text-xs tabular-nums">{{ item.width }} × {{ item.height }} · {{ Math.ceil(item.duration) }} 秒 · {{ (item.size_bytes / 1e6).toFixed(1) }} MB</p>
        <div class="flex flex-wrap items-center gap-2">
          <template v-if="draft">
            <button
              type="button" class="btn btn-sm" :class="ids.includes(item.id) ? 'btn-primary' : 'btn-outline'"
              :disabled="busy || (!ids.includes(item.id) && !canSelect)" :aria-pressed="ids.includes(item.id)" @click="toggle(item.id)"
            >
              {{ ids.includes(item.id) ? '已选 ' + (ids.indexOf(item.id) + 1) : '选用' }}
            </button>
            <template v-if="ids.length > 1 && ids.includes(item.id)">
              <button type="button" class="btn btn-outline btn-sm" :disabled="busy || ids[0] === item.id" @click="move(ids.indexOf(item.id), -1)">前移</button>
              <button type="button" class="btn btn-outline btn-sm" :disabled="busy || ids.at(-1) === item.id" @click="move(ids.indexOf(item.id), 1)">后移</button>
            </template>
          </template>
          <button
            type="button"
            class="btn btn-outline btn-sm"
            :disabled="busy || canResume || !productId"
            @click="openAudioEditor(item)"
          >
            <PhSlidersHorizontal :size="13" />处理音频
          </button>
          <button v-if="!draft" type="button" class="btn btn-outline btn-sm" :disabled="busy || canResume" @click="remove(item)">移除</button>
        </div>
      </article>
    </div>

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
  </section>
</template>
