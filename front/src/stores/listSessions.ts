import { reactive } from 'vue'
import { defineStore } from 'pinia'

/** 仅在当前登录会话的 Pinia 内存中保留（不写浏览器存储）；切换账号或登出时由 account store 调用 clear() 并整页刷新隔离。 */
export const useListSessionsStore = defineStore('listSessions', () => {
  const entries = reactive(new Map<string, object>())
  function get<T extends object>(key: string, create: () => T): T {
    if (!entries.has(key)) entries.set(key, create())
    return entries.get(key) as T
  }
  function removeCompleted(kind: 'products' | 'drafts', completed: string[]) {
    const session = entries.get('workflow:' + kind) as { ids: string[] } | undefined
    if (!session || !completed.length) return
    const removed = new Set(completed)
    session.ids = session.ids.filter(id => !removed.has(id))
  }
  function clear() { entries.clear() }
  return { entries, get, clear, removeCompleted }
})
