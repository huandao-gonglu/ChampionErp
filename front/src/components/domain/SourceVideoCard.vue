<script setup lang="ts">
import { computed } from 'vue'
import { PhDownloadSimple, PhPlay, PhSlidersHorizontal, PhSpinnerGap, PhVideoCamera, PhWarningCircle, PhX } from '@phosphor-icons/vue'
import type { BackendSourceVideoAsset } from '@/types/workflow'
import { sourceVideoPositionLabel } from '@/utils/draftVideos'

const props = defineProps<{
  item: BackendSourceVideoAsset
  index: number
  importing?: boolean
  progress?: number
  progressLabel?: string
  error?: string
  disabled: boolean
}>()

defineEmits<{
  preview: []
  import: []
  importOptions: []
  clearError: []
}>()

const label = computed(() => props.item.title?.trim() || `采集视频 ${props.index + 1}`)
const positionLabel = computed(() => sourceVideoPositionLabel(props.item.position))
const percent = computed(() => Math.max(0, Math.min(100, Math.round(props.progress ?? 0))))
</script>

<template>
  <article
    :data-source-video-url="item.url"
    class="group flex min-w-0 flex-col overflow-hidden rounded-2xl border border-dashed bg-white transition dark:bg-dark-900"
    :class="error && !importing
      ? 'border-danger-300 dark:border-danger-500/50'
      : 'border-accent-300 hover:border-primary-400 dark:border-dark-600 dark:hover:border-primary-500/70'"
  >
    <div class="relative aspect-square overflow-hidden bg-accent-50 dark:bg-dark-800">
      <button
        type="button"
        class="relative block h-full w-full"
        :disabled="importing"
        :aria-label="`预览采集视频 ${label}`"
        @click="$emit('preview')"
      >
        <img
          v-if="item.cover_url"
          :src="item.cover_url"
          alt=""
          loading="lazy"
          decoding="async"
          referrerpolicy="no-referrer"
          class="h-full w-full object-contain transition-transform group-hover:scale-[1.03]"
          :draggable="false"
        />
        <video
          v-else-if="item.url"
          :src="item.url"
          preload="metadata"
          muted
          playsinline
          referrerpolicy="no-referrer"
          class="pointer-events-none h-full w-full object-contain"
        />
        <span class="absolute left-2 top-2 inline-flex items-center gap-1 rounded-sm bg-black/65 px-1.5 py-0.5 text-caption text-white">
          <PhVideoCamera :size="13" />{{ importing ? '导入中' : '采集视频 · 待导入' }}
        </span>
        <span
          v-if="!importing"
          class="absolute inset-0 m-auto grid size-9 place-items-center rounded-full border border-white/60 bg-black/50 text-white transition group-hover:bg-black/65"
        >
          <PhPlay :size="16" weight="fill" />
        </span>
        <span class="absolute bottom-2 right-2 rounded-sm bg-black/65 px-1.5 py-0.5 text-caption text-white">
          {{ positionLabel }}
        </span>
      </button>

      <div
        v-if="importing"
        data-testid="video-progress-overlay"
        role="status"
        aria-live="polite"
        class="absolute inset-0 z-10 flex flex-col items-center justify-center gap-2 bg-black/70 px-4 text-center text-white backdrop-blur-[2px]"
      >
        <PhSpinnerGap :size="22" class="animate-spin text-primary-400" aria-hidden="true" />
        <span class="text-xs font-medium leading-snug">{{ progressLabel || '正在下载并转码…' }}</span>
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
        <span class="truncate font-semibold" :title="item.title || item.url">{{ label }}</span>
        <button
          type="button"
          class="btn btn-ghost shrink-0 !p-1"
          title="音频设置并导入"
          :aria-label="`音频设置并导入 ${label}`"
          :disabled="disabled || importing"
          @click="$emit('importOptions')"
        >
          <PhSlidersHorizontal :size="15" />
        </button>
      </div>
      <div
        v-if="error && !importing"
        data-testid="video-card-error"
        role="alert"
        class="flex items-start gap-1.5 rounded-lg border border-danger-200 bg-danger-50/90 px-2 py-1.5 text-caption leading-snug text-danger-700 dark:border-danger-500/30 dark:bg-danger-500/15 dark:text-danger-200"
      >
        <PhWarningCircle :size="14" weight="fill" class="mt-0.5 shrink-0 text-danger-600 dark:text-danger-300" aria-hidden="true" />
        <span class="min-w-0 flex-1 break-words">{{ error }}</span>
        <button
          type="button"
          aria-label="关闭导入错误提示"
          class="shrink-0 rounded p-0.5 opacity-70 transition hover:opacity-100"
          @click="$emit('clearError')"
        >
          <PhX :size="12" aria-hidden="true" />
        </button>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-1">
        <span
          class="text-caption"
          :class="error && !importing ? 'font-medium text-danger-600 dark:text-danger-300' : 'muted'"
        >
          {{ importing ? '后台转码中' : error ? '导入失败' : '未下载转码' }}
        </span>
        <button
          type="button"
          class="btn btn-outline btn-xs"
          :disabled="disabled || importing"
          @click="$emit('import')"
        >
          <PhDownloadSimple :size="12" aria-hidden="true" />{{ importing ? '转码导入中…' : error ? '重试导入' : '导入素材池' }}
        </button>
      </div>
    </div>
  </article>
</template>
