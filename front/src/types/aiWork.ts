import type { UIMessage } from 'ai'

export interface PydanticConversationSummary {
  title?: string
  pinned?: boolean
  conversation_id: string
  created_at: string
  updated_at: string
}

export interface PydanticConversationListResponse {
  ok: boolean
  conversations: PydanticConversationSummary[]
  has_more?: boolean
}

export interface PydanticConversationDetailResponse {
  ok: boolean
  conversation_id: string
  created_at: string
  updated_at: string
  messages: unknown[]
}

/** 全局对话 conversation ID 前缀，后端同时用它做快速路由过滤。 */
export const GLOBAL_CHAT_CONVERSATION_PREFIX = 'conversation_global_chat_'
export const MAX_CHAT_DRAFT_IDS = 1000

/** Vercel `UIMessagePart`（默认泛型），供纯展示组件渲染单个 part。 */
export type AiUiPart = UIMessage['parts'][number]

export interface AiTurnTiming {
  started_at: string
  finished_at?: string
  status?: string
}

/** 服务端在 UIMessage.metadata 中附加的脚本写回执，不改变原生工具状态。 */
export interface BusinessWriteReceipt {
  tool_call_id: string
  tool_name: string
  output: Record<string, unknown>
}

export interface CodeProgressToolCount {
  name: string
  started: number
  completed: number
  failed: number
  active: number
}

export interface CodeProgressFatalError {
  code: string
  message: string
  tool_name?: string
  status_code?: number
  use_case_id?: string
  use_case_label?: string
  model_id?: string
  model_name?: string
  count?: number
}

/** 服务端经瞬态 data-code-progress 事件推送的 run_code 子工具实时进度。 */
export interface CodeProgressSnapshot {
  tool_call_id: string
  tool_name: string
  started: number
  completed: number
  failed: number
  active: number
  tools: CodeProgressToolCount[]
  fatal_errors?: CodeProgressFatalError[]
}

/** 服务端经瞬态 data-image-batch 事件推送的修图/翻译进行中批次标识。 */
export interface LiveImageBatchHint {
  tool_call_id: string
  batch_id: string
  draft_id?: string
}

/** 服务端经瞬态 data-context-usage 事件推送的实时上下文占用快照。 */
export interface ContextUsageSnapshot {
  used_tokens: number
  window_tokens: number
  resolved: boolean
  fraction: number
}

export interface ContextBreakdownItem {
  key: string
  group: string
  label: string
  chars: number
  share: number
  estimated_tokens: number
}

export interface ContextTimelineEntry {
  step: number
  message_index: number
  timestamp: string
  model_name: string
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  cache_hit_rate: number
  history_chars: number
  tool_calls: string[]
  top_items: ContextBreakdownItem[]
}

export interface ContextCompactionRecord {
  timestamp: string
  tier: string
  strategy: string
  stage: string
  before_tokens: number
  after_tokens: number
  reclaimed_tokens: number
  replaced_range: [number, number]
  detail: string
}

export interface AiContextDiagnosticsResponse {
  ok: boolean
  conversation_id: string
  summary: {
    model_name: string
    message_count: number
    request_count: number
    used_tokens: number
    window_tokens: number
    window_resolved: boolean
    used_fraction: number
    latest_input_tokens: number
    latest_cache_read_tokens: number
    latest_cache_hit_rate: number
    total_input_tokens: number
    total_output_tokens: number
    total_cache_read_tokens: number
    total_cache_write_tokens: number
    overall_cache_hit_rate: number
    history_chars: number
    compaction_count: number
  }
  breakdown: ContextBreakdownItem[]
  timeline: ContextTimelineEntry[]
  compactions: ContextCompactionRecord[]
}

/**
 * `/ui-messages` 派生读取响应。`messages` 是官方 Adapter `dump_messages()`
 * 以 JSON alias 序列化出的 Vercel `UIMessage[]`。
 */
export interface AiWorkUiMessagesResponse {
  ok: boolean
  conversation_id: string
  history_version: number
  created_at: string
  updated_at: string
  messages: UIMessage[]
  parallel_replies?: AiWorkUiMessagesResponse[]
  run_error?: { code: string; message: string } | null
  run_active?: boolean
  latest_message_id?: string | null
  run_status?: 'claimed' | 'completed' | 'failed' | 'cancelled' | null
  pending_tool_calls?: PendingToolCall[]
  received_messages?: { message_id: string; status: string; text: string }[]
}

export interface AiChatCancelResponse {
  ok: boolean
  conversation_id: string
}

export interface PendingToolCall {
  tool_call_id: string
  tool_name: string
  kind: 'approval' | 'external' | 'input' | 'desktop'
  requested_at?: string
  title?: string
  question?: string
  options?: string[]
  summary: string
  progress?: string
  desktop_reason?: string
  review?: Record<string, unknown>
}
export interface ManualAiAction {
  title: string
  state: 'running' | 'waiting' | 'completed' | 'failed' | 'partial' | 'needs_input' | 'cancelled' | 'unknown'
  message?: string
  scope?: Record<string, unknown>
  result?: Record<string, unknown>
  job?: { kind: 'image_batch' | 'image_preparation'; id: string }
}
