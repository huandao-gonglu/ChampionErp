import { apiClient } from './client'
import type {
  AiContextDiagnosticsResponse,
  AiWorkUiMessagesResponse,
  AiChatCancelResponse,
  PydanticConversationDetailResponse,
  PydanticConversationListResponse,
} from '@/types/aiWork'

const CONVERSATIONS_PATH = '/api/v1/ai-work/conversations'

export async function fetchPydanticConversations(
  limit = 100, scope: 'all' | 'chats' | 'pinned' = 'all', offset = 0, signal?: AbortSignal, q = '',
): Promise<PydanticConversationListResponse> {
  const response = await apiClient.get<PydanticConversationListResponse>(CONVERSATIONS_PATH, {
    params: { limit, scope, offset, ...(q ? { q } : {}) }, signal,
    ...(scope !== 'all' ? { timeout: 15_000 } : {}),
  })
  return response.data
}

export type ChatManagementAction = 'pin' | 'unpin' | 'rename' | 'delete'

export async function manageConversation(id: string, action: ChatManagementAction, title?: string) {
  await apiClient.post('/api/v1/ai-chat/manage', { id, action, title })
}

export async function fetchConversationTitle(id: string) {
  const response = await apiClient.get<{ title: string; title_pending: boolean; title_manual?: boolean }>(
    `${CONVERSATIONS_PATH}/${encodeURIComponent(id)}/title`,
  )
  return response.data
}

export async function fetchPydanticConversation(
  conversationId: string,
): Promise<PydanticConversationDetailResponse> {
  const response = await apiClient.get<PydanticConversationDetailResponse>(
    `${CONVERSATIONS_PATH}/${encodeURIComponent(conversationId)}`,
  )
  return response.data
}

export async function fetchUiMessages(
  conversationId: string, signal?: AbortSignal,
): Promise<AiWorkUiMessagesResponse> {
  const response = await apiClient.get<AiWorkUiMessagesResponse>(
    `${CONVERSATIONS_PATH}/${encodeURIComponent(conversationId)}/ui-messages`, { signal },
  )
  return response.data
}

export async function fetchConversationContextUsage(
  conversationId: string, signal?: AbortSignal,
): Promise<AiContextDiagnosticsResponse> {
  const response = await apiClient.get<AiContextDiagnosticsResponse>(
    `${CONVERSATIONS_PATH}/${encodeURIComponent(conversationId)}/context-usage`, { signal },
  )
  return response.data
}

/** 使用同一次历史读取的版本和运行状态，避免漏掉末次提交之后的运行结束通知。 */
export function conversationEventsUrl(
  conversationId: string,
  afterHistoryVersion: number,
  afterRunActive?: boolean,
): string {
  const encoded = encodeURIComponent(conversationId)
  return (
    `${CONVERSATIONS_PATH}/${encoded}/events`
    + `?after_history_version=${Math.max(0, Math.floor(afterHistoryVersion))}`
    + (afterRunActive === undefined ? '' : `&after_run_active=${Number(afterRunActive)}`)
  )
}

/** 聊天流接口不走 Axios；此路径常量供共享 Chat transport 使用。 */
export const AI_CHAT_RUNS_PATH = '/api/v1/ai-chat/runs'

export async function forkChatConversation(conversationId: string, messageId: string): Promise<AiWorkUiMessagesResponse> {
  const response = await apiClient.post<AiWorkUiMessagesResponse>('/api/v1/ai-chat/fork', {
    id: conversationId, message_id: messageId,
  })
  return response.data
}

export async function updateQueuedMessage(id: string, messageId: string, action: 'delete' | 'send'): Promise<void> {
  await apiClient.post('/api/v1/ai-chat/queue', { id, message_id: messageId, action })
}

export async function cancelChatRun(conversationId: string, messageId: string): Promise<AiChatCancelResponse> {
  const response = await apiClient.post<AiChatCancelResponse>('/api/v1/ai-chat/cancel', {
    id: conversationId, message_id: messageId,
  })
  return response.data
}

export async function resolveDesktopToolCalls(
  conversationId: string,
  action: 'bind' | 'fail',
  toolCallIds?: string[],
  reason?: string,
): Promise<{ ok: boolean; conversation_id: string; bound?: number; failed?: number }> {
  const response = await apiClient.post<{ ok: boolean; conversation_id: string; bound?: number; failed?: number }>(
    '/api/v1/ai-chat/desktop-resume',
    {
      id: conversationId,
      action,
      ...(toolCallIds?.length ? { tool_call_ids: toolCallIds } : {}),
      ...(reason ? { reason } : {}),
    },
  )
  return response.data
}
