<script setup lang="ts">
import { PhArrowLeft, PhArrowRight } from '@phosphor-icons/vue'

const props = defineProps<{ ids: string[]; id: string; name: string; disabled: boolean }>()
const emit = defineEmits<{ reorder: [ids: string[]] }>()

function move(step: number) {
  const next = [...props.ids]
  const index = next.indexOf(props.id)
  const to = index + step
  if (index < 0 || to < 0 || to >= next.length) return
  next.splice(index, 1)
  next.splice(to, 0, props.id)
  emit('reorder', next)
}
</script>

<template>
  <div v-if="ids.length > 1 && ids.includes(id)" class="flex items-center gap-0.5 text-caption tabular-nums">
    <span>{{ ids.indexOf(id) + 1 }}</span>
    <button type="button" class="btn btn-ghost !p-1" :disabled="disabled || ids[0] === id" :aria-label="`前移视频 ${name}`" title="前移一位" @click="move(-1)">
      <PhArrowLeft :size="14" />
    </button>
    <button type="button" class="btn btn-ghost !p-1" :disabled="disabled || ids.at(-1) === id" :aria-label="`后移视频 ${name}`" title="后移一位" @click="move(1)">
      <PhArrowRight :size="14" />
    </button>
  </div>
</template>
