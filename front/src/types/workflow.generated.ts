/**
 * 此文件由 scripts/generate_frontend_types.py 自动生成。
 * 请修改 erp_web/schemas 后重新运行生成器，不要手工编辑。
 */

export const API_SCHEMA_VERSION = 1 as const
export const PRODUCT_SCHEMA_VERSION = 5 as const

export interface BackendUserAgentsDocument {
  content: string
  revision: string
}

export interface BackendAiSkuStrategyDefault {
  mode: "as_is" | "value_first" | "profit_first" | "custom"
  custom_note: string
}

export interface BackendDesktopCall {
  id: string
  operation: "browser.status" | "collect.read" | "collect.verify" | "video.normalize" | "video.render" | "video.inspect" | "video.audio" | "video.preview" | "browser.ai.open" | "browser.ai.chat" | "canvas.check" | "canvas.edit" | "canvas.accounts" | "canvas.account.login" | "canvas.account.logout" | "canvas.account.toggle" | "cli.run" | "cli.status" | "config.read" | "config.write" | "auth.open"
  params: Record<string, unknown>
  timeout: number
}

export interface BackendDesktopReply {
  id: string
  ok: boolean
  result?: Record<string, unknown>
  error?: string
  error_code?: string
  outcome_unknown?: boolean
  trace?: Record<string, unknown>
}

export interface BackendAlibabaAuthorizationStatus {
  ok: boolean
  application_type: "alibaba" | "alibaba_crossborder" | "onebound"
  active: boolean
  application_configured: boolean
  can_authorize: boolean
  authorized: boolean
  member_id: string
  account_name: string
  attempt: "idle" | "waiting" | "expired" | "failed"
  expires_at: number
  refreshable: boolean
  needs_reauthorization: boolean
}

export interface BackendOneBoundQuotaEntry {
  id: string
  member_id: string
  kind: "grant" | "earn" | "spend" | "adjust"
  category: "" | "trade" | "auth" | "collect"
  amount: number
  ref: string
  note: string
  created: number
}

export interface BackendOneBoundBuyerQuota {
  member_id: string
  account_name: string
  balance: number
  granted: number
  earned: number
  adjusted: number
  spent_total: number
  spent_trade: number
  spent_auth: number
  spent_collect: number
}

export interface BackendUserOneBoundQuotaSummary {
  configured: boolean
  authorized: boolean
  member_id: string
  account_name: string
  balance: number | null
  shared_user_count: number
}

export interface BackendOneBoundKeyQuotaStatus {
  configured: boolean
  today_snapshot: number | null
  today_estimated: number
  daily_max: number | null
  reserve: number
  expires: string
  days_until_expiry: number | null
  expiring_soon: boolean
  expired: boolean
  observed_at: number | null
  disabled: boolean
  disabled_code: string
  disabled_message: string
  disabled_at: number | null
  exhausted_until: number | null
  initial_grant: number
}

export interface BackendOneBoundQuotaView {
  ok: boolean
  configured: boolean
  is_admin: boolean
  active_provider: string
  authorized: boolean
  buyer: BackendOneBoundBuyerQuota | null
  buyers: Array<BackendOneBoundBuyerQuota>
  key: BackendOneBoundKeyQuotaStatus | null
  entries: Array<BackendOneBoundQuotaEntry>
}

export interface BackendForbiddenCategory {
  category_id: string
  name: string
}

export interface BackendForbiddenCategories {
  platform: "yandex"
  filename: string
  imported_at: string
  categories: Array<BackendForbiddenCategory>
}

export interface BackendPublicEnterpriseApplication {
  app_key: string
  redirect_uri: string
  secret_configured: boolean
}

export interface BackendPublicOneBoundApplication {
  api_key: string
  secret_configured: boolean
  initial_grant: number
}

export interface BackendPublicExchangeRateSettings {
  exchange_rate_api_url: string
  exchange_rate_timeout_seconds: string
  exchange_rate_cache_ttl_seconds: string
}

export interface BackendManagedSettings {
  ok: boolean
  revision: string
  exchange_rates: BackendPublicExchangeRateSettings
  alibaba: BackendPublicEnterpriseApplication
  alibaba_crossborder: BackendPublicEnterpriseApplication
  onebound: BackendPublicOneBoundApplication
  alibaba_api_application: "alibaba" | "alibaba_crossborder" | "onebound"
  crossborderbus_secret_configured: boolean
  gemini_canvas_url: string
}

export interface BackendTariffVersion {
  version: string
  effective_date: string
  rules_count: number
  error: string
}

export interface BackendTariffSettings {
  version: string
  effective_date: string
  rules_count: number
  error: string
  platform: "yandex" | "ozon"
  source: "personal" | "shared"
  shared: BackendTariffVersion
  update_available: boolean
}

export interface BackendTariffSettingsResponse {
  ok: boolean
  items: Array<BackendTariffSettings>
}

export interface BackendTariffRule {
  id: string
  name: string
  carrier: string
  service: string
  transport: string
  group: string
  currency: string
  fixed: string
  per_g: string
  step_g: string
  min_g: string
  max_g: string
  price_min: string
  price_max: string
  price_currency: string
  max_edge_cm: string
  max_sum_cm: string
  max_dims_cm?: string
  volume_divisor_g: string
  battery: boolean | null
  battery_note?: string
  liquid: boolean | null
  min_monthly_orders?: number | null
  source_cell: string
}

