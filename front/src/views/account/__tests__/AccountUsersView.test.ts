import { createPinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import { createAccountUser, listAccountUsers, setAccountUserOneBoundQuota, setAccountUserStatus, type AccountUser } from '@/api/accounts'
import { fetchOneBoundQuota } from '@/api/alibabaAuthorization'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import AccountUsersView from '../AccountUsersView.vue'

vi.mock('@/api/alibabaAuthorization', () => ({ fetchOneBoundQuota: vi.fn() }))
vi.mock('@/api/accounts', () => ({
  listAccountUsers: vi.fn(),
  createAccountUser: vi.fn(),
  resetAccountUserPassword: vi.fn(),
  setAccountUserStatus: vi.fn(),
  setAccountUserOneBoundQuota: vi.fn(),
}))

const admin: AccountUser = {
  id: 'admin-erp', email: 'admin@example.test', display_name: '初始管理员', role: 'admin', status: 'enabled', created_at: 0, updated_at: 0,
  onebound_quota: { configured: true, authorized: false, member_id: '', account_name: '', balance: null, shared_user_count: 0 },
}
const buyer: AccountUser = {
  id: 'user-b', email: 'b@example.test', display_name: '采购员乙', role: 'user', status: 'enabled', created_at: 0, updated_at: 0,
  onebound_quota: { configured: true, authorized: true, member_id: 'member-b', account_name: '1688买家乙', balance: 185, shared_user_count: 2 },
}

const counts = { enabled: 2, disabled: 0 }
beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(listAccountUsers).mockResolvedValue({
    items: [admin, buyer], counts,
    page: 1, total: 2, limit: 30,
  })
})

function mountView(pinia = createPinia()) {
  return mount(AccountUsersView, {
    global: { plugins: [pinia], stubs: { Teleport: true } },
  })
}

it('用户管理展示账号、万邦买家额度与账号管理操作', async () => {
  const wrapper = mountView()
  await flushPromises()
  const [adminRow, buyerRow] = wrapper.findAll('tbody tr')
  expect(vi.mocked(listAccountUsers).mock.calls).toEqual([[{ page: 1, q: '' }]])
  expect(wrapper.findAll('th').map(header => header.text())).toEqual(['用户信息', '角色', '状态', '万邦额度', '注册时间', '最近登录', '操作'])
  expect(adminRow.text()).toContain('管理员')
  expect(adminRow.text()).toContain('未授权')
  expect(adminRow.text()).toContain('暂无记录')
  expect(buyerRow.text()).toContain('185 次')
  expect(buyerRow.text()).toContain('1688买家乙')
  expect(buyerRow.text()).toContain('2 人共用')
  expect(buyerRow.findAll('button').map(button => button.text())).toEqual(['采购员乙', '调整额度', '详情'])
  expect(wrapper.find('select').exists()).toBe(false)
  wrapper.unmount()
})

