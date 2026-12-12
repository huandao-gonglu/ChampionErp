import { reactive } from 'vue'
import { defineStore } from 'pinia'

/** 仅在当前 Pinia 登录会话内保留；调用方将业务身份纳入键，不写浏览器存储。 */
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