export interface BackendTariffRulesResponse {
  ok: boolean
  platform: "yandex" | "ozon"
  source: "personal" | "shared"
  version: string
  filename: string
  sheet: string
  imported_at: string
  effective_date: string
  agency_fee_rub?: string
  warnings: Array<string>
  calculation_notes: Array<string>
  rules: Array<BackendTariffRule>
}

export interface BackendTariffFieldChange {
  before: unknown
  after: unknown
}

export interface BackendTariffRuleChange {
  id: string
  name: string
  fields: Record<string, BackendTariffFieldChange>
}

export interface BackendTariffDiff {
  after_version: string
  added: Array<Record<string, unknown>>
  removed: Array<Record<string, unknown>>
  changed: Array<BackendTariffRuleChange>
  policy_change: unknown
  status: string
}

export interface BackendWechatChannelStatus {
  ok: boolean
  bound: boolean
  connected: boolean
  status: string
  conversation_id: string
  qr_image: string
  error: string
  pending_deliveries: number
  forward_types: Array<"reply" | "progress" | "approval" | "error" | "command">
}

export interface BackendOrderCenterFilters {
  shop?: string
  procurement_status?: "" | "unpurchased" | "partial" | "purchased" | "unknown"
  declaration_status?: "" | "unsubmitted" | "submitting" | "unknown" | "created" | "error" | "cancelled"
  warehouse_status?: "" | "NEW" | "FULFILLMENT_CREATED" | "WAITING_DOMESTIC_SHIPMENT" | "WAREHOUSE_RECEIVED" | "PACKING" | "SHIPPED" | "COMPLETED" | "EXCEPTION" | "CANCELLED"
  has_waybill?: "" | "yes" | "no"
  domestic_status?: "" | "waiting" | "in_transit" | "signed" | "unsigned" | "unknown"
  domestic_carrier?: string
  receiving_warehouse?: string
  platform_carrier?: string
  exception_type?: "" | "any" | "purchase" | "label" | "declaration" | "warehouse"
  deadline_from?: string
  deadline_to?: string
  deadline_status?: "" | "today" | "tomorrow" | "overdue"
  time_zone?: string
}

export interface BackendOrderChatAttachment {
  name: string
  url: string
}

export interface BackendOrderChatMessage {
  id: string
  sender: string
  created_at: string
  text: string
  attachments: Array<BackendOrderChatAttachment>
}

export interface BackendOrderChatHistory {
  ok: boolean
  chat_id: string
  messages: Array<BackendOrderChatMessage>
}

export interface BackendOrderChatSent {
  ok: boolean
  chat_id: string
}

export interface BackendAlibabaPurchaseAddressFields {
  fullName: string
  mobile: string
  phone: string
  provinceText: string
  cityText: string
  areaText: string
  townText: string
  address: string
  postCode: string
}

export interface BackendAlibabaPurchaseAddressCandidate {
  id: string
  kind: string
  label: string
  text: string
  is_default: boolean
  blocked_reason: string
}

export interface BackendAlibabaPurchaseAddresses {
  ok: boolean
  items: Array<BackendAlibabaPurchaseAddressCandidate>
  notice: string
}

export interface BackendAlibabaParsedPurchaseAddress {
  ok: boolean
  address: BackendAlibabaPurchaseAddressFields
  warnings: Array<string>
}

export interface BackendAlibabaPaymentAgreement {
  channel: "alipay" | "shegou"
  ready: boolean
  signed: boolean
  bound: boolean
  sign_url: string
  message: string
}

export interface BackendAlibabaPurchasePayment {
  state: string
  channel: string
  amount_fen: number
  request_id: string
  message: string
}

export interface BackendAlibabaSelfPurchaseCandidate {
  id: string
  offer_id: string
  sku_id: string
  specification: string
  product_url: string
}

export interface BackendAlibabaBatchPurchaseItem {
  line_key: string
  component_key?: string
  title: string
  supplier: string
  candidate: BackendAlibabaSelfPurchaseCandidate
  quantity: number
}

export interface BackendAlibabaSelfPurchasePreview {
  items?: Array<BackendAlibabaBatchPurchaseItem>
  supplier?: string
  candidate: BackendAlibabaSelfPurchaseCandidate
  quantity: number
  recipient: string
  address: string
  phone: string
  goods_fen: number
  shipping_fen: number
  total_fen: number
  flow: string
  pay_channels: Array<string>
  expires_at: number
}

export interface BackendAlibabaSelfPurchaseRecord {
  payment?: BackendAlibabaPurchasePayment | null
  purchase_record_ids?: Array<string>
  id: string
  state: string
  preview: BackendAlibabaSelfPurchasePreview
  order_numbers: Array<string>
  order_status: string
  message: string
  pay_channel: string
  created_at: string
  purchase_record_id: string
}

export interface BackendAlibabaSelfPurchaseComponentOption {
  component_key: string
  specification: string
  supplier: string
  unit_quantity: number
  required_quantity: number
  purchased_quantity: number
  remaining_quantity: number
  can_purchase: boolean
  blocked_reason: string
  candidate: BackendAlibabaSelfPurchaseCandidate | null
  records: Array<BackendAlibabaSelfPurchaseRecord>
}

