<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { PhMusicNotes, PhPause, PhPlay, PhUploadSimple, PhX } from '@phosphor-icons/vue'
import type { VideoBgmItem } from '@/api/productVideos'

const props = withDefaults(
  defineProps<{
    builtin: VideoBgmItem[]
    history: VideoBgmItem[]
    selectedId?: string
    loading?: boolean
    uploading?: boolean
    uploadLabel?: string
    removingId?: string
    error?: string
    disabled?: boolean
  }>(),
  { selectedId: '', loading: false, uploading: false, uploadLabel: '', removingId: '', error: '', disabled: false }
)

const emit = defineEmits<{
  select: [id: string]
  upload: [files: File[]]
  remove: [item: VideoBgmItem]
  previewStart: [id: string]
}>()

const fileInput = ref<HTMLInputElement>()
const playingId = ref('')
let player: HTMLAudioElement | null = null

function stopPreview() {
  if (player) {
    player.pause()
    player.src = ''
    player = null
  }
  playingId.value = ''
}

onBeforeUnmount(() => {
  stopPreview()
})

function togglePreview(item: VideoBgmItem) {
  if (playingId.value === item.id) {
    stopPreview()
    return
  }
  stopPreview()
  emit('previewStart', item.id)
  const audio = new Audio('/file?bgm=' + encodeURIComponent(item.id))
  audio.onended = () => {
    if (playingId.value === item.id) playingId.value = ''
  }
  audio.onerror = () => {
    if (playingId.value === item.id) playingId.value = ''
  }
  player = audio
  playingId.value = item.id
  void audio.play().catch(() => {
    if (playingId.value === item.id) playingId.value = ''
  })
}

defineExpose({ stopPreview })

function handleFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length || props.disabled || props.uploading) return
  emit('upload', files)
}

function handleRemove(item: VideoBgmItem) {
  if (playingId.value === item.id) stopPreview()
  emit('remove', item)
}

function formatDuration(seconds: number) {
  const total = Math.max(0, Math.round(seconds || 0))
  const m = Math.floor(total / 60)
  const s = total % 60
  return m > 0 ? `${m}:${String(s).padStart(2, '0')}` : `${s} 秒`
}
</script>

