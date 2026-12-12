<script setup lang="ts">
const page = defineModel<number>('page', { required: true })
const size = defineModel<number>('size', { required: true })
defineProps<{ total: number }>()
</script>

<template>
  <footer class="ws-table__footer !border-t-0 !p-0">
    <span>共 {{ total }} 条</span>
    <div class="flex items-center gap-2">
      <button type="button" class="btn btn-ghost h-10 !px-3" :disabled="page <= 1" @click="page--">上一页</button>
      <span class="tabular-nums">{{ page }} / {{ Math.max(1, Math.ceil(total / size)) }}</span>
      <button type="button" class="btn btn-ghost h-10 !px-3" :disabled="page * size >= total" @click="page++">下一页</button>
      <select v-model.number="size" class="input h-10 !w-auto !py-0" aria-label="每页条数">
        <option v-for="n in [25, 50, 100, 200]" :key="n" :value="n">{{ n }} 条 / 页</option>
      </select>
    </div>
  </footer>
</template>
