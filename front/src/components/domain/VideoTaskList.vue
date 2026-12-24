<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { PhCaretDown, PhCaretRight, PhFilmStrip, PhSpinnerGap } from '@phosphor-icons/vue'
import { finalStates, taskLabels, videoControl, videoTasks, type VideoTask } from '@/api/videoTasks'
import type { VideoPoolResult } from '@/api/productVideos'

const props = defineProps<{ productId: string }>()
const emit = defineEmits<{ edit: [id: string]; poolChange: [result: VideoPoolResult] }>()
const items = ref<VideoTask[]>([])
const connected = ref(false)
const expanded = ref<boolean>()
const busy = ref('')
const error = ref('')
const offset = ref(0)
const more = ref(false)
const pageSize = 5
const pending = computed(() => items.value.filter(row => !finalStates.has(row.status)))
const attention = computed(() => items.value.filter(row => ['review', 'failed', 'unknown', 'awaiting_selection'].includes(row.status)))
const isOpen = computed(() => expanded.value ?? Boolean(pending.value.length || attention.value.length))
const modes: Record<string, string> = {
  auto: '自动选材', clean: '去字幕', translate: '字幕翻译', music_only: '处理音轨', original: '保留原片',
  slideshow: '图集合成', scan: '字幕识别', edit: '编辑原片', import: '导入源片', upload: '上传视频',
}
let timer: ReturnType<typeof setTimeout> | undefined
let poolRevision: string | undefined
let generation = 0
let disposed = false

async function refresh() {
  clearTimeout(timer)
  const version = ++generation
  const product = props.productId
  if (!product || disposed) return
  try {
    const data = await videoTasks(product, offset.value, pageSize, poolRevision)
    if (version !== generation) return
    poolRevision = data.pool_revision
    items.value = data.items
    more.value = data.more
    connected.value = data.connected
    error.value = ''
    if (data.pool_update) emit('poolChange', data.pool_update)
  } catch (e) {
    if (version === generation) error.value = (e as Error).message || '视频任务暂不可用'
  } finally {
    if (version === generation && !disposed) {
      timer = setTimeout(refresh, pending.value.length ? 2500 : 15000)
    }
  }
}

async function control(row: VideoTask, action: 'pause' | 'resume' | 'cancel') {
  if (busy.value) return
  busy.value = row.task_id
  const product = props.productId
  try {
    await videoControl(product, row.task_id, action)
    if (product === props.productId) await refresh()
  } catch (e) {
    if (product === props.productId) error.value = (e as Error).message || '无法更新视频任务'
  } finally { busy.value = '' }
}

function page(next: number) {
  if (next !== offset.value) expanded.value = true
  offset.value = next
  void refresh()
}

function registered(event: Event) {
  if ((event as CustomEvent).detail === props.productId) page(0)
}

watch(() => props.productId, () => {
  poolRevision = undefined
  items.value = []
  error.value = ''
  expanded.value = undefined
  page(0)
})
onMounted(() => {
  window.addEventListener('video-registered', registered)
  void refresh()
})
onBeforeUnmount(() => {
  disposed = true
  generation++
  clearTimeout(timer)
  window.removeEventListener('video-registered', registered)
})
</script>