export interface BackendAlibabaSelfPurchaseOptions {
  warehouse_required: boolean
  receiving_revision: number
  warehouse_name: string
  receiving_address: BackendAlibabaPurchaseAddressFields | null
  ok: boolean
  remaining_quantity: number
  can_purchase: boolean
  blocked_reason: string
  is_bundle?: boolean
  line_quantity?: number
  components?: Array<BackendAlibabaSelfPurchaseComponentOption>
  candidates: Array<BackendAlibabaSelfPurchaseCandidate>
  records: Array<BackendAlibabaSelfPurchaseRecord>
}

export interface BackendAlibabaBatchPurchaseLine {
  line_key: string
  component_key?: string
  is_bundle?: boolean
  unit_quantity?: number
  line_quantity?: number
  bundle_title?: string
  title: string
  sku: string
  supplier: string
  options: BackendAlibabaSelfPurchaseOptions
}

export interface BackendAlibabaBatchPurchaseOptions {
  ok: boolean
  warehouse_required?: boolean
  receiving_revision?: number
  warehouse_name?: string
  receiving_address?: BackendAlibabaPurchaseAddressFields | null
  lines: Array<BackendAlibabaBatchPurchaseLine>
  records: Array<BackendAlibabaSelfPurchaseRecord>
}

export interface BackendDirectPurchaseResolvedSku {
  sku_id: string
  spec_id: string
  specification: string
  price: string
  stock: string
  image: string
  purchasable: boolean
  block_reason: string
}

export interface BackendDirectPurchaseResolvedProduct {
  ok: boolean
  resolve_token: string
  offer_id: string
  product_url: string
  title: string
  supplier: string
  main_image: string
  skus: Array<BackendDirectPurchaseResolvedSku>
}

export interface BackendDirectPurchasePreviewItem {
  offer_id: string
  sku_id: string
  spec_id: string
  specification: string
  price: string
  image: string
  quantity: number
}

export interface BackendDirectPurchasePreviewView {
  offer_id: string
  product_url: string
  title: string
  supplier: string
  main_image: string
  items: Array<BackendDirectPurchasePreviewItem>
  total_quantity: number
  recipient: string
  phone: string
  address: string
  goods_fen: number
  shipping_fen: number
  total_fen: number
  flow: string
  pay_channels: Array<string>
  expires_at: number
}

export interface BackendDirectPurchaseRecord {
  id: string
  state: string
  preview: BackendDirectPurchasePreviewView
  payment: BackendAlibabaPurchasePayment | null
  order_numbers: Array<string>
  order_status: string
  order_status_code: string
  message: string
  pay_channel: string
  quota_credited: boolean
  created_at: string
  updated_at: string
}

export interface BackendDirectPurchaseState {
  ok: boolean
  configured: boolean
  authorized: boolean
  session_ready: boolean
  member_id: string
  account_name: string
  blocked_reason: string
  records: Array<BackendDirectPurchaseRecord>
  page: number
  per_page: number
  total: number
  record_count: number
  unpaid_count: number
}

export interface BackendAlibabaOrderStatus {
  order_number: string
  status: string
  status_label: string
}

export interface BackendAlibabaLogisticsStep {
  time: string
  description: string
}

export interface BackendAlibabaParcel {
  logistics_id: string
  company: string
  tracking_number: string
  status: string
  status_label: string
  steps: Array<BackendAlibabaLogisticsStep>
}

export interface BackendAlibabaPurchaseProduct {
  item_id: string
  quantity: number | null
  offer_id: string
  sku_id: string
  spec_id: string
  name: string
  specification: string
  image_url: string
}

export interface BackendAlibabaPurchaseQueryResult {
  ok: boolean
  record_id: string
  order_number: string
  checked_at: string
  order: BackendAlibabaOrderStatus | null
  logistics: Array<BackendAlibabaParcel> | null
  logistics_warning: string
  logistics_checked_at?: string
  products: Array<BackendAlibabaPurchaseProduct>
}

export interface BackendPurchasePackageStatus {
  id: string
  order_numbers: Array<string>
  company: string
  tracking_number: string
  source: "order" | "logistics"
  status: string
  status_label: string
  updated_at: string
  stale: boolean
}

export interface BackendPurchaseTrackingSummary {
  packages?: Array<BackendPurchasePackageStatus>
  orders: Array<BackendAlibabaOrderStatus>
  unknown_count: number
  has_waybill: boolean
  stale: boolean
}

export interface BackendPurchaseProgressView {
  state: "syncing" | "synced" | "pending_review" | "locked" | "error"
  attempted_at: string
  message: string
  error: string
  data: BackendAlibabaPurchaseQueryResult | null
}

export interface BackendOperationAvailability {
  desktop_reason: string
  blocked_use_cases: Record<string, string>
  desktop_use_cases: Array<string>
  delegated_use_cases: Array<string>
}

export interface BackendDesktopHandoffCreated {
  ok: boolean
  request_id: string
  expires_in: number
}

export interface BackendDesktopHandoffStatus {
  ok: boolean
  opened: boolean
}

export interface BackendDesktopHandoffResolved {
  ok: boolean
  target: string
  state: Record<string, unknown>
  opened: boolean
}

export interface BackendDesktopInstaller {
  label: string
  version: string
  url: string
}

export interface BackendDesktopInstallers {
  ok: boolean
  items: Array<BackendDesktopInstaller>
}

