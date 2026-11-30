<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import { useBackdropDismiss } from '@/composables/useBackdropDismiss'

defineOptions({ inheritAttrs: false })
const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    variant?: 'dialog' | 'drawer'
    width?: string
    closeDisabled?: boolean
    modal?: boolean
  }>(),
  { variant: 'dialog', width: undefined, closeDisabled: false, modal: true }
)
const emit = defineEmits<{ close: [] }>()
const titleId = useId()
const dialog = ref<HTMLDialogElement | null>(null)
let restoreScroll = () => {}
function requestClose() {
  if (!props.closeDisabled) emit('close')
}
function handleEscape(event: KeyboardEvent) {
  if (props.modal) return
  event.preventDefault()
  event.stopPropagation()
  requestClose()
}
const { recordBackdropPointer, dismissFromBackdrop, resetBackdropPointer } =
  useBackdropDismiss(requestClose)

function unlock() {
  restoreScroll()
  restoreScroll = () => {}
}
watch(
  () => props.open,
  async (open) => {
    await nextTick()
    if (!dialog.value || props.open !== open) return
    if (open && !dialog.value.open) {
      const active = document.activeElement as HTMLElement | null
      // 外层草稿本身可滚动，连同页面一起锁定；关闭后还原原有样式和焦点。
      const locked: Array<[HTMLElement, string]> = []
      let node: HTMLElement | null = active || document.body
      while (node) {
        if (/(auto|scroll)/.test(getComputedStyle(node).overflowY) || node === document.body) {
          locked.push([node, node.style.overflow])
          node.style.overflow = 'hidden'
        }
        node = node.parentElement
      }
      restoreScroll = () => {
        locked.forEach(([element, overflow]) => {
          element.style.overflow = overflow
        })
        if (active?.isConnected) active.focus({ preventScroll: true })
      }
      if (props.modal) dialog.value.showModal()
      else dialog.value.show()
    } else if (!open) {
      dialog.value.close()
      resetBackdropPointer()
      unlock()
    }
  },
  { immediate: true }
)
onBeforeUnmount(() => {
  dialog.value?.close()
  unlock()
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open && !modal"
      data-testid="workspace-dialog-backdrop"
      class="fixed inset-0 z-50 bg-slate-950/70"
      @pointerdown="recordBackdropPointer"
      @pointerup="dismissFromBackdrop"
      @pointercancel="resetBackdropPointer"
    />
    <dialog
      v-bind="$attrs"
      ref="dialog"
      :aria-labelledby="titleId"
      :aria-modal="modal"
      :class="{ 'z-50': !modal }"
      :data-variant="variant"
      :style="width ? { '--workspace-dialog-width': width } : undefined"
      class="fixed inset-0 m-auto max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-4xl rounded-3xl border border-accent-200 bg-white p-0 text-accent-950 shadow-xl backdrop:bg-slate-950/60 open:flex open:flex-col dark:border-dark-700 dark:bg-dark-900 dark:text-white"
      @cancel.prevent="requestClose"
      @keydown.esc="handleEscape"
      @pointerdown="modal ? recordBackdropPointer($event) : resetBackdropPointer()"
      @pointerup="modal ? dismissFromBackdrop($event) : resetBackdropPointer()"
      @pointercancel="resetBackdropPointer"
    >
      <header
        class="flex shrink-0 items-center justify-between gap-4 border-b border-slate-200 px-5 py-4 dark:border-dark-700"
      >
        <slot name="header" :title-id="titleId">
          <h3 :id="titleId" class="text-lg font-bold">{{ title }}</h3>
        </slot>
        <div class="flex shrink-0 items-center gap-2">
          <button
            type="button"
            class="btn btn-outline"
            :disabled="closeDisabled"
            :aria-label="`关闭${title}`"
            autofocus
            @click="requestClose"
          >
            <slot name="close">关闭</slot>
          </button>
          <slot name="header-actions" />
        </div>
      </header>
      <section v-if="$slots.toolbar" class="workspace-dialog-toolbar shrink-0"><slot name="toolbar" /></section>
      <div data-workspace-dialog-body class="min-h-0 overflow-y-auto overscroll-contain p-5"><slot /></div>
      <footer
        v-if="$slots.footer"
        class="shrink-0 border-t border-slate-200 px-5 py-4 dark:border-dark-700"
      >
        <slot name="footer" />
      </footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
dialog {
  max-width: var(--workspace-dialog-width, 56rem);
}
dialog[data-variant='drawer'] {
  inset: 0 0 0 auto;
  margin: 0;
  height: 100dvh;
  max-height: 100dvh;
  width: min(100%, var(--workspace-dialog-width, 656px));
  border-radius: 0;
}
dialog[data-variant='drawer'] > div {
  flex: 1;
}
</style>
