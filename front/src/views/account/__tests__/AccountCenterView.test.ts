import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import { accountDevices, changeDisplayName, listAdminEvents, logoutOtherDevices } from '@/api/accounts'
import { useAccountStore } from '@/stores/account'
import AccountCenterView from '../AccountCenterView.vue'

const route = vi.hoisted(() => ({ query: { account_section: '' } }))
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => ({}) }))
vi.mock('@/api/accounts', () => ({
  accountDevices: vi.fn(), changeDisplayName: vi.fn(), listAdminEvents: vi.fn(), logoutOtherDevices: vi.fn(),
}))
const current = { device: '桌面客户端', created_at: 100, is_current: true }
function render() {
  return mount(AccountCenterView, { global: { stubs: { Teleport: true, NewAPIAccount: true } } })
}
beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
  useAccountStore().user = { id: 'a', email: 'a@example.test', display_name: '甲', role: 'user', status: 'enabled', created_at: 1, updated_at: 1 }
  vi.mocked(accountDevices).mockResolvedValue([current, { device: '旧浏览器', created_at: 10, is_current: false }])
  route.query.account_section = 'events'
})

it('普通用户只能进入个人资料，修改名称后更新账号，退出其他设备保留当前登录', async () => {
  const view = render()
  await flushPromises()
  expect(view.find('[role="tablist"]').exists()).toBe(false)
  expect(listAdminEvents).not.toHaveBeenCalled()
  const button = (label: string) => view.findAll('button').find(item => item.text() === label)!
  await button('修改显示名称').trigger('click')
  vi.mocked(changeDisplayName).mockResolvedValue({ ...useAccountStore().user!, display_name: '乙' })
  await view.get('dialog input').setValue(' 乙 ')
  await view.get('dialog form').trigger('submit')
  await flushPromises()
  expect(changeDisplayName).toHaveBeenCalledWith('乙')
  expect(useAccountStore().user?.display_name).toBe('乙')
  expect(view.text()).toContain('旧浏览器')
  await button('退出其他设备').trigger('click')
  expect(logoutOtherDevices).not.toHaveBeenCalled()
  vi.mocked(logoutOtherDevices).mockResolvedValue({ count: 1, newapi_sync_pending: false })
  vi.mocked(accountDevices).mockResolvedValue([current])
  await view.get('dialog form').trigger('submit')
  await flushPromises()
  expect(logoutOtherDevices).toHaveBeenCalledOnce()
  expect(view.text()).not.toContain('旧浏览器')
  expect(view.text()).toContain('当前登录')
  expect(button('退出其他设备').element.disabled).toBe(true)
  view.unmount()
})

it('管理员按本地自然日、操作人、目标和类型筛选，翻页沿用已提交条件', async () => {
  useAccountStore().user!.role = 'admin'
  vi.mocked(listAdminEvents).mockResolvedValue({
    items: [{ id: 2, action: 'quota', actor_name: '甲', actor_email: 'a@example.test', target_name: '乙',
      target_email: 'b@example.test', created_at: 100, detail: '买家 B，10 → 100 次' }],
    total: 31, limit: 30, page: 1,
  })
  const view = render()
  await flushPromises()
  expect(view.findAll('[role="tab"]').map(tab => tab.text())).toEqual(['我的账号', '用户管理', '操作记录'])
  expect(accountDevices).not.toHaveBeenCalled()
  expect(view.get('tbody').text()).toContain('买家 B，10 → 100 次')
  await view.get('[aria-label="操作人"]').setValue(' 甲 ')
  await view.get('[aria-label="目标用户"]').setValue('乙')
  await view.get('[aria-label="操作类型"]').setValue('quota')
  await view.get('[aria-label="开始日期"]').setValue('2026-12-12')
  await view.get('[aria-label="结束日期"]').setValue('2026-12-12')
  await view.get('form').trigger('submit')
  await flushPromises()
  const filters = { actor: '甲', target: '乙', action: 'quota', start: new Date(2026, 11, 12).getTime() / 1000, end: new Date(2026, 11, 13).getTime() / 1000 }
  expect(listAdminEvents).toHaveBeenLastCalledWith({ page: 1, ...filters })
  await view.get('[aria-label="目标用户"]').setValue('新条件')
  await view.findAll('button').find(btn => btn.text() === '下一页')!.trigger('click')
  await flushPromises()
  expect(listAdminEvents).toHaveBeenLastCalledWith({ page: 2, ...filters })
  view.unmount()
})