export interface BackendDesktopUpdateNotice {
  version: string
  minimum: string
  required: boolean
}

export interface BackendApiResponse {
  schemaVersion?: number
  ok?: boolean
  error?: string
  error_code?: string
  message?: string
  status?: string
  verification?: BackendCollectionVerification
  data?: unknown
  items?: Array<unknown>
  product?: Record<string, unknown>
  productsIndex?: Array<Record<string, unknown>>
  draftsIndex?: Array<Record<string, unknown>>
  task?: Record<string, unknown>
}

export interface BackendAppStateResponse {
  schemaVersion: number
  ok: boolean
  product: BackendProduct
  appConfig: Record<string, unknown>
  storeConfig: Record<string, unknown>
  storeAuthSummary: Record<string, unknown>
  mercadolibreAuthChecklist: Record<string, unknown>
  imagePool: Array<Record<string, unknown>>
  sourceImages: Array<string>
  generatedImages: Array<Record<string, unknown>>
  platformOptions: Array<Record<string, unknown>>
  outputDir: string
  approvalToken: string
}

export interface BackendDraftClaimTarget {
  platform: string
  site: string
  language: string
}

export interface BackendCollectionVerification {
  browser_tab_id: string
  source_url: string
  platform: string
}

export interface BackendCollectionVerificationStatus {
  ok: boolean
  status: "waiting_verification" | "loading" | "ready" | "unavailable"
  message: string
}

export interface BackendCollectionLink {
  id: string
  revision: number
  url: string
  mode: "browser" | "api"
  status: "pending" | "running" | "waiting_verification" | "success" | "failed" | "unconfirmed"
  platform: string
  createdAt: string | null
  updatedAt: string
  title?: string
  productId?: string
  image?: string
  price?: string
  currency?: string
  skuCount?: number
  imageCount?: number
  partial?: boolean
  error?: string
  errorCode?: string
  message?: string
  nextAction?: string
  screenshot?: string
  snapshot?: string
}

export interface BackendCollectionLinkEvent {
  at: string
  status: "pending" | "running" | "waiting_verification" | "success" | "failed" | "unconfirmed"
  message: string
  code: string
}

export interface BackendAiCapabilityProfile {
  version?: number
  tested?: boolean
  connection_type?: string
  provider_id?: string
  api_style?: string
  model?: string
  base_url?: string
  request_mode?: string
  operation?: string
  strategy?: string
  tested_at?: string
  probe_version?: string
  configuration_fingerprint?: string
  supports_tool_choice_required?: boolean
  observed_thinking?: boolean
}

export interface BackendAiModelConfig {
  id?: string
  name?: string
  connection_type?: string
  api_location?: string
  api_device_id?: string
  api_device_current?: boolean
  api_connection_id?: string
  provider_id?: string
  provider?: string
  api_style?: string
  base_url?: string
  model?: string
  capabilities?: Array<string>
  disabled_capabilities?: Array<string>
  system_managed?: boolean
  system_removable?: boolean
  capability_profiles?: Record<string, BackendAiCapabilityProfile>
  timeout_seconds?: number
  thinking_enabled?: boolean
  thinking_level?: string
  max_concurrency?: number
  canvas_managed?: boolean
  canvas_url?: string
  local_connection_id?: string
  local_config_fingerprint?: string
  browser_provider?: string
  browser_mode?: string
  browser_profile?: string
  browser_port?: string
  browser_url?: string
  browser_proxy?: string
  extra?: Record<string, unknown>
  enabled?: boolean
}

export interface BackendCanvasAccountSummary {
  id?: string
  profile?: string
  email?: string
  name?: string
  enabled?: boolean
  status?: string
  last_checked_at?: string
  last_error?: string
  cooldown_seconds?: number
  busy?: boolean
  preview_cached?: boolean
}

export interface BackendCanvasAccountStatus {
  scope: string
  desktop_online: boolean
  accounts: Array<BackendCanvasAccountSummary>
}

export interface BackendCanvasImageModelOption {
  id: string
  label: string
  supports_thinking_level: boolean
  description: string
}

export interface BackendCanvasThinkingLevelOption {
  value: string
  label: string
  description: string
}

export interface BackendAiReasoningSettings {
  mode?: string
  effort?: string
  budget_tokens?: number
}

export interface BackendAiBrowserPreset {
  id: string
  label: string
  description: string
  model: BackendAiModelConfig
  supported_capabilities: Array<string>
}

export interface BackendAiGenerationSettings {
  temperature?: number
  max_output_tokens?: number
  reasoning?: BackendAiReasoningSettings
}

export interface BackendAiUseCaseBinding {
  model_id?: string
  timeout_override_seconds?: number
  generation?: BackendAiGenerationSettings
}

export interface BackendWatermarkSettings {
  text: string
  image_data_url: string
  opacity: number
  size_percent: number
  density: number
  color: string
}

export interface BackendWatermarkPreview {
  preview_url: string
  sample_name: string
  message: string
}

export interface BackendSystemSettings {
  orders_auto_sync_interval_hours: number
  watermark: BackendWatermarkSettings
  wechat_forward_types: Array<"reply" | "progress" | "approval" | "error" | "command">
}

