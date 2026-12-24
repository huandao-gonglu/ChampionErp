<script setup lang="ts">
import { computed } from 'vue'
import { PhPlay, PhSlidersHorizontal, PhSpinnerGap, PhVideoCamera, PhWarningCircle, PhX } from '@phosphor-icons/vue'
import type { BackendVideoAsset } from '@/types/workflow'
import { videoDuration } from '@/utils/draftVideos'

const props = defineProps<{
  asset: BackendVideoAsset
  selected?: boolean
  disabled: boolean
  processing?: boolean
  progress?: number
  progressLabel?: string
  error?: string
}>()
defineEmits<{ preview: []; editAudio: []; clearError: [] }>()

const percent = computed(() => Math.max(0, Math.min(100, Math.round(props.progress ?? 0))))
</script>

<template>
  <article
    :data-video-id="asset.id"
    class="group flex min-w-0 flex-col overflow-hidden rounded-2xl border bg-white transition dark:bg-dark-900"
    :class="selected
      ? 'border-primary-500 ring-2 ring-primary-200 dark:ring-primary-500/35'
      : error && !processing
        ? 'border-danger-300 dark:border-danger-500/50'
        : 'border-accent-200 hover:border-accent-300 dark:border-dark-700 dark:hover:border-dark-600'"
  >
    <div class="relative aspect-square overflow-hidden bg-accent-50 dark:bg-dark-800">
      <button
        type="button"
        class="relative block h-full w-full"
        :aria-label="`预览视频 ${asset.filename}`"
        @click="$emit('preview')"
      >
        <img
          :src="'/file?video=' + asset.id + '&poster=1'" alt="" loading="lazy" decoding="async"
          class="h-full w-full object-contain transition-transform group-hover:scale-[1.03]" :draggable="false"
        />
        <span class="absolute left-2 top-2 inline-flex items-center gap-1 rounded-sm bg-black/65 px-1.5 py-0.5 text-caption text-white">
          <PhVideoCamera :size="13" />视频
        </span>
        <span
          v-if="!processing"
          class="absolute inset-0 m-auto grid size-9 place-items-center rounded-full border border-white/60 bg-black/50 text-white"
        >
          <PhPlay :size="16" weight="fill" />
        </span>
        <span class="absolute bottom-2 right-2 rounded-sm bg-black/65 px-1.5 py-0.5 text-caption tabular-nums text-white">{{ videoDuration(asset.duration) }}</span>
      </button>

      <div
        v-if="processing"
        data-testid="video-progress-overlay"
        role="status"
        aria-live="polite"
        class="absolute inset-0 z-10 flex flex-col items-center justify-center gap-2 bg-black/70 px-4 text-center text-white backdrop-blur-[2px]"
      >
        <PhSpinnerGap :size="22" class="animate-spin text-primary-400" aria-hidden="true" />
        <span class="text-xs font-medium leading-snug">{{ progressLabel || '正在处理音频…' }}</span>
        <div v-if="percent" class="h-1.5 w-full max-w-[140px] overflow-hidden rounded-full bg-white/20">
          <div
            class="h-full rounded-full bg-primary-400 transition-[width] duration-300 ease-out"
            :class="percent >= 88 ? 'animate-pulse' : ''"
            :style="{ width: `${percent}%` }"
          />
        </div>
        <span v-if="percent" class="text-caption tabular-nums text-white/80">{{ percent }}%</span>
      </div>
    </div>

    <div class="flex flex-1 flex-col justify-between gap-1.5 p-2.5 text-xs">
      <div class="flex items-center justify-between gap-1">
        <span class="truncate font-semibold" :title="asset.filename">{{ asset.filename }}</span>
        <button type="button" class="btn btn-ghost shrink-0 !p-1" :title="asset.project_id ? '继续编辑' : '编辑视频（打码 / 裁剪 / 字幕 / 音频）'" :aria-label="(asset.project_id ? '继续编辑 ' : '编辑视频 ') + asset.filename" :disabled="disabled || processing" @click="$emit('editAudio')">
          <PhSlidersHorizontal :size="15" />
        </button>
      </div>
      <div
        v-if="error && !processing"
        data-testid="video-card-error"
        role="alert"
        class="flex items-start gap-1.5 rounded-lg border border-danger-200 bg-danger-50/90 px-2 py-1.5 text-caption leading-snug text-danger-700 dark:border-danger-500/30 dark:bg-danger-500/15 dark:text-danger-200"
      >
        <PhWarningCircle :size="14" weight="fill" class="mt-0.5 shrink-0 text-danger-600 dark:text-danger-300" aria-hidden="true" />
        <span class="min-w-0 flex-1 break-words">{{ error }}</span>
        <button
          type="button"
          aria-label="关闭视频错误提示"
          class="shrink-0 rounded p-0.5 opacity-70 transition hover:opacity-100"
          @click="$emit('clearError')"
        >
          <PhX :size="12" aria-hidden="true" />
        </button>
      </div>
      <slot />
    </div>
  </article>
</template>
