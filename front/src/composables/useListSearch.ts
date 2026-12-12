import { onScopeDispose, watch, type Ref } from 'vue'

export function useListSearch(input: Ref<string>, apply: (value: string) => void) {
  let timer: ReturnType<typeof setTimeout> | undefined
  let composing = false
  function cancel() { clearTimeout(timer); timer = undefined }
  function submit(event?: KeyboardEvent) {
    if (composing || event?.isComposing) return
    cancel()
    apply(input.value.trim())
  }
  function schedule() {
    cancel()
    if (composing) return
    if (!input.value) submit()
    else timer = setTimeout(submit, 300)
  }
  watch(input, schedule, { flush: 'sync' })
  onScopeDispose(cancel)
  return { submit, cancel, events: {
    compositionstart() { composing = true; cancel() },
    compositionend() { composing = false; schedule() },
    keydown(event: KeyboardEvent) {
      if (event.key === 'Enter' && !composing && !event.isComposing) { event.preventDefault(); submit(event) }
    },
  } }
}