it('管理员输入目标余额调整万邦额度并处理 409 冲突，遮罩拖出不关闭、正常遮罩点击关闭', async () => {
  vi.mocked(setAccountUserOneBoundQuota).mockResolvedValueOnce({
    ok: true, user_id: 'user-b', member_id: 'member-b', account_name: '1688买家乙',
    shared_user_count: 2, changed: true, previous_balance: 185, delta: 315, balance: 500,
  })
  const wrapper = mountView()
  await flushPromises()

  // 1) 打开弹窗，验证内容区拖出不关闭、正常遮罩点击关闭。
  await wrapper.findAll('button').find(button => button.text() === '调整额度')!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('当前共有 2 个 ERP 账号授权了同一个 1688 买家')
  const dialog = wrapper.get('dialog')
  const pointer = { isPrimary: true, button: 0, pointerId: 1 }
  await wrapper.get('[data-testid="quota-target-input"]').trigger('pointerdown', pointer)
  await dialog.trigger('pointerup', pointer)
  expect(wrapper.findComponent(WorkspaceDialog).props('open')).toBe(true)

  await dialog.trigger('pointerdown', pointer)
  await dialog.trigger('pointerup', pointer)
  await flushPromises()
  expect(wrapper.findComponent(WorkspaceDialog).props('open')).toBe(false)

  // 2) 重新打开并提交目标余额 500 + 备注。
  await wrapper.findAll('button').find(button => button.text() === '调整额度')!.trigger('click')
  await flushPromises()
  await wrapper.get('[data-testid="quota-target-input"]').setValue('500')
  await wrapper.get('[data-testid="quota-note-input"]').setValue('客服补发')
  expect(wrapper.text()).toContain('+315')
  vi.mocked(listAccountUsers).mockResolvedValueOnce({
    items: [admin, { ...buyer, onebound_quota: { ...buyer.onebound_quota!, balance: 500 } }], counts,
    page: 1, total: 2, limit: 30,
  })
  await wrapper.get('dialog form').trigger('submit')
  await flushPromises()
  expect(setAccountUserOneBoundQuota).toHaveBeenCalledWith({
    user_id: 'user-b', target_balance: 500, expected_balance: 185, expected_member_id: 'member-b', note: '客服补发',
  })
  expect(wrapper.findComponent(WorkspaceDialog).props('open')).toBe(false)
  expect(wrapper.text()).toContain('已将买家 1688买家乙 的万邦余额调整为 500 次（+315）')
  expect(wrapper.text()).toContain('500 次')

  // 3) 409 余额并发变更冲突：保留弹窗并刷新最新余额。
  await wrapper.findAll('button').find(button => button.text() === '调整额度')!.trigger('click')
  await flushPromises()
  await wrapper.get('[data-testid="quota-target-input"]').setValue('100')
  const conflict = Object.assign(new Error('该买家当前余额已变更为 520 次，请刷新后重新确认。'), { status: 409 })
  vi.mocked(setAccountUserOneBoundQuota).mockRejectedValueOnce(conflict)
  vi.mocked(listAccountUsers).mockResolvedValueOnce({
    items: [admin, { ...buyer, onebound_quota: { ...buyer.onebound_quota!, balance: 520 } }], counts,
    page: 1, total: 2, limit: 30,
  })
  await wrapper.get('dialog form').trigger('submit')
  await flushPromises()
  expect(wrapper.findComponent(WorkspaceDialog).props('open')).toBe(true)
  expect(wrapper.get('dialog [role="alert"]').text()).toContain('520 次')
  expect(wrapper.get('dialog').text()).toContain('当前余额：520 次')
  vi.mocked(setAccountUserOneBoundQuota).mockRejectedValueOnce(conflict)
  vi.mocked(listAccountUsers).mockResolvedValueOnce({
    items: [admin, { ...buyer, onebound_quota: { ...buyer.onebound_quota!, member_id: 'member-new' } }],
    page: 1, total: 2, limit: 30, counts,
  })
  await wrapper.get('dialog form').trigger('submit')
  await flushPromises()
  expect(wrapper.findComponent(WorkspaceDialog).props('open')).toBe(false)
  expect(wrapper.get('[role="alert"]').text()).toContain('请核对最新绑定')
  wrapper.unmount()
})

it('切换状态同时显示搜索范围内的用户数，返回时保留状态', async () => {
  const pinia = createPinia()
  const wrapper = mountView(pinia)
  await flushPromises()
  const tabs = wrapper.findAll('nav[aria-label="用户状态"] button')
  expect(tabs.map(tab => tab.text())).toEqual(['全部 2', '已启用 2', '已禁用 0'])
  vi.mocked(listAccountUsers).mockResolvedValueOnce({ items: [], page: 1, total: 0, limit: 30, counts })
  await tabs[2].trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('没有匹配的用户')
  wrapper.unmount()
  const next = mountView(pinia)
  await flushPromises()
  expect(listAccountUsers).toHaveBeenLastCalledWith({ page: 1, q: '', status: 'disabled' })
  next.unmount()
})

