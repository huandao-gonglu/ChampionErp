<script setup lang="ts">
import { vDesktop } from '@/utils/desktopHandoffDirective'
import { modelOperationReason } from '@/utils/desktop'
import type { Marketplace, Product } from '@/types/workflow'
import { statusBadgeClass, workflowStatusLabel } from '@/utils/status'

const props = defineProps<{
  product: Product
  activeMarketplace: Marketplace
  imagePrompt: string
}>()

const emit = defineEmits<{
  setMarketplace: [value: Marketplace]
  generate: []
  generateImagePrompt: []
}>()

const marketplaces: Array<{ key: Marketplace; label: string; language: string }> = [
  { key: 'mercadolibre', label: '美客多', language: '英语（Global）/ 西班牙语 / 葡萄牙语' },
  { key: 'yandex', label: 'Yandex', language: '俄语' },
  { key: 'ozon', label: 'Ozon', language: '俄语' },
]

function copyPrompt() {
  if (props.imagePrompt) void navigator.clipboard?.writeText(props.imagePrompt)
}
</script>

<template>
  <section class="card">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="card-title">AI 文案 / 翻译</h2>
        <p class="muted mt-1">生成或导入的文案和图片会保存到草稿和图片池。</p>
      </div>
      <select aria-label="文案目标平台" :value="props.activeMarketplace" class="input w-72" @change="emit('setMarketplace', ($event.target as HTMLSelectElement).value as Marketplace)">
        <option v-for="marketplace in marketplaces" :key="marketplace.key" :value="marketplace.key">{{ marketplace.label }} / {{ marketplace.language }}</option>
      </select>
    </div>

    <div class="mt-4 flex flex-wrap gap-2">
      <span v-if="modelOperationReason('copy.generate')" role="status" class="muted">{{ modelOperationReason('copy.generate') }}</span>
      <button v-desktop="'copy.generate'" class="btn btn-primary" :disabled="!!modelOperationReason('copy.generate')" @click="emit('generate')">生成 AI 文案</button>
      <button class="btn btn-secondary" @click="emit('generateImagePrompt')">生成 GPT 生图任务包</button>
      <button class="btn btn-outline" :disabled="!props.imagePrompt" @click="copyPrompt">复制生图提示词</button>
    </div>

    <article class="mt-4 rounded-2xl border border-accent-200 bg-accent-50 p-4 dark:border-dark-700 dark:bg-dark-800">
      <div class="flex items-center justify-between gap-3">
        <h3 class="font-semibold">{{ props.product.drafts[props.activeMarketplace].language || props.activeMarketplace }}</h3>
        <span :class="statusBadgeClass(props.product.drafts[props.activeMarketplace].status)">
          {{ workflowStatusLabel(props.product.drafts[props.activeMarketplace].status) }}
        </span>
      </div>
      <div class="mt-4 space-y-3">
        <label class="block">
          <p class="text-xs font-semibold text-slate-500">标题</p>
          <input v-model="props.product.drafts[props.activeMarketplace].title" class="input mt-1" placeholder="待生成" />
        </label>
        <label class="block">
          <p class="text-xs font-semibold text-slate-500">描述</p>
          <textarea v-model="props.product.drafts[props.activeMarketplace].description" class="input mt-1 min-h-36" placeholder="待生成" />
        </label>
      </div>
    </article>

    <article v-if="props.imagePrompt" class="mt-4 rounded-2xl border border-info-100 bg-info-50 p-4 dark:border-info-500/30 dark:bg-info-500/10">
      <div class="flex items-center justify-between gap-3">
        <h3 class="font-semibold text-info-950 dark:text-info-100">GPT 生图任务包</h3>
        <button class="btn btn-outline py-1.5" @click="copyPrompt">复制</button>
      </div>
      <pre class="mt-3 max-h-80 overflow-auto whitespace-pre-wrap rounded-xl bg-white p-3 text-xs text-slate-700 dark:bg-dark-900 dark:text-accent-200">{{ props.imagePrompt }}</pre>
    </article>
  </section>
</template>
