<script setup lang="ts">
import { computed, ref } from 'vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { handleImageFallback, imageFallbackUrl, imageThumbUrl } from '@/utils/draftImages'
import type { ImageAsset } from '@/types/workflow'

const props = withDefaults(defineProps<{
  modelValue: string
  images?: ImageAsset[]
  disabled?: boolean
  label?: string
  inherited?: boolean
  allowInherit?: boolean
}>(), { images: () => [], label: 'SKU 图片' })
const emit = defineEmits<{ 'update:modelValue': [assetId: string]; inherit: [] }>()
const open = ref(false)
const trigger = ref<HTMLButtonElement | null>(null)
const current = computed(() => props.images.find(image => image.id === props.modelValue))
function show() {
  open.value = true
}
function close() {
  open.value = false
  trigger.value?.focus()
}
function choose(assetId: string) {
  emit('update:modelValue', assetId)
  close()
}
</script>

<template>
  <div class="space-y-2">
    <div class="flex items-center gap-3">
      <img v-if="current" :src="imageThumbUrl(current)" loading="lazy" decoding="async" referrerpolicy="no-referrer" :alt="label" class="size-14 rounded-lg border object-contain" @error="handleImageFallback($event, imageFallbackUrl(current, 'thumb'))" />
      <div class="space-y-1">
        <p class="text-xs" :class="modelValue && !current ? 'text-red-600' : 'text-slate-500'">{{ modelValue && !current ? '关联图片已移出图片池，请重新选择' : inherited ? '使用商品默认图' : current ? '已选择图片' : '未单独指定，使用公共发布图片' }}</p>
        <button ref="trigger" type="button" class="btn btn-outline !px-3 !py-1.5 text-xs" :disabled="disabled" :aria-label="`选择${label}`" @click="show">从图片池选图</button>
        <button v-if="allowInherit && !inherited" type="button" class="ml-2 text-xs text-primary-700" :disabled="disabled" @click="emit('inherit')">恢复商品默认图</button>
      </div>
    </div>
    <WorkspaceDialog
      :open="open"
      :title="`${label} · 从图片池选择`"
      width="48rem"
      :modal="false"
      :z-index="60"
      :aria-label="`选择${label}`"
      @close="close"
    >
      <p v-if="open && !images.length" class="py-6 text-sm text-slate-500">图片池为空，请先在图片页上传图片。</p>
      <div v-if="open" class="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <button v-for="image in images" :key="image.id" type="button" class="overflow-hidden rounded-xl border-2 p-2 text-left" :class="image.id === modelValue ? 'border-primary-500' : 'border-slate-200 dark:border-dark-700'" :aria-label="`使用图片 ${image.id}`" :aria-pressed="image.id === modelValue" :disabled="disabled" @click="choose(image.id)">
          <img :src="imageThumbUrl(image)" loading="lazy" decoding="async" referrerpolicy="no-referrer" :alt="image.id" class="aspect-square w-full object-contain" @error="handleImageFallback($event, imageFallbackUrl(image, 'thumb'))" />
          <span class="mt-2 block truncate text-xs">{{ image.origin === 'ai_generated' ? '处理后的图片' : image.origin === 'local_upload' ? '上传图片' : '商品图片' }}<template v-if="image.width && image.height"> · {{ image.width }}×{{ image.height }}</template></span>
        </button>
      </div>
      <template #footer>
        <div class="flex flex-wrap gap-3">
          <button v-if="allowInherit" type="button" class="btn btn-outline" :disabled="disabled" @click="emit('inherit'); close()">使用商品默认图</button>
          <button type="button" class="btn btn-outline" :disabled="disabled" @click="choose('')">使用公共发布图片</button>
        </div>
      </template>
    </WorkspaceDialog>
  </div>
</template>
