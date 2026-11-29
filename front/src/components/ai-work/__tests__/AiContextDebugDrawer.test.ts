import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import AiContextDebugDrawer from '../AiContextDebugDrawer.vue'

const fetchConversationContextUsage = vi.fn()

vi.mock('@/api/aiWork', () => ({
  fetchConversationContextUsage: (...args: unknown[]) => fetchConversationContextUsage(...args),
}))

describe('AiContextDebugDrawer 开发者上下文面板', () => {
  beforeEach(() => {
    fetchConversationContextUsage.mockReset()
    HTMLDialogElement.prototype.showModal = vi.fn(function (this: HTMLDialogElement) {
      this.setAttribute('open', '')
    })
    HTMLDialogElement.prototype.close = vi.fn(function (this: HTMLDialogElement) {
      this.removeAttribute('open')
    })
  })

  it('打开后渲染窗口占用、成分构成、压缩记录与逐请求时间线', async () => {
    fetchConversationContextUsage.mockResolvedValue({
      ok: true,
      conversation_id: 'conversation_global_chat_demo',
      summary: {
        model_name: 'deepseek-flash',
        message_count: 18,
        request_count: 2,
        used_tokens: 96000,
        window_tokens: 200000,
        window_resolved: false,
        used_fraction: 0.48,
        latest_input_tokens: 96000,
        latest_cache_read_tokens: 90000,
        latest_cache_hit_rate: 0.9375,
        total_input_tokens: 150000,
        total_output_tokens: 3200,
        total_cache_read_tokens: 138000,
        total_cache_write_tokens: 0,
        overall_cache_hit_rate: 0.92,
        history_chars: 180000,
        compaction_count: 1,
      },
      breakdown: [
        { key: 'thinking', group: 'thinking', label: '模型思考', chars: 90000, share: 0.5, estimated_tokens: 48000 },
        { key: 'tool_return:run_code', group: 'tool_return', label: '工具结果 · run_code', chars: 54000, share: 0.3, estimated_tokens: 28800 },
        { key: 'system_instructions', group: 'system_instructions', label: '系统指令', chars: 36000, share: 0.2, estimated_tokens: 19200 },
      ],
      timeline: [
        {
          step: 1,
          message_index: 1,
          timestamp: '2026-11-29T03:36:00Z',
          model_name: 'deepseek-flash',
          input_tokens: 54000,
          output_tokens: 1200,
          cache_read_tokens: 48000,
          cache_write_tokens: 0,
          cache_hit_rate: 0.8889,
          history_chars: 90000,
          tool_calls: ['run_code'],
          top_items: [],
        },
        {
          step: 2,
          message_index: 3,
          timestamp: '2026-11-29T03:37:00Z',
          model_name: 'deepseek-flash',
          input_tokens: 96000,
          output_tokens: 2000,
          cache_read_tokens: 90000,
          cache_write_tokens: 0,
          cache_hit_rate: 0.9375,
          history_chars: 180000,
          tool_calls: ['draft_package_estimates_confirm'],
          top_items: [],
        },
      ],
      compactions: [
        {
          timestamp: '2026-11-29T03:36:30Z',
          tier: '阶段边界收口',
          strategy: 'StageBoundaryClosure',
          stage: '类目与禁售筛查 / 文案生成',
          before_tokens: 80000,
          after_tokens: 32000,
          reclaimed_tokens: 48000,
          replaced_range: [0, 8],
          detail: '收口已完成阶段',
        },
      ],
    })

    const wrapper = mount(AiContextDebugDrawer, {
      props: {
        open: true,
        conversationId: 'conversation_global_chat_demo',
        historyVersion: 5,
        liveUsage: { used_tokens: 100000, window_tokens: 200000, resolved: true, fraction: 0.5 },
      },
      attachTo: document.body,
    })
    await flushPromises()

    expect(fetchConversationContextUsage).toHaveBeenCalledWith('conversation_global_chat_demo', expect.any(AbortSignal))
    expect(document.body.textContent).toContain('50.0%')
    expect(document.body.textContent).toContain('模型思考')
    expect(document.body.textContent).toContain('阶段边界收口')
    expect(document.body.textContent).toContain('draft_package_estimates_confirm')
    wrapper.unmount()
  })

  it('新建未落库对话返回 404 CHAT_NOT_FOUND 时展示空态而非错误告警', async () => {
    fetchConversationContextUsage.mockRejectedValue(
      Object.assign(new Error('Pydantic 对话不存在。'), { status: 404, code: 'CHAT_NOT_FOUND' }),
    )

    const wrapper = mount(AiContextDebugDrawer, {
      props: {
        open: true,
        conversationId: 'conversation_global_chat_new',
        historyVersion: 0,
        liveUsage: null,
      },
      attachTo: document.body,
    })
    await flushPromises()

    expect(document.body.querySelector('[role="alert"]')).toBeNull()
    expect(document.body.querySelector('[data-testid="ai-context-debug-empty"]')?.textContent).toContain(
      '当前对话尚未产生模型请求',
    )
    wrapper.unmount()
  })
})
