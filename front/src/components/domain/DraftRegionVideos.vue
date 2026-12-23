<script setup lang="ts">
import { computed } from 'vue'
import { PhPlus } from '@phosphor-icons/vue'
import { maxVideos, type DraftVideoState } from '@/utils/draftVideos'
import type { BackendVideoAsset } from '@/types/workflow'
import ProductVideoCard from './ProductVideoCard.vue'
import VideoOrderButtons from './VideoOrderButtons.vue'

const props = defineProps<{
  videos: DraftVideoState
  region: 'common' | 'sku'
  disabled: boolean
  reprocessTask?: (id: string) => { progress: number; label: string } | undefined
  videoError?: (id: string) => string
}>()
const emit = defineEmits<{
  preview: [asset: BackendVideoAsset]
  editAudio: [asset: BackendVideoAsset]
  clearError: [id: string]
  changeShared: [ids: string[]]
  editSkus: [ids: string[]]
}>()

const cards = computed(() => {
  const { common, exclusive, shared, byVideo } = props.videos
  return (props.region === 'common' ? common : exclusive).map(item => {
    const owners = byVideo.get(item.id) ?? []
    return { item, owners, owner: owners.length === 1 ? owners[0] : undefined, shared: shared.includes(item.id) }
  })
})

function toggle(id: string, checked: boolean) {
  const ids = props.videos.shared
  if (checked && ids.length >= maxVideos) return
  emit('changeShared', checked ? [...ids, id] : ids.filter(key => key !== id))
}
</script>

<template>
  <ProductVideoCard
    v-for="{ item, shared, owners, owner } in cards" :key="item.id"
    :asset="item" :selected="shared || region === 'sku'" :disabled="disabled"
    :processing="Boolean(reprocessTask?.(item.id))"
    :progress="reprocessTask?.(item.id)?.progress"
    :progress-label="reprocessTask?.(item.id)?.label"
    :error="videoError?.(item.id)"
    @preview="emit('preview', item)" @edit-audio="emit('editAudio', item)" @clear-error="emit('clearError', item.id)"
  >
    <div v-if="region === 'common'" class="flex flex-wrap items-center justify-between gap-1">
      <label class="flex min-h-6 cursor-pointer items-center gap-1.5" :class="shared ? 'font-semibold text-primary-700 dark:text-primary-300' : 'muted text-xs'">
        <input
          type="checkbox" class="size-4 accent-primary-600" :checked="shared"
          :aria-label="`随商品发布 ${item.filename}`" :disabled="disabled || (!shared && videos.shared.length >= maxVideos)"
          @change="toggle(item.id, ($event.target as HTMLInputElement).checked)"
        >
        随商品发布
      </label>
      <VideoOrderButtons :id="item.id" :ids="videos.shared" :name="item.filename" :disabled="disabled" @reorder="emit('changeShared', $event)" />
    </div>
    <div v-else class="flex items-center justify-between gap-1">
      <label v-if="owner" class="flex min-h-6 min-w-0 cursor-pointer items-center gap-1.5 font-semibold text-primary-700 dark:text-primary-300" :title="owner.name + ' 专属'">
        <input
          type="checkbox" class="size-4 shrink-0 accent-primary-600" checked :disabled="disabled"
          :aria-label="`${owner.name} 专属视频 ${item.filename}`"
          @change="owner.row.overrides.video_asset_ids = owner.ids.filter(id => id !== item.id)"
        >
        <span class="truncate">{{ owner.name }}</span><span class="shrink-0">专属</span>
      </label>
      <button
        v-else type="button" class="font-semibold text-primary-700 hover:underline dark:text-primary-300"
        :title="owners.map(sku => sku.name).join('、')" :disabled="disabled"
        @click="emit('editSkus', owners.map(sku => sku.row.sku_id))"
      >
        {{ owners.length }} 个 SKU 单独使用
      </button>
      <span v-if="shared" class="status-badge">也共用</span>
      <button
        v-else type="button" class="btn btn-ghost shrink-0 !p-1" :disabled="disabled || videos.shared.length >= maxVideos"
        :aria-label="`将 ${item.filename} 也设为共用视频`" title="也设为共用视频" @click="toggle(item.id, true)"
      >
        <PhPlus :size="12" />共用
      </button>
    </div>
  </ProductVideoCard>
</template>