export interface BackendAppConfig {
  system_settings?: BackendSystemSettings
  forbidden_categories?: BackendForbiddenCategories
  image_hosting?: Record<string, unknown>
  image_presets?: Record<string, unknown>
  ai_tool_approval_mode?: "ask" | "auto" | "full"
  ai_sku_strategy_default?: BackendAiSkuStrategyDefault
  ai_models?: Array<BackendAiModelConfig>
  ai_use_case_bindings?: Record<string, BackendAiUseCaseBinding>
  pricing?: Record<string, unknown>
  pricing_defaults?: Record<string, unknown>
  yandex_warehouses?: Record<string, unknown>
  pricing_templates?: Record<string, unknown>
  browser?: Record<string, unknown>
}

export interface BackendStoreConfig {
  mercadolibre?: Record<string, unknown>
  yandex?: Record<string, unknown>
  ozon?: Record<string, unknown>
}

export interface BackendImageItem {
  hosting_profile_id?: string
  delivery_fingerprint?: string
  delivery_provider?: string
  storage_key?: string
  content_sha256?: string
  watermark_fingerprint?: string
  delivery_source_sha256?: string
  watermark_source_url?: string
  url?: string
  id?: string
  path?: string
  thumb_url?: string
  preview_url?: string
  original_url?: string
  fallback_thumb_url?: string
  fallback_preview_url?: string
  width?: number
  height?: number
  size_label?: string
  origin?: string
  usage?: string
  platforms?: Array<string>
  selected?: boolean
  is_main?: boolean
  is_sku?: boolean
  order?: number
  status?: string
  sku?: string
  note?: string
  derived_from_id?: string
  source_asset_id?: string
  target_language?: string
  provider?: string
  translate_job_id?: string
  delivery_error?: string
  platform_picture_id?: string
  mercadolibre_picture_id?: string
  upload_status?: string
  upload_error?: string
  uploaded_at?: string
  platform_uploads?: Record<string, Record<string, unknown>>
  raw?: Record<string, unknown>
}

export interface BackendDraftImageRef {
  asset_id?: string
  role?: string
  order?: number
  label?: string
  note?: string
  alt_text?: string
  source_asset_id?: string
}

export interface BackendImageBatchItemPayload {
  index: number
  source_id: string
  source_url: string
  status: "queued" | "running" | "success" | "failed"
  result_urls: Array<string>
  error: string
  outcome_unknown: boolean
  started_at: string
  finished_at: string
  result_asset_ids?: Array<string>
  error_code?: string
  trace?: Record<string, unknown> | null
}

export interface BackendImageBatchSnapshot {
  conversation_id: string
  product_id: string
  draft_id: string
  prompt: string
  items: Array<BackendImageBatchItemPayload>
  created_at: string
  updated_at: string
  queued: number
  running: number
  success: number
  failed: number
  total: number
  completed: number
  terminal: boolean
  image_set?: BackendImageSetPlanPayload | null
}

export interface BackendImagePreparationProgress {
  batch_id: string
  draft_id: string
  status: "queued" | "needs_confirmation" | "needs_sku_visual_facts" | "kept" | "generated" | "failed" | "needs_selection"
  message: string
  planned_count: number
}

export interface BackendImageBatchState {
  ok: boolean
  image_batch: BackendImageBatchSnapshot | null
  image_preparation: BackendImagePreparationProgress | null
}

export interface BackendImagePresetSlotPayload {
  key: string
  title: string
  role: "main" | "detail" | "scene" | "selling_point" | "material" | "size" | "package"
  prompt: string
}

export interface BackendImageStylePresetPayload {
  id: string
  name: string
  description: string
  builtin: boolean
  platforms: Array<string>
  aspect_ratio: "auto" | "1:1" | "3:4" | "4:3"
  default_common_strategy?: "redraw_each" | "preset_slots"
  allow_main_image_text?: boolean
  style_prompt: string
  main_page_prompt: string
  secondary_page_prompt: string
  sku_page_prompt: string
  missing_sku_page_prompt: string
  slots: Array<BackendImagePresetSlotPayload>
}

export interface BackendImagePresetsConfigurationPayload {
  default_preset_by_platform: Record<string, string>
  custom_presets: Array<BackendImageStylePresetPayload>
}

export interface BackendImagePresetsViewPayload {
  default_preset_by_platform: Record<string, string>
  presets: Array<BackendImageStylePresetPayload>
  builtin_presets?: Array<BackendImageStylePresetPayload>
  builtin_system_prompt?: string
}

export interface BackendImageSetPagePayload {
  key: string
  title: string
  role: "main" | "detail" | "scene" | "selling_point" | "material" | "size" | "package"
  prompt: string
  source_image_ids: Array<string>
  scope?: "common" | "sku"
  sku_ids?: Array<string>
  sku_source_mode?: "original" | "synthesized"
  visual_description?: string
}

export interface BackendImageSetPlanPayload {
  style: string
  pages: Array<BackendImageSetPagePayload>
  mode?: "preset_direct" | "custom_plan"
  common_strategy?: "redraw_each" | "preset_slots" | null
  preset_id?: string
  user_prompt?: string
  aspect_ratio?: "auto" | "1:1" | "3:4" | "4:3"
  allow_main_image_text?: boolean
}

export interface BackendSkuVisualSpecPayload {
  sku_ids: Array<string>
  reference_image_ids: Array<string>
  visual_description: string
}

