<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { PhMusicNotes, PhPause, PhPlay, PhUploadSimple, PhX } from '@phosphor-icons/vue'
import {
  loadVideoBgmLibrary,
  removeBuiltinVideoBgm,
  uploadBuiltinVideoBgm,
  type VideoBgmItem,
} from '@/api/productVideos'

const items = ref<VideoBgmItem[]>([])
const loading = ref(true)
const uploading = ref(false)
const uploadProgress = ref('')
const removingId = ref('')
const error = ref('')
const notice = ref('')
const fileInput = ref<HTMLInputElement>()
const playingId = ref('')
let player: HTMLAudioElement | null = null
let disposed = false

function stopPreview() {
  if (player) {
    player.pause()
    player.src = ''
    player = null
  }
  playingId.value = ''
}

onBeforeUnmount(() => {
  disposed = true
  stopPreview()
})

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await loadVideoBgmLibrary()
    items.value = data.builtin || []
  } catch (e) {
    error.value = (e as Error).message || '加载系统背景音乐失败'
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void load()
})

function togglePreview(item: VideoBgmItem) {
  if (playingId.value === item.id) {
    stopPreview()
    return
  }
  stopPreview()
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

async function handleUpload(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length || uploading.value) return
  uploading.value = true
  uploadProgress.value = ''
  error.value = notice.value = ''
  const addedNames: string[] = []
  const failed: string[] = []
  try {
    for (let index = 0; index < files.length; index++) {
      const file = files[index]!
      if (disposed) return
      uploadProgress.value = files.length > 1 ? `上传中 ${index + 1} / ${files.length}…` : '上传中…'
      try {
        const result = await uploadBuiltinVideoBgm(file)
        if (disposed) return
        items.value = result.builtin || []
        addedNames.push(result.item?.name || file.name)
      } catch (e) {
        if (disposed) return
        failed.push(`${file.name}：${(e as Error).message || '上传失败'}`)
      }
    }
    if (addedNames.length === 1) {
      notice.value = `已添加系统音源「${addedNames[0]}」，全部账号在视频编辑的「内置」分组立即可用`
    } else if (addedNames.length > 1) {
      notice.value = `已批量添加 ${addedNames.length} 首系统音源，全部账号在视频编辑的「内置」分组立即可用`
    }
    if (failed.length) {
      error.value = failed.length === 1 && !addedNames.length
        ? failed[0]!.replace(/^[^：]+：/, '')
        : `以下 ${failed.length} 首上传失败：${failed.join('；')}`
    }
  } finally {
    if (!disposed) {
      uploading.value = false
      uploadProgress.value = ''
    }
  }
}

async function handleRemove(item: VideoBgmItem) {
  if (!item.removable || removingId.value) return
  removingId.value = item.id
  error.value = notice.value = ''
  if (playingId.value === item.id) stopPreview()
  try {
    const result = await removeBuiltinVideoBgm(item.id)
    items.value = result.builtin || []
    notice.value = `已删除系统音源「${item.name}」`
  } catch (e) {
    error.value = (e as Error).message || '删除系统音源失败'
  } finally {
    removingId.value = ''
  }
}

function formatDuration(seconds: number) {
  const total = Math.max(0, Math.round(seconds || 0))
  const m = Math.floor(total / 60)
  const s = total % 60
  return m > 0 ? `${m}:${String(s).padStart(2, '0')}` : `${s} 秒`
}
</script>

<template>
  <section
    class="admin-settings-card space-y-4 bg-accent-50 dark:bg-dark-950/70"
    aria-labelledby="admin-video-bgm-title"
    data-testid="admin-video-bgm-panel"
  >
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h3 id="admin-video-bgm-title" class="flex items-center gap-2 font-semibold">
          <PhMusicNotes :size="18" />系统内置视频背景音乐
        </h3>
        <p class="muted mt-1 text-sm">
          上传后自动进入所有账号视频编辑时的「内置」分组；仅管理员可在此删除自己上传的系统音源。
        </p>
      </div>
      <div class="flex items-center gap-2">
        <input
          ref="fileInput"
          class="hidden"
          type="file"
          multiple
          accept=".mp3,.m4a,.wav,.aac,.ogg,.flac,audio/*"
          @change="handleUpload"
        >
        <button
          type="button"
          class="btn btn-outline btn-sm"
          :disabled="uploading"
          @click="fileInput?.click()"
        >
          <PhUploadSimple :size="15" />{{ uploading ? (uploadProgress || '上传中…') : '上传系统音源' }}
        </button>
      </div>
    </div>

    <p v-if="loading" role="status" class="text-xs text-accent-500">正在加载系统音源…</p>
    <p v-if="error" role="alert" class="text-sm text-red-600 dark:text-red-400">{{ error }}</p>
    <p v-if="notice" role="status" class="text-xs text-green-700 dark:text-green-400">{{ notice }}</p>

    <div v-if="items.length" class="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
      <div
        v-for="item in items"
        :key="item.id"
        class="flex items-center gap-2 rounded-lg border border-accent-200 bg-white px-3 py-2 text-sm dark:border-dark-700 dark:bg-dark-900"
      >
        <button
          type="button"
          class="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-accent-300 text-accent-700 hover:bg-accent-100 dark:border-dark-600 dark:text-dark-200 dark:hover:bg-dark-700"
          :aria-label="(playingId === item.id ? '停止试听 ' : '试听 ') + item.name"
          @click="togglePreview(item)"
        >
          <PhPause v-if="playingId === item.id" :size="13" weight="fill" />
          <PhPlay v-else :size="13" weight="fill" />
        </button>
        <div class="min-w-0 flex-1">
          <p class="truncate font-medium" :title="item.name">{{ item.name }}</p>
          <p class="text-xs text-accent-500">
            {{ formatDuration(item.duration) }} · {{ item.removable ? '管理员上传' : '系统默认' }}
          </p>
        </div>
        <button
          v-if="item.removable"
          type="button"
          class="flex h-6 w-6 shrink-0 items-center justify-center rounded text-accent-400 hover:bg-rose-50 hover:text-rose-600 dark:text-dark-400 dark:hover:bg-rose-950/40 dark:hover:text-rose-300"
          :aria-label="'删除系统音源 ' + item.name"
          :disabled="removingId === item.id"
          @click="handleRemove(item)"
        >
          <PhX :size="14" />
        </button>
      </div>
    </div>
    <p v-else-if="!loading" class="text-xs text-accent-500">暂无系统内置背景音乐。</p>
  </section>
</template>
