import { flushPromises, shallowMount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import * as handoffApi from '@/api/desktopHandoff'
import { useWorkflowStore } from '@/stores/workflow'
import { useWorkflowActivityStore } from '@/stores/workflow/activity'
import { useWorkflowCollectionStore } from '@/stores/workflow/collection'
import { receivedDesktopHandoff, type DesktopWorkflowState } from '@/utils/desktopHandoff'
import { workflowNavItems } from '@/constants/navigation'
import WorkflowView from '../WorkflowView.vue'

beforeEach(() => {
  vi.spyOn(window, 'matchMedia').mockImplementation(query => ({
    matches: false, media: query, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  }))
  vi.spyOn(handoffApi, 'confirmDesktopHandoff').mockResolvedValue(undefined)
  vi.stubGlobal('championDesktop', { localOperations: true })
})
afterEach(() => {
  receivedDesktopHandoff.value = null
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function setup(
  state: DesktopWorkflowState,
  { busy = false, routeTarget = '/?tab=library&library_tab=uncollected', handoffTarget = routeTarget }: {
    busy?: boolean
    routeTarget?: string
    handoffTarget?: string
  } = {},
) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const workflow = useWorkflowStore()
  const collection = useWorkflowCollectionStore()
  const activity = useWorkflowActivityStore()
  activity.loading = busy
  vi.spyOn(workflow, 'loadState').mockResolvedValue(undefined)
  vi.spyOn(workflow, 'hydrateTab').mockResolvedValue(undefined)
  const batch = vi.spyOn(collection, 'runLinks').mockResolvedValue(undefined)
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', name: 'WorkflowHome', component: WorkflowView },
  ] })
  await router.push(routeTarget)
  receivedDesktopHandoff.value = { requestId: 'collect-request', target: handoffTarget, state: { workflow: state } }
  const wrapper = shallowMount(WorkflowView, {
    global: { plugins: [pinia, router], stubs: { AppSidebar: false } },
  })
  await flushPromises()
  return { wrapper, workflow, collection, activity, batch }
}

it('已打开的客户端忙碌时等待，空闲后仅采集网页指定的重试项（兼容旧 /?tab=collect 与新入口）', async () => {
  const targets = [{ id: 'link-to-retry', revision: 4 }]
  const { wrapper, activity, batch } = await setup(
    { collectAction: { type: 'batch', targets } },
    { busy: true, routeTarget: '/?tab=library&library_tab=uncollected', handoffTarget: '/?tab=collect' },
  )
  try {
    expect(batch).not.toHaveBeenCalled()
    expect(handoffApi.confirmDesktopHandoff).not.toHaveBeenCalled()
    activity.loading = false
    await flushPromises()
    expect(batch).toHaveBeenCalledOnce()
    expect(batch).toHaveBeenCalledWith(targets)
  } finally { wrapper.unmount() }
})

it('只恢复采集箱未采集页面时不自动执行，旧 /?tab=collect 路由定位到采集箱', async () => {
  const { wrapper, batch } = await setup(
    { collect: { mode: 'browser', productUrl: '', platform: 'unknown' } },
    { routeTarget: '/?tab=collect', handoffTarget: '/?tab=collect' },
  )
  try {
    expect(handoffApi.confirmDesktopHandoff).toHaveBeenCalledOnce()
    expect(batch).not.toHaveBeenCalled()
    expect(workflowNavItems.some(item => item.key === 'collect')).toBe(false)
    expect(wrapper.get('aside [aria-current="page"]').text()).toContain('采集箱')
  } finally { wrapper.unmount() }
})

it('侧边栏采集箱角标随未采集链接状态动态变色与展示', async () => {
  const { wrapper, collection } = await setup({})
  try {
    expect(wrapper.find('[data-testid="sidebar-nav-badge"]').exists()).toBe(false)
    collection.links = [
      { id: '1', revision: 1, url: 'https://detail.1688.com/offer/1.html', mode: 'browser', platform: '1688', status: 'pending', createdAt: '2026-12-15T08:00:00Z', updatedAt: '2026-12-15T08:00:00Z' },
      { id: '2', revision: 1, url: 'https://detail.1688.com/offer/2.html', mode: 'browser', platform: '1688', status: 'success', productId: 'p-1', createdAt: '2026-12-15T08:00:00Z', updatedAt: '2026-12-15T08:00:00Z' },
    ]
    await flushPromises()
    expect(wrapper.get('[data-testid="sidebar-nav-badge"]').text()).toBe('1')
    collection.links = [
      { id: '1', revision: 2, url: 'https://detail.1688.com/offer/1.html', mode: 'browser', platform: '1688', status: 'waiting_verification', createdAt: '2026-12-15T08:00:00Z', updatedAt: '2026-12-15T08:00:00Z' },
    ]
    await flushPromises()
    expect(wrapper.get('[data-testid="sidebar-nav-badge"]').text()).toBe('待验证')
  } finally { wrapper.unmount() }
})