export interface BackendMissingSkuGroupPayload {
  group_key: string
  sku_ids: Array<string>
  names: Array<string>
  options_summary: string
  has_visual_facts: boolean
  auto_description: string
  candidate_reference_ids: Array<string>
  is_bundle?: boolean
}

export interface BackendDraftSkuImageInspectionPayload {
  bound_sku_count: number
  missing_with_facts: Array<BackendMissingSkuGroupPayload>
  missing_needs_visual_fact: Array<BackendMissingSkuGroupPayload>
  candidate_reference_ids: Array<string>
}

export interface BackendMercadoLibreMarketplaceBinding {
  seller_id: string
  site_id: string
  logistic_type: string
  business_model: string
  pricing_model: string
  user_product: boolean | null
}

export interface BackendMercadoLibreMarketplaceUser {
  user_id: string
  site_id: string
  marketplace_bindings: Array<BackendMercadoLibreMarketplaceBinding>
}

export interface BackendMercadoLibreMarketPublication {
  site_id?: string
  seller_id?: string
  logistic_type?: string
  item_id?: string
  user_product_id?: string
  status?: string
  price?: number | string
  net_proceeds?: number | string
  free_shipping?: boolean
  sale_terms?: Array<Record<string, unknown>>
  currency_id?: string
  listing_type_id?: string
  error?: Record<string, unknown> | Array<unknown> | string
  last_operation?: Record<string, unknown>
  updated_at?: string
}

export interface BackendMercadoLibrePublication {
  model?: string
  account_user_id?: string
  parent_item_id?: string
  parent_user_product_id?: string
  siteless_user_product_id?: string
  siteless_family_id?: string
  seller_id?: string
  family_name?: string
  status?: string
  markets?: Array<BackendMercadoLibreMarketPublication>
  confirmed_payload?: Record<string, unknown>
  error?: Record<string, unknown> | Array<unknown> | string
  last_operation?: Record<string, unknown>
  updated_at?: string
}

export interface BackendConfirmedEdgeEstimate {
  low: number
  suggested: number
  high: number
  basis: string
  origin?: "ai" | "derived" | "supplier"
}

export interface BackendProductDimensionSource {
  kind: "image" | "ocr" | "group" | "reference"
  sha256?: string
  ocr_version?: string
  source_sku_id: string
  asset_id: string
  value: number
  basis: string
}

export interface BackendProductSkuBundleComponent {
  sku_id: string
  quantity: number
}

export interface BackendProductSku {
  id?: string
  master_sku?: string
  source_sku_id?: string
  source_offer_id?: string
  source_spec_id?: string
  name?: string
  options?: Record<string, string>
  cost_cny?: string
  supplier_stock?: string
  image_asset_id?: string
  barcode?: string
  product_dimensions?: Record<string, string>
  product_dimension_basis?: string
  product_dimension_sources?: Record<string, BackendProductDimensionSource>
  packaging_profile?: "auto" | "soft_bag" | "carton" | "fragile" | "retail_box"
  package_mode?: "derived" | "independent" | "manual"
  rigid_capacity_ml?: number
  package_dimensions?: Record<string, string>
  package_estimates?: Record<string, BackendConfirmedEdgeEstimate>
  battery?: boolean
  liquid?: boolean
  active?: boolean
  source_snapshot?: Record<string, unknown>
  bundle_components?: Array<BackendProductSkuBundleComponent>
  weight_override?: boolean
}

export interface BackendSourceVideoAsset {
  url?: string
  cover_url?: string
  title?: string
  position?: string
}

export interface BackendVideoAsset {
  id: string
  filename: string
  size_bytes: number
  duration: number
  width: number
  height: number
  fps: number
  codec: string
  source_url?: string
  kind?: string
  project_id?: string
  source_id?: string
}

export interface BackendProductSource {
  source_platform?: string
  source_url?: string
  title?: string
  price?: string
  legacy_product_cost_cny?: string
  currency?: string
  material?: string
  package_contents?: Array<string>
  variants?: Array<Record<string, unknown>>
  skus?: Array<Record<string, unknown>>
  attributes?: Record<string, unknown>
  attribute_matches?: Record<string, unknown>
  dimensions?: Record<string, string>
  package_dimensions?: Record<string, string>
  product_weight_kg?: string
  package_weight_kg?: string
  weight_kg?: string
  images?: Array<string>
  image_pool?: Array<BackendImageItem>
  source_videos?: Array<BackendSourceVideoAsset>
  video_pool?: Array<BackendVideoAsset>
  collect_status?: string
  collect_logs?: Array<unknown>
  collect_diagnostics?: Record<string, unknown>
  brand?: string
  model?: string
  sku?: string
  created_at?: string
}

export interface BackendMercadoLibreSiteToSell {
  site_id?: string
  logistic_type?: string
  price?: number | string
  net_proceeds?: number | string
  listing_type_id?: string
  status?: string
  free_shipping?: boolean
  sale_terms?: Array<Record<string, unknown>>
}

export interface BackendDraftCategoryBlock {
  code?: string
  reason?: string
  matched_category_ids?: Array<string>
  matched_forbidden_ids?: Array<string>
  checked_at?: string
}

export interface BackendCopyBasis {
  version?: number
  platform?: string
  language?: string
  sku_facts?: Record<string, string>
  shared_copy_digest?: string
  sku_title_digests?: Record<string, string>
  review_mode?: "generated" | "manual_confirmed"
}

