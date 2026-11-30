import { describe, expect, it } from 'vitest'
import { splitAssistantText, visibleAssistantText } from '../aiThinkingPresentation'

describe('思考文本的展示投影', () => {
  it('允许连续开头标签，正文中的标签原样保留', () => {
    const text = '\n<think>甲</think>\n<think>乙</think>答案举例：<think>丙</think>'
    expect(splitAssistantText(text)).toEqual([
      { kind: 'thinking', text: '甲' }, { kind: 'thinking', text: '乙' },
      { kind: 'text', text: '答案举例：<think>丙</think>' },
    ])
    expect(visibleAssistantText(text)).toBe('答案举例：<think>丙</think>')
  })

  it('不根据语言切换或 Final answer 字样猜测异常内容的分界', () => {
    const text = '<think>分析 Final answer: 中文答复'
    expect(splitAssistantText(text)).toEqual([{ kind: 'unseparated', text }])
    expect(visibleAssistantText(text)).toBe('')
  })

  it('流结束后不把普通残缺标签无限当成思考', () => {
    expect(visibleAssistantText('<thi', true)).toBe('')
    expect(visibleAssistantText('<thi')).toBe('<thi')
  })

  it('正文尾部残留 DeepSeek DSML 闭合标记时按未执行工具文本折叠', () => {
    const leaked = 'Now: collect SKU dims.\n</｜｜DSML｜｜ parameter>\n</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>'
    expect(splitAssistantText(leaked)).toEqual([{ kind: 'tool-markup', text: leaked }])
    expect(visibleAssistantText(leaked)).toBe('')
  })

  it('正文开头出现未闭合的 DeepSeek DSML calls 标记时即时按未执行工具文本折叠', () => {
    const leaked = '\n\n<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="run_code">'
    expect(splitAssistantText(leaked, true)).toEqual([{ kind: 'tool-markup', text: leaked }])
    expect(visibleAssistantText(leaked, true)).toBe('')
  })

  it('兼容 <thinking>、<analysis>、<summary> 内部标签块并在流式开头前缀时隐藏', () => {
    const withThinking = '<thinking>Remaining 65 SKUs</thinking>包装尺寸已保存。'
    expect(splitAssistantText(withThinking)).toEqual([
      { kind: 'thinking', text: 'Remaining 65 SKUs' },
      { kind: 'text', text: '包装尺寸已保存。' },
    ])
    expect(visibleAssistantText(withThinking)).toBe('包装尺寸已保存。')

    const compacted = '<analysis>step 1</analysis>\n<summary>done</summary>'
    expect(visibleAssistantText(compacted)).toBe('')
    expect(visibleAssistantText('<anal', true)).toBe('')
    expect(visibleAssistantText('<thinking>未闭合')).toBe('')
  })

  it('正文泄露 <final><parameter ...></parameter></result> 协议封装时按未执行工具文本折叠', () => {
    const leaked = '<final>\n<parameter name="code">Check findings:\n- ok\n</parameter>\n</result>'
    expect(splitAssistantText(leaked)).toEqual([{ kind: 'tool-markup', text: leaked }])
    expect(visibleAssistantText(leaked)).toBe('')
    expect(visibleAssistantText('<final>\n<param', true)).toBe('')
    expect(visibleAssistantText('<final>普通说明文本')).toBe('<final>普通说明文本')
  })

  it('中间过程步骤中未闭合思考标签直接折叠为思考块，空白思考标签不渲染空折叠项', () => {
    expect(
      splitAssistantText('<think>\n18 份草稿属性已完成，准备生成文案。', false, { treatUnclosedAsThinking: true }),
    ).toEqual([
      { kind: 'thinking', text: '18 份草稿属性已完成，准备生成文案。' },
    ])
    expect(splitAssistantText('<think>\n \n</think>\n\n已完成 18 份草稿准备。')).toEqual([
      { kind: 'text', text: '已完成 18 份草稿准备。' },
    ])
    expect(splitAssistantText('<think>\n \n</think>')).toEqual([])
  })
})
