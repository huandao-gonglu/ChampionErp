<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'

const props = defineProps<{
  items: { id: string; label: string }[]
  disabled: boolean
  unit?: string
}>()
defineEmits<{ remove: [ids: string[]] }>()
const open = ref(false)
const search = ref('')
const visible = computed(() => {
  const query = search.value.trim().toLowerCase()
  return props.items.filter(item => (item.id + ' ' + item.label).toLowerCase().includes(query))
})
watch(() => props.disabled || !props.items.length, close => { if (close) open.value = false })
</script>

<template>
  <span class="inline-flex items-center gap-1">
    <button type="button" class="btn btn-ghost !px-2 text-primary-700 dark:text-primary-300" title="查看已选" :disabled="disabled" @click="search = ''; open = true">已选 {{ items.length }} {{ unit }} ▾</button>
    <button type="button" class="btn btn-ghost !px-2" :disabled="disabled" @click="$emit('remove', items.map(item => item.id))">清空勾选</button>
    <WorkspaceDialog :open="open" title="已选记录" width="560px" @close="open = false">
      <div class="control-row mb-3 flex items-center gap-3">
        <input v-model="search" type="search" class="input" aria-label="查找已选记录" placeholder="按名称或编号查找" />
        <span class="shrink-0 tabular-nums">{{ visible.length }} / {{ items.length }}</span>
      </div>
      <ul class="divide-y divide-accent-200 dark:divide-dark-700">
        <li v-for="item in visible" :key="item.id" class="flex items-center justify-between gap-3 py-2">
          <div class="min-w-0 break-words text-sm">{{ item.label }}<div class="muted">{{ item.id }}</div></div>
          <button type="button" class="ws-row-btn shrink-0" :disabled="disabled" @click="$emit('remove', [item.id])">取消勾选</button>
        </li>
      </ul>
      <p v-if="!visible.length" role="status">没有匹配的已选记录</p>
    </WorkspaceDialog>
  </span>
</template>
