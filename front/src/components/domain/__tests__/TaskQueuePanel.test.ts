import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import TaskQueuePanel from '../TaskQueuePanel.vue'
import styles from '@/style.css?inline'
import { checkTask, fetchTask, fetchTasks, retryPublishTask } from '@/api/taskQueue'
import { onlineAction, type OnlineJob } from '@/api/onlineProducts'
import type { BackendQueueTask } from '@/types/workflow.generated'

vi.mock('@/api/taskQueue', () => ({ checkTask: vi.fn(), fetchTask: vi.fn(), fetchTasks: vi.fn(), retryPublishTask: vi.fn() }))
vi.mock('@/api/onlineProducts', () => ({ onlineAction: vi.fn() }))
const task: BackendQueueTask = {
  id: 'publish:job-1:ozon', job_id: 'job-1', source: 'publish', origin: 'page', platform: 'ozon',
  account_id: 'store-1', operation: 'publish', title: '测试商品', target_id: 'product-1',
  status: 'waiting', business_status: 'pending_confirmation', created_at: '2026-10-30T10:00:00Z', updated_at: '2026-10-30T10:01:00Z',
  error: '', protection: '禁止重复发布', can_retry: false, can_check: true, confirmation: {
    state: 'waiting', checks_used: 1, checks_remaining: 9, requests_used: 2, requests_remaining: 78,
    last_checked_at: Date.now() / 1000 - 60, next_check_at: Date.now() / 1000 + 60, deadline_at: Date.now() / 1000 + 900, error: '',
  },
}
const detail = { ok: true, task, detail: { status: 'pending_confirmation', result: { task_id: 'remote-1' } } }
function render(props: { initialTaskId?: string; initialSource?: string } = {}, attachTo?: HTMLElement) {
  return mount(TaskQueuePanel, { props, attachTo, global: { stubs: { teleport: true, OnlineOperationRecovery: true } } })
}
let wrapper: ReturnType<typeof render>
beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  vi.useFakeTimers()
  Object.defineProperty(document, 'hidden', { configurable: true, value: false })
  vi.mocked(fetchTasks).mockResolvedValue({ ok: true, items: [task], total: 1, page: 1, accounts: ['store-1'] })
  vi.mocked(fetchTask).mockResolvedValue(detail)
})
afterEach(() => { wrapper?.unmount(); vi.clearAllMocks(); vi.useRealTimers() })

