<script setup lang="ts">
import ToolbarPopover from './ToolbarPopover.vue'
withDefaults(defineProps<{ label?: string; activeCount?: number; expanded?: boolean }>(), {
  label: '列表筛选', activeCount: 0, expanded: false,
})
defineEmits<{ reset: []; 'update:expanded': [value: boolean] }>()
</script>

<template>
  <div class="page-toolbar" role="group" :aria-label="label">
    <div class="control-row flex flex-wrap items-center gap-2">
      <slot />
      <ToolbarPopover v-if="$slots.more" label="更多筛选" :width="640" :open="expanded" @update:open="$emit('update:expanded', $event)">
        <template #trigger>更多筛选<span v-if="activeCount">（{{ activeCount }}）</span></template>
        <div class="grid items-end gap-3 sm:grid-cols-2 lg:grid-cols-3"><slot name="more" /></div>
      </ToolbarPopover>
      <button type="button" class="btn btn-ghost" @click="$emit('reset')">重置</button>
      <slot name="actions" />
    </div>
  </div>
</template>
