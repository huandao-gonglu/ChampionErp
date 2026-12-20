import { apiClient } from './client'

export interface SimulationQuoteRow {
  target_key: string
  feasible: boolean
  excluded_reason: string
  currency: string
  total_price: number | null
  unit_price: number | null
  order_profit_cny: number | null
  unit_profit_cny: number | null
  margin_percent: number | null
  shipping_cost_cny: number | null
  shipping_route: string
  warehouse_id?: string
  crosses_tier: boolean
  estimate_needs_review?: boolean
  estimate_check_reason?: string
}

export interface SimulationCandidateRow {
  candidate_id: string
  name: string
  total_units: number
  comparable_units: number
  comparable_unit_label: string
  available_stock: number | null
  cost_cny: number | null
  package_source: string
  package_basis: string
  feasible: boolean
  excluded_reason: string
  quotes: SimulationQuoteRow[]
}

export interface SimulationCoPublishGroupRow {
  group_id: string
  name: string
  candidate_ids: string[]
  feasible: boolean
  excluded_reason: string
  yandex_warehouse_id: string
  candidates: Array<{
    candidate_id: string
    name: string
    feasible: boolean
    excluded_reason: string
    quotes: SimulationQuoteRow[]
  }>
}

export interface BundleSimulationView {
  has_simulation: boolean
  simulation_id: string
  created_at?: string
  stale: boolean
  stale_reasons: string[]
  target_keys: string[]
  candidates: SimulationCandidateRow[]
  co_publish_groups?: SimulationCoPublishGroupRow[]
}

const BUNDLE_SIMULATION_TIMEOUT_MS = 15_000

export async function fetchDraftBundleSimulation(draftId: string): Promise<BundleSimulationView | null> {
  if (!draftId) return null
  const { data } = await apiClient.get<BundleSimulationView>('/api/business-queries/draft.bundle_simulations', {
    params: { draft_id: draftId },
    timeout: BUNDLE_SIMULATION_TIMEOUT_MS,
  })
  return data?.has_simulation ? data : null
}
