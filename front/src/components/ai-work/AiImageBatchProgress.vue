<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { fetchImageBatchState, type ImageBatchSnapshot, type ImageBatchState } from '@/api/imageBatches'

const MAX_EMPTY_ACTIVE_POLLS = 15

const props = defineProps<{ conversationId: string; active?: boolean; collapsible?: boolean; label?: string }>()
const emit = defineEmits<{ change: [batch: ImageBatchSnapshot | null] }>()
const batch = ref<ImageBatchSnapshot | null>(null)
const preparation = ref<ImageBatchState['image_preparation']>(null)
const error = ref('')
const loaded = ref(false)
const hasRecord = ref(false)
const emptyPolls = ref(0)
const expanded = ref(false)
let generation = 0
let timer: ReturnType<typeof setTimeout> | undefined

const waitingForMissing = computed(() => (
  Boolean(props.active) && !batch.value && !preparation.value && emptyPolls.value < MAX_EMPTY_ACTIVE_POLLS
))

const visible = computed(() => {
  if (batch.value || preparation.value) return true
  if (props.collapsible) return Boolean(error.value || !loaded.value || waitingForMissing.value)
  return Boolean(hasRecord.value && error.value)
})

// 使用领域快照读取进度，不从模型文字或 SSE 结束事件推断批次完成。
async function refresh(id: string, requestGeneration: number) {
  try {
    const state = await fetchImageBatchState(id)
    if (generation !== requestGeneration) return
    const value = state.image_batch
    if (value && value.conversation_id !== id) throw new Error('返回的图片记录与当前任务不一致')
    if (state.image_preparation && state.image_preparation.batch_id !== id) throw new Error('返回的套图记录与当前任务不一致')
    batch.value = value
    preparation.value = state.image_preparation ?? null
    if (value || state.image_preparation) {
      hasRecord.value = true
      emptyPolls.value = 0
    } else if (props.active) {
      emptyPolls.value += 1
    }
    loaded.value = true
    error.value = ''
    emit('change', value)
  } catch (cause) {
    if (generation !== requestGeneration) return
    error.value = cause instanceof Error ? cause.message : '读取图片进度失败'
  }
  const shouldRetryError = Boolean(error.value) && Boolean(props.collapsible || hasRecord.value)
  const pending = preparation.value?.status === 'queued'
    || (batch.value ? !batch.value.terminal : waitingForMissing.value)
  if (generation === requestGeneration && (shouldRetryError || pending)) {
    timer = setTimeout(() => { void refresh(id, requestGeneration) }, error.value ? 3000 : 1000)
  }
}

watch(() => [props.conversationId, props.active] as const, ([id], old) => {
  generation += 1
  clearTimeout(timer)
  if (id !== old?.[0]) {
    batch.value = null
    preparation.value = null
    loaded.value = false
    hasRecord.value = false
    emptyPolls.value = 0
    expanded.value = false
    error.value = ''
    emit('change', null)
  } else {
    emptyPolls.value = 0
  }
  if (id && !id.startsWith('conversation_global_chat_')) void refresh(id, generation)
}, { immediate: true })

onBeforeUnmount(() => { generation += 1; clearTimeout(timer) })

const labels = { queued: '排队中', running: '处理中', success: '处理成功', failed: '处理失败' }
const icons = { queued: '○', running: '◌', success: '✓', failed: '✕' }
function safeUrl(url: string): boolean {
  return /^https?:\/\//i.test(url) || /^\/file\?path=/.test(url)
}
function toggleItems(event: Event) {
  expanded.value = (event.target as HTMLDetailsElement).open
}
</script>

<template>
  <section v-if="visible" class="my-3 space-y-2" :class="collapsible ? 'text-xs' : 'text-sm'" aria-label="图片处理进度" data-testid="image-batch-progress">
    <p v-if="label" class="break-all font-medium text-slate-600 dark:text-accent-300">{{ label }}</p>
    <p v-if="batch && !collapsible" class="whitespace-pre-wrap text-slate-700 dark:text-accent-200">{{ batch.prompt }}</p>
    <div v-if="batch" role="status" aria-live="polite">
      <p class="font-semibold">
        {{ batch.terminal ? '处理结束' : `已处理 ${batch.completed} / ${batch.total} 张` }}
        · 成功 {{ batch.success }} 张 · 失败 {{ batch.failed }} 张
      </p>
      <p v-if="!batch.terminal" class="mt-1 text-xs text-slate-500 dark:text-accent-300">
        处理中 {{ batch.running }} 张 · 排队中 {{ batch.queued }} 张
      </p>
    </div>
    <p v-else-if="preparation" role="status" :class="preparation.status === 'failed' ? 'text-rose-600 dark:text-rose-300' : 'text-slate-500 dark:text-accent-300'">
      <template v-if="preparation.status === 'queued'">正在准备图片通道 · 待生成 {{ preparation.planned_count }} 张</template>
      <template v-else>{{ preparation.message }}</template>
    </p>
    <p v-else-if="!error" role="status" class="text-slate-500 dark:text-accent-300">{{ !loaded || active ? '正在读取图片进度…' : '未找到图片批次记录。' }}</p>
    <p v-if="batch?.terminal && preparation" role="status" :class="preparation.status === 'failed' ? 'text-rose-600 dark:text-rose-300' : 'text-slate-500 dark:text-accent-300'">
      {{ preparation.status === 'queued' ? '正在整理结果并应用到草稿…' : preparation.message }}
    </p>
    <p v-if="error" role="alert" class="text-rose-600 dark:text-rose-300">进度暂时无法更新：{{ error }}</p>
    <component :is="collapsible ? 'details' : 'div'" v-if="batch" @toggle="toggleItems">
      <summary v-if="collapsible" class="cursor-pointer text-primary-600 dark:text-primary-300">逐张进度与结果 · {{ batch.total }} 张</summary>
      <ol v-if="!collapsible || expanded" class="max-h-80 space-y-2 overflow-auto">
        <li v-for="item in batch.items" :key="item.index" :data-status="item.status" class="border-b border-slate-100 py-2 dark:border-dark-700">
          <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span aria-hidden="true" :class="{ 'text-emerald-600': item.status === 'success', 'text-rose-600': item.status === 'failed' }">{{ icons[item.status] }}</span>
            <span>第 {{ item.index + 1 }} 张{{ batch.image_set ? ` · ${batch.image_set.pages[item.index]?.title || '套图'}` : '' }}：{{ item.outcome_unknown ? '结果待核对' : labels[item.status] }}</span>
            <a v-if="safeUrl(item.source_url)" :href="item.source_url" target="_blank" rel="noopener noreferrer" class="text-primary-600 underline dark:text-primary-300">查看原图</a>
            <template v-for="(url, index) in item.result_urls" :key="url">
              <a v-if="safeUrl(url)" :href="url" target="_blank" rel="noopener noreferrer" class="text-primary-600 underline dark:text-primary-300">查看结果图{{ item.result_urls.length > 1 ? ` ${index + 1}` : '' }}</a>
            </template>
          </div>
          <p v-if="item.error" class="mt-1 pl-5 text-xs text-rose-600 dark:text-rose-300">{{ item.error }}</p>
        </li>
      </ol>
    </component>
  </section>
</template>
