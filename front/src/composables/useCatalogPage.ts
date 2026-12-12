import { computed, nextTick, onBeforeUnmount, ref, shallowRef, toRefs, watch } from 'vue'
import { useListSessionsStore } from '@/stores/listSessions'
import { previewDelete, readCatalogPage, type ListKind, type ListQuery, type Preview } from '@/api/workflow/catalogPage'
import { useListSearch } from './useListSearch'

export function useCatalogPage<T>(kind: ListKind, idOf: (row: T) => string, active: () => boolean) {
  const defaults = () => ({ q: '', stage: 'all', collect: 'all', platform: '', sort: kind === 'products' ? 'updated' : 'created',
    scope: 'unpublished', prep: 'all', page: 1, per_page: 50 })
  const session = useListSessionsStore().get('workflow:' + kind, () => ({
    filters: defaults(), search: '', ids: [] as string[], top: 0,
  }))
  const { search, ids } = toRefs(session)
  const filters = session.filters
  const rows = shallowRef<T[]>([])
  const summaries = shallowRef<T[]>([])
  const counts = ref<Record<string, number>>({})
  const preparation = ref<Record<string, number>>({})
  const sources = ref<string[]>([])
  const total = ref(0)
  const table = ref<{ restoreScroll(top: number): void }>()
  const error = ref(''), notice = ref(''), pending = ref(true)
  const preview = ref<Preview>()
  const previewBusy = ref(false)
  let ticket = 0, check = 0
  let controller: AbortController | undefined
  let applied: ListQuery = {}
  const searchInput = useListSearch(search, q => { filters.q = q })
  const query = computed(() => {
    const { q, stage, collect, platform, sort, scope, prep, page, per_page } = filters
    return { view: 'list', page, per_page, q, platform, sort, ...(kind === 'drafts' ? { scope, prep } : { stage, collect }) } as ListQuery
  })
  const locked = computed(() => pending.value || !!error.value || !active() || ids.value.length > 5000)
  const selected = computed(() => {
    const index = new Map([...summaries.value, ...rows.value].map(item => [idOf(item), item]))
    return ids.value.flatMap(id => index.get(id) ?? [])
  })
  function invalidate() {
    controller?.abort()
    ticket++; check++; preview.value = undefined; previewBusy.value = false
    pending.value = true
  }
  async function refresh() {
    invalidate()
    if (!active()) return
    const current = ticket
    const params = query.value
    controller = new AbortController()
    error.value = ''
    try {
      const result = await readCatalogPage(kind, params, [...ids.value], controller.signal)
      if (current !== ticket) return
      applied = params
      rows.value = result.items
      summaries.value = result.selected
      ids.value = result.ids
      total.value = result.total
      counts.value = result.counts
      preparation.value = result.preparation
      sources.value = result.sources
      if (result.hidden || result.invalid) notice.value = '已取消 ' + result.hidden + ' 项不符合条件的勾选，' + result.invalid + ' 项已失效。'
      if (result.page !== filters.page) filters.page = result.page
      await nextTick()
      if (current === ticket) table.value?.restoreScroll(session.top)
    } catch (cause) {
      if (current === ticket) error.value = cause instanceof Error ? cause.message : '读取失败，请重试。'
    } finally { if (current === ticket) pending.value = false }
  }
  function toggle(values: string[], checked: boolean) {
    if (locked.value) return
    check++; preview.value = undefined
    const next = new Set(ids.value)
    for (const value of values) { if (checked) next.add(value); else next.delete(value) }
    if (next.size > 5000) { notice.value = '一次最多勾选 5000 项，请缩小范围。'; return }
    ids.value = [...next]
    notice.value = ''
  }
  async function preflight(values: string[], linked = false) {
    if (locked.value) return
    const current = ++check
    preview.value = undefined
    previewBusy.value = true
    try {
      const result = await previewDelete(kind, applied, [...values], linked)
      if (current !== check) return
      preview.value = result
      return result
    } catch (cause) {
      if (current === check) error.value = cause instanceof Error ? cause.message : '核对删除范围失败。'
    } finally { if (current === check) previewBusy.value = false }
  }
  function reset() {
    searchInput.cancel()
    search.value = ''
    Object.assign(filters, defaults(), { per_page: filters.per_page })
    session.top = 0
  }
  watch(() => [filters.q, filters.platform, filters.stage, filters.collect, filters.scope, filters.prep, filters.sort, filters.per_page],
    () => { filters.page = 1; session.top = 0 }, { flush: 'sync' })
  watch(() => filters.page, () => { session.top = 0 }, { flush: 'sync' })
  watch(active, enabled => {
    if (!enabled) { invalidate(); searchInput.cancel() }
  }, { flush: 'sync' })
  watch(query, invalidate, { flush: 'sync' })
  watch([query, active], refresh, { immediate: true })
  onBeforeUnmount(invalidate)
  return { ...toRefs(filters), search, ids, rows, selected, counts, preparation, sources, total, error, notice, locked,
    pending, table, session, preview, previewBusy, preflight, toggle, reset, refresh, events: searchInput.events,
    confirmation: computed(() => preview.value && { version: preview.value.version, query: applied }) }
}
