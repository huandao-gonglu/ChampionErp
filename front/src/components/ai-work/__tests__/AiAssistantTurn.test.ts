import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import AiAssistantTurn from '../AiAssistantTurn.vue'

afterEach(() => vi.unstubAllGlobals())

describe('AiAssistantTurn 的正文标签展示', () => {
  it('复制回复仅包含明确的答复，不包含折叠的思考', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { clipboard: { writeText } })
    const wrapper = mount(AiAssistantTurn, { props: {
      parts: [{ type: 'text', text: '<think>内部分析</think>答复内容' }],
    } })
    await wrapper.get('button').trigger('click')
    expect(writeText).toHaveBeenCalledWith('答复内容')
    wrapper.unmount()
  })

  it('未分开的回复保留在折叠块，不提供误导性的正文复制', () => {
    const wrapper = mount(AiAssistantTurn, { props: {
      parts: [{ type: 'text', text: '<think>分析和答复混在一起' }],
    } })
    expect(wrapper.get<HTMLDetailsElement>('[data-testid="ai-part-unseparated"]').element.open).toBe(false)
    expect(wrapper.find('button').exists()).toBe(false)
    wrapper.unmount()
  })

  it('仅收到折叠内容时继续显示执行进度', () => {
    const wrapper = mount(AiAssistantTurn, { props: {
      active: true, parts: [{ type: 'text', text: '<think>分析中', state: 'streaming' }],
    } })
    expect(wrapper.find('[data-testid="ai-turn-progress"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="ai-part-text"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('奔跑小鹿作为底部唯一活跃锚点全程常驻，随思考、工具、流式回复与停滞切换步态，完成后收起', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-27T08:00:00Z'))
    const wrapper = mount(AiAssistantTurn, { props: { active: true, parts: [] } })
    try {
      const progress = () => wrapper.get('[data-testid="ai-turn-progress"]')
      const deer = () => progress().get('[data-testid="ai-running-deer"]')
      expect(wrapper.findAll('[data-testid="ai-running-deer"]')).toHaveLength(1)
      expect(wrapper.get('[data-testid="ai-turn-status"]').text()).toBe('正在思考…')
      expect(deer().get('svg').attributes('viewBox')).toBe('0 0 320 256')
      expect(deer().attributes('data-gait')).toBe('trot')
      expect(deer().find('[data-testid="ai-deer-question"]').exists()).toBe(false)

      // 长时间无任何输出且无活动工具 -> 平滑降速为四拍缓步。
      await vi.advanceTimersByTimeAsync(7000)
      expect(deer().attributes('data-gait')).toBe('slow')
      expect(deer().attributes('data-pace')).toBe('0.46')

      // 隐藏思考高速输出时，小鹿加速切入飞跃疾驰。
      await vi.advanceTimersByTimeAsync(200)
      await wrapper.setProps({
        parts: [{ type: 'reasoning', text: '正在快速梳理商品类目、属性、库存与核价规则，准备生成最终答复内容。', state: 'streaming' }],
      })
      expect(deer().attributes('data-gait')).toBe('gallop')
      expect(Number(deer().attributes('data-pace'))).toBeGreaterThan(1.4)

      // 工具执行中，小鹿保持常驻并以精简阶段文案反馈，不与上方工具标题重复。
      await wrapper.setProps({
        parts: [{ type: 'tool-draft_attributes_read', toolCallId: 'c1', state: 'input-available', input: {} } as never],
      })
      expect(wrapper.find('[data-testid="ai-running-deer"]').exists()).toBe(true)
      expect(wrapper.get('[data-testid="ai-turn-status"]').text()).toBe('正在执行…')

      // 可见正文流式输出时，小鹿继续常驻并提示正在回复。
      await wrapper.setProps({
        parts: [{ type: 'text', text: '开始输出最终答复。', state: 'streaming' }],
      })
      expect(wrapper.find('[data-testid="ai-running-deer"]').exists()).toBe(true)
      expect(wrapper.get('[data-testid="ai-turn-status"]').text()).toBe('正在回复…')

      // 回合完成后退场，不残留运行小鹿。
      await wrapper.setProps({
        active: false,
        parts: [{ type: 'text', text: '处理完成。' }],
      })
      expect(wrapper.find('[data-testid="ai-turn-progress"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="ai-running-deer"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('等待用户确认或回复时在小鹿头顶显示问号气泡，外部后台执行时不显示', async () => {
    const approvalPart = {
      type: 'tool-draft_publish',
      toolCallId: 'call-approval',
      state: 'input-available',
      input: {},
    } as never
    const inputPart = {
      type: 'tool-request_user_input',
      toolCallId: 'call-input',
      state: 'input-available',
      input: { question: '请选择上架站点？' },
    } as never
    const externalPart = {
      type: 'tool-image_batch_start',
      toolCallId: 'call-external',
      state: 'input-available',
      input: {},
    } as never

    const wrapper = mount(AiAssistantTurn, {
      props: {
        active: false,
        parts: [approvalPart],
        pendingToolCalls: [{
          tool_call_id: 'call-approval',
          tool_name: 'draft_publish',
          kind: 'approval',
          summary: '确认发布草稿',
        }],
      },
    })
    try {
      expect(wrapper.get('[data-testid="ai-turn-status"]').text()).toBe('等待你确认')
      expect(wrapper.get('[data-testid="ai-running-deer"]').attributes('data-gait')).toBe('idle')
      expect(wrapper.find('[data-testid="ai-deer-question"]').exists()).toBe(true)

      await wrapper.setProps({
        parts: [inputPart],
        pendingToolCalls: [{
          tool_call_id: 'call-input',
          tool_name: 'request_user_input',
          kind: 'input',
          summary: '等待选择站点',
        }],
      })
      expect(wrapper.get('[data-testid="ai-turn-status"]').text()).toBe('等待你回复')
      expect(wrapper.get('[data-testid="ai-running-deer"]').attributes('data-gait')).toBe('idle')
      expect(wrapper.find('[data-testid="ai-deer-question"]').exists()).toBe(true)

      await wrapper.setProps({
        parts: [approvalPart, inputPart],
        pendingToolCalls: [
          { tool_call_id: 'call-approval', tool_name: 'draft_publish', kind: 'approval', summary: '确认发布草稿' },
          { tool_call_id: 'call-input', tool_name: 'request_user_input', kind: 'input', summary: '等待选择站点' },
        ],
      })
      expect(wrapper.get('[data-testid="ai-turn-status"]').text()).toBe('等待你回复与确认')
      expect(wrapper.find('[data-testid="ai-deer-question"]').exists()).toBe(true)

      await wrapper.setProps({
        parts: [externalPart],
        pendingToolCalls: [{
          tool_call_id: 'call-external',
          tool_name: 'image_batch_start',
          kind: 'external',
          summary: '后台处理图片中',
        }],
      })
      expect(wrapper.find('[data-testid="ai-deer-question"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('系统开启减少动态效果时，小鹿停在静态站姿且不启动动画帧循环', () => {
    const raf = vi.fn(() => 1)
    vi.stubGlobal('requestAnimationFrame', raf)
    vi.stubGlobal('matchMedia', vi.fn().mockReturnValue({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    const wrapper = mount(AiAssistantTurn, { props: { active: true, parts: [] } })
    try {
      expect(wrapper.find('[data-testid="ai-running-deer"]').exists()).toBe(true)
      expect(raf).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('中间工具轮未闭合 <think> 按思考过程折叠，沙箱重置后由后续步骤恢复的 run_code 不残留红框告警', async () => {
    const wrapper = mount(AiAssistantTurn, {
      props: {
        parts: [
          { type: 'text', text: '<think>\nNow build attributes for 18 drafts' },
          {
            type: 'tool-run_code',
            toolCallId: 'call-crash',
            state: 'output-error',
            input: { code: 'x = 1' },
            errorText: 'The code crashed the sandbox worker and the session was reset. Revise the code and try again.',
          } as never,
          {
            type: 'tool-run_code',
            toolCallId: 'call-ok',
            state: 'output-available',
            input: { code: 'x = 2' },
            output: { ok: true },
          } as never,
          { type: 'text', text: '18 份草稿已全部完成。' },
        ],
      },
    })
    try {
      // 沙箱重置已由后续成功步骤恢复，不应进入 attention 告警区。
      expect(wrapper.find('[data-testid="ai-turn-attention"]').exists()).toBe(false)
      const processDetails = wrapper.get<HTMLDetailsElement>('[data-testid="ai-turn-process"]')
      processDetails.element.open = true
      await processDetails.trigger('toggle')
      expect(wrapper.find('[data-testid="ai-part-unseparated"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="ai-part-reasoning"]').exists()).toBe(true)
      expect(wrapper.get('[data-testid="ai-turn-response"]').text()).toContain('18 份草稿已全部完成。')
    } finally {
      wrapper.unmount()
    }
  })

  it('实时步骤角标如实反映累计步数与并行项，不虚构总步数分母', async () => {
    const toolPart = (id: string, state: 'input-streaming' | 'input-available' | 'output-available') => ({
      type: 'tool-draft_read',
      toolCallId: id,
      state,
      input: { draft_id: id },
      ...(state === 'output-available' ? { output: { ok: true } } : {}),
    } as never)

    const wrapper = mount(AiAssistantTurn, {
      props: {
        active: true,
        parts: [toolPart('t1', 'input-available')],
      },
    })
    try {
      // 仅 1 个步骤时不显示角标。
      expect(wrapper.find('[data-testid="ai-turn-step-count"]').exists()).toBe(false)

      // 初始并行发起 2 项工具。
      await wrapper.setProps({
        parts: [toolPart('t1', 'input-streaming'), toolPart('t2', 'input-available')],
      })
      expect(wrapper.get('[data-testid="ai-turn-step-count"]').text()).toBe('并行 2 项')

      // 完成 1 项、剩余 1 项运行中。
      await wrapper.setProps({
        parts: [toolPart('t1', 'output-available'), toolPart('t2', 'input-available')],
      })
      expect(wrapper.get('[data-testid="ai-turn-step-count"]').text()).toBe('第 2 步')

      // 两项均完成后模型思考/回复阶段，展示已完成步数。
      await wrapper.setProps({
        parts: [toolPart('t1', 'output-available'), toolPart('t2', 'output-available')],
      })
      expect(wrapper.get('[data-testid="ai-turn-step-count"]').text()).toBe('已完成 2 步')

      // 已有已完成步骤后再次并行发起 3 项工具。
      await wrapper.setProps({
        parts: [
          toolPart('t1', 'output-available'),
          toolPart('t2', 'output-available'),
          toolPart('t3', 'input-available'),
          toolPart('t4', 'input-available'),
          toolPart('t5', 'input-streaming'),
        ],
      })
      expect(wrapper.get('[data-testid="ai-turn-step-count"]').text()).toBe('已完成 2 步 · 并行 3 项')

      // 并行项逐步收尾至最后 1 项与全部完成。
      await wrapper.setProps({
        parts: [
          toolPart('t1', 'output-available'),
          toolPart('t2', 'output-available'),
          toolPart('t3', 'output-available'),
          toolPart('t4', 'output-available'),
          toolPart('t5', 'input-available'),
        ],
      })
      expect(wrapper.get('[data-testid="ai-turn-step-count"]').text()).toBe('第 5 步')

      await wrapper.setProps({
        parts: [
          toolPart('t1', 'output-available'),
          toolPart('t2', 'output-available'),
          toolPart('t3', 'output-available'),
          toolPart('t4', 'output-available'),
          toolPart('t5', 'output-available'),
          { type: 'text', text: '正在整理总结…', state: 'streaming' },
        ],
      })
      expect(wrapper.get('[data-testid="ai-turn-step-count"]').text()).toBe('已完成 5 步')
      expect(wrapper.get('[data-testid="ai-turn-step-count"]').text()).not.toContain('/')
    } finally {
      wrapper.unmount()
    }
  })
})
