<script setup lang="ts">
import { PhPlay, PhSlidersHorizontal, PhVideoCamera } from '@phosphor-icons/vue'
import type { BackendVideoAsset } from '@/types/workflow'
import { videoDuration } from '@/utils/draftVideos'

defineProps<{ asset: BackendVideoAsset; selected?: boolean; disabled: boolean }>()
defineEmits<{ preview: []; editAudio: [] }>()
</script>

<template>
  <article
    :data-video-id="asset.id"
    class="group flex min-w-0 flex-col overflow-hidden rounded-2xl border bg-white transition dark:bg-dark-900"
    :class="selected ? 'border-primary-500 ring-2 ring-primary-200 dark:ring-primary-500/35' : 'border-accent-200 hover:border-accent-300 dark:border-dark-700 dark:hover:border-dark-600'"
  >
    <button
      type="button" class="relative aspect-square overflow-hidden bg-accent-50 dark:bg-dark-800"
      :aria-label="`预览视频 ${asset.filename}`" @click="$emit('preview')"
    >
      <img
        :src="'/file?video=' + asset.id + '&poster=1'" alt="" loading="lazy" decoding="async"
        class="h-full w-full object-contain transition-transform group-hover:scale-[1.03]" :draggable="false"
      />
      <span class="absolute left-2 top-2 inline-flex items-center gap-1 rounded-sm bg-black/65 px-1.5 py-0.5 text-caption text-white">
        <PhVideoCamera :size="13" />视频
      </span>
      <span class="absolute inset-0 m-auto grid size-9 place-items-center rounded-full border border-white/60 bg-black/50 text-white">
        <PhPlay :size="16" weight="fill" />
      </span>
      <span class="absolute bottom-2 right-2 rounded-sm bg-black/65 px-1.5 py-0.5 text-caption tabular-nums text-white">{{ videoDuration(asset.duration) }}</span>
    </button>
    <div class="flex flex-1 flex-col justify-between gap-1.5 p-2.5 text-xs">
      <div class="flex items-center justify-between gap-1">
        <span class="truncate font-semibold" :title="asset.filename">{{ asset.filename }}</span>
        <button type="button" class="btn btn-ghost shrink-0 !p-1" title="处理音频" :aria-label="`处理音频 ${asset.filename}`" :disabled="disabled" @click="$emit('editAudio')">
          <PhSlidersHorizontal :size="15" />
        </button>
      </div>
      <slot />
    </div>
  </article>
</template>
