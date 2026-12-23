import { computed, ref, watch } from 'vue'
import { businessStorageKey } from '@/utils/accountTransport'

const HISTORY_LIMIT = 40

/** 只在收到成片回执后清理由该次提交生成的草稿，保留其他窗口之后的编辑。 */
export interface VideoDraftReceipt {
  key: string
  saved: string
}

export function clearSubmittedVideoDraft(receipt: VideoDraftReceipt) {
  try {
    if (localStorage.getItem(receipt.key) === receipt.saved) localStorage.removeItem(receipt.key)
  } catch { /* 存储被禁用时没有可清理的持久草稿。 */ }
}

export function useVideoEditHistory<T>(
  snapshot: () => T,
  restore: (state: T) => void,
  dragging: () => boolean,
) {
  const previous = ref<string[]>([])
  const following = ref<string[]>([])
  const status = ref('')
  let key = ''
  let initial = ''
  let current = ''
  let typingTarget: Element | null = null
  let typedAt = 0

  function persist() {
    if (!key) return
    try {
      if (current === initial) localStorage.removeItem(key)
      else localStorage.setItem(key, current)
      status.value = current === initial ? '' : '草稿已保存'
    } catch {
      status.value = '无法保存草稿，关闭后会丢失编辑'
    }
  }

  function begin(productId: string, videoId: string) {
    const prefix = businessStorageKey('video-edit-draft:v1')
    key = videoId ? `${prefix}:${encodeURIComponent(productId)}:${videoId}` : ''
    previous.value = []
    following.value = []
    typingTarget = null
    status.value = ''
    initial = current = JSON.stringify(snapshot())
    if (!key) return
    try {
      const saved = localStorage.getItem(key)
      if (!saved) return
      restore(JSON.parse(saved))
      current = JSON.stringify(snapshot())
      previous.value.push(initial)
      status.value = '已恢复本机草稿'
    } catch {
      restore(JSON.parse(initial))
      status.value = '无法读取本机草稿'
    }
  }

  function record() {
    if (!key || dragging()) return
    const next = JSON.stringify(snapshot())
    if (next === current) return
    const target = document.activeElement
    const input = target?.matches('textarea, input[type="text"], input[type="number"]') ? target : null
    const now = Date.now()
    if (!input || typingTarget !== input || now - typedAt > 800) {
      previous.value.push(current)
      if (previous.value.length > HISTORY_LIMIT) previous.value.shift()
    }
    typedAt = now
    typingTarget = input
    following.value = []
    current = next
    persist()
  }

  // 拖动过程不写存储，松开后作为一步撤销。同步的批量修改由 Vue 合并。
  watch(() => dragging() ? null : snapshot(), record, { deep: true })

  function move(from: string[], to: string[]) {
    if (dragging()) return
    const entry = from.pop()
    if (!entry) return
    typingTarget = null
    to.push(current)
    current = entry
    restore(JSON.parse(entry))
    persist()
  }

  return {
    begin, status,
    canUndo: computed(() => previous.value.length > 0),
    canRedo: computed(() => following.value.length > 0),
    undo: () => move(previous.value, following.value),
    redo: () => move(following.value, previous.value),
    receipt(): VideoDraftReceipt {
      record()
      return { key, saved: current }
    },
  }
}
