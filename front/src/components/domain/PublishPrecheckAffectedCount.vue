<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  skuIds?: string[]
  assetIds?: string[]
  skuCodeById?: Record<string, string>
}>()

const skuSummary = computed(() => {
  const ids = (props.skuIds || []).map((id) => String(id || '').trim()).filter(Boolean)
  if (!ids.length) return ''
  const map = props.skuCodeById || {}
  const mapped: string[] = []
  const seen = new Set<string>()
  for (const id of ids) {
    const code = String(map[id] || '').trim()
    if (code && !seen.has(code)) {
      mapped.push(code)
      seen.add(code)
    }
  }
  if (!mapped.length) return `受影响的 ${ids.length} 个 SKU`
  if (ids.length === 1 && mapped.length === 1) return `受影响 SKU：${mapped[0]}`
  if (ids.length <= 3 && mapped.length === ids.length) return `受影响 SKU：${mapped.join('、')}（共 ${ids.length} 个）`
  return `受影响 SKU：${mapped.slice(0, 3).join('、')} 等共 ${ids.length} 个`
})
</script>

<template>
  <p v-if="skuSummary || props.assetIds?.length" class="mt-2 text-xs" data-testid="precheck-affected-count">
    <span v-if="skuSummary">{{ skuSummary }}</span>
    <span v-if="skuSummary && props.assetIds?.length"> · </span>
    <span v-if="props.assetIds?.length">涉及 {{ props.assetIds.length }} 张图片</span>
  </p>
</template>
