import type { AiUiPart, BusinessWriteReceipt, LiveImageBatchHint } from '@/types/aiWork'
import { aiToolName, isAiToolPart, type ToolPartView } from './aiMessagePresentation'

export interface AiImageBatchReference {
  batchId: string
  draftId: string
  active: boolean
}

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown> : {}
}

/** 只读取图片工具的结构化回执/实时建批提示/有效等待参数，不从模型正文猜测批次或完成状态。 */
export function collectAiImageBatches(
  parts: AiUiPart[],
  receipts: BusinessWriteReceipt[] = [],
  liveBatches?: Record<string, LiveImageBatchHint[]>,
): AiImageBatchReference[] {
  const batches = new Map<string, AiImageBatchReference>()
  function add(value: unknown, active = false) {
    const row = record(value)
    if (typeof row.batch_id !== 'string' || !row.batch_id.trim()) return
    const batchId = row.batch_id.trim()
    const previous = batches.get(batchId)
    batches.set(batchId, {
      batchId,
      draftId: previous?.draftId || (typeof row.draft_id === 'string' ? row.draft_id : ''),
      active: Boolean(previous?.active || active || row.status === 'queued'),
    })
  }
  function collect(name: string, output: unknown, input?: unknown, state?: string) {
    if (['draft_images_prepare', 'image_edit', 'image_translate'].includes(name)) {
      add(output)
      add(record(record(output).error).details)
    }
    if (name === 'draft_images_wait') {
      if (state === 'output-error') return
      const errCode = record(record(output).error).code
      if (errCode === 'IMAGE_JOB_NOT_FOUND') return
      const waiting = state === 'input-available'
      const args = record(input)
      if (Array.isArray(args.batches)) args.batches.forEach(row => add(row, waiting))
      else add(args, waiting)
      // 原生 Deferred 结束后仍从原等待参数恢复这些批次。
    }
  }
  for (const part of parts) {
    if (!isAiToolPart(part)) continue
    const tool = part as ToolPartView
    const hints = tool.toolCallId ? liveBatches?.[tool.toolCallId] : undefined
    if (Array.isArray(hints)) {
      const running = tool.state === 'input-available'
      for (const hint of hints) add(hint, running)
    }
    collect(aiToolName(part), tool.output, tool.input, tool.state)
  }
  for (const receipt of receipts) collect(receipt.tool_name, receipt.output)
  return [...batches.values()]
}