export interface BackendDraftTargetSite {
  platform?: string
  site?: string
  language?: string
  listing_currency?: string
  currency_fingerprint?: string
  category_id?: string
  description_category_id?: string
  category_path?: string
  attributes?: Record<string, unknown>
  validation_errors?: Array<unknown>
  category_precheck?: Record<string, unknown>
  category_block?: BackendDraftCategoryBlock
  publish_status?: string
  status?: string
  last_precheck?: Record<string, unknown>
  last_precheck_target?: Record<string, unknown>
  last_publish_task?: Record<string, unknown>
  sites_to_sell?: Array<BackendMercadoLibreSiteToSell>
}

export interface BackendPlatformDraft {
  images_manually_modified_at?: string
  image_preparation?: Record<string, string>
  sku_items?: Array<Record<string, unknown>>
  grouping?: Record<string, unknown>
  draft_id?: string
  product_id?: string
  source_product_id?: string
  platform?: string
  platforms?: Array<string>
  enabled?: boolean
  site?: string
  country?: string
  status?: string
  publish_status?: string
  global_title?: string
  title?: string
  description?: string
  category_id?: string
  description_category_id?: string
  category_path?: string
  target_sites?: Array<BackendDraftTargetSite>
  attributes?: Record<string, unknown>
  pricing?: Record<string, unknown>
  search_terms?: Array<string>
  copy_warnings?: Array<string>
  language?: string
  validation_errors?: Array<unknown>
  images?: Array<BackendDraftImageRef>
  video_asset_ids?: Array<string>
  sale_terms?: Array<Record<string, unknown>>
  guarantee_period?: Record<string, unknown>
  allow_gtin_exemption?: boolean
  shipping?: Record<string, unknown>
  category_precheck?: Record<string, unknown>
  category_block?: BackendDraftCategoryBlock
  last_precheck?: Record<string, unknown>
  last_precheck_target?: Record<string, unknown>
  last_publish_task?: Record<string, unknown>
  ai_copy_ready?: boolean
  copy_generated_at?: string
  copy_source?: string
  copy_operation_key?: string
  copy_sku_ids?: Array<string>
  copy_basis?: BackendCopyBasis
  created_at?: string
  updated_at?: string
}

export interface BackendProduct {
  schema_version?: number
  product_id?: string
  name?: string
  brand?: string
  model?: string
  category?: string
  target_customer?: string
  sku?: string
  stock?: string
  upc?: string
  materials?: Array<string>
  package_includes?: Array<string>
  colors?: Array<string>
  avoid_claims?: Array<string>
  dimensions?: string
  weight_kg?: string
  source?: BackendProductSource
  drafts?: Record<string, BackendPlatformDraft>
  marketplace_terms?: Record<string, unknown>
  attributes?: Record<string, unknown>
  listing_overrides?: Record<string, unknown>
  copy_results?: Record<string, unknown>
  sku_items?: Array<BackendProductSku>
  pricing_defaults?: Record<string, unknown>
  publish_preview?: Record<string, unknown>
  collect_status?: string
  collect_logs?: Array<unknown>
  workflow_statuses?: Record<string, string>
  in_library?: boolean
  created_at?: string
  updated_at?: string
}

export interface BackendOcrLine {
  text: string
  score: number
  poly: Array<Array<number>>
}

export interface BackendSkuOcrRow {
  sku_id: string
  asset_id: string
  sha256: string
  status: "unavailable" | "pending" | "ready" | "empty"
  image_url: string
  match_text: string
  lines: Array<BackendOcrLine>
  candidates: Record<string, number>
}

export interface BackendSkuOcrResult {
  product_id: string
  updated_at: string
  version: string
  rows: Array<BackendSkuOcrRow>
}

export interface BackendPublishConfirmation {
  submitted_at?: string
  next_check_at?: string
  last_checked_at?: string
  check_error?: string
  requires_attention?: boolean
}

export interface BackendPublishPlatformState {
  platform?: string
  product_id?: string
  draft_id?: string
  site?: string
  status?: string
  stage?: string
  error?: string
  result?: Record<string, unknown> | null
  attempts?: number
  created_at?: string
  updated_at?: string
  category_id?: string
  confirmation?: BackendPublishConfirmation
}

export interface BackendPublishJob {
  job_id?: string
  draft_id?: string
  status?: string
  product_name?: string
  product?: BackendProduct
  platforms?: Record<string, BackendPublishPlatformState>
  persisted_drafts?: Record<string, Record<string, unknown>>
  created_at?: string
  updated_at?: string
}

export interface BackendPublishJobSiteToSellSummary {
  site_id: string
  logistic_type: string
}

export interface BackendPublishJobMarketResultSummary {
  site_id: string
  logistic_type: string
  status: string
  item_id: string
  error: string
  error_code: string
}

export interface BackendPublishJobPlatformSummary {
  platform: string
  draft_id: string
  site: string
  sites_to_sell: Array<BackendPublishJobSiteToSellSummary>
  market_results: Array<BackendPublishJobMarketResultSummary>
  status: string
  stage: string
  attempts: number
  error: string
  error_code: string
  next_action: string
  updated_at: string
  confirmation: BackendPublishConfirmation
}

