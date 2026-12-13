import { computed } from 'vue'
import { useAiChatStore } from '@/stores/aiChat'
import { useAiChatPreferencesStore } from '@/stores/aiChatPreferences'
import { filterCommandsByQuery } from '@/services/chatCommands'
import type { ChatCommand, ChatCommandContext } from '@/services/chatCommands'

/** 面板条目：命令本身 + 当前状态下是否可执行（不可用时灰色禁用展示）。 */
export interface ChatCommandEntry {
  command: ChatCommand
  enabled: boolean
  meta?: string
}

/** 参数候选项：用于 `/model <模型>` 与 `/effort <深度>` 的内联选择面板。 */
export interface ChatCommandArgumentOption {
  key: string
  badge: string
  title: string
  description: string
  insertValue: string
  active: boolean
  enabled: boolean
  apply: () => Promise<boolean>
}

export interface ChatCommandArgumentPanel {
  commandName: string
  header: string
  currentSummary: string
  loading: boolean
  saving: boolean
  error: string
  emptyMessage: string
  options: ChatCommandArgumentOption[]
  retry: () => void
}

/**
 * 命令面板与 aiChat store 之间的桥接。
 *
 * 命令的定义与可见性规则集中在 `services/chatCommands`（统一注册点），
 * 这里只负责从 store 当前状态构建注册表所需的上下文，并提供：
 * - `commandsFor(query)`：按 `/` 之后的查询串返回命令条目（含可用性标记）；
 * - `argumentPanelFor(commandName, query)`：返回 `/model`、`/effort` 的参数候选面板；
 * - `selectCommand(command)` / `selectArgumentOption(...)`：面板选中动作。
 */