<template>
  <section v-if="items.length || error || offset" aria-label="视频任务" class="card-compact grid gap-2 text-xs">
    <div class="flex flex-wrap items-center gap-2">
      <button class="inline-flex items-center gap-1 font-semibold" type="button" :aria-expanded="isOpen" @click="expanded = !isOpen">
        <PhCaretDown v-if="isOpen" /><PhCaretRight v-else /><PhFilmStrip :size="16" />视频任务
      </button>
      <span v-if="pending.length" class="muted">进行中 {{ pending.length }}</span>
      <span v-if="attention.length" class="text-warning-700 dark:text-warning-300">{{ attention.length }} 项需核对</span>
      <button class="btn btn-outline btn-xs ml-auto" type="button" @click="refresh()">刷新</button>
    </div>
    <p v-if="!connected && pending.length" class="muted">请在桌面客户端登录同一账号，已开始的任务需要原设备继续。</p>
    <p v-if="error" role="alert" class="text-danger-600">{{ error }}</p>
    <template v-if="isOpen">
      <article v-for="row in items" :key="row.task_id" class="grid gap-1 border-t border-accent-200 py-2 dark:border-dark-700">
        <div class="flex flex-wrap items-center gap-2">
          <strong>{{ modes[row.preset || ''] || '视频制作' }}</strong>
          <span v-if="row.image_count">{{ row.image_count }} 张图片</span>
          <span v-else-if="row.source_name" class="min-w-0 truncate" :title="row.source_name">{{ row.source_name }}</span>
          <span v-if="row.bgm_name" class="muted">{{ row.bgm_name }}</span>
          <span v-if="row.draft_id" class="muted">草稿 {{ row.draft_id }}</span>
          <span class="ml-auto inline-flex items-center gap-1 font-medium" role="status">
            <PhSpinnerGap v-if="busy === row.task_id" class="animate-spin" />
            {{ row.pause_after_step ? '本步骤完成后暂停' : taskLabels[row.status] }}
          </span>
        </div>
        <progress
          v-if="['rendering', 'preparing', 'recognizing'].includes(row.status)"
          aria-label="当前步骤进度" class="h-1 w-full" max="100" :value="row.progress || undefined"
        />
        <p v-if="row.selection_reason" class="muted">{{ row.selection_reason }}</p>
        <div v-if="row.adoption || row.processed_count || row.reused" class="muted flex flex-wrap gap-2">
          <span v-if="row.reused">复用已有结果</span>
          <span v-if="row.processed_count">已处理 {{ row.processed_count }} 段字幕</span>
          <span v-if="row.adoption === 'adopted'">已采用到 {{ row.adopted_sku_ids?.length }} 个 SKU</span>
          <span v-else-if="row.video_id">已保存到商品视频池</span>
        </div>
        <p v-if="row.reason" class="break-words">{{ row.reason }}</p>
        <details v-if="row.review_points?.length">
          <summary class="cursor-pointer">{{ row.review_points.length }} 处待检查</summary>
          <ul>
            <li v-for="(point, index) in row.review_points" :key="index">
              {{ point.position ? '第 ' + point.position + ' 张' : (point.time ?? 0).toFixed(2) + ' 秒' }} · {{ point.reason }}
            </li>
          </ul>
        </details>
        <div v-if="row.project_id || !finalStates.has(row.status)" class="flex flex-wrap gap-2">
          <button v-if="row.project_id" type="button" class="btn btn-outline btn-xs" @click="emit('edit', row.project_id)">继续编辑</button>
          <template v-if="!finalStates.has(row.status) && row.status !== 'finalizing'">
            <button v-if="row.status === 'paused' || row.pause_after_step" type="button" class="btn btn-outline btn-xs" :disabled="!!busy" @click="control(row, 'resume')">
              {{ row.pause_after_step ? '撤销暂停' : '继续' }}
            </button>
            <button v-else-if="row.status !== 'awaiting_selection'" type="button" class="btn btn-outline btn-xs" :disabled="!!busy" @click="control(row, 'pause')">暂停</button>
            <button type="button" class="btn btn-outline btn-xs" :disabled="!!busy" @click="control(row, 'cancel')">取消制作</button>
          </template>
        </div>
      </article>
      <div v-if="offset || more" class="flex items-center justify-end gap-2">
        <button type="button" class="btn btn-outline btn-xs" :disabled="!offset" @click="page(offset - pageSize)">上一页</button>
        <span>第 {{ 1 + offset / pageSize }} 页</span>
        <button type="button" class="btn btn-outline btn-xs" :disabled="!more" @click="page(offset + pageSize)">下一页</button>
      </div>
    </template>
  </section>
</template>
