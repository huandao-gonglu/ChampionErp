<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { SlideCrop } from '@/api/productVideos'
import type { ImageAsset } from '@/types/workflow'
import { handleImageFallback, imageFallbackUrl, imagePreviewUrl } from '@/utils/draftImages'

const props = defineProps<{ image: ImageAsset; crop?: SlideCrop; cover?: boolean }>()
const naturalRatio = ref(0)
watch(() => props.image.id, () => { naturalRatio.value = 0 })
function loaded(event: Event) {
  const node = event.target as HTMLImageElement
  if (node.naturalHeight) naturalRatio.value = node.naturalWidth / node.naturalHeight
}

// 先裁掉原图边缘，再按预览框适配。前景、转场和虚化背景共用同一块画面。
const frame = computed(() => {
  if (!props.crop) return
  const { width, height } = props.image
  const original = naturalRatio.value || (width > 0 && height > 0 ? width / height : 1)
  const ratio = original * props.crop.w / props.crop.h
  const fit = props.cover ? 'max' : 'min'
  return {
    width: `${fit}(100cqw, ${100 * ratio}cqh)`,
    height: `${fit}(100cqh, ${100 / ratio}cqw)`,
  }
})
const source = computed(() => {
  const crop = props.crop
  if (!crop) return
  return {
    width: `${100 / crop.w}%`, height: `${100 / crop.h}%`,
    transform: `translate(${-100 * crop.x}%, ${-100 * crop.y}%)`,
  }
})
</script>

<template>
  <span class="pointer-events-none block h-full w-full overflow-hidden [container-type:size]">
    <span
      class="block overflow-hidden"
      :class="crop ? 'absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2' : 'h-full w-full'"
      :style="frame"
    >
      <img
        :src="imagePreviewUrl(image)" alt="" class="block h-full w-full max-w-none"
        :class="crop ? 'object-fill' : cover ? 'object-cover' : 'object-contain'"
        :style="source" @load="loaded" @error="handleImageFallback($event, imageFallbackUrl(image, 'preview'))"
      >
    </span>
  </span>
</template>