export function useChatCommands() {
  const chatStore = useAiChatStore()
  const chatPreferences = useAiChatPreferencesStore()

  const context = computed<ChatCommandContext>(() => ({
    isBusy: chatStore.isBusy,
    hasAttachments: chatStore.images.attachments.length > 0,
    openResume: chatStore.openResume,
    startConversation: chatStore.startConversation,
    stopStreaming: chatStore.stopStreaming,
    refreshHistory: chatStore.refreshHistory,
  }))

  function commandMeta(name: string): string | undefined {
    if (name === 'model' && chatPreferences.activeModelShortLabel) {
      return `当前：${chatPreferences.activeModelShortLabel}`
    }
    if (name === 'effort' && chatPreferences.activeModel) {
      return `当前：${chatPreferences.currentEffortShortLabel}`
    }
    return undefined
  }

  /** 按查询串（`/` 之后的部分）返回命令条目；查询串为空返回全部命令。 */
  function commandsFor(query: string): ChatCommandEntry[] {
    return filterCommandsByQuery(query).map((command) => ({
      command,
      enabled: command.available(context.value),
      meta: commandMeta(command.name),
    }))
  }

  function refreshPreferences(options?: { force?: boolean; silent?: boolean }): Promise<boolean> {
    return chatPreferences.refresh(options)
  }

  function argumentPanelFor(commandName: string, query: string): ChatCommandArgumentPanel | null {
    const retry = () => { void chatPreferences.refresh({ force: true, silent: false }) }
    if (commandName === 'model') {
      const allChatModels = chatPreferences.chatModels
      const nameCounts = new Map<string, number>()
      for (const model of allChatModels) {
        const key = model.name.toLowerCase()
        nameCounts.set(key, (nameCounts.get(key) ?? 0) + 1)
      }
      const filtered = chatPreferences.filterChatModels(query)
      const options: ChatCommandArgumentOption[] = filtered.map((model) => {
        const duplicateName = (nameCounts.get(model.name.toLowerCase()) ?? 0) > 1
        const detailParts = [
          model.provider,
          model.capabilities.includes('image_understanding') ? '支持识图' : '',
        ].filter(Boolean)
        return {
          key: model.id,
          badge: model.model || model.id,
          title: (model.displayPrefix || '') + model.name,
          description: detailParts.join(' · ') || model.id,
          insertValue: duplicateName ? model.id : model.name,
          active: chatPreferences.activeModel?.id === model.id,
          enabled: !chatPreferences.saving,
          apply: () => chatStore.applyModelSwitch(model.id),
        }
      })
      const trimmed = query.trim().toLowerCase()
      const matchesAuto = !trimmed
        || 'auto'.includes(trimmed)
        || 'default'.includes(trimmed)
        || '自动匹配'.includes(trimmed)
      if (chatPreferences.explicitModelId && matchesAuto) {
        options.push({
          key: '__auto__',
          badge: 'auto',
          title: '自动匹配',
          description: '清除手动指定，按能力自动选择可用对话模型',
          insertValue: 'auto',
          active: false,
          enabled: !chatPreferences.saving,
          apply: () => chatStore.applyModelSwitch(''),
        })
      }
      const currentSummary = chatPreferences.activeModelShortLabel
        ? chatPreferences.explicitModelId
          ? `当前：${chatPreferences.activeModelShortLabel}`
          : `当前：${chatPreferences.activeModelShortLabel}（自动）`
        : ''
      const emptyMessage = !allChatModels.length
        ? '暂无可用于对话的 API 模型，请先在「授权配置 → AI 模型」中配置启用且支持 Function Call 的 API 模型。'
        : `未找到匹配「${query.trim()}」的可用对话模型`
      return {
        commandName: 'model',
        header: '切换模型',
        currentSummary,
        loading: chatPreferences.loading && !chatPreferences.loaded,
        saving: chatPreferences.saving,
        error: !chatPreferences.loaded ? chatPreferences.error : '',
        emptyMessage,
        options,
        retry,
      }
    }
    if (commandName === 'effort') {
      const filtered = chatPreferences.filterEffortOptions(query)
      const options: ChatCommandArgumentOption[] = filtered.map((option) => ({
        key: option.value,
        badge: option.value,
        title: option.label,
        description: option.description,
        insertValue: option.value,
        active: chatPreferences.currentEffortValue === option.value,
        enabled: option.enabled && !chatPreferences.saving,
        apply: () => chatStore.applyEffortSwitch(option.value),
      }))
      const currentSummary = chatPreferences.activeModelShortLabel
        ? `${chatPreferences.activeModelShortLabel} · 当前：${chatPreferences.currentEffortShortLabel}`
        : ''
      const emptyMessage = !chatPreferences.effortOptions.length
        ? (chatPreferences.effortUnavailableReason || '当前模型暂不支持思考深度设置。')
        : `未找到匹配「${query.trim()}」的思考深度选项`
      return {
        commandName: 'effort',
        header: '思考深度',
        currentSummary,
        loading: chatPreferences.loading && !chatPreferences.loaded,
        saving: chatPreferences.saving,
        error: !chatPreferences.loaded ? chatPreferences.error : '',
        emptyMessage,
        options,
        retry,
      }
    }
    return null
  }

  /**
   * 面板选中命令，返回是否已直接触发执行（false 表示仅预填命令前缀等待继续输入参数）：
   * - 当前不可用的命令直接忽略（面板以灰色禁用态展示，不附原因）；
   * - `required` 参数命令，或对 `optional` 参数命令按 Tab 补全 / 当前已附带图片时，
   *   把输入预填为 `/name `，由用户继续补充正文或从候选列表选择；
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

  async function selectArgumentOption(
    option: ChatCommandArgumentOption,
    commandName: string,
    mode: 'execute' | 'complete' = 'execute',
  ): Promise<boolean> {
    if (!option.enabled) return false
    if (mode === 'complete') {
      chatStore.input = `/${commandName} ${option.insertValue}`
      return false
    }
    const submitted = chatStore.input
    const ok = await option.apply()
    if (ok && chatStore.input === submitted) {
      chatStore.input = ''
    }
    return ok
  }

  return {
    commandsFor,
    argumentPanelFor,
    selectCommand,
    selectArgumentOption,
    refreshPreferences,
    preferencesLoaded: computed(() => chatPreferences.loaded),
  }
}