<template>
  <div class="grid gap-3" data-testid="video-bgm-picker">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-1.5 text-xs text-accent-600 dark:text-dark-300">
        <PhMusicNotes :size="15" />
        <span>上传本地音频会自动记录到「历史」分组，方便下次直接选用</span>
      </div>
      <input
        ref="fileInput"
        class="hidden"
        type="file"
        multiple
        accept=".mp3,.m4a,.wav,.aac,.ogg,.flac,audio/*"
        @change="handleFileChange"
      >
      <button
        type="button"
        class="btn btn-outline btn-sm"
        :disabled="disabled || uploading"
        @click="fileInput?.click()"
      >
        <PhUploadSimple :size="14" />{{ uploading ? (uploadLabel || '上传音频中…') : '上传音频' }}
      </button>
    </div>

    <p v-if="error" role="alert" class="text-xs text-red-600 dark:text-red-400">{{ error }}</p>
    <p v-if="loading && !builtin.length && !history.length" role="status" class="text-xs text-accent-500">正在加载音源列表…</p>

    <div class="grid gap-3 sm:grid-cols-2">
      <div class="grid content-start gap-1.5 rounded-lg border border-accent-200 p-2.5 dark:border-dark-700" data-testid="bgm-group-builtin">
        <div class="flex items-center justify-between text-xs font-semibold text-accent-700 dark:text-dark-200">
          <span>内置</span>
          <span class="font-normal tabular-nums text-accent-500">{{ builtin.length }}</span>
        </div>
        <div v-if="builtin.length" class="grid max-h-56 gap-1 overflow-y-auto pr-0.5">
          <div
            v-for="item in builtin"
            :key="item.id"
            class="flex items-center gap-2 rounded-md border px-2 py-1.5 text-sm transition"
            :class="selectedId === item.id
              ? 'border-blue-500 bg-blue-50/70 dark:border-blue-400 dark:bg-blue-950/30'
              : 'border-transparent hover:border-accent-200 hover:bg-accent-50 dark:hover:border-dark-700 dark:hover:bg-dark-800/60'"
          >
            <button
              type="button"
              class="flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-accent-300 text-accent-700 hover:bg-accent-100 dark:border-dark-600 dark:text-dark-200 dark:hover:bg-dark-700"
              :aria-label="(playingId === item.id ? '停止试听 ' : '试听 ') + item.name"
              @click.stop="togglePreview(item)"
            >
              <PhPause v-if="playingId === item.id" :size="12" weight="fill" />
              <PhPlay v-else :size="12" weight="fill" />
            </button>
            <button
              type="button"
              class="flex min-w-0 flex-1 items-center justify-between gap-2 text-left"
              :disabled="disabled"
              :aria-pressed="selectedId === item.id"
              @click="emit('select', item.id)"
            >
              <span class="truncate font-medium" :title="item.name">{{ item.name }}</span>
              <span class="shrink-0 text-xs tabular-nums text-accent-500">{{ formatDuration(item.duration) }}</span>
            </button>
          </div>
        </div>
        <p v-else class="py-3 text-center text-xs text-accent-500">暂无内置音源</p>
      </div>

      <div class="grid content-start gap-1.5 rounded-lg border border-accent-200 p-2.5 dark:border-dark-700" data-testid="bgm-group-history">
        <div class="flex items-center justify-between text-xs font-semibold text-accent-700 dark:text-dark-200">
          <span>历史</span>
          <span class="font-normal tabular-nums text-accent-500">{{ history.length }}</span>
        </div>
        <div v-if="history.length" class="grid max-h-56 gap-1 overflow-y-auto pr-0.5">
          <div
            v-for="item in history"
            :key="item.id"
            class="flex items-center gap-2 rounded-md border px-2 py-1.5 text-sm transition"
            :class="selectedId === item.id
              ? 'border-blue-500 bg-blue-50/70 dark:border-blue-400 dark:bg-blue-950/30'
              : 'border-transparent hover:border-accent-200 hover:bg-accent-50 dark:hover:border-dark-700 dark:hover:bg-dark-800/60'"
          >
            <button
              type="button"
              class="flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-accent-300 text-accent-700 hover:bg-accent-100 dark:border-dark-600 dark:text-dark-200 dark:hover:bg-dark-700"
              :aria-label="(playingId === item.id ? '停止试听 ' : '试听 ') + item.name"
              @click.stop="togglePreview(item)"
            >
              <PhPause v-if="playingId === item.id" :size="12" weight="fill" />
              <PhPlay v-else :size="12" weight="fill" />
            </button>
            <button
              type="button"
              class="flex min-w-0 flex-1 items-center justify-between gap-2 text-left"
              :disabled="disabled"
              :aria-pressed="selectedId === item.id"
              @click="emit('select', item.id)"
            >
              <span class="truncate font-medium" :title="item.name">{{ item.name }}</span>
              <span class="shrink-0 text-xs tabular-nums text-accent-500">{{ formatDuration(item.duration) }}</span>
            </button>
            <button
              type="button"
              class="flex h-6 w-6 shrink-0 items-center justify-center rounded text-accent-400 hover:bg-rose-50 hover:text-rose-600 dark:text-dark-400 dark:hover:bg-rose-950/40 dark:hover:text-rose-300"
              :aria-label="'删除历史音源 ' + item.name"
              :disabled="disabled || removingId === item.id"
              @click.stop="handleRemove(item)"
            >
              <PhX :size="14" />
            </button>
          </div>
        </div>
        <p v-else class="py-3 text-center text-xs text-accent-500">上传过的音频会自动记录在这里</p>
      </div>
    </div>
  </div>
</template>
