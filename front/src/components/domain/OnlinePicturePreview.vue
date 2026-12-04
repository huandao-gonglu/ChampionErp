<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { onlineDisplayImageUrl } from '@/utils/draftImages'

const props = withDefaults(defineProps<{ src: string; alt: string; tier?: 'thumb' | 'preview' }>(), {
  tier: 'thumb',
})
const failed = ref(false)
const useRawFallback = ref(false)
const attempt = ref(0)
const rewrittenSrc = computed(() => onlineDisplayImageUrl(props.src, props.tier))
const activeSrc = computed(() => (useRawFallback.value ? props.src : rewrittenSrc.value))

watch(() => [props.src, props.tier], () => {
  failed.value = false
  useRawFallback.value = false
  attempt.value = 0
})

function onError() {
  if (!useRawFallback.value && rewrittenSrc.value && rewrittenSrc.value !== props.src) {
    useRawFallback.value = true
    return
  }
  failed.value = true
}

function retry() {
  failed.value = false
  useRawFallback.value = false
  attempt.value++
}
</script>

<template>
  <div class="overflow-hidden rounded-lg border border-accent-200 bg-white dark:border-dark-700 dark:bg-dark-950">
    <img v-if="activeSrc && !failed" :key="`${attempt}:${useRawFallback ? 'raw' : 'opt'}`" :src="activeSrc" loading="lazy" decoding="async" :alt="alt" referrerpolicy="no-referrer" class="size-full object-contain" @error="onError" />
    <div v-else class="flex size-full flex-col items-center justify-center gap-1 p-2 text-center text-xs text-accent-500">
      <span>{{ src ? '图片加载失败' : '暂无预览' }}</span>
      <button v-if="src" type="button" :aria-label="`重新加载${alt}`" class="text-primary-700 dark:text-primary-300" @click="retry">重试</button>
    </div>
  </div>
</template>
