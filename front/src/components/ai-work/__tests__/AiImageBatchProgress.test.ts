import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import AiImageBatchProgress from '../AiImageBatchProgress.vue'
import { fetchImageBatchState, type ImageBatchSnapshot } from '@/api/imageBatches'

vi.mock('@/api/imageBatches', () => ({ fetchImageBatchState: vi.fn() }))
const fetchBatch = vi.mocked(fetchImageBatchState)
const state = (image_batch: ImageBatchSnapshot | null) => ({ ok: true, image_batch, image_preparation: null })

function snapshot(id = 'conversation_batch'): ImageBatchSnapshot {
  return {
    draft_id: '',
    conversation_id: id, product_id: 'p', prompt: '翻译成俄语', created_at: '', updated_at: '',
    total: 4, completed: 2, success: 1, failed: 1, running: 1, queued: 1, terminal: false,
    items: ['success', 'failed', 'running', 'queued'].map((state, index) => ({
      index, source_id: String(index), source_url: `/file?path=source-${index}.png`,
      status: state as ImageBatchSnapshot['items'][number]['status'],
      result_urls: index === 0 ? ['/file?path=result.png'] : [],
      error: index === 1 ? '图片服务返回 HTTP 502。' : '', outcome_unknown: false,
      started_at: '', finished_at: '',
    })),
  }
}

beforeEach(() => { vi.useFakeTimers(); fetchBatch.mockReset() })
afterEach(() => { vi.clearAllTimers(); vi.useRealTimers() })

describe('图片批次展示', () => {
  it('恢复完整逐张记录，并在没有前台 Chat 时继续刷新未完成批次', async () => {
    fetchBatch.mockResolvedValue(state(snapshot()))
    const wrapper = mount(AiImageBatchProgress, { props: { conversationId: 'conversation_batch' } })
    await flushPromises()
    expect(wrapper.text()).toContain('已处理 2 / 4 张')
    expect(wrapper.text()).toContain('成功 1 张 · 失败 1 张')
    expect(wrapper.text()).toContain('HTTP 502')
    expect(wrapper.findAll('li').map(row => row.attributes('data-status'))).toEqual(['success', 'failed', 'running', 'queued'])
    expect(wrapper.get('[data-status="queued"]').text()).toContain('○')
    expect(wrapper.get('[data-status="queued"]').text()).not.toContain('✓')
    expect(wrapper.get('a[href="/file?path=result.png"]').text()).toBe('查看结果图')
    await vi.advanceTimersByTimeAsync(1000)
    expect(fetchBatch).toHaveBeenCalledTimes(2)
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(3000)
    expect(fetchBatch).toHaveBeenCalledTimes(2)
  })

  it('完成批次停止轮询，切换会话时丢弃旧请求结果', async () => {
    let resolveOld!: (value: ReturnType<typeof state>) => void
    fetchBatch.mockReturnValueOnce(new Promise(resolve => { resolveOld = resolve }))
    const wrapper = mount(AiImageBatchProgress, { props: { conversationId: 'conversation_old' } })
    fetchBatch.mockResolvedValue(state({ ...snapshot('conversation_new'), terminal: true }))
    await wrapper.setProps({ conversationId: 'conversation_new' })
    await flushPromises()
    resolveOld(state(snapshot('conversation_old')))
    await flushPromises()
    expect(wrapper.text()).toContain('处理结束')
    expect(wrapper.emitted('change')?.at(-1)?.[0]).toMatchObject({ conversation_id: 'conversation_new' })
    await vi.advanceTimersByTimeAsync(5000)
    expect(fetchBatch).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('不存在批次时只查询一次，危险图片链接不渲染', async () => {
    fetchBatch.mockResolvedValue(state(null))
    const wrapper = mount(AiImageBatchProgress, { props: { conversationId: 'conversation_other' } })
    await flushPromises()
    await vi.advanceTimersByTimeAsync(5000)
    expect(fetchBatch).toHaveBeenCalledTimes(1)
    const value = snapshot('conversation_new')
    value.items[0].source_url = 'javascript:alert(1)'
    value.items[0].result_urls = ['//evil.example/a', 'javascript:alert(1)']
    fetchBatch.mockResolvedValue(state(value))
    await wrapper.setProps({ conversationId: 'conversation_new' })
    await flushPromises()
    expect(wrapper.get('li').findAll('a')).toHaveLength(0)
    wrapper.unmount()
  })

  it('未建逐图批次时展示准备数量，预检失败后展示原因并停止轮询', async () => {
    const preparation = { batch_id: 'prep', draft_id: 'd', status: 'queued' as const, planned_count: 6, message: '已提交' }
    fetchBatch.mockResolvedValue({ ...state(null), image_preparation: preparation })
    const wrapper = mount(AiImageBatchProgress, { props: { conversationId: 'prep', active: true, collapsible: true } })
    await flushPromises()
    expect(wrapper.text()).toContain('待生成 6 张')
    fetchBatch.mockResolvedValue({ ...state(null), image_preparation: { ...preparation, status: 'failed' as const, message: '图片通道连接失败，图片尚未发送。' } })
    await vi.advanceTimersByTimeAsync(1000)
    expect(wrapper.text()).toContain('图片通道连接失败')
    await vi.advanceTimersByTimeAsync(5000)
    expect(fetchBatch).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('读取失败仍显示错误并重试，恢复后可展开逐图结果', async () => {
    fetchBatch.mockRejectedValueOnce(new Error('连接中断'))
    const wrapper = mount(AiImageBatchProgress, { props: { conversationId: 'conversation_batch', collapsible: true } })
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('连接中断')
    fetchBatch.mockResolvedValue(state(snapshot()))
    await vi.advanceTimersByTimeAsync(3000)
    expect(wrapper.text()).toContain('处理中 1 张 · 排队中 1 张')
    expect(wrapper.find('li').exists()).toBe(false)
    const details = wrapper.get('details')
    details.element.open = true
    await details.trigger('toggle')
    expect(wrapper.findAll('li')).toHaveLength(4)
    wrapper.unmount()
  })

  it('非折叠模式从未加载到批次时不显示错误条且停止重试；折叠模式空批次达到上限后停止轮询并隐藏', async () => {
    fetchBatch.mockRejectedValueOnce(new Error('网络错误'))
    const topBar = mount(AiImageBatchProgress, { props: { conversationId: 'conv-never-had-batch' } })
    await flushPromises()
    expect(topBar.find('[data-testid="image-batch-progress"]').exists()).toBe(false)
    await vi.advanceTimersByTimeAsync(10000)
    expect(fetchBatch).toHaveBeenCalledTimes(1)
    topBar.unmount()

    fetchBatch.mockReset()
    fetchBatch.mockResolvedValue(state(null))
    const card = mount(AiImageBatchProgress, { props: { conversationId: 'ghost', active: true, collapsible: true } })
    await flushPromises()
    await vi.advanceTimersByTimeAsync(20000)
    expect(fetchBatch).toHaveBeenCalledTimes(15)
    expect(card.find('[data-testid="image-batch-progress"]').exists()).toBe(false)
    card.unmount()
  })
})
