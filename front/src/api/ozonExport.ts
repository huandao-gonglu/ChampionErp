import { apiClient } from '@/api/client'
import type {
  BackendOzonCommissionCandidate,
  BackendOzonCommissionView,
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
  ozon_shop?: string
  commission_percent?: string
  commission_bands_percent?: string[]
  vat_mode?: 'auto' | 'ru_22' | 'excluded'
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

export interface CommissionQuery {
  category_id: string
  type_id: string
  shop: string
  q: string
  offset: number
  limit: number
}

export interface CommissionCommand {
  action: 'refresh' | 'import' | 'map' | 'unmap' | 'recommend' | 'correct' | 'remove'
  revision: number
  category_id?: string
  type_id?: string
  type_name?: string
  title?: string
  candidate_id?: string
  shop?: string
  brand?: string
  band?: string
  percent?: string
  valid_from?: string
  valid_until?: string
  evidence?: string
  xlsx_base64?: string
}

export async function queryOzonCommissions(params: CommissionQuery) {
  return checked((await apiClient.get<BackendOzonCommissionView>('/api/business-queries/pricing.ozon_commissions', { params })).data)
}

export async function updateOzonCommissions(command: CommissionCommand) {
  return checked((await apiClient.post<{ ok: boolean; items?: BackendOzonCommissionCandidate[] }>(
    '/api/online-products/ozon-export/commission', { command },
  )).data)
}
