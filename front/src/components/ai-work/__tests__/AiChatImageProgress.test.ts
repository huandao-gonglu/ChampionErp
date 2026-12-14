import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import AiAssistantTurn from '../AiAssistantTurn.vue'
import { fetchImageBatchState, type ImageBatchState } from '@/api/imageBatches'
import { collectAiImageBatches } from '@/utils/aiImageBatches'
import type { AiUiPart } from '@/types/aiWork'

vi.mock('@/api/imageBatches', () => ({ fetchImageBatchState: vi.fn() }))
const fetchBatch = vi.mocked(fetchImageBatchState)
const preparePart = (id: string): AiUiPart => ({
  type: 'tool-draft_images_prepare', toolCallId: `prepare-${id}`, state: 'output-available',
  input: { draft_id: `draft-${id}` }, output: { batch_id: id, draft_id: `draft-${id}`, status: 'queued' },
} as AiUiPart)

function state(id: string, terminal = false): ImageBatchState {
  return {
    ok: true, image_preparation: null,
    image_batch: {
      conversation_id: id, product_id: 'p', draft_id: `draft-${id}`, prompt: '套图', created_at: '', updated_at: '',
      total: 2, completed: terminal ? 2 : 0, success: terminal ? 2 : 0, failed: 0,
      queued: terminal ? 0 : 1, running: terminal ? 0 : 1, terminal,
      items: ['running', 'queued'].map((status, index) => ({
        index, source_id: String(index), source_url: '', status: terminal ? 'success' : status as 'running' | 'queued',
        result_urls: terminal ? ['/file?path=result.png'] : [], error: '', outcome_unknown: false, started_at: '', finished_at: '',
      })),
    },
  }
}

beforeEach(() => { vi.useFakeTimers(); fetchBatch.mockReset() })
afterEach(() => { vi.clearAllTimers(); vi.useRealTimers() })

describe('主对话图片进度', () => {
  it('多草稿提交后立即展示进度，准备/等待去重，AI 回合结束仍刷新至终态', async () => {
    fetchBatch.mockImplementation(async id => state(id))
    const parts = [preparePart('a'), preparePart('b')]
    const wrapper = mount(AiAssistantTurn, { props: { parts, active: true } })
    await flushPromises()
    expect(wrapper.findAll('[data-testid="image-batch-progress"]')).toHaveLength(2)
    expect(wrapper.get('[data-testid="ai-turn-image-tasks"]').text()).toContain('处理中 1 张 · 排队中 1 张')
    await wrapper.setProps({ active: false, parts: [...parts, {
      type: 'tool-draft_images_wait', toolCallId: 'wait', state: 'input-available',
      input: { batches: [{ draft_id: 'draft-a', batch_id: 'a' }, { draft_id: 'draft-b', batch_id: 'b' }] },
    } as AiUiPart] })
    expect(wrapper.findAll('[data-testid="image-batch-progress"]')).toHaveLength(2)
    fetchBatch.mockImplementation(async id => state(id, true))
    await vi.advanceTimersByTimeAsync(1000)
    expect(wrapper.get('[data-testid="ai-turn-image-tasks"]').text()).toContain('成功 2 张')
    expect(fetchBatch).toHaveBeenCalledTimes(4)
    await vi.advanceTimersByTimeAsync(4000)
    expect(fetchBatch).toHaveBeenCalledTimes(4)
    const details = wrapper.get<HTMLDetailsElement>('[data-testid="ai-turn-image-tasks"] details')
    details.element.open = true
    await details.trigger('toggle')
    expect(wrapper.get('[data-testid="ai-turn-image-tasks"] a').text()).toBe('查看结果图')
    wrapper.unmount()
  })

  it('历史等待参数和脚本写回执可恢复批次，正文及其他工具的同名字段不被当作图片任务', () => {
    const parts = [
      { type: 'text', text: 'batch_id: fabricated' },
      { type: 'tool-product_read', toolCallId: 'read', state: 'output-available', output: { batch_id: 'unrelated' } },
      { type: 'tool-draft_images_wait', toolCallId: 'wait', state: 'output-available', input: { draft_id: 'd', batch_id: 'waited' }, output: {} },
      { type: 'tool-image_edit', toolCallId: 'edit', state: 'output-available', output: { ok: false, error: { details: { batch_id: 'failed-batch' } } } },
    ] as AiUiPart[]
    const batches = collectAiImageBatches(parts, [{
      tool_call_id: 'code__1', tool_name: 'draft_images_prepare', output: { batch_id: 'receipt', draft_id: 'd2', status: 'queued' },
    }])
    expect(batches.map(batch => batch.batchId)).toEqual(['waited', 'failed-batch', 'receipt'])
  })

  it('单图修图执行期间通过 liveImageBatches 实时展示进度，且忽略失败或不存在的 wait 参数', async () => {
    fetchBatch.mockImplementation(async id => state(id))
    const editRunning: AiUiPart = {
      type: 'tool-image_edit', toolCallId: 'edit-1', state: 'input-available', input: { product_id: 'p' },
    } as AiUiPart
    const invalidWaits: AiUiPart[] = [
      { type: 'tool-draft_images_wait', toolCallId: 'bad-1', state: 'output-error', input: { batch_id: 'ghost-err' }, errorText: '执行失败' } as AiUiPart,
      { type: 'tool-draft_images_wait', toolCallId: 'bad-2', state: 'output-available', input: { batch_id: 'ghost-404' }, output: { ok: false, error: { code: 'IMAGE_JOB_NOT_FOUND' } } } as AiUiPart,
    ]
    const wrapper = mount(AiAssistantTurn, {
      props: {
        parts: [editRunning, ...invalidWaits],
        active: true,
        liveImageBatches: { 'edit-1': [{ tool_call_id: 'edit-1', batch_id: 'ai_image_live', draft_id: 'draft-live' }] },
      },
    })
    await flushPromises()
    expect(wrapper.findAll('[data-testid="image-batch-progress"]')).toHaveLength(1)
    expect(wrapper.get('[data-testid="ai-turn-image-tasks"]').text()).toContain('处理中 1 张 · 排队中 1 张')
    // 完成后 output 带同一 batch_id，自动去重且不闪烁。
    await wrapper.setProps({
      parts: [{
        type: 'tool-image_edit', toolCallId: 'edit-1', state: 'output-available',
        input: { product_id: 'p' }, output: { batch_id: 'ai_image_live', draft_id: 'draft-live', status: 'completed' },
      } as AiUiPart],
      active: false,
      liveImageBatches: {},
    })
    expect(wrapper.findAll('[data-testid="image-batch-progress"]')).toHaveLength(1)
    wrapper.unmount()
  })
})