export interface BackendPublishJobSummary {
  job_id: string
  product_id: string
  product_name: string
  draft_id: string
  status: string
  raw_status: string
  stage: string
  attempts: number
  error: string
  error_code: string
  next_action: string
  platforms: Array<BackendPublishJobPlatformSummary>
  created_at: string
  updated_at: string
}

export interface BackendTaskConfirmationSummary {
  state: string
  checks_used: number
  checks_remaining: number
  requests_used: number
  requests_remaining: number
  last_checked_at: number
  next_check_at: number
  deadline_at: number
  error: string
}

export interface BackendQueueTask {
  id: string
  job_id: string
  source: "publish" | "online"
  origin: string
  platform: string
  account_id: string
  operation: string
  title: string
  target_id: string
  status: string
  business_status: string
  created_at: string
  updated_at: string
  error: string
  protection: string
  confirmation: BackendTaskConfirmationSummary | null
  can_check: boolean
  can_retry: boolean
}

export interface BackendTaskQueueResponse {
  ok: boolean
  items: Array<BackendQueueTask>
  total: number
  page: number
  accounts: Array<string>
}

export interface BackendTaskQueueDetail {
  ok: boolean
  task: BackendQueueTask
  detail: Record<string, unknown>
}

export interface BackendOzonExportTemplateAttribute {
  column: string
  attr_id: string
  name: string
  value_type: string
  required: boolean
  is_collection: boolean
  max_value_count: number
  options: Array<string>
  options_total: number
  ai_fillable: boolean
  description: string
}

export interface BackendOzonExportTemplate {
  category: string
  category_id: string
  currency: string
  required_fields: Array<string>
  extra_fields: Record<string, string>
  type_options: Array<string>
  type_ids?: Record<string, string>
  attributes: Array<BackendOzonExportTemplateAttribute>
}

export interface BackendOzonExportRowPricing {
  mode: "yandex" | "recalculate"
  status: "yandex" | "calculated" | "manual" | "error"
  source_price_cny: string
  cost_cny: string
  cost_source: "local" | "sku" | "override" | "missing" | ""
  domestic_freight_cny: string
  packaging_cost_cny: string
  other_cost_cny: string
  shipping_cny: string
  ogl_group: string
  billable_weight_g: string
  volume_weight_g: string
  break_even_cny: string
  import_vat_cny: string
  commission_band_rub: string
  electronic_fee_cny: string
  return_loss_cny: string
  commission_percent: string
  commission_cny: string
  commission_source: "official" | "shop" | "manual" | "missing" | ""
  commission_detail?: string
  official_commission_percent?: string
  payment_fee_cny: string
  other_fee_cny: string
  total_cost_cny: string
  profit_cny: string
  margin_percent: string
  is_loss: boolean
  error: string
}

export interface BackendOzonExportRow {
  listing_id: string
  seller_sku: string
  version: string
  title_before: string
  title_changed: boolean
  fields: Record<string, string>
  field_sources: Record<string, "rule" | "override" | "template">
  errors: Array<string>
  warnings: Array<string>
  pricing: BackendOzonExportRowPricing
}

export interface BackendOzonExportSummary {
  total: number
  ready: number
  missing: number
  barcode_missing: number
  title_changed: number
}

export interface BackendOzonExportPricingSummary {
  mode: "yandex" | "recalculate"
  import_vat_percent: string
  target_margin_percent: string
  commission_mode: "auto" | "manual"
  commission_percent: string
  commission_status: "unused" | "official" | "manual" | "manual_required"
  commission_message: string
  rub_cny_rate: string
  ogl_tariff_version: string
  default_payment_fee_percent: string
  default_other_fee_percent: string
  default_return_rate_percent: string
  matched_local_cost: number
  missing_local_cost: number
  loss_count: number
  commission_version?: string
  commission_effective_from?: string
  commission_revision?: number
  commission_origin?: string
  commission_shops?: Array<string>
}

export interface BackendOzonCommissionCandidate {
  id: string
  name_ru: string
  name_zh: string
  name_en: string
  category_ru: string
  category_zh: string
  category_en: string
  rates: Array<string>
}

export interface BackendOzonCommissionRule {
  shop: string
  category_id: string
  type_id: string
  brand: string
  band: string
  percent: string
  valid_from: string
  valid_until: string
  evidence: string
}

export interface BackendOzonCommissionView {
  ok: boolean
  revision: number
  version: string
  effective_from: string
  origin: string
  imported_at: string
  bands: Array<string>
  items: Array<BackendOzonCommissionCandidate>
  total: number
  mapping: string
  corrections: Array<BackendOzonCommissionRule>
  shops: Array<string>
}

export interface BackendOzonExportPreview {
  ok: boolean
  template: BackendOzonExportTemplate
  rows: Array<BackendOzonExportRow>
  summary: BackendOzonExportSummary
  pricing: BackendOzonExportPricingSummary
  preview_fingerprint: string
}

export interface BackendOzonExportAiFillRow {
  listing_id: string
  seller_sku: string
  template_fields: Record<string, string>
  filled_count: number
  skipped_invalid: Array<string>
}

export interface BackendOzonExportAiFillResponse {
  ok: boolean
  model_name: string
  groups_processed: number
  total_filled: number
  rows: Array<BackendOzonExportAiFillRow>
  warnings: Array<string>
}

export interface BackendOzonExportDownload {
  ok: boolean
  filename: string
  file_base64: string
}