it('用户详情只读该买家的流水，拖出不关闭，点击遮罩关闭，禁用须确认', async () => {
  vi.mocked(fetchOneBoundQuota).mockResolvedValue({
    ok: true, configured: true, is_admin: true, active_provider: 'onebound', authorized: true, key: null, buyer: null, buyers: [],
    entries: [{ id: '1', member_id: 'member-b', kind: 'adjust', category: '', amount: 35, note: '活动补发', created: 100, ref: '' }],
  })
  const wrapper = mountView()
  await flushPromises()
  const row = wrapper.get('[data-row-key="user-b"]')
  await row.trigger('click')
  await flushPromises()
  expect(fetchOneBoundQuota).toHaveBeenCalledWith({ entry_member_id: 'member-b', entry_offset: 0, entry_limit: 11 })
  const drawer = 'dialog[data-variant="drawer"]'
  const backdrop = wrapper.get('[data-testid="workspace-dialog-backdrop"]')
  const pointer = { isPrimary: true, button: 0, pointerId: 1 }
  expect(wrapper.get(drawer).text()).toContain('活动补发')
  await wrapper.get(drawer + ' h3').trigger('pointerdown', pointer)
  await backdrop.trigger('pointerup', pointer)
  expect(wrapper.find(drawer).exists()).toBe(true)
  await backdrop.trigger('pointerdown', pointer)
  await backdrop.trigger('pointerup', pointer)
  await flushPromises()
  expect(wrapper.find(drawer).exists()).toBe(false)
  await row.trigger('click')
  await flushPromises()
  await wrapper.get(drawer).findAll('button').find(btn => btn.text() === '禁用用户')!.trigger('click')
  await flushPromises()
  expect(setAccountUserStatus).not.toHaveBeenCalled()
  const form = wrapper.get('dialog form')
  expect(form.text()).toContain('业务数据会保留')
  vi.mocked(setAccountUserStatus).mockRejectedValueOnce(new Error('禁用失败'))
  await form.trigger('submit')
  await flushPromises()
  expect(setAccountUserStatus).toHaveBeenCalledWith('user-b', 'disabled')
  expect(wrapper.get('dialog [role="alert"]').text()).toContain('禁用失败')
  wrapper.unmount()
})

it('创建弹窗只提交普通账号资料，成功后关闭并刷新用户和计数', async () => {
  const wrapper = mountView()
  await flushPromises()
  await wrapper.findAll('button').find(button => button.text() === '创建用户')!.trigger('click')
  await flushPromises()
  const form = wrapper.get('dialog form')
  expect(form.find('select').exists()).toBe(false)
  await form.get('input[autocomplete="off"]:not([type])').setValue(' 客服丙 ')
  await form.get('[type="email"]').setValue('c@example.test')
  await form.get('[type="password"]').setValue('test-password-for-user-c')
  vi.mocked(listAccountUsers).mockResolvedValueOnce({
    items: [admin, buyer, { ...buyer, id: 'c', display_name: '客服丙', email: 'c@example.test' }],
    counts: { enabled: 3, disabled: 0 }, page: 1, total: 3, limit: 30,
  })
  await form.trigger('submit')
  await flushPromises()
  expect(createAccountUser).toHaveBeenCalledWith({
    display_name: '客服丙', email: 'c@example.test', password: 'test-password-for-user-c',
  })
  expect(wrapper.find('dialog form').exists()).toBe(false)
  expect(wrapper.get('tbody').text()).toContain('客服丙')
  expect(wrapper.get('nav[aria-label="用户状态"]').text()).toContain('全部 3')
  wrapper.unmount()
})

it('账号搜索等待 300 毫秒，重置取消尚未生效的搜索', async () => {
  vi.useFakeTimers()
  const wrapper = mountView()
  try {
    await flushPromises()
    const input = wrapper.get('[aria-label="按邮箱或名称查询"]')
    await input.setValue('测试')
    await vi.advanceTimersByTimeAsync(299)
    expect(listAccountUsers).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(listAccountUsers).toHaveBeenLastCalledWith({page: 1, q: '测试'})
    await input.setValue('另一位')
    await wrapper.findAll('button').find(button => button.text() === '重置')!.trigger('click')
    await vi.advanceTimersByTimeAsync(301)
    expect(listAccountUsers).toHaveBeenLastCalledWith({page: 1, q: ''})
    expect(listAccountUsers).toHaveBeenCalledTimes(3)
  } finally {
    wrapper.unmount()
    vi.useRealTimers()
  }
})

it('返回时沿用生效搜索，失败保留条件，刷新后显示无匹配', async () => {
  const pinia = createPinia()
  const first = mountView(pinia)
  await flushPromises()
  await first.get('[aria-label="按邮箱或名称查询"]').setValue('不存在')
  await first.get('form').trigger('submit')
  await flushPromises()
  first.unmount()
  vi.mocked(listAccountUsers).mockRejectedValueOnce(new Error('读取中断'))
  const next = mountView(pinia)
  await flushPromises()
  expect(next.text()).toContain('读取中断')
  vi.mocked(listAccountUsers).mockResolvedValueOnce({ items: [], page: 1, total: 0, limit: 30, counts: { enabled: 0, disabled: 0 } })
  await next.get('button[aria-label="刷新列表"]').trigger('click')
  await flushPromises()
  expect(listAccountUsers).toHaveBeenLastCalledWith({ page: 1, q: '不存在' })
  expect(next.text()).toContain('没有匹配的用户')
  next.unmount()
})
