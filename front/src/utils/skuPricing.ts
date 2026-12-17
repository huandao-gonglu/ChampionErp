import type { BackendConfirmedEdgeEstimate, DraftSku, PricingTargetInput, ProductSku, UnknownRecord } from '@/types/workflow'

export interface PackageEstimateEndpointSummary {
  package: Record<string, string>
  route: string
  warehouse_id: string
  applied_price: UnknownRecord
  shipping_cost_cny?: number | null
  is_loss?: boolean
  error?: string
  skipped_reason?: string
}

export interface PackageEstimateCheck {
  status: 'locked' | 'pending_review'
  priced_endpoint: 'high'
  fields: string[]
  field_origins: Record<string, string>
  tolerance_percent?: number
  price_diff_percent?: number | null
  reason?: string
  low: PackageEstimateEndpointSummary
  high: PackageEstimateEndpointSummary
}

export function pricingRecord(value: unknown): UnknownRecord {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as UnknownRecord : {}
}

export function shippingCostCny(quote: UnknownRecord): unknown {
  // 展示本次核价快照，不使用后来刷新或修改的参考汇率。
  if (quote.shipping_cost_cny != null) return quote.shipping_cost_cny
  if (quote.shipping_currency === 'CNY') return quote.shipping_amount
  const rate = Number(quote.usd_cny_rate ?? pricingRecord(quote.calculation_basis).usd_cny_rate)
  if (quote.shipping_currency === 'USD' && Number.isFinite(rate) && rate > 0
    && quote.shipping_amount != null && quote.shipping_amount !== '' && Number.isFinite(Number(quote.shipping_amount))) {
    return Number(quote.shipping_amount) * rate
  }
  return undefined
}

export interface SkuPricingEntry {
  key: string
  row: DraftSku
  target: PricingTargetInput
  name: string
  cost: unknown
  dimensions: UnknownRecord
  productDimensions: UnknownRecord
  packageMode: ProductSku['package_mode']
  packageEstimates: Record<string, BackendConfirmedEdgeEstimate>
  packageEstimateCheck: PackageEstimateCheck | null
  quote: UnknownRecord | null
  errors: string[]
  status: 'pending' | 'error' | 'loss' | 'applied' | 'preview'
}

export function buildSkuPricingEntries(rows: DraftSku[], skus: ProductSku[], targets: PricingTargetInput[], tariffVersions: Record<string, string> = {}): SkuPricingEntry[] {
  const skuById = new Map(skus.map(sku => [sku.id, sku]))
  return rows.filter(row => row.selected).flatMap(row => {
    const sku = skuById.get(row.sku_id)
    const quotes = Object.fromEntries(Object.entries(pricingRecord(row.pricing.targets)).map(([key, value]) => [key.toLowerCase(), value]))
    return targets.map(target => {
      const saved = pricingRecord(quotes[target.targetKey.toLowerCase()])
      const quote = Object.keys(saved).length ? saved : null
      const errors = [...new Set((Array.isArray(quote?.errors) ? quote.errors : []).map(error => (
        typeof error === 'string' ? error : String(pricingRecord(error).message || pricingRecord(error).field || '')
      )).filter(Boolean))]
      const commission = pricingRecord(pricingRecord(quote?.calculation_basis).commission_evidence)
      const tariffVersion = pricingRecord(pricingRecord(quote?.calculation_basis).shipping_evidence).tariff_version
      if (tariffVersion && target.platform in tariffVersions && tariffVersions[target.platform] !== tariffVersion) {
        errors.push('国际物流运费表已更新，请重新核价')
      }
      if (quote && !errors.length && (commission.purpose !== 'prelisting'
        || ['/v5/product/info/prices', '/v3/product/info/list'].includes(String(commission.endpoint)))) {
        errors.push('历史报价缺少上架前官方佣金依据，请重新核价')
      }
      if (quote && !errors.length && target.platform === 'ozon'
        && (pricingRecord(pricingRecord(quote.calculation_basis).shipping_evidence).source !== 'ogl_tariff'
          || !pricingRecord(quote.calculation_basis).electronic_service)) {
        errors.push('此报价尚未使用 OGL，请重新核价')
      }
      if (quote && !errors.length && target.platform === 'yandex'
        && !pricingRecord(pricingRecord(pricingRecord(quote.calculation_basis).shipping_evidence).fulfillment_plan).fingerprint) {
        errors.push('此报价缺少仓库物流方案，请配置后重新核价')
      }
      const rawCheck = pricingRecord(quote?.package_estimate_check)
      const packageEstimateCheck = (rawCheck.status === 'locked' || rawCheck.status === 'pending_review')
        ? rawCheck as unknown as PackageEstimateCheck
        : null
      return {
        key: `${row.sku_id}:${target.targetKey}`,
        row, target,
        name: sku?.name || row.sku || row.sku_id,
        cost: sku?.cost_cny,
        dimensions: { ...sku?.package_dimensions },
        productDimensions: { ...sku?.product_dimensions },
        packageMode: sku?.package_mode || 'derived',
        packageEstimates: { ...(sku?.package_estimates || {}) },
        packageEstimateCheck,
        quote, errors,
        status: !quote ? 'pending' : errors.length ? 'error' : quote.is_loss ? 'loss' : row.pricing.applied ? 'applied' : 'preview',
      }
    })
  })
}

export function skuPricingCanApply(entries: SkuPricingEntry[]): boolean {
  return entries.length > 0 && entries.every(entry => (
    entry.quote && !entry.errors.length && !entry.quote.is_loss
    && Number.isFinite(Number(pricingRecord(entry.quote.applied_price).amount))
    && Number(pricingRecord(entry.quote.applied_price).amount) > 0
  ))
}
