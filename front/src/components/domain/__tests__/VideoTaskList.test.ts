import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import * as api from '@/api/videoTasks'
import VideoTaskList from '../VideoTaskList.vue'

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})
const task = { task_id: 'a', draft_id: 'draft-1', status: 'waiting_desktop', step: 'ocr', preset: 'clean' }
const productId = 'ice'

it('区分等待、暂停与真实进度，控制只带商品和原任务编号', async () => {
  const load = vi.spyOn(api, 'videoTasks').mockResolvedValueOnce({ connected: false, more: false, items: [task,
    { ...task, task_id: 'b', preset: 'slideshow', status: 'waiting_images' }] })
    .mockResolvedValueOnce({ connected: true, more: false, items: [{ ...task, status: 'paused' }] })
    .mockResolvedValueOnce({ connected: true, more: false, items: [{ ...task, status: 'recognizing', progress: 27 }] })
    .mockResolvedValue({ connected: true, more: false, items: [{ ...task, status: 'cancelled' }] })
  const change = vi.spyOn(api, 'videoControl').mockResolvedValue({ ok: true })
  const wrapper = mount(VideoTaskList, { props: { productId } })
  const click = async (label: string) => {
    await wrapper.findAll('button').find(item => item.text() === label)!.trigger('click')
    await flushPromises()
  }
  await flushPromises()
  expect(wrapper.text()).toContain('等待本轮套图')
  expect(wrapper.text()).toContain('等待桌面客户端')
  expect(wrapper.text()).toContain('同一账号')
  expect(wrapper.find('progress').exists()).toBe(false)
  await click('暂停')
  await click('继续')
  expect(wrapper.get('progress').attributes('value')).toBe('27')
  await click('取消制作')
  expect(load).toHaveBeenCalledTimes(4)
  expect(change.mock.calls).toEqual(['pause', 'resume', 'cancel'].map(action => [productId, 'a', action]))
})

it('完成后展示待查时间、采用结果及可重开的工程，分页读取', async () => {
  vi.useFakeTimers()
  const load = vi.spyOn(api, 'videoTasks').mockResolvedValueOnce({ connected: true, more: false, items: [task] })
    .mockResolvedValueOnce({ connected: true, more: true, pool_revision: 'r2',
      pool_update: { updated_at: '2', video_pool: [] }, items: [{ ...task, status: 'review', video_id: 'v',
      project_id: 'project', reason: '需检查遮罩', adoption: 'pool_only', review_points: [{ time: 12.3, reason: '鞋底' }] }] })
    .mockResolvedValue({ connected: true, more: false, items: [{ ...task, status: 'completed', adoption: 'adopted',
      adopted_sku_ids: ['sku1', 'sku2'] }] })
  const wrapper = mount(VideoTaskList, { props: { productId } })
  await flushPromises()
  await vi.advanceTimersByTimeAsync(2500)
  expect(wrapper.text()).toContain('12.30 秒')
  expect(wrapper.text()).toContain('已保存到商品视频池')
  expect(wrapper.emitted('poolChange')?.length).toBe(1)
  await wrapper.findAll('button').find(item => item.text() === '继续编辑')!.trigger('click')
  expect(wrapper.emitted('edit')).toEqual([['project']])
  await wrapper.findAll('button').find(item => item.text() === '下一页')!.trigger('click')
  await flushPromises()
  expect(load).toHaveBeenLastCalledWith(productId, 5, 5, 'r2')
  expect(wrapper.text()).toContain('已采用到 2 个 SKU')
})

it.each([true, false])('手动成片跨轮询入池时同步一次，曾显示制作中 %s', async (reopened) => {
  vi.useFakeTimers()
  const manual = { ...task, draft_id: '', preset: 'upload' }
  const done = { ...manual, status: 'completed', video_id: 'new' }
  const update = { updated_at: '2', video_pool: [] }
  const load = vi.spyOn(api, 'videoTasks')
    .mockResolvedValueOnce({ connected: true, more: false, pool_revision: 'r1', items: reopened ? [manual] : [] })
    .mockResolvedValueOnce({ connected: true, more: false, pool_revision: 'r2', pool_update: update, items: [done] })
    .mockResolvedValue({ connected: true, more: false, pool_revision: 'r2', items: [done] })
  const wrapper = mount(VideoTaskList, { props: { productId } })
  await flushPromises()
  await vi.advanceTimersByTimeAsync(reopened ? 2500 : 15000)
  expect(load).toHaveBeenLastCalledWith(productId, 0, 5, 'r1')
  await vi.advanceTimersByTimeAsync(15000)
  expect(load).toHaveBeenLastCalledWith(productId, 0, 5, 'r2')
  expect(wrapper.emitted('poolChange')).toEqual([[update]])
  await wrapper.setProps({ productId: 'next' })
  expect(load).toHaveBeenLastCalledWith('next', 0, 5, undefined)
})

it('切换商品后丢弃旧的在途查询', async () => {
  let resolve!: (result: Awaited<ReturnType<typeof api.videoTasks>>) => void
  vi.spyOn(api, 'videoTasks').mockImplementationOnce(() => new Promise(done => { resolve = done }))
    .mockResolvedValue({ connected: true, more: false, items: [] })
  const wrapper = mount(VideoTaskList, { props: { productId } })
  await wrapper.setProps({ productId: 'new' })
  resolve({ connected: false, more: false, items: [task] })
  await flushPromises()
  expect(wrapper.find('section').exists()).toBe(false)
})
