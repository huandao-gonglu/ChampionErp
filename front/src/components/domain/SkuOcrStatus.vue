<script setup lang="ts">
import type { OcrProgress } from '@/stores/skuOcr'

defineProps<{ state?: OcrProgress }>()
defineEmits<{ retry: [] }>()
</script>

<template>
  <div v-if="state && (state.busy || state.total || state.error || state.unavailable)" class="flex flex-wrap items-center gap-2 text-xs text-accent-600 dark:text-accent-300">
    <span role="status">
      {{ state.busy ? (state.total ? '正在识别 SKU 原图' : '等待识别 SKU 原图') : 'SKU 原图识别' }}
      <template v-if="state.total">已处理 {{ state.completed }}/{{ state.total }} 张</template>
    </span>
    <span v-if="state.unavailable">有 {{ state.unavailable }} 个规格缺少可用的本地原图</span>
    <span v-if="state.error" class="text-amber-700 dark:text-amber-300">{{ state.error }}</span>
    <button v-if="!state.busy && (state.error || state.unavailable)" type="button" class="underline" @click="$emit('retry')">重试未完成的图片</button>
    <span v-if="!state.busy && state.completed">在商品规格详情中核对原图标注，识别不会自动改写尺寸。</span>
  </div>
</template>
