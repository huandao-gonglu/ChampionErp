import { computed } from 'vue'
import { useAiChatStore } from '@/stores/aiChat'
import { filterCommandsByQuery } from '@/services/chatCommands'
import type { ChatCommand, ChatCommandContext } from '@/services/chatCommands'

/** 面板条目：命令本身 + 当前状态下是否可执行（不可用时灰色禁用展示）。 */
export interface ChatCommandEntry {
  command: ChatCommand
  enabled: boolean
}

/**
 * 命令面板与 aiChat store 之间的桥接。
 *
 * 命令的定义与可见性规则集中在 `services/chatCommands`（统一注册点），
 * 这里只负责从 store 当前状态构建注册表所需的上下文，并提供：
 * - `commandsFor(query)`：按 `/` 之后的查询串返回命令条目（含可用性标记）；
 * - `selectCommand(command)`：面板选中动作。
 */
export function useChatCommands() {
  const chatStore = useAiChatStore()

  const context = computed<ChatCommandContext>(() => ({
    isBusy: chatStore.isBusy,
    hasAttachments: chatStore.images.attachments.length > 0,
    openResume: chatStore.openResume,
    startConversation: chatStore.startConversation,
    stopStreaming: chatStore.stopStreaming,
    refreshHistory: chatStore.refreshHistory,
  }))

  /** 按查询串（`/` 之后的部分）返回命令条目；查询串为空返回全部命令。 */
  function commandsFor(query: string): ChatCommandEntry[] {
    return filterCommandsByQuery(query).map((command) => ({
      command,
      enabled: command.available(context.value),
    }))
  }

  /**
   * 面板选中命令，返回是否已直接触发执行（false 表示仅预填命令前缀等待继续输入参数）：
   * - 当前不可用的命令直接忽略（面板以灰色禁用态展示，不附原因）；
   * - `required` 参数命令，或对 `optional` 参数命令按 Tab 补全 / 当前已附带图片时，
   *   把输入预填为 `/name `，由用户继续补充正文或再次回车发送；
   * - 其他情况直接复用 store 的发送分发路径执行（等价于输入 `/name` 并发送）。
   */
  function selectCommand(command: ChatCommand, mode: 'execute' | 'complete' = 'execute'): boolean {
    if (!command.available(context.value)) return false
    if (
      command.argMode === 'required'
      || (command.argMode === 'optional' && (mode === 'complete' || context.value.hasAttachments))
    ) {
      chatStore.input = `/${command.name} `
      return false
    }
    chatStore.input = `/${command.name}`
    chatStore.sendMessage()
    return true
  }

  return { commandsFor, selectCommand }
}