describe('统一任务队列', () => {
  it.each([403, 404])('定位目标返回 %i 时移除临时链接并恢复列表', async status => {
    vi.mocked(fetchTask).mockRejectedValueOnce(Object.assign(new Error('不可访问'), { status }))
    wrapper = render({ initialTaskId: task.id, initialSource: 'online' })
    await flushPromises()
    expect(wrapper.emitted('close-task')).toHaveLength(1)
    expect(wrapper.text()).toContain('任务已失效或无权访问')
    expect(fetchTasks).toHaveBeenCalled()
  })

  it('同排的搜索、下拉和日期控件保持等高，日期标签不拉伸相邻控件', async () => {
    const style = document.createElement('style')
    style.textContent = styles
    document.head.append(style)
    try {
      wrapper = render({}, document.body)
      await flushPromises()
      const group = wrapper.get('[aria-label="任务筛选"]')
      const fields = group.findAll('input, select')
      expect(getComputedStyle(group.get('.control-row').element).alignItems).toBe('center')
      expect(fields).toHaveLength(9)
      expect(group.findAll('label > .field-label, label > .sr-only')).toHaveLength(fields.length)
      expect(getComputedStyle(wrapper.get('[aria-label="刷新列表"]').element).minHeight).toBe('2.5rem')
      for (const field of fields) {
        const css = getComputedStyle(field.element)
        expect(css.height).toBe('2.5rem')
        expect(css.boxSizing).toBe('border-box')
      }
    } finally {
      style.remove()
    }
  })

  it('操作、店铺和起止日期可组合筛选，保留原有查询条件', async () => {
    wrapper = render()
    await flushPromises()
    await wrapper.get('button[aria-label="更多筛选"]').trigger('click')
    await wrapper.get('[aria-label="操作类型"]').setValue('publish')
    await wrapper.get('[aria-label="店铺"]').setValue('store-1')
    const [start, end] = wrapper.findAll('input[type="date"]')
    await start.setValue('2026-10-01')
    await end.setValue('2026-10-31')
    await vi.advanceTimersByTimeAsync(250)
    expect(fetchTasks).toHaveBeenLastCalledWith(expect.objectContaining({
      operation: 'publish', account_id: 'store-1', since: '2026-10-01', until: '2026-10-31',
    }))
  })

  it('通过任务链接进入时，列表返回晚于详情也只读取一次详情', async () => {
    let finish!: (value: Awaited<ReturnType<typeof fetchTasks>>) => void
    vi.mocked(fetchTasks).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    wrapper = render({ initialTaskId: task.id })
    await flushPromises()
    expect(fetchTask).toHaveBeenCalledOnce()
    finish({ ok: true, items: [task], total: 1, page: 1, accounts: [] })
    await flushPromises()
    expect(fetchTask).toHaveBeenCalledOnce()
  })

  it('已展开任务的后台详情较慢时，列表继续刷新且不重复请求详情', async () => {
    wrapper = render({ initialTaskId: task.id })
    await flushPromises()
    let finish!: (value: typeof detail) => void
    vi.mocked(fetchTask).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    await vi.advanceTimersByTimeAsync(10000)
    expect(fetchTasks).toHaveBeenCalledTimes(3)
    expect(fetchTask).toHaveBeenCalledTimes(2)
    finish(detail)
    await flushPromises()
  })

  it('已完成发布保留逐 SKU 内容警告且不显示失败', async () => {
    vi.mocked(fetchTask).mockResolvedValue({ ok: true, task: { ...task, status: 'completed', business_status: 'success' },
      detail: { result: { sku_results: [{ sku: 'SKU-1', status: 'published', result: {
        warnings: [{ message: 'Недопустимые символы', comment: '请使用俄文字母' }],
      } }] } } })
    wrapper = render({ initialTaskId: task.id })
    await flushPromises()
    const dialog = wrapper.get('dialog')
    expect(dialog.text()).toContain('已发布 1')
    expect(dialog.text()).toContain('失败 0')
    expect(dialog.text()).toContain('内容警告：Недопустимые символы：请使用俄文字母')
    expect(checkTask).not.toHaveBeenCalled()
    expect(retryPublishTask).not.toHaveBeenCalled()
  })

  it('显示平台在售及未完成的价格步骤，查询不会续提', async () => {
    const receipt = { ...detail, task: { ...task, status: 'needs_attention', can_retry: true }, detail: { attempts: 1,
      result: { sku_results: [{ sku: 'A', status: 'submission_paused', result: { checkpoint: {
        completed_steps: ['offer_mapping', 'campaign_offer'], evidence: { campaign_observation: { status: 'PUBLISHED' } },
      } } }] } } }
    vi.mocked(fetchTask).mockResolvedValue(receipt)
    vi.mocked(checkTask).mockResolvedValue({ ...receipt, checked: true, resolution: 'needs_attention' })
    wrapper = render({ initialTaskId: task.id })
    await flushPromises()
    const dialog = wrapper.get('dialog')
    expect(dialog.text()).toContain('平台在售 1')
    expect(dialog.text()).toContain('已提交商品资料、上架条件')
    expect(dialog.text()).toContain('待提交 1')
    await dialog.findAll('button').find(button => button.text() === '查询平台结果')!.trigger('click')
    await flushPromises()
    expect(checkTask).toHaveBeenCalledWith(task.id)
    expect(retryPublishTask).not.toHaveBeenCalled()
  })

  it('中断发布仅在点击后重试原任务，展示执行次数与逐项错误', async () => {
    const interrupted = { ...task, status: 'interrupted', business_status: 'interrupted', can_retry: true, confirmation: null }
    const stopped = { ok: true, task: interrupted, detail: { attempts: 1, result: { sku_results: [
      { sku: 'SKU-1', status: 'outcome_unknown', error: '库存提交失败（HTTP 500）' },
      { sku: 'SKU-2', status: 'pending_submission' },
    ] } } }
    vi.mocked(fetchTasks).mockResolvedValue({ ok: true, items: [interrupted], total: 1, page: 1, accounts: [] })
    vi.mocked(fetchTask).mockResolvedValue(stopped)
    wrapper = render({ initialTaskId: task.id })
    await flushPromises()
    expect(wrapper.get('dialog').text()).toContain('发布执行次数1')
    expect(wrapper.get('dialog').text()).toContain('手动重试次数0')
    expect(wrapper.get('dialog').text()).toContain('库存提交失败（HTTP 500）')
    expect(wrapper.get('dialog').text()).toContain('待提交')
    expect(wrapper.get('dialog').text()).toContain('待提交 1 · 结果未知 1')
    await vi.advanceTimersByTimeAsync(5000)
    expect(retryPublishTask).not.toHaveBeenCalled()
    expect(checkTask).not.toHaveBeenCalled()
    vi.mocked(fetchTask).mockResolvedValue({ ...stopped, detail: { ...stopped.detail, attempts: 2 } })
    await wrapper.findAll('button').find(button => button.text() === '继续提交未完成步骤')!.trigger('click')
    await flushPromises()
    expect(retryPublishTask).toHaveBeenCalledOnce()
    expect(retryPublishTask).toHaveBeenCalledWith(task.job_id, task.platform)
    expect(onlineAction).not.toHaveBeenCalled()
    expect(wrapper.get('dialog').text()).toContain('发布执行次数2')
    expect(wrapper.get('dialog').text()).toContain('手动重试次数1')
  })

  it('点击任务打开右侧抽屉，内部拖出不关闭，完整遮罩点击关闭并停止详情轮询', async () => {
    wrapper = render()
    await flushPromises()
    expect(wrapper.find('dialog').exists()).toBe(false)
    await wrapper.findAll('button').find(button => button.text() === '测试商品')!.trigger('click')
    await flushPromises()
    expect(wrapper.get('dialog').attributes()).toMatchObject({ 'data-variant': 'drawer', 'aria-modal': 'false' })
    expect(wrapper.get('dialog').text()).toContain('任务详情')
    const pointer = { isPrimary: true, button: 0, pointerId: 1 }
    const backdrop = wrapper.get('[data-testid="workspace-dialog-backdrop"]')
    await wrapper.get('dialog h2').trigger('pointerdown', pointer)
    await backdrop.trigger('pointerup', pointer)
    expect(wrapper.find('dialog').exists()).toBe(true)
    await backdrop.trigger('pointerdown', pointer)
    await backdrop.trigger('pointerup', pointer)
    expect(wrapper.find('dialog').exists()).toBe(false)
    expect(wrapper.emitted('close-task')).toEqual([[]])
    vi.mocked(fetchTask).mockClear()
    await vi.advanceTimersByTimeAsync(5000)
    await flushPromises()
    expect(fetchTask).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('测试商品')
  })

  it('关闭加载中的抽屉后忽略迟到详情，再次打开读取失败时可重试', async () => {
    let resolveDetail!: (value: typeof detail) => void
    vi.mocked(fetchTask).mockReturnValueOnce(new Promise(resolve => { resolveDetail = resolve }))
    wrapper = render()
    await flushPromises()
    await wrapper.findAll('button').find(button => button.text() === '测试商品')!.trigger('click')
    expect(wrapper.get('dialog').text()).toContain('正在读取任务详情')
    await wrapper.get('[aria-label="关闭任务详情"]').trigger('click')
    resolveDetail(detail)
    await flushPromises()
    expect(wrapper.find('dialog').exists()).toBe(false)
    vi.mocked(fetchTask).mockRejectedValueOnce(new Error('详情暂时不可用'))
    await wrapper.findAll('button').find(button => button.text() === '测试商品')!.trigger('click')
    await flushPromises()
    expect(wrapper.get('dialog [role="alert"]').text()).toContain('详情暂时不可用')
    await wrapper.get('dialog [role="alert"] button').trigger('click')
    await flushPromises()
    expect(wrapper.get('dialog').text()).toContain('禁止重复发布')
    expect(wrapper.find('dialog [role="alert"]').exists()).toBe(false)
  })

  it('查询提交期间阻止关闭，完成后支持 Escape 关闭', async () => {
    let resolveCheck!: (value: typeof detail & { checked: boolean; resolution: string }) => void
    vi.mocked(checkTask).mockReturnValueOnce(new Promise(resolve => { resolveCheck = resolve }))
    wrapper = render({ initialTaskId: task.id })
    await flushPromises()
    await wrapper.findAll('button').find(button => button.text() === '查询平台结果')!.trigger('click')
    expect(wrapper.get('[aria-label="关闭任务详情"]').attributes('disabled')).toBeDefined()
    const pointer = { isPrimary: true, button: 0, pointerId: 1 }
    const backdrop = wrapper.get('[data-testid="workspace-dialog-backdrop"]')
    await backdrop.trigger('pointerdown', pointer)
    await backdrop.trigger('pointerup', pointer)
    await wrapper.get('dialog').trigger('keydown', { key: 'Escape' })
    expect(wrapper.find('dialog').exists()).toBe(true)
    resolveCheck({ ...detail, checked: true, resolution: 'pending' })
    await flushPromises()
    await wrapper.get('dialog').trigger('keydown', { key: 'Escape' })
    expect(wrapper.find('dialog').exists()).toBe(false)
  })

  it('页面轮询只读本地任务，筛选来源和状态发送给列表接口', async () => {
    wrapper = render()
    await flushPromises()
    expect(wrapper.text()).toContain('等待结果')
    await wrapper.get('select[aria-label="业务来源"]').setValue('online')
    await wrapper.get('select[aria-label="状态"]').setValue('needs_attention')
    await vi.advanceTimersByTimeAsync(250)
    await flushPromises()
    expect(fetchTasks).toHaveBeenLastCalledWith(expect.objectContaining({ source: 'online', status: 'needs_attention', page: 1 }))
    await vi.advanceTimersByTimeAsync(5000)
    await flushPromises()
    expect(checkTask).not.toHaveBeenCalled()
  })

  it('显式查询更新原任务详情并展示查询计划', async () => {
    wrapper = render()
    await flushPromises()
    await wrapper.findAll('button').find(button => button.text() === '测试商品')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('自动查询剩余轮数')
    expect(wrapper.text()).toContain('自动确认截止时间')
    const completed = { ...detail, task: { ...task, status: 'completed', business_status: 'success' } }
    vi.mocked(checkTask).mockResolvedValue({ ...completed, checked: true, resolution: 'applied' })
    vi.mocked(fetchTask).mockResolvedValue(completed)
    await wrapper.findAll('button').find(button => button.text() === '查询平台结果')!.trigger('click')
    await flushPromises()
    expect(checkTask).toHaveBeenCalledOnce()
    expect(checkTask).toHaveBeenCalledWith(task.id)
    expect(wrapper.text()).toContain('已完成')
    expect(wrapper.text()).toContain('已查询，任务结果已更新')
  })

  it('显示需要处理和已结束未确认，保留在线修改的人工核对入口', async () => {
    const online = { ...task, id: 'online:change-1', job_id: 'change-1', source: 'online' as const, operation: 'price',
      status: 'needs_attention', business_status: 'needs_attention', confirmation: { ...task.confirmation!, state: 'needs_attention', error: '价格隔离', next_check_at: 0 } }
    vi.mocked(fetchTasks).mockResolvedValue({ ok: true, items: [online, { ...task, id: 'closed', title: '旧修改', status: 'closed_unconfirmed' }], total: 2, page: 1, accounts: ['store-1'] })
    vi.mocked(fetchTask).mockResolvedValue({ ok: true, task: online, detail: { id: 'change-1', status: 'needs_attention', request: {}, result: {} } })
    wrapper = render()
    await flushPromises()
    expect(wrapper.text()).toContain('已结束，未确认')
    await wrapper.findAll('button').find(button => button.text() === '测试商品')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('价格隔离')
    expect(wrapper.find('online-operation-recovery-stub').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('仅重试失败项')
    expect(checkTask).not.toHaveBeenCalled()
  })

  it('从在线商品入口直接选中当前列表之外的任务，只读取本地详情', async () => {
    const online: BackendQueueTask = { ...task, id: 'online:change-1', job_id: 'change-1', source: 'online', operation: 'price' }
    vi.mocked(fetchTasks).mockResolvedValue({ ok: true, items: [], total: 0, page: 1, accounts: [] })
    vi.mocked(fetchTask).mockResolvedValue({ ok: true, task: online, detail: { id: 'change-1', operation: 'price', request: {}, result: {} } })
    wrapper = render({ initialTaskId: online.id, initialSource: 'online' })
    await flushPromises()
    expect(fetchTasks).toHaveBeenCalledWith(expect.objectContaining({ source: 'online' }))
    expect(fetchTask).toHaveBeenCalledWith(online.id)
    expect(wrapper.get('dialog').text()).toContain('测试商品')
    expect(checkTask).not.toHaveBeenCalled()
    expect(onlineAction).not.toHaveBeenCalled()
  })

  it('同步任务展示进度与失败项，显式重试后选中新任务', async () => {
    const sync: BackendQueueTask = { ...task, id: 'online:sync-1', job_id: 'sync-1', source: 'online',
      operation: 'sync', title: '同步店铺商品', target_id: '*', status: 'partial', business_status: 'partial',
      protection: '', confirmation: null, can_retry: true, can_check: false }
    const syncJob: OnlineJob = { id: 'sync-1', operation: 'sync', platform: 'mercadolibre', status: 'partial',
      created_at: '', updated_at: '', target_id: '*', request: {},
      result: { completed: 2, failed: 1, discovered: 3, items: [{ remote_id: 'SKU-3', status: 'failed', error: '商品详情读取失败' }] } }
    const retried: BackendQueueTask = { ...sync, id: 'online:sync-2', job_id: 'sync-2', status: 'queued', business_status: 'queued', can_retry: false }
    const newJob: OnlineJob = { ...syncJob, id: 'sync-2', status: 'queued', result: {} }
    vi.mocked(fetchTasks).mockResolvedValue({ ok: true, items: [sync], total: 1, page: 1, accounts: [] })
    vi.mocked(fetchTask).mockImplementation(async id => ({ ok: true, task: id === sync.id ? sync : retried, detail: { ...(id === sync.id ? syncJob : newJob) } }))
    vi.mocked(onlineAction).mockResolvedValue(newJob)
    wrapper = render({ initialTaskId: sync.id })
    await flushPromises()
    expect(wrapper.get('dialog').text()).toContain('已发现 3 件 · 成功 2 件 · 失败 1 件')
    expect(wrapper.get('dialog').text()).toContain('SKU-3：商品详情读取失败')
    expect(wrapper.find('online-operation-recovery-stub').exists()).toBe(false)
    expect(wrapper.get('dialog').text()).not.toContain('查询平台结果')
    expect(onlineAction).not.toHaveBeenCalled()
    await wrapper.findAll('button').find(button => button.text() === '仅重试失败项')!.trigger('click')
    await flushPromises()
    expect(onlineAction).toHaveBeenCalledWith('retry', { job_id: 'sync-1', idempotency_key: expect.any(String) })
    expect(fetchTask).toHaveBeenLastCalledWith(retried.id)
    expect(wrapper.get('dialog').text()).toContain('sync-2')
    expect(wrapper.text()).toContain('重试任务已入队')
    expect(checkTask).not.toHaveBeenCalled()
  })

  it('自动预算耗尽后仍允许显式人工查询，页面轮询不重新启动查询', async () => {
    const expired = { ...task, status: 'needs_attention', confirmation: { ...task.confirmation!,
      state: 'needs_attention', checks_remaining: 0, requests_remaining: 0, deadline_at: Date.now() / 1000 - 60, next_check_at: 0 } }
    const expiredDetail = { ...detail, task: expired }
    vi.mocked(fetchTasks).mockResolvedValue({ ok: true, items: [expired], total: 1, page: 1, accounts: ['store-1'] })
    vi.mocked(fetchTask).mockResolvedValue(expiredDetail)
    vi.mocked(checkTask).mockResolvedValue({ ...expiredDetail, checked: true, resolution: 'pending' })
    wrapper = render()
    await flushPromises()
    await wrapper.findAll('button').find(button => button.text() === '测试商品')!.trigger('click')
    await flushPromises()
    const query = wrapper.findAll('button').find(button => button.text() === '查询平台结果')
    expect(query).toBeDefined()
    await query!.trigger('click')
    await flushPromises()
    expect(checkTask).toHaveBeenCalledOnce()
    await vi.advanceTimersByTimeAsync(5000)
    await flushPromises()
    expect(checkTask).toHaveBeenCalledOnce()
  })
})

describe('列表查询节奏和会话恢复', () => {
  it('搜索停输 300ms 生效，回车立即提交且不重复，清空立即生效', async () => {
    wrapper = render(); await flushPromises()
    const input = wrapper.get('input[aria-label="搜索任务号或商品"]')
    await input.setValue('商品')
    await vi.advanceTimersByTimeAsync(299)
    expect(fetchTasks).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(fetchTasks).toHaveBeenLastCalledWith(expect.objectContaining({ q: '商品' }))
    await input.setValue('新商品')
    await input.trigger('keydown', { key: 'Enter' }); await flushPromises()
    const count = vi.mocked(fetchTasks).mock.calls.length
    await vi.advanceTimersByTimeAsync(300)
    expect(fetchTasks).toHaveBeenCalledTimes(count)
    await input.setValue(''); await flushPromises()
    expect(fetchTasks).toHaveBeenLastCalledWith(expect.objectContaining({ q: '' }))
  })

  it('中文组合输入不查询，组合结束后才计时', async () => {
    wrapper = render(); await flushPromises()
    const input = wrapper.get('input[aria-label="搜索任务号或商品"]')
    await input.trigger('compositionstart')
    await input.setValue('商品'); await vi.advanceTimersByTimeAsync(400)
    expect(fetchTasks).toHaveBeenCalledTimes(1)
    await input.trigger('compositionend'); await vi.advanceTimersByTimeAsync(299)
    expect(fetchTasks).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(fetchTasks).toHaveBeenLastCalledWith(expect.objectContaining({ q: '商品' }))
  })

  it('轮询不提前读取输入，新查询不被未完成的轮询吞掉，迟到错误无效', async () => {
    wrapper = render(); await flushPromises()
    await vi.advanceTimersByTimeAsync(4800)
    let rejectOld!: (error: Error) => void
    vi.mocked(fetchTasks).mockReturnValueOnce(new Promise((_, reject) => { rejectOld = reject }))
    await wrapper.get('input[aria-label="搜索任务号或商品"]').setValue('新条件')
    await vi.advanceTimersByTimeAsync(200)
    expect(fetchTasks).toHaveBeenLastCalledWith(expect.objectContaining({ q: '' }))
    await vi.advanceTimersByTimeAsync(100)
    expect(fetchTasks).toHaveBeenLastCalledWith(expect.objectContaining({ q: '新条件' }))
    rejectOld(new Error('过期请求失败')); await flushPromises()
    expect(wrapper.text()).not.toContain('过期请求失败')
  })

  it('离开停止轮询，重新挂载恢复页码和生效条件，重新读取列表', async () => {
    vi.mocked(fetchTasks).mockResolvedValue({ ok: true, items: [task], total: 100, page: 1, accounts: [] })
    wrapper = render(); await flushPromises()
    await wrapper.get('[aria-label="业务来源"]').setValue('publish'); await flushPromises()
    await wrapper.findAll('button').find(b => b.text() === '下一页')!.trigger('click'); await flushPromises()
    wrapper.unmount(); vi.mocked(fetchTasks).mockClear()
    await vi.advanceTimersByTimeAsync(6000)
    expect(fetchTasks).not.toHaveBeenCalled()
    wrapper = render(); await flushPromises()
    expect(fetchTasks).toHaveBeenLastCalledWith(expect.objectContaining({ source: 'publish', page: 2 }))
  })

  it('显式链接覆盖来源，关闭后恢复原来源和分页，同页改目标直接读取', async () => {
    vi.mocked(fetchTasks).mockResolvedValue({ ok: true, items: [task], total: 100, page: 1, accounts: [] })
    wrapper = render(); await flushPromises()
    await wrapper.get('[aria-label="业务来源"]').setValue('publish'); await flushPromises()
    await wrapper.findAll('button').find(b => b.text() === '下一页')!.trigger('click'); await flushPromises()
    await wrapper.findAll('button').find(b => b.text() === '下一页')!.trigger('click'); await flushPromises()
    await wrapper.setProps({ initialTaskId: 'online:first', initialSource: 'online' }); await flushPromises()
    expect(fetchTask).toHaveBeenLastCalledWith('online:first')
    await wrapper.setProps({ initialTaskId: 'online:second' }); await flushPromises()
    expect(fetchTask).toHaveBeenLastCalledWith('online:second')
    await wrapper.get('[aria-label="关闭任务详情"]').trigger('click'); await flushPromises()
    expect(fetchTasks).toHaveBeenLastCalledWith(expect.objectContaining({ source: 'publish', page: 3 }))
  })

  it('重置保留列表可操作，刷新失败保留旧行并提供重试', async () => {
    wrapper = render(); await flushPromises()
    await wrapper.get('[aria-label="状态"]').setValue('waiting'); await flushPromises()
    await wrapper.findAll('button').find(b => b.text() === '重置')!.trigger('click'); await flushPromises()
    expect(fetchTasks).toHaveBeenLastCalledWith(expect.objectContaining({ status: '', page: 1 }))
    vi.mocked(fetchTasks).mockRejectedValueOnce(new Error('暂时不可用'))
    await wrapper.get('[aria-label="刷新列表"]').trigger('click'); await flushPromises()
    expect(wrapper.text()).toContain('测试商品')
    expect(wrapper.get('[role="alert"]').text()).toContain('重试')
  })

  it('输入防抖未生效前离开页面，再次挂载时搜索框回正为已生效条件', async () => {
    wrapper = render(); await flushPromises()
    const input = wrapper.get('input[aria-label="搜索任务号或商品"]')
    await input.setValue('未提交词')
    // 未满 300ms 即卸载，applied.q 仍为 ''。
    wrapper.unmount()
    wrapper = render(); await flushPromises()
    expect((wrapper.get('input[aria-label="搜索任务号或商品"]').element as HTMLInputElement).value).toBe('')
    expect(fetchTasks).toHaveBeenLastCalledWith(expect.objectContaining({ q: '' }))
  })
})
