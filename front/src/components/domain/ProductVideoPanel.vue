<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { PhUploadSimple, PhVideoCamera } from '@phosphor-icons/vue'
import { removeVideo, videoUpload, type VideoPoolResult } from '@/api/productVideos'
import type { BackendVideoAsset, DraftDetail, ProductSku } from '@/types/workflow'

const props = defineProps<{
  productId: string
  pool: BackendVideoAsset[]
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
let controller: AbortController | undefined
let send: ReturnType<typeof videoUpload> | undefined
let disposed = false
onBeforeUnmount(() => {
  disposed = true
  controller?.abort()
})
const busy = computed(() => props.loading || progress.value !== null || removing.value)
const names = computed(() => new Map(props.skus?.map(sku => [sku.id, sku.name])))
const row = computed(() => props.draft?.skuItems.find(item => item.sku_id === scope.value))
const shared = computed(() => props.draft?.videoAssetIds ?? [])
const ids = computed(() => row.value?.overrides.video_asset_ids ?? shared.value)
const inheriting = computed(() => !!row.value && row.value.overrides.video_asset_ids === undefined)
const canSelect = computed(() => ids.value.length < 6 || inheriting.value)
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

async function upload() {
  if (busy.value || !props.productId || !send) return
  controller = new AbortController()
  error.value = notice.value = ''
  canResume.value = false
  progress.value = 0
  try {
    const result = await send(controller.signal, n => { progress.value = n })
    if (disposed) return
    emit('poolChange', result)
    if (props.draft && result.video_id && !ids.value.includes(result.video_id) && canSelect.value) {
      toggle(result.video_id)
      notice.value = '视频已选中，保存草稿后生效'
    } else notice.value = '视频已在商品素材池中'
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
  try {
    send = videoUpload(file, props.productId)
    void upload()
  } catch (e) {
    error.value = (e as Error).message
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
      <input ref="picker" class="hidden" type="file" accept=".mp4,video/mp4" @change="choose(($event.target as HTMLInputElement).files?.[0])">
      <button class="btn btn-outline btn-sm ml-auto" type="button" :disabled="busy || canResume || !productId" @click="picker?.click()">
        <PhUploadSimple :size="16" />上传视频
      </button>
    </div>
    <div class="text-xs text-accent-600 dark:text-dark-300">
      <p v-if="draft" class="mb-1">{{ scopeHint }}</p>
      <p v-else class="mb-1">上传后可在 Yandex 草稿中选用。</p>
      可拖入 MP4（H.264、非 HDR），最大 100 MB，长边 1080–1920 像素，20–30 帧/秒，最长 20 分钟。
    </div>
    <div v-if="progress !== null" class="flex items-center gap-2 text-sm">
      <progress class="w-40" :value="progress" max="100" />{{ progress === 99 ? '正在校验视频' : progress + '%' }}
      <button type="button" class="btn btn-outline btn-sm" @click="controller?.abort()">暂停</button>
    </div>
    <div v-if="error" role="alert" class="flex items-center gap-2 text-sm text-red-600 dark:text-red-400">
      {{ error }}
      <button v-if="canResume" class="btn btn-outline btn-sm" type="button" @click="upload()">继续上传</button>
      <button v-if="canResume" class="btn btn-outline btn-sm" type="button" @click="cancel">取消</button>
    </div>
    <p v-if="notice" role="status" class="text-xs">{{ notice }}</p>
    <div v-if="ordered.length" class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
      <article v-for="item in ordered" :key="item.id" class="min-w-0 rounded-lg border p-2" :class="ids.includes(item.id) ? 'border-blue-500' : 'border-accent-200 dark:border-dark-700'">
        <video
          class="aspect-video w-full rounded-md bg-black object-contain" controls playsinline preload="none"
          :aria-label="item.filename" :src="'/file?video=' + item.id" :poster="'/file?video=' + item.id + '&poster=1'"
        />
        <p class="mt-2 truncate text-sm font-medium" :title="item.filename">{{ item.filename }}</p>
        <p class="mb-2 text-xs tabular-nums">{{ item.width }} × {{ item.height }} · {{ Math.ceil(item.duration) }} 秒 · {{ (item.size_bytes / 1e6).toFixed(1) }} MB</p>
        <div v-if="draft" class="flex flex-wrap items-center gap-2">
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
        </div>
        <button v-else type="button" class="btn btn-outline btn-sm" :disabled="busy || canResume" @click="remove(item)">移除</button>
      </article>
    </div>
  </section>
</template>
