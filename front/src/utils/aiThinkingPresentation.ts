/** 仅用于显示；文本标签不改变原生消息、工具执行或历史。 */
export interface AssistantTextSegment {
  kind: 'text' | 'thinking' | 'unseparated' | 'tool-markup'
  text: string
}

const HIDDEN_OPEN_TAGS = ['<think>', '<thinking>', '<analysis>', '<summary>', '<final>'] as const
const OPEN_TAG_RE = /^<(think|thinking|analysis|summary)>/i
const TOOL_MARKUP_RE = /^<run_code>\s*<code>|^<[｜|]{1,2}DSML[｜|]{1,2}\s*(?:function_calls|calls|invoke)\b|<\/[｜|]{1,2}DSML[｜|]{1,2}\s*(?:function_calls|calls|invoke|parameter)\s*>|^<final>\s*<parameter\b|^<parameter\s+name=["'][^"']+["']\s*>|<\/parameter>\s*<\/result>/i

export interface SplitAssistantTextOptions {
  /** 中间工具调用步骤中的未闭合思考标签（无后续正文）直接按思考块折叠，不提示“未分开回复”。 */
  treatUnclosedAsThinking?: boolean
}

export function splitAssistantText(
  text: string,
  streaming = false,
  options: SplitAssistantTextOptions = {},
): AssistantTextSegment[] {
  const segments: AssistantTextSegment[] = []
  let rest = text
  while (rest) {
    const prefix = rest.trimStart()
    const lowerPrefix = prefix.toLowerCase()
    if (
      streaming
      && lowerPrefix
      && (
        HIDDEN_OPEN_TAGS.some(tag => tag.startsWith(lowerPrefix) && lowerPrefix.length < tag.length)
        || /^<final>\s*(?:<p[a-z]*)?$/i.test(prefix)
      )
    ) {
      segments.push({ kind: 'unseparated', text: rest })
      break
    }
    // 只处理开头的标签块；正文提及标签或代码示例不做解释。
    const openMatch = OPEN_TAG_RE.exec(prefix)
    if (!openMatch) {
      const toolMarkup = TOOL_MARKUP_RE.test(prefix)
      if (prefix) {
        const segmentText = rest === text ? rest : prefix
        segments.push({ kind: toolMarkup ? 'tool-markup' : 'text', text: segmentText })
      }
      break
    }
    const tag = openMatch[1].toLowerCase()
    const closeRe = new RegExp(`</${tag}>`, 'i')
    const afterOpen = prefix.slice(openMatch[0].length)
    const closeMatch = closeRe.exec(afterOpen)
    if (!closeMatch) {
      if (options.treatUnclosedAsThinking) {
        const thinkingText = afterOpen.trim()
        if (thinkingText) segments.push({ kind: 'thinking', text: thinkingText })
        break
      }
      // 没有可靠分界时保留整段，包括可能混在里面的答复；不猜测语言或标题。
      segments.push({ kind: 'unseparated', text: rest })
      break
    }
    const thinkingText = afterOpen.slice(0, closeMatch.index)
    if (thinkingText.trim()) {
      segments.push({ kind: 'thinking', text: thinkingText })
    }
    rest = afterOpen.slice(closeMatch.index + closeMatch[0].length)
  }
  return segments
}

export function visibleAssistantText(text: string, streaming = false): string {
  return splitAssistantText(text, streaming).filter(segment => segment.kind === 'text')
    .map(segment => segment.text).join('')
}
