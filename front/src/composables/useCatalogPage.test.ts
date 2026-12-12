// @vitest-environment jsdom
import { defineComponent } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { expect, it, vi } from 'vitest'
import { useCatalogPage } from './useCatalogPage'
import { readCatalogPage } from '@/api/workflow/catalogPage'

vi.mock('@/api/workflow/catalogPage', () => ({ readCatalogPage: vi.fn(), previewDelete: vi.fn() }))
it('只在最新成功回执后收窄跨页目标，恢复时核对失效项', async () => {
  setActivePinia(createPinia())
  const all = Array.from({length: 21}, (_, i) => String(i))
  const result = (ids: string[], page: number) => ({ items: ids.slice(0, 3), selected: ids, ids, page,
    total: 400, counts: {}, preparation: {}, sources: [], hidden: 8, invalid: 1 })
  const read = vi.mocked(readCatalogPage)
  read.mockImplementation(async (_, q, ids) => result(ids, Number(q.page)))
  let list!: ReturnType<typeof useCatalogPage<string>>
  const component = defineComponent({ setup() {
    list = useCatalogPage<string>('products', row => row, () => true)
    return () => null
  } })
  const first = mount(component)
  await flushPromises()
  list.toggle(all, true)
  list.page.value = 8
  await flushPromises()
  expect(list.ids.value).toEqual(all)
  first.unmount()
  read.mockResolvedValueOnce(result(all.slice(0, 20), 8))
  const second = mount(component)
  await flushPromises()
  expect(list.ids.value).toHaveLength(20)
  expect(list.page.value).toBe(8)
  read.mockRejectedValueOnce(new Error('查询失败'))
  list.platform.value = '1688'
  await flushPromises()
  expect(list.locked.value).toBe(true)
  expect(list.ids.value).toHaveLength(20)
  let resolve!: (value: unknown) => void
  read.mockReturnValueOnce(new Promise(done => { resolve = done }))
  const old = list.refresh()
  read.mockResolvedValueOnce(result(all.slice(0, 12), 1))
  await list.refresh()
  resolve(result([], 1))
  await old
  expect(list.selected.value).toEqual(all.slice(0, 12))
  list.reset()
  await flushPromises()
  expect(list.ids.value).toEqual(all.slice(0, 12))
  second.unmount()
})
