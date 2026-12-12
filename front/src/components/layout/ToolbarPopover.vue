<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import { onClickOutside, useElementBounding, useWindowSize } from '@vueuse/core'
import { PhCaretDown } from '@phosphor-icons/vue'

const props = withDefaults(defineProps<{
  label: string
  width?: number
  disabled?: boolean
  iconOnly?: boolean
  subtle?: boolean
}>(), { width: 432 })
const open = defineModel<boolean>('open', { default: false })
const root = ref<HTMLElement>()
const trigger = ref<HTMLButtonElement>()
const panel = ref<HTMLElement>()
const id = useId()
const anchor = useElementBounding(trigger)
const viewport = useWindowSize({ listenOrientation: false })
const placement = computed(() => {
  const width = Math.min(props.width, viewport.width.value - 24)
  const left = Math.max(12, Math.min(anchor.right.value - width, viewport.width.value - width - 12))
  const top = Math.max(12, Math.min(anchor.bottom.value + 8, viewport.height.value - 260))
  return { width: width + 'px', left: left + 'px', top: top + 'px', maxHeight: (viewport.height.value - top - 12) + 'px' }
})
function close() {
  open.value = false
  trigger.value?.focus({ preventScroll: true })
}
function dismiss() {
  if (open.value) open.value = false
}
function escape(event: KeyboardEvent) {
  if (!open.value) return
  event.stopPropagation()
  close()
}
onClickOutside(root, dismiss)
function leave(event: FocusEvent) {
  if (event.relatedTarget && !root.value?.contains(event.relatedTarget as Node)) dismiss()
}
watch(open, async value => {
  if (!value) return
  await nextTick()
  anchor.update()
  panel.value?.focus({ preventScroll: true })
}, { immediate: true })
</script>

<template>
  <div ref="root" class="inline-flex min-w-0" @keydown.esc="escape" @focusout="leave">
    <button
      ref="trigger" type="button" class="whitespace-nowrap"
      :class="[subtle ? 'inline-flex min-h-6 items-center gap-1 font-medium hover:underline' : 'btn btn-outline h-10', { 'toolbar-icon': iconOnly }]" :disabled="disabled" :aria-label="label" :title="label"
      aria-haspopup="dialog" :aria-controls="id" :aria-expanded="open" @click="open = !open"
    >
      <slot name="trigger">{{ label }}</slot>
      <PhCaretDown v-if="!iconOnly" :size="13" aria-hidden="true" />
    </button>
    <div
      v-show="open" :id="id" ref="panel" role="dialog" :aria-label="label" tabindex="-1"
      class="fixed z-40 overflow-auto overscroll-contain rounded-xl border border-accent-200 bg-white p-3 text-sm shadow-xl outline-none dark:border-dark-600 dark:bg-dark-800 dark:text-accent-100"
      :style="placement"
    >
      <slot :close="close" />
    </div>
  </div>
</template>
