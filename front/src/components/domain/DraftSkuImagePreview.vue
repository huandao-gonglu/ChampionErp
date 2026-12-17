<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { handleImageFallback, imageFallbackUrl, imageOriginalUrl, imagePreviewUrl, skuPublishImages, type SkuImageAssignment } from '@/utils/draftImages'
import type { BackendVideoAsset, DraftDetail, ImageAsset } from '@/types/workflow'
import type { DraftVideoState } from '@/utils/draftVideos'

const props = defineProps<{ draft: DraftDetail; images: ImageAsset[]; assignments: SkuImageAssignment[]; videos?: DraftVideoState }>()
defineEmits<{ play: [item: BackendVideoAsset] }>()
const videoMap = computed(() => new Map(props.videos?.pool.map(item => [item.id, item])))
const selectedId = ref('')
const preview = ref<ImageAsset | null>(null)
const candidates = computed(() => props.assignments.filter(sku => sku.selected))
watch(candidates, skus => { if (!skus.some(sku => sku.skuId === selectedId.value)) selectedId.value = skus[0]?.skuId || '' }, { immediate: true })
const sku = computed(() => candidates.value.find(sku => sku.skuId === selectedId.value))
const imageMap = computed(() => new Map(props.images.map(image => [image.id, image])))
const missingSkuImage = computed(() => Boolean(sku.value?.imageAssetId && !imageMap.value.has(sku.value.imageAssetId)))
const rows = computed(() => sku.value ? skuPublishImages(props.draft, sku.value, props.images).map(ref => ({ ...ref, image: imageMap.value.get(ref.assetId) })) : [])
</script>

<template>
  <section class="space-y-4" aria-label="SKU 发布图片预览">
    <div v-if="videos?.selected.length" class="space-y-2">
      <h4 class="text-sm font-semibold">发布视频 · {{ videos.withVideo }} / {{ videos.selected.length }} 个 SKU 带视频</h4>
      <div class="max-h-56 divide-y divide-accent-200 overflow-y-auto dark:divide-dark-700">
        <div v-for="item in videos.selected" :key="item.row.sku_id" :data-preview-video-sku="item.row.sku_id" class="flex flex-wrap items-center gap-2 py-2 text-xs">
          <span class="w-44 truncate font-semibold" :title="item.name">{{ item.name }}</span>
          <span class="status-badge" :data-tone="item.ids.length ? 'success' : undefined">{{ item.mode }}</span>
          <span v-if="!item.ids.length && item.row.overrides.video_asset_ids === undefined" class="muted text-xs">不带视频</span>
          <template v-for="(id, index) in item.ids" :key="id">
            <button
              v-if="videoMap.has(id)" type="button" class="max-w-full truncate text-primary-700 hover:underline dark:text-primary-300"
              :title="videoMap.get(id)!.filename" @click="$emit('play', videoMap.get(id)!)"
            >
              {{ index + 1 }} · {{ videoMap.get(id)!.filename }}
            </button>
            <span v-else class="text-danger-600">视频缺失</span>
          </template>
        </div>
      </div>
    </div>
    <p class="muted text-xs">按当前编辑内容展示单个 SKU 的发布图片顺序，格式和数量以发布预检为准。</p>

    <div v-if="candidates.length" class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent-200 bg-accent-50/70 p-3 dark:border-dark-700 dark:bg-dark-800/60">
      <label class="flex min-w-0 flex-1 items-center gap-2.5 text-xs font-semibold text-accent-700 dark:text-accent-200">
        <span class="shrink-0">查看 SKU</span>
        <select v-model="selectedId" class="input max-w-xs py-1.5 text-xs font-normal">
          <option v-for="item in candidates" :key="item.skuId" :value="item.skuId">{{ item.name }}</option>
        </select>
      </label>
      <span v-if="sku && !missingSkuImage" class="status-badge" :data-tone="rows.length ? 'success' : 'warning'">
        {{ !sku.imageAssetId ? '使用公共图集主图' : sku.inherited ? '主图沿用商品默认图' : '主图由当前草稿单独设置' }} · 共 {{ rows.length }} 张
      </span>
    </div>
    <p v-else class="rounded-xl border border-accent-200 bg-accent-50 p-4 text-xs text-accent-500 dark:border-dark-700 dark:bg-dark-800 dark:text-accent-400">
      尚未选择发布的 SKU，请先在 SKU 页选择。
    </p>

    <template v-if="sku">
      <p v-if="missingSkuImage" role="alert" class="rounded-xl border border-danger-200 bg-danger-50 px-3.5 py-2.5 text-xs font-medium text-danger-700 dark:border-danger-500/30 dark:bg-danger-500/10 dark:text-danger-200">
        该 SKU 关联图片已不在素材库，无法组装发布图片，请重新设置 SKU 主图。
      </p>
      <template v-else>
        <p v-if="!rows.length" role="alert" class="rounded-xl border border-danger-200 bg-danger-50 px-3.5 py-2.5 text-xs font-medium text-danger-700 dark:border-danger-500/30 dark:bg-danger-500/10 dark:text-danger-200">
          尚无明确的图片选择，请设置 SKU 主图或加入公共图集后再预检。
        </p>
        <div v-else class="grid max-h-[26rem] grid-cols-2 gap-3 overflow-y-auto sm:grid-cols-3 md:grid-cols-4">
          <article
            v-for="(row, index) in rows"
            :key="row.assetId"
            :data-preview-image-id="row.assetId"
            class="overflow-hidden rounded-2xl border bg-white dark:bg-dark-900"
            :class="index === 0 ? 'border-primary-500 ring-1 ring-primary-200 dark:ring-primary-500/30' : 'border-accent-200 dark:border-dark-700'"
          >
            <div class="relative aspect-square bg-accent-50 p-1.5 dark:bg-dark-800">
              <button
                v-if="row.image"
                type="button"
                class="block h-full w-full focus-visible:ring-2 focus-visible:ring-primary-500"
                :aria-label="`预览 SKU 发布图片 ${index + 1}`"
                @click="preview = row.image"
              >
                <img :src="imagePreviewUrl(row.image)" loading="lazy" decoding="async" referrerpolicy="no-referrer" :alt="`发布图片 ${index + 1}`" class="h-full w-full object-contain" @error="handleImageFallback($event, imageFallbackUrl(row.image, 'preview'))" />
              </button>
              <p v-else class="flex h-full items-center justify-center p-2 text-center text-xs text-danger-600">公共素材缺失，请重新选图</p>
              <span
                class="pointer-events-none absolute left-2 top-2 rounded-sm px-1.5 py-0.5 text-caption font-semibold"
                :class="index === 0 ? 'bg-primary-600 text-white' : 'bg-accent-950/70 text-white'"
              >
                {{ index === 0 ? '01 主图' : String(index + 1).padStart(2, '0') }}
              </span>
            </div>
            <p class="px-2.5 py-1.5 text-xs text-accent-600 dark:text-accent-300">{{ index + 1 }} · {{ index === 0 ? '主图' : '附图' }}</p>
          </article>
        </div>
      </template>
    </template>
  </section>

  <WorkspaceDialog :open="Boolean(preview)" title="SKU 发布图片预览" @close="preview = null">
    <img v-if="preview" :src="imageOriginalUrl(preview)" decoding="async" referrerpolicy="no-referrer" alt="SKU 发布图片完整预览" class="mx-auto max-h-[70dvh] max-w-full object-contain" @error="handleImageFallback($event, imageFallbackUrl(preview, 'preview'))" />
  </WorkspaceDialog>
</template>
