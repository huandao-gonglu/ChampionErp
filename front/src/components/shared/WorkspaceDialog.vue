<script lang="ts">
const scrollLockState = new WeakMap<HTMLElement, { count: number; original: string }>()
</script>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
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
    zIndex?: number
  }>(),
  { variant: 'dialog', width: undefined, closeDisabled: false, modal: true, zIndex: undefined }
)
const emit = defineEmits<{ close: [] }>()
const titleId = useId()
const dialog = ref<HTMLDialogElement | null>(null)
const backdropStyle = computed(() => (props.zIndex != null ? { zIndex: props.zIndex } : undefined))
const dialogStyle = computed(() => {
  const style: Record<string, string | number> = {}
  if (props.width) style['--workspace-dialog-width'] = props.width
  if (!props.modal && props.zIndex != null) style.zIndex = props.zIndex
  return Object.keys(style).length ? style : undefined
})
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
      // 外层草稿本身可滚动，连同页面一起锁定；嵌套弹窗通过引用计数确保任意关闭顺序都能完整还原。
      const locked: HTMLElement[] = []
      let node: HTMLElement | null = active || document.body
      while (node) {
        if (/(auto|scroll)/.test(getComputedStyle(node).overflowY) || node === document.body) {
          const current = scrollLockState.get(node)
          if (current) {
            current.count += 1
          } else {
            scrollLockState.set(node, { count: 1, original: node.style.overflow })
            node.style.overflow = 'hidden'
          }
          locked.push(node)
        }
        node = node.parentElement
      }
      restoreScroll = () => {
        locked.forEach((element) => {
          const current = scrollLockState.get(element)
          if (!current) return
          current.count -= 1
          if (current.count <= 0) {
            element.style.overflow = current.original
            scrollLockState.delete(element)
          }
        })
        if (active?.isConnected) active.focus({ preventScroll: true })
      }
      if (props.modal) {
        dialog.value.showModal()
      } else {
        dialog.value.show()
        dialog.value.querySelector<HTMLElement>('[autofocus]')?.focus({ preventScroll: true })
      }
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
      class="fixed inset-0 z-50 bg-slate-950/40 dark:bg-black/60"
      :style="backdropStyle"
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
      :style="dialogStyle"
      class="fixed inset-0 m-auto max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-4xl rounded-3xl border border-accent-200 bg-white p-0 text-accent-950 shadow-xl backdrop:bg-slate-950/40 dark:backdrop:bg-black/60 open:flex open:flex-col dark:border-dark-700 dark:bg-dark-900 dark:text-white"
      @cancel.prevent="requestClose"
      @keydown.esc="handleEscape"
      @pointerdown="modal ? recordBackdropPointer($event) : resetBackdropPointer()"
      @pointerup="modal ? dismissFromBackdrop($event) : resetBackdropPointer()"
      @pointercancel="resetBackdropPointer"
    >
      <header
        class="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-accent-200 p-3 sm:px-5 sm:py-4 dark:border-dark-700"
      >
        <slot name="header" :title-id="titleId">
          <h3 :id="titleId" class="min-w-0 flex-1 break-words text-base font-semibold">{{ title }}</h3>
        </slot>
        <div class="ml-auto flex max-w-full flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            class="btn btn-ghost btn-sm"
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
      <div data-workspace-dialog-body class="min-h-0 overflow-y-auto overscroll-contain p-3 sm:p-5"><slot /></div>
      <footer
        v-if="$slots.footer"
        class="shrink-0 border-t border-accent-200 p-3 sm:px-5 sm:py-4 dark:border-dark-700"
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
