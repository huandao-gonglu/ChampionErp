import { apiClient } from '@/api/client'
import type {
  BackendOzonExportAiFillResponse,
  BackendOzonExportDownload,
  BackendOzonExportPreview,
  BackendOzonExportTemplateAttribute,
} from '@/types/workflow.generated'

export type OzonExportPreview = BackendOzonExportPreview
export type OzonExportRow = OzonExportPreview['rows'][number]
export type OzonExportTemplateAttribute = BackendOzonExportTemplateAttribute
export type OzonExportAiFillResponse = BackendOzonExportAiFillResponse
export type OzonExportPricingMode = 'yandex' | 'recalculate'

export interface OzonExportPricingRequest {
  mode: OzonExportPricingMode
  target_margin_percent?: string
  commission_percent?: string
  domestic_freight_cny?: string
  packaging_cost_cny?: string
  other_cost_cny?: string
  payment_fee_percent?: string
  other_fee_percent?: string
  return_rate_percent?: string
  rub_cny_rate?: string
}

export interface OzonExportRequest {
  account_id: string
  listing_ids: string[]
  template_name: string
  template_base64: string
  overrides: Record<string, Record<string, string | Record<string, string>>>
  pricing?: OzonExportPricingRequest
  preview_fingerprint?: string
}

export interface OzonExportAiFillRequest {
  account_id: string
  listing_ids: string[]
  template_name: string
  template_base64: string
  overrides: Record<string, Record<string, string | Record<string, string>>>
  overwrite_existing?: boolean
}

function checked<T extends { ok: boolean }>(data: T & { error?: string }): T {
  if (!data.ok) throw new Error(data.error || 'Ozon 模板导出失败')
  return data
}

export async function previewOzonExport(body: OzonExportRequest): Promise<OzonExportPreview> {
  return checked((await apiClient.post<OzonExportPreview>('/api/online-products/ozon-export/preview', body)).data)
}

export async function aiFillOzonExport(body: OzonExportAiFillRequest): Promise<OzonExportAiFillResponse> {
  return checked((await apiClient.post<OzonExportAiFillResponse>('/api/online-products/ozon-export/ai-fill', body)).data)
}

export async function generateOzonExport(body: OzonExportRequest): Promise<BackendOzonExportDownload> {
  return checked((await apiClient.post<BackendOzonExportDownload>('/api/online-products/ozon-export/download', body)).data)
}
