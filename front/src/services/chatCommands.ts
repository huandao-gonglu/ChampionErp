/** 会话快捷命令；审批直接使用原生工具卡。 */
export interface ChatCommandContext {
  isBusy: boolean
  hasAttachments?: boolean
  openResume: () => void
  startConversation: () => void
  sendInNewConversation?: (text: string) => boolean
  stopStreaming: () => void
  refreshHistory: () => void
}
export interface ChatCommandMatch { command: ChatCommand; arg: string }
export interface ChatCommand {
  /** 命令名，输入形式为 `/<name>`。 */
  name: string
  /** 面板展示的简短标题。 */
  title: string
  /** 面板展示的一句话说明。 */
  description: string
  /**
   * 尾随参数模式：
   * - 未设置：仅精确匹配 `/<name>`；
   * - `'optional'`：无参直接执行（如 `/new`），有空白分隔的正文时带参执行（如 `/new 首条消息`）；
   * - `'required'`：必须带参数，面板选中时只预填 `/<name> ` 等待继续输入。
   */
  argMode?: 'optional' | 'required'
  /** 条件可见性：返回 false 时不出现在面板，也不会被分发执行。 */
  available: (context: ChatCommandContext) => boolean
  /** 执行命令；返回 true 表示已消费、应清空输入；false 保留输入（如用户取消确认、缺少参数或转为桌面交接）。 */
  execute: (context: ChatCommandContext, arg: string) => boolean | Promise<boolean>
}

export const CHAT_COMMANDS: readonly ChatCommand[] = [
  {
    name: 'new',
    title: '新对话',
    description: '开始新对话，也可后接空格直接发送首条消息',
    argMode: 'optional',
    available: () => true,
    execute: (context, arg) => {
      if ((arg || context.hasAttachments) && context.sendInNewConversation) {
        return context.sendInNewConversation(arg)
      }
      context.startConversation()
      return true
    },
  },
  {
    name: 'resume',
    title: '切换对话',
    description: '选择要继续的历史对话',
    available: context => !context.hasAttachments,
    execute: context => { context.openResume(); return true },
  },
  {
    name: 'cancel',
    title: '取消当前操作',
    description: '停止后续操作，已发出的平台请求按回执对账',
    available: context => !context.hasAttachments,
    execute: context => { context.stopStreaming(); return true },
  },
  {
    name: 'refresh',
    title: '刷新历史',
    description: '读取服务端已提交消息',
    available: context => !context.hasAttachments,
    execute: context => { context.refreshHistory(); return true },
  },
]

export function matchChatCommand(text: string): ChatCommandMatch | null {
  const trimmed = text.trim()
  if (!trimmed.startsWith('/')) return null
  for (const command of CHAT_COMMANDS) {
    const prefix = `/${command.name}`
    if (trimmed === prefix) return { command, arg: '' }
    if (command.argMode && trimmed.startsWith(prefix) && /^\s/.test(trimmed.slice(prefix.length))) {
      return { command, arg: trimmed.slice(prefix.length).trim() }
    }
  }
  return null
}

/**
 * 按 `/` 之后的命令名查询串过滤命令（名称前缀匹配，忽略大小写），不做可见性筛选。
 * 出现空白字符后视为已进入参数输入阶段，不再展示命令补全列表。
 * 面板会恒定展示匹配到的命令，`available` 为 false 的以灰色禁用态呈现（不附原因）；
 * 发送分发仍只执行可用命令。
 */
export function filterCommandsByQuery(query: string): ChatCommand[] {
  if (/\s/.test(query)) return []
  const normalized = query.toLowerCase()
  return CHAT_COMMANDS.filter((command) => (
    normalized === '' || command.name.toLowerCase().startsWith(normalized)
  ))
}
