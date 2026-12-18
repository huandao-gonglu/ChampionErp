<script setup lang="ts">
import { useListSessionsStore } from '@/stores/listSessions'
import { focusTab, tabState } from '@/utils/tabNavigation'
import { desktopOperationReason, hasLocalOperations, modelOperationReason } from '@/utils/desktop'
import { formatDateTime } from '@/utils/format'
import { vDesktop } from '@/utils/desktopHandoffDirective'
import { launchDesktop, useDesktopHandoffContext, receivedDesktopHandoff, acknowledgeDesktopHandoff } from '@/utils/desktopHandoff'
import { computed, inject, reactive, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import { useAccountStore } from '@/stores/account'
import ApiModelPicker from './ApiModelPicker.vue'
import GeminiCanvasSettingsCard from './GeminiCanvasSettingsCard.vue'
import { testAiModel } from '@/api/workflow/settings'
import { useNewApiCatalog } from '@/composables/useNewApiCatalog'
import { applyCapabilityReceipts } from '@/services/aiCapabilityChecks'
import { cancelChatRun } from '@/api/aiWork'
import { useAiChatStore } from '@/stores/aiChat'
import PageHeader from '@/components/layout/PageHeader.vue'
import PageSaveButton from '@/components/layout/PageSaveButton.vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { providePageSaveAction, type PageSaveAction } from '@/composables/usePageSaveAction'
import AlibabaSettingsPanel from '@/components/auth/AlibabaSettingsPanel.vue'
import CrossborderBusSettingsPanel from '@/components/auth/CrossborderBusSettingsPanel.vue'
import OrderIntegrationSettings from '@/components/domain/OrderIntegrationSettings.vue'
import { routeLocationKey } from 'vue-router'
import { CAPABILITY_PROBE_DESCRIPTIONS } from '@/constants/aiCapabilityProbe'
import type {
  AuthResult,
  BackendCanvasAccountStatus,
  BackendCanvasImageModelOption,
  BackendCanvasThinkingLevelOption,
  Marketplace,
  MarketplaceOption,
  MercadoLibreAuthChecklist,
  MercadoLibreTestMode,
  UnknownRecord,
} from '@/types/workflow'
import {
  MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED_MESSAGE,
  mercadoLibreAccountSiteId,
  mercadoLibreHasFullyManagedBinding,
  mercadoLibreListingModel as resolveMercadoLibreListingModel,
  mercadoLibreMarketplaceBindings,
  type MercadoLibreMarketplaceBinding,
} from '@/utils/mercadolibreGlobalSelling'

const DEFAULT_ML_REDIRECT_URI = 'https://example.com/callback'

const props = defineProps<{
  appConfig: UnknownRecord
  aiConfig: UnknownRecord
  storeConfig: UnknownRecord
  storeAuthSummary: UnknownRecord
  platformOptions: MarketplaceOption[]
  mercadolibreChecklist: MercadoLibreAuthChecklist | null
  lastResult: AuthResult | null
  authLink: string
  loading: boolean
  modelsReading?: boolean
  modelsSaving?: boolean
  storeSaving?: boolean
  error?: string
}>()

const emit = defineEmits<{
  saveAi: [config: UnknownRecord]
  testAi: [model: UnknownRecord, onStart?: (id: string) => void]
  testApi: [kind: 'exchange_rate' | '1688', config: UnknownRecord, testValue?: string]
  saveStore: [config: UnknownRecord]
  saveCurrency: [platform: Marketplace, currency: string]
  testAuth: [platform: Marketplace, scope?: string, config?: UnknownRecord]
  refreshChecklist: []
  generateMlLink: [appId: string, redirectUri: string]
  openMlLink: [url: string, browser?: string]
  refreshMlToken: [params: UnknownRecord]
  realMlTest: [mode: MercadoLibreTestMode, categoryId?: string]
  exchangeMlCode: [codeOrUrl: string, params: UnknownRecord]
  clearAuth: [platform: Marketplace]
  clearError: []
}>()

const form = reactive({
  mlAppId: '',
  mlClientSecret: '',
  mlRedirectUri: DEFAULT_ML_REDIRECT_URI,
  mlCode: '',
  mlCategoryId: '',
  yandexApiToken: '',
  yandexCampaignId: '',
  ozonClientId: '',
  ozonApiKey: '',
})

const selectedStorePlatform = ref<Marketplace>('mercadolibre')
const activePinia = getActivePinia()
const accountStore = activePinia ? useAccountStore(activePinia) : null
const isAdmin = computed(() => Boolean(accountStore?.isAdmin))
type AuthSettingsTab = 'ai_models' | 'ai_bindings' | 'stores' | 'crossborderbus' | 'alibaba'
const activeAuthSettingsTab = ref<AuthSettingsTab>('ai_models')
const authRoute = inject(routeLocationKey, undefined)
const preference = activePinia ? useListSessionsStore(activePinia).get('workflow:auth', () => ({ section: activeAuthSettingsTab.value })) : null
const validAuthSections = new Set<AuthSettingsTab>(['ai_models', 'ai_bindings', 'stores', 'crossborderbus', 'alibaba'])
watch(() => authRoute?.query.auth_section, section => {
  const value = Array.isArray(section) ? section[0] : section
  if (value && validAuthSections.has(value as AuthSettingsTab)) {
    activeAuthSettingsTab.value = value as AuthSettingsTab
  } else {
    activeAuthSettingsTab.value = preference?.section || 'ai_models'
  }
}, { immediate: true })
const selectedAiModelIndex = ref(0)
const aiModels = ref<UnknownRecord[]>([])
const aiSettingsError = ref('')
const catalog = useNewApiCatalog()
const catalogSource = computed(() => aiModels.value.find(row => row.system_managed && !row.system_removable))
const addingSystem = ref(false)
const catalogQuery = ref('')
const catalogMatches = computed(() => catalog.items.value.filter(row =>
  row.id.toLowerCase().includes(catalogQuery.value.trim().toLowerCase()),
))
const batch = reactive({
  confirm: false, pending: false, stopping: false, modelId: '', conversation: '',
  keys: [] as string[], results: {} as UnknownRecord, summary: '', error: '',
})
const batchProgress = computed<UnknownRecord>(() => {
  if (!batch.pending || !batch.conversation || !activePinia) return {}
  const chat = useAiChatStore(activePinia)
  if (chat.activeConversationId !== batch.conversation) return {}
  const action = asRecord(asRecord(chat.messages[0]?.metadata).manual_ai_action)
  return action.state === 'running' ? action : {}
})
const aiUseCaseBindings = ref<Record<string, UnknownRecord>>({})
const pendingSave = ref<{ tab: AuthSettingsTab; successText: string } | null>(null)
const saveFeedback = ref<{ tab: AuthSettingsTab; text: string } | null>(null)
const canvasStatus = ref<BackendCanvasAccountStatus>({ scope: 'web_offline', desktop_online: false, accounts: [] })
const API_CONNECTION_TYPE = 'api'
const CLI_CONNECTION_TYPE = 'cli'
const BROWSER_CONNECTION_TYPE = 'browser'
const BROWSER_MODE_MANAGED_PROFILE = 'managed_profile'
const BROWSER_MODE_EXISTING_BROWSER = 'existing_browser'
const PROVIDER_ID_OPENAI = 'openai'
const PROVIDER_ID_ANTHROPIC = 'anthropic'
const PROVIDER_ID_GOOGLE = 'google'
const PROVIDER_ID_DEEPSEEK = 'deepseek'
const PROVIDER_ID_ALIBABA = 'alibaba'
const PROVIDER_ID_OMLX = 'omlx'
const fallbackProviders = [
  { id: PROVIDER_ID_OPENAI, label: 'OpenAI（官方 / 兼容协议）', description: '连接 OpenAI 官方，或 DeepSeek、New API、OpenRouter、硅基流动、vLLM 等任意 OpenAI 兼容服务；系统会自动匹配最合适的 API 协议。', provider_family: 'openai', default_base_url: 'https://api.openai.com/v1', default_api_style: 'openai_compatible', supported_api_styles: ['openai_compatible', 'openai_responses'], model_discovery: 'openai_models', base_url_editable: true },
  { id: PROVIDER_ID_ANTHROPIC, label: 'Anthropic（Claude）', description: '使用 Pydantic AI 原生 Anthropic 协议连接 Claude 官方或 Anthropic 兼容代理。', provider_family: 'anthropic', default_base_url: 'https://api.anthropic.com', default_api_style: 'anthropic_messages', supported_api_styles: ['anthropic_messages'], model_discovery: 'anthropic_models', base_url_editable: true },
  { id: PROVIDER_ID_GOOGLE, label: 'Google Gemini', description: '使用 Pydantic AI 原生 Google Gemini 协议连接 AI Studio 或自定义代理。', provider_family: 'google', default_base_url: 'https://generativelanguage.googleapis.com', default_api_style: 'google_gemini', supported_api_styles: ['google_gemini'], model_discovery: 'google_models', base_url_editable: true },
  { id: PROVIDER_ID_ALIBABA, label: '阿里云百炼 / Qwen', description: '使用 Pydantic AI 的 AlibabaProvider，支持百炼原生 Thinking 与联网参数。', provider_family: 'alibaba', default_base_url: 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1', default_api_style: 'openai_compatible', supported_api_styles: ['openai_compatible', 'openai_responses'], model_discovery: 'openai_models', base_url_editable: true },
  { id: PROVIDER_ID_OMLX, label: 'oMLX（本地模型）', description: '通过 OpenAI 兼容接口连接 oMLX，默认使用 Chat Completions，支持模型 Thinking 开关。', provider_family: 'omlx', default_base_url: 'http://127.0.0.1:8000/v1', default_api_style: 'openai_compatible', supported_api_styles: ['openai_compatible', 'openai_responses'], model_discovery: 'openai_models', base_url_editable: true },
]
const modelListDependencyFields = new Set(['provider_id', 'base_url'])
const capabilityProbeDependencyFields = new Set([
  'api_location',
  'provider_id',
  'api_style',
  'base_url',
  'model',
  'connection_type',
  'cli_tool',
  'command',
  'profile',
  'sandbox',
  'browser_provider',
  'browser_mode',
  'browser_profile',
  'browser_port',
  'browser_url',
  'browser_proxy',
])
const aiRequestPending = ref(false)
const aiRequestMessage = ref('')
const capabilityProbeDialog = reactive({
  open: false,
  capability: '',
  pending: false,
  error: '',
  originalCapabilities: [] as string[],
})
const customRequestBodyEditor = reactive({
  modelId: '',
  text: '',
  error: '',
})

const storePlatforms = computed(() => props.platformOptions.map((platform) => ({
  key: platform.key,
  label: platform.label,
  subtitle: `${platform.sites.map((site) => `${site.label}（${site.code}）`).join('、')}共用同一套授权`,
})))

const authSettingsTabs: Array<{ key: AuthSettingsTab; label: string; summary: string }> = [
  { key: 'ai_models', label: 'AI 模型', summary: '配置模型、能力和连接测试' },
  { key: 'ai_bindings', label: '功能绑定', summary: '模型和功能 Prompt' },
  { key: 'stores', label: '店铺授权', summary: '按一级平台保存，子站点共用凭证' },
  { key: 'alibaba', label: '1688 授权', summary: '采购订单、物流查询与商品采集' },
  { key: 'crossborderbus', label: '跨境巴士', summary: '账号授权与物流收货地址' },
]

const capabilityOptions = [
  { value: 'chat', label: '文本' },
  { value: 'json', label: 'JSON 模式' },
  { value: 'web_search', label: '联网搜索' },
  { value: 'image_understanding', label: '图片理解' },
  { value: 'image_generate', label: '图像生成' },
  { value: 'image_edit', label: '图像编辑' },
  { value: 'tool_calling', label: 'Function Call' },
]
const visibleCapabilityOptions = computed(() => capabilityOptions.filter(item => {
  if (selectedFixedCanvas.value) return item.value === 'image_edit'
  if (selectedAiModelIsApi.value) return true
  return ['chat', 'json', 'web_search', 'image_generate'].includes(item.value)
    || (selectedCanvas.value && item.value === 'image_edit')
}))
const allCapabilityValues = capabilityOptions.map((item) => item.value)
const imageCapabilityValues = new Set(['image_generate', 'image_edit'])
const desktopShell = hasLocalOperations()
const desktopReason = computed(desktopOperationReason)
const localOperations = computed(() => desktopShell && !desktopReason.value)
const connectionTypeOptions = [
  { value: API_CONNECTION_TYPE, label: 'API 服务' },
  { value: CLI_CONNECTION_TYPE, label: '本地 CLI' },
  { value: BROWSER_CONNECTION_TYPE, label: '浏览器网页' },
]
const browserModeOptions = [
  { value: BROWSER_MODE_MANAGED_PROFILE, label: '项目托管 Profile' },
  { value: BROWSER_MODE_EXISTING_BROWSER, label: '连接已打开浏览器' },
]
const fallbackCliTools = [
  { value: 'codex', label: 'Codex CLI', command: 'codex', installed: false, path: '' },
  { value: 'claude', label: 'Claude CLI', command: 'claude', installed: false, path: '' },
  { value: 'gemini', label: 'Gemini CLI', command: 'gemini', installed: false, path: '' },
  { value: 'glm', label: 'GLM CLI', command: 'glm', installed: false, path: '' },
  { value: 'custom', label: '自定义 CLI', command: '', installed: false, path: '' },
]
const cliSandboxOptions = ['read-only', 'workspace-write', 'danger-full-access']
const fallbackImageQualityValues = ['auto', 'low', 'medium', 'high']
const imageQualityLabels: Record<string, string> = {
  auto: '自动',
  low: '低',
  medium: '中',
  high: '高',
}
const reasoningEffortLabels: Record<string, string> = {
  minimal: '最小（minimal）',
  low: '低（low）',
  medium: '中（medium）',
  high: '高（high）',
  xhigh: '极高（xhigh）',
  max: '最大（max）',
}

function asRecord(value: unknown): UnknownRecord {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as UnknownRecord : {}
}

function textValue(value: unknown): string {
  return String(value ?? '').trim()
}

function firstText(...values: unknown[]): string {
  for (const value of values) {
    const text = textValue(value)
    if (text) return text
  }
  return ''
}

function normalizeConnectionType(value: unknown): string {
  const text = firstText(value).toLowerCase()
  if (text === CLI_CONNECTION_TYPE) return CLI_CONNECTION_TYPE
  if (text === BROWSER_CONNECTION_TYPE) return BROWSER_CONNECTION_TYPE
  return API_CONNECTION_TYPE
}

function normalizeProviderId(value: unknown): string {
  return firstText(value).toLowerCase()
}

function providerLabel(providerId: string): string {
  if (providerId === PROVIDER_ID_OPENAI) return 'OpenAI（官方 / 兼容协议）'
  if (providerId === PROVIDER_ID_ANTHROPIC) return 'Anthropic（Claude）'
  if (providerId === PROVIDER_ID_GOOGLE) return 'Google Gemini'
  if (providerId === PROVIDER_ID_OMLX) return 'oMLX（本地模型）'
  if (providerId === PROVIDER_ID_DEEPSEEK) return 'DeepSeek'
  if (providerId === PROVIDER_ID_ALIBABA) return '阿里云百炼 / Qwen'
  return providerId || '未选择服务商'
}

function providerDefaultApiStyle(providerId: string): string {
  if (providerId === PROVIDER_ID_ANTHROPIC) return 'anthropic_messages'
  if (providerId === PROVIDER_ID_GOOGLE) return 'google_gemini'
  return 'openai_compatible'
}

function isOfficialOpenAiBaseUrl(baseUrl: string): boolean {
  const text = firstText(baseUrl)
  if (!text) return false
  try {
    return new URL(text).hostname.toLowerCase() === 'api.openai.com'
  } catch {
    return false
  }
}

function inferredApiStyleForModel(providerId: string, baseUrl: string, modelName: string): string {
  if (providerId === PROVIDER_ID_ANTHROPIC) return 'anthropic_messages'
  if (providerId === PROVIDER_ID_GOOGLE) return 'google_gemini'
  if (providerId === PROVIDER_ID_OPENAI) {
    const normalizedModel = firstText(modelName).toLowerCase()
    if (/(?:^|[/-])codex\b|^gpt-5[\w.-]*-pro\b|^o3-pro\b/.test(normalizedModel)) {
      return 'openai_responses'
    }
    if (isOfficialOpenAiBaseUrl(baseUrl) && /^(?:gpt-5|o3|o4)\b/.test(normalizedModel)) {
      return 'openai_responses'
    }
  }
  return 'openai_compatible'
}

function apiStyleLabel(apiStyle: string): string {
  if (apiStyle === 'openai_responses') return 'Responses'
  if (apiStyle === 'anthropic_messages') return 'Anthropic Messages'
  if (apiStyle === 'google_gemini') return 'Google Gemini'
  return 'Chat Completions'
}

function maskSecret(value: unknown): string {
  const text = firstText(value)
  if (!text) return ''
  if (text.length <= 8) return '*'.repeat(text.length)
  return `${text.slice(0, 4)}...${text.slice(-4)}`
}

function displayAiModelRecord(value: unknown): UnknownRecord {
  const record = { ...asRecord(value) }
  const apiKey = firstText(record.api_key)
  if (apiKey) {
    record.api_key = ''
    record.api_key_configured = true
    record.api_key_masked = firstText(record.api_key_masked, maskSecret(apiKey))
  }
  return record
}

function eventText(event: Event): string {
  return (event.target as HTMLInputElement | HTMLSelectElement).value
}

function eventChecked(event: Event): boolean {
  return (event.target as HTMLInputElement).checked
}

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.map((item) => String(item || '').trim()).filter(Boolean) : []
}

function normalizeCapabilityProfiles(value: unknown): UnknownRecord {
  const source = asRecord(value)
  const profiles: UnknownRecord = {}
  for (const capability of allCapabilityValues) {
    const profile = asRecord(source[capability])
    if (!Object.keys(profile).length) continue
    profiles[capability] = JSON.parse(JSON.stringify(profile)) as UnknownRecord
  }
  return profiles
}

function normalizeModelOptions(value: unknown): Array<{ id: string; label: string }> {
  const rawItems = Array.isArray(value) ? value : []
  const options: Array<{ id: string; label: string }> = []
  const seen = new Set<string>()
  for (const item of rawItems) {
    const record = asRecord(item)
    const id = firstText(record.id, item)
    if (!id || seen.has(id)) continue
    seen.add(id)
    options.push({ id, label: firstText(record.label, record.name, id) })
  }
  return options
}

function normalizeCliToolOptions(value: unknown): Array<{ value: string; label: string; command: string; installed: boolean; path: string }> {
  const rawItems = Array.isArray(value) ? value : []
  const source = rawItems.length ? rawItems : fallbackCliTools
  const options: Array<{ value: string; label: string; command: string; installed: boolean; path: string }> = []
  const seen = new Set<string>()
  for (const item of source) {
    const record = asRecord(item)
    const valueText = firstText(record.value, record.id, item)
    if (!valueText || seen.has(valueText)) continue
    seen.add(valueText)
    const fallback = fallbackCliTools.find((tool) => tool.value === valueText)
    options.push({
      value: valueText,
      label: firstText(record.label, fallback?.label, valueText),
      command: firstText(record.command, fallback?.command),
      installed: Boolean(record.installed),
      path: firstText(record.path),
    })
  }
  return options
}

function cliToolDefaultCommand(cliTool: string): string {
  return normalizeCliToolOptions(props.aiConfig.cli_tools).find((tool) => tool.value === cliTool)?.command
    || fallbackCliTools.find((tool) => tool.value === cliTool)?.command
    || ''
}

function cliToolLabel(cliTool: string): string {
  return normalizeCliToolOptions(props.aiConfig.cli_tools).find((tool) => tool.value === cliTool)?.label
    || fallbackCliTools.find((tool) => tool.value === cliTool)?.label
    || cliTool
}

function normalizeAiModelRow(value: unknown, index: number): UnknownRecord {
  const record = asRecord(value)
  const fallbackId = index === 0 ? 'default_text' : index === 1 ? 'default_image' : `ai_model_${index + 1}`
  const model = firstText(record.model)
  const connectionType = normalizeConnectionType(record.connection_type)
  const cliTool = firstText(record.cli_tool, record.cli_provider, 'codex')
  const providerId = normalizeProviderId(record.provider_id)
  return {
    id: firstText(record.id, fallbackId),
    ...(record.system_managed === true ? { system_managed: true } : {}),
    ...(record.system_managed === true && record.system_removable === true ? { system_removable: true } : {}),
    ...(record.canvas_managed === true ? { canvas_managed: true } : {}),
    ...(record.canvas_url ? { canvas_url: firstText(record.canvas_url) } : {}),
    local_connection_id: firstText(record.local_connection_id),
    local_config_fingerprint: firstText(record.local_config_fingerprint),
    name: firstText(record.name, record.id, `AI 模型 ${index + 1}`),
    connection_type: connectionType,
    ...(connectionType === API_CONNECTION_TYPE && !record.system_managed ? {
      api_location: record.api_location === 'desktop' ? 'desktop' : 'server',
      ...(record.api_location === 'desktop' && record.api_connection_id ? {
        api_connection_id: record.api_connection_id, api_device_id: record.api_device_id,
        api_device_current: record.api_device_current === true,
      } : {}),
    } : {}),
    provider: connectionType === CLI_CONNECTION_TYPE
      ? firstText(record.provider, cliToolLabel(cliTool))
      : connectionType === BROWSER_CONNECTION_TYPE
        ? firstText(record.provider, '浏览器 AI')
        : providerLabel(providerId),
    provider_id: connectionType === API_CONNECTION_TYPE ? providerId : '',
    api_style: firstText(record.api_style, providerDefaultApiStyle(providerId)),
    base_url: firstText(record.base_url),
    api_key: firstText(record.api_key),
    api_key_masked: firstText(record.api_key_masked),
    model,
    quality: firstText(record.quality),
    size: firstText(record.size),
    timeout_seconds: firstText(record.timeout_seconds),
    ...(connectionType === API_CONNECTION_TYPE && typeof record.thinking_enabled === 'boolean'
      ? { thinking_enabled: record.thinking_enabled }
      : {}),
    ...(connectionType === BROWSER_CONNECTION_TYPE && firstText(record.thinking_level)
      ? { thinking_level: firstText(record.thinking_level) }
      : {}),
    ...(connectionType === BROWSER_CONNECTION_TYPE && firstText(record.max_concurrency)
      ? { max_concurrency: firstText(record.max_concurrency) }
      : {}),
    capabilities: record.canvas_managed === true ? ['image_edit'] : asStringArray(record.capabilities),
    disabled_capabilities: asStringArray(record.disabled_capabilities),
    capability_profiles: normalizeCapabilityProfiles(record.capability_profiles),
    cli_tool: cliTool,
    command: firstText(record.command, record.cli_command, connectionType === CLI_CONNECTION_TYPE ? cliToolDefaultCommand(cliTool) : ''),
    profile: firstText(record.profile, record.cli_profile),
    sandbox: firstText(record.sandbox, 'read-only'),
    browser_provider: firstText(record.browser_provider, record.browserProvider),
    browser_mode: firstText(record.browser_mode, record.browserMode, BROWSER_MODE_MANAGED_PROFILE),
    browser_profile: firstText(record.browser_profile, record.browserProfile),
    browser_port: firstText(record.browser_port, record.browserPort),
    browser_url: firstText(record.browser_url, record.browserUrl),
    browser_proxy: firstText(record.browser_proxy),
    extra: asRecord(record.extra),
    enabled: record.enabled !== false,
    api_key_configured: Boolean(record.api_key_configured),
    generation_capabilities: JSON.parse(JSON.stringify(asRecord(record.generation_capabilities))) as UnknownRecord,
  }
}

function defaultAiModelRow(index: number): UnknownRecord {
  return normalizeAiModelRow({
    id: `ai_model_${Date.now()}_${index + 1}`,
    name: `AI 模型 ${index + 1}`,
    connection_type: API_CONNECTION_TYPE,
    provider: 'OpenAI',
    provider_id: PROVIDER_ID_OPENAI,
    api_style: 'openai_compatible',
    base_url: 'https://api.openai.com/v1',
    api_key: '',
    model: '',
    capabilities: [],
    enabled: true,
  }, index)
}

function uniqueAiModelId(baseId: string): string {
  const existing = new Set(aiModels.value.map((model) => String(model.id || '').trim()).filter(Boolean))
  const base = (baseId || 'ai_model').replace(/\s+/g, '_').replace(/[^\w.-]/g, '_') || 'ai_model'
  let candidate = `${base}_copy`
  let suffix = 2
  while (existing.has(candidate)) {
    candidate = `${base}_copy_${suffix}`
    suffix += 1
  }
  return candidate
}

function uniqueAiModelName(baseName: string): string {
  const existing = new Set(aiModels.value.map((model) => String(model.name || '').trim()).filter(Boolean))
  const base = baseName || 'AI 模型'
  let candidate = `${base} 副本`
  let suffix = 2
  while (existing.has(candidate)) {
    candidate = `${base} 副本 ${suffix}`
    suffix += 1
  }
  return candidate
}

function normalizeUseCaseBindings(value: unknown): Record<string, UnknownRecord> {
  const record = asRecord(value)
  const result: Record<string, UnknownRecord> = {}
  for (const [key, raw] of Object.entries(record)) {
    const item = asRecord(raw)
    const modelId = firstText(item.model_id, typeof raw === 'string' ? raw : '')
    const timeoutOverrideSeconds = firstText(item.timeout_override_seconds)
    const generation = asRecord(item.generation)
    const reasoning = asRecord(generation.reasoning)
    const normalizedGeneration: UnknownRecord = {
      temperature: firstText(generation.temperature),
      max_output_tokens: firstText(generation.max_output_tokens),
      reasoning: {
        mode: firstText(reasoning.mode),
        effort: firstText(reasoning.effort),
        budget_tokens: firstText(reasoning.budget_tokens),
      },
    }
    const hasGeneration = Boolean(
      firstText(normalizedGeneration.temperature, normalizedGeneration.max_output_tokens)
      || firstText(asRecord(normalizedGeneration.reasoning).mode, asRecord(normalizedGeneration.reasoning).effort, asRecord(normalizedGeneration.reasoning).budget_tokens),
    )
    if (key && (modelId || timeoutOverrideSeconds || hasGeneration)) {
      result[key] = {
        model_id: modelId,
        timeout_override_seconds: timeoutOverrideSeconds,
        generation: normalizedGeneration,
      }
    }
  }
  return result
}

let lastIncomingAiModels: UnknownRecord[] = []
const savedAiModelsSnapshot = ref('')
const savedStoreFormSnapshot = ref<Record<string, string>>({})
function fillFromProps() {
  const ml = asRecord(props.storeConfig.mercadolibre)
  const yandex = asRecord(props.storeConfig.yandex)
  const ozon = asRecord(props.storeConfig.ozon)
  const modelRows = Array.isArray(props.aiConfig.ai_models) ? props.aiConfig.ai_models : Array.isArray(props.appConfig.ai_models) ? props.appConfig.ai_models : []
  const incoming = modelRows.length ? modelRows.map((item, index) => normalizeAiModelRow(displayAiModelRecord(item), index)) : [defaultAiModelRow(0)]
  const previous = new Map(lastIncomingAiModels.map(model => [model.id, model]))
  const local = new Map(aiModels.value.map(model => [model.id, model]))
  const selectedId = aiModels.value[selectedAiModelIndex.value]?.id
  // 单个模型自动保存后，保留其他模型尚未提交的编辑、新增和删除。
  aiModels.value = incoming.flatMap(model => {
    const unchanged = JSON.stringify(previous.get(model.id)) === JSON.stringify(model)
    if (unchanged && !local.has(model.id)) return []
    return [unchanged ? local.get(model.id)! : model]
  })
  for (const model of local.values()) {
    if (!previous.has(model.id) && !incoming.some(row => row.id === model.id)) aiModels.value.push(model)
  }
  lastIncomingAiModels = JSON.parse(JSON.stringify(incoming)) as UnknownRecord[]
  savedAiModelsSnapshot.value = JSON.stringify(lastIncomingAiModels)
  const selectedIndex = aiModels.value.findIndex(model => model.id === selectedId)
  selectedAiModelIndex.value = selectedIndex >= 0 ? selectedIndex : Math.min(selectedAiModelIndex.value, Math.max(aiModels.value.length - 1, 0))
  if (!batch.pending || !aiBindingsDirty.value) {
    aiUseCaseBindings.value = normalizeUseCaseBindings(props.aiConfig.ai_use_case_bindings || props.appConfig.ai_use_case_bindings)
  }
  const rawCanvasStatus = asRecord(props.aiConfig.canvas_status)
  if (Object.keys(rawCanvasStatus).length) {
    canvasStatus.value = {
      scope: firstText(rawCanvasStatus.scope, desktopShell ? 'desktop' : 'web_offline'),
      desktop_online: rawCanvasStatus.desktop_online === true,
      accounts: Array.isArray(rawCanvasStatus.accounts) ? rawCanvasStatus.accounts as BackendCanvasAccountStatus['accounts'] : [],
    }
  }
  form.mlAppId = String(ml.app_id || '')
  form.mlClientSecret = String(ml.client_secret || ml.app_secret || '')
  form.mlRedirectUri = String(ml.redirect_uri || DEFAULT_ML_REDIRECT_URI)
  form.yandexApiToken = String(yandex.api_token || '')
  form.yandexCampaignId = String(yandex.campaign_id || '')
  form.ozonClientId = String(ozon.client_id || '')
  form.ozonApiKey = String(ozon.api_key || '')
  savedStoreFormSnapshot.value = {
    mercadolibre: JSON.stringify([form.mlAppId, form.mlClientSecret, form.mlRedirectUri]),
    yandex: JSON.stringify([form.yandexApiToken, form.yandexCampaignId]),
    ozon: JSON.stringify([form.ozonClientId, form.ozonApiKey]),
  }
}

watch(() => [props.appConfig, props.aiConfig, props.storeConfig], fillFromProps, { immediate: true, deep: true })

const selectedAiModel = computed(() => aiModels.value[selectedAiModelIndex.value] || null)
const orderedAiModelEntries = computed(() => {
  const entries = aiModels.value.map((model, index) => ({ model, index }))
  const rank = (model: UnknownRecord) => model.system_managed === true ? 0 : model.canvas_managed === true ? 1 : 2
  return [...entries].sort((a, b) => rank(a.model) - rank(b.model))
})
const selectedFixedCanvas = computed(() => selectedAiModel.value?.canvas_managed === true)
const canvasImageModels = computed<BackendCanvasImageModelOption[]>(() => (
  Array.isArray(props.aiConfig.canvas_image_models)
    ? props.aiConfig.canvas_image_models as BackendCanvasImageModelOption[]
    : []
))
const canvasThinkingLevels = computed<BackendCanvasThinkingLevelOption[]>(() => (
  Array.isArray(props.aiConfig.canvas_thinking_levels)
    ? props.aiConfig.canvas_thinking_levels as BackendCanvasThinkingLevelOption[]
    : []
))
const isCanvasBoundToImageTranslate = computed(() => {
  if (!selectedFixedCanvas.value || !selectedAiModel.value) return false
  return useCaseBindingField('image.translate', 'model_id') === firstText(selectedAiModel.value.id)
})

const expiredCanvasAccounts = computed(() => (
  (canvasStatus.value.accounts || []).filter(
    item => item.status === 'login_required' || item.status === 'signed_out',
  )
))
const expiredCanvasAccountLabels = computed(() => (
  expiredCanvasAccounts.value
    .map(item => {
      const label = String(item.email || item.name || item.profile || item.id || '未命名账号')
      return item.enabled === false ? `${label}（已停用）` : label
    })
    .join('、')
))

const restrictedCanvasAccounts = computed(() => (
  (canvasStatus.value.accounts || []).filter(item => item.status === 'restricted')
))

function focusGeminiCanvasSettings() {
  activeAuthSettingsTab.value = 'ai_models'
  const canvasIndex = aiModels.value.findIndex(item => item.canvas_managed === true)
  if (canvasIndex >= 0) selectedAiModelIndex.value = canvasIndex
}

function canvasSidebarSummary(): string {
  const list = canvasStatus.value.accounts || []
  const enabledCount = list.filter(item => item.enabled !== false).length
  const signedInCount = list.filter(item => item.status === 'signed_in' || item.status === 'rate_limited').length
  const failedCount = list.filter(item => item.status === 'signed_in' && item.last_error).length
  const expiredCount = expiredCanvasAccounts.value.length
  const restrictedCount = restrictedCanvasAccounts.value.length
  if (!desktopShell && !canvasStatus.value.desktop_online) return '固定 · 需桌面端登录'
  if (!list.length) return '固定 · 未登录 Google 账号'
  if (expiredCount > 0 && signedInCount > 0) return `固定 · 已登录 ${signedInCount} / ${list.length} · ${expiredCount} 个待验证`
  if (expiredCount > 0) return `固定 · ${expiredCount} 个账号待验证`
  if (restrictedCount > 0 && signedInCount > 0) return `固定 · 已登录 ${signedInCount} / ${list.length} · ${restrictedCount} 个受限`
  if (restrictedCount > 0) return `固定 · ${restrictedCount} 个账号受 Google 限制`
  if (failedCount) return `固定 · 已登录 ${signedInCount} / ${list.length} · ${failedCount} 个通道异常`
  if (signedInCount > 0) return `固定 · 已登录 ${signedInCount} / ${list.length} 个账号`
  return `固定 · ${enabledCount} 个账号待核验`
}

function handleCanvasFieldUpdate(field: string, value: string | boolean) {
  if (!selectedAiModel.value || !selectedFixedCanvas.value || aiControlsLocked.value) return
  if (!desktopShell) {
    handleCanvasHandoffDesktop()
    return
  }
  if (field === 'model' && selectedAiModel.value[field] !== value) selectedAiModel.value.capability_profiles = {}
  selectedAiModel.value[field] = value
}

function handleCanvasAccountsUpdated(status: BackendCanvasAccountStatus) {
  canvasStatus.value = status
}

function handleCanvasBindImageTranslate() {
  if (!selectedFixedCanvas.value || !selectedAiModel.value) return
  const modelId = firstText(selectedAiModel.value.id)
  if (!modelId) return
  setUseCaseBinding('image.translate', modelId)
  saveAiSettings('bindings')
}

function handleCanvasHandoffDesktop() {
  const modelId = firstText(selectedAiModel.value?.id)
  void launchDesktop({
    target: '/?tab=auth&auth_section=ai_models',
    state: { modelSettings: { selectedModelId: modelId } },
  })
}
const aiUseCases = computed(() => Array.isArray(props.aiConfig.ai_use_cases) ? props.aiConfig.ai_use_cases.map(asRecord) : [])
const cliToolOptions = computed(() => normalizeCliToolOptions(props.aiConfig.cli_tools))
const browserPresets = computed(() => {
  const presets = Array.isArray(props.aiConfig.browser_presets) ? props.aiConfig.browser_presets : []
  return presets.map(asRecord).map(preset => ({
    id: firstText(preset.id),
    label: firstText(preset.label, preset.id),
    model: asRecord(preset.model),
  })).filter(preset => preset.id && preset.model.connection_type === BROWSER_CONNECTION_TYPE)
})
const browserProviderOptions = computed(() => [...new Map(browserPresets.value.map(preset => [
  firstText(preset.model.browser_provider),
  { value: firstText(preset.model.browser_provider), label: preset.label },
] as const)).values()].filter(option => option.value))
const browserProviderIsListed = computed(() => browserProviderOptions.value.some(option =>
  option.value === modelField('browser_provider'),
))
const providerOptions = computed(() => {
  const configuredItems = Array.isArray(props.aiConfig.providers) ? props.aiConfig.providers : []
  const rawItems = configuredItems.length ? configuredItems : fallbackProviders
  return rawItems.map((item) => {
    const record = asRecord(item)
    return {
      id: firstText(record.id, record.value),
      label: firstText(record.label, record.id, record.value),
      description: firstText(record.description),
      providerFamily: firstText(record.provider_family, 'generic_openai'),
      defaultBaseUrl: firstText(record.default_base_url),
      defaultApiStyle: firstText(record.default_api_style, 'openai_compatible'),
      supportedApiStyles: asStringArray(record.supported_api_styles).length ? asStringArray(record.supported_api_styles) : ['openai_compatible'],
      baseUrlEditable: record.base_url_editable !== false,
      modelDiscovery: firstText(record.model_discovery, 'manual'),
    }
  }).filter((item) => item.id)
})

function aiModelProviderLabel(model: UnknownRecord): string {
  const connectionType = normalizeConnectionType(model.connection_type)
  if (connectionType === CLI_CONNECTION_TYPE) {
    return cliToolLabel(firstText(model.cli_tool, 'codex'))
  }
  if (connectionType === BROWSER_CONNECTION_TYPE) return '浏览器 AI'
  const providerId = normalizeProviderId(model.provider_id)
  const label = providerOptions.value.find((item) => item.id === providerId)?.label || providerLabel(providerId)
  return model.api_location === 'desktop' ? '电脑 · ' + label : label
}
const DEFAULT_GENERAL_USE_CASE_ID = 'global.chat'
const IMAGE_TRANSLATE_USE_CASE_ID = 'image.translate'
const PRIMARY_USE_CASE_ORDER = [DEFAULT_GENERAL_USE_CASE_ID, IMAGE_TRANSLATE_USE_CASE_ID] as const
const INHERITING_USE_CASE_IDS = new Set([
  'category.product_match',
  'copy.generate',
  'copy.preview',
  'text.translate',
])
const bindableUseCases = computed(() => aiUseCases.value.filter(useCase => useCase.global_binding !== false))
const primaryBindableUseCases = computed(() => (
  PRIMARY_USE_CASE_ORDER
    .map(id => bindableUseCases.value.find(useCase => firstText(useCase.id) === id))
    .filter((item): item is UnknownRecord => Boolean(item))
))
const overrideBindableUseCases = computed(() => (
  bindableUseCases.value.filter(useCase => !PRIMARY_USE_CASE_ORDER.includes(firstText(useCase.id) as typeof PRIMARY_USE_CASE_ORDER[number]))
))
const defaultGeneralModelId = computed(() => useCaseBindingField(DEFAULT_GENERAL_USE_CASE_ID, 'model_id'))
const defaultGeneralModel = computed(() => (
  defaultGeneralModelId.value
    ? aiModels.value.find(model => firstText(model.id) === defaultGeneralModelId.value && model.enabled !== false) || null
    : null
))
const defaultGeneralModelLabel = computed(() => (
  defaultGeneralModel.value ? firstText(defaultGeneralModel.value.name, defaultGeneralModel.value.id) : ''
))
const activeModelOverrideCount = computed(() => (
  overrideBindableUseCases.value.filter(useCase => Boolean(useCaseBindingField(firstText(useCase.id), 'model_id'))).length
))
const activeParamOverrideCount = computed(() => (
  bindableUseCases.value.filter(useCase => {
    const id = firstText(useCase.id)
    const binding = asRecord(aiUseCaseBindings.value[id])
    return Boolean(firstText(binding.timeout_override_seconds) || useCaseBindingGenerationPayload(binding))
  }).length
))
const advancedOverrideSummary = computed(() => {
  const parts: string[] = []
  if (activeModelOverrideCount.value > 0) parts.push(`已单独覆盖 ${activeModelOverrideCount.value} 项模型`)
  if (activeParamOverrideCount.value > 0) parts.push(`${activeParamOverrideCount.value} 项参数覆盖`)
  return parts.length ? parts.join(' · ') : '均跟随默认通用模型'
})
function resetAllModelOverrides() {
  if (aiControlsLocked.value) return
  for (const useCase of overrideBindableUseCases.value) {
    const id = firstText(useCase.id)
    if (id && useCaseBindingField(id, 'model_id')) setUseCaseBinding(id, '')
  }
}
function primaryUseCaseTitle(useCase: UnknownRecord): string {
  const id = firstText(useCase.id)
  if (id === DEFAULT_GENERAL_USE_CASE_ID) return '默认通用模型'
  if (id === IMAGE_TRANSLATE_USE_CASE_ID) return '图片翻译/重绘模型'
  return firstText(useCase.label, id)
}
function primaryUseCaseDescription(useCase: UnknownRecord): string {
  const id = firstText(useCase.id)
  if (id === DEFAULT_GENERAL_USE_CASE_ID) {
    return '负责全局 AI 对话、商品类目匹配、文案生成、翻译，以及支持识图时的套图规划。'
  }
  if (id === IMAGE_TRANSLATE_USE_CASE_ID) {
    return '负责商品图与草稿套图的图片翻译和重绘（例如内置 Gemini Canvas）。'
  }
  return ''
}
function useCaseDefaultOptionLabel(useCase: UnknownRecord): string {
  const id = firstText(useCase.id)
  if (INHERITING_USE_CASE_IDS.has(id)) {
    return defaultGeneralModelLabel.value
      ? `跟随默认通用模型（${defaultGeneralModelLabel.value}）`
      : '跟随默认通用模型'
  }
  return '自动匹配'
}
function missingCapabilitiesForModel(model: UnknownRecord, useCase: UnknownRecord): string[] {
  const capabilities = new Set(modelCapabilities(model))
  const isApi = normalizeConnectionType(model.connection_type) === API_CONNECTION_TYPE
  return useCaseRequiredCapabilities(useCase)
    .filter(capability => (capability === 'image_understanding' && !isApi) || !capabilities.has(capability))
    .map(capability => capabilityLabelByValue[capability] || capability)
}
function inheritedCapabilityGapText(useCase: UnknownRecord): string {
  const id = firstText(useCase.id)
  if (!INHERITING_USE_CASE_IDS.has(id) || useCaseBindingField(id, 'model_id') || !defaultGeneralModel.value) return ''
  const missing = missingCapabilitiesForModel(defaultGeneralModel.value, useCase)
  if (!missing.length) return ''
  return `默认通用模型「${defaultGeneralModelLabel.value}」缺少：${missing.join('、')}，需在此单独选择支持该能力的模型。`
}
const defaultGeneralCapabilityGaps = computed(() => {
  if (!defaultGeneralModel.value) return []
  return overrideBindableUseCases.value
    .filter(useCase => INHERITING_USE_CASE_IDS.has(firstText(useCase.id)) && !useCaseBindingField(firstText(useCase.id), 'model_id'))
    .map(useCase => ({
      id: firstText(useCase.id),
      label: firstText(useCase.label, useCase.id),
      missing: missingCapabilitiesForModel(defaultGeneralModel.value!, useCase),
    }))
    .filter(item => item.missing.length > 0)
})
const activeAuthSettingsTabMeta = computed(() => authSettingsTabs.find((tab) => tab.key === activeAuthSettingsTab.value) || authSettingsTabs[0])
const capabilityLabelByValue = Object.fromEntries(capabilityOptions.map((item) => [item.value, item.label]))
const selectedAiModelConnectionType = computed(() => normalizeConnectionType(modelField('connection_type', API_CONNECTION_TYPE)))
const selectedSystemModel = computed(() => selectedAiModel.value?.system_managed === true)
const systemConnectionFields = new Set([
  'id', 'connection_type', 'provider_id', 'api_style', 'base_url', 'api_location', 'api_device_id', 'api_connection_id',
  'api_key',
])

function isPinnedAiModel(model: UnknownRecord): boolean {
  return (model.system_managed === true && !model.system_removable) || model.canvas_managed === true
}

function aiModelTabClass(entry: { model: UnknownRecord; index: number }): string {
  const active = selectedAiModelIndex.value === entry.index
  if (isPinnedAiModel(entry.model)) {
    return active
      ? 'border-primary-300 bg-info-50 text-primary-700 shadow-sm dark:border-primary-500/50 dark:bg-info-950/60 dark:text-primary-100'
      : 'border-info-200 bg-info-50/80 text-accent-800 hover:bg-info-100/70 dark:border-info-500/30 dark:bg-info-950/35 dark:text-accent-100 dark:hover:bg-info-950/55'
  }
  return active
    ? 'border-primary-300 bg-white text-primary-700 shadow-sm dark:border-primary-500/40 dark:bg-primary-500/10 dark:text-primary-100'
    : 'border-accent-200 bg-white text-accent-700 hover:bg-accent-50 dark:border-dark-700 dark:bg-dark-900/70 dark:text-accent-200'
}

function modelForServer(row: UnknownRecord): UnknownRecord {
  if (row.system_managed) {
    for (const field of systemConnectionFields) {
      if (field !== 'id') delete row[field]
    }
  }
  return row
}

const selectedAiModelIsApi = computed(() => selectedAiModelConnectionType.value === API_CONNECTION_TYPE)
const desktopApi = computed(() => selectedAiModelIsApi.value && modelField('api_location') === 'desktop')
const apiOnOtherDevice = computed(() => desktopApi.value && Boolean(modelField('api_connection_id')) && !selectedAiModel.value?.api_device_current)
const apiAddressLocked = computed(() => desktopApi.value && (!desktopShell || apiOnOtherDevice.value))
function handoffModel() {
  return { ...selectedAiModel.value, api_key: '' }
}
const localModelBlocked = computed(() => desktopShell && !selectedAiModelIsApi.value && Boolean(desktopReason.value))
useDesktopHandoffContext(() => authRoute?.path === '/' && authRoute.query.tab === 'auth' && activeAuthSettingsTab.value === 'ai_models' ? {
  target: '/?tab=auth&auth_section=ai_models',
  state: { modelSettings: { selectedModelId: modelField('id'), model: handoffModel() } },
} : null)

const selectedCanvas = computed(() => selectedAiModelConnectionType.value === 'browser' &&
  ['google', 'gemini', 'bard', 'gemini.google.com'].includes(String(selectedAiModel.value?.browser_provider || '').toLowerCase()))
const selectedAiModelIsCli = computed(() => selectedAiModelConnectionType.value === CLI_CONNECTION_TYPE)
const selectedModelThinkingSupported = computed(() => firstText(asRecord(derivedGenerationCapabilities(selectedAiModel.value).reasoning).status) === 'supported')
const selectedModelThinkingExplicit = computed(() => typeof selectedAiModel.value?.thinking_enabled === 'boolean')
const selectedProviderSpec = computed(() => providerOptions.value.find((item) => item.id === modelField('provider_id')))
const selectedProviderIsListed = computed(() => Boolean(selectedProviderSpec.value))
const selectedProviderApiStyleOptions = computed(() => selectedProviderSpec.value?.supportedApiStyles || [providerDefaultApiStyle(modelField('provider_id'))])
const selectedProviderBaseUrlEditable = computed(() => {
  if (selectedProviderSpec.value) return selectedProviderSpec.value.baseUrlEditable !== false
  return modelField('provider_id') !== PROVIDER_ID_DEEPSEEK
})
const selectedProviderSupportsModelDiscovery = computed(() => (
  ['openai_models', 'anthropic_models', 'google_models'].includes(selectedProviderSpec.value?.modelDiscovery || '')
  || modelField('provider_id') === PROVIDER_ID_DEEPSEEK
))
const capabilityProbeLabel = computed(() => capabilityLabelByValue[capabilityProbeDialog.capability] || capabilityProbeDialog.capability || '能力')
const selectedCliToolStatus = computed(() => cliToolOptions.value.find((tool) => tool.value === modelField('cli_tool', 'codex')) || cliToolOptions.value[0])
const selectedCliStatusText = computed(() => {
  const tool = selectedCliToolStatus.value
  if (!tool) return '未检测到本地 CLI 工具'
  if (tool.value === 'custom') return '自定义 CLI 已预留，请填写完整命令；当前版本先支持 Codex CLI'
  const status = tool.installed ? `已检测到：${tool.path || tool.command}` : `未检测到 ${tool.command || tool.label}，请先安装或填写完整路径`
  return tool.value === 'codex' ? status : `${status}；当前版本先支持 Codex CLI，其他工具为预留`
})
const imageQualityOptions = computed(() => {
  const values = asStringArray(props.aiConfig.image_quality_options)
  const source = values.length ? values : fallbackImageQualityValues
  const current = modelField('quality')
  const seen = new Set<string>()
  const result: Array<{ value: string; label: string }> = []
  for (const value of [...source, current]) {
    if (!value || seen.has(value)) continue
    seen.add(value)
    result.push({ value, label: imageQualityLabels[value] || value })
  }
  return result
})
const selectedModelListReady = computed(() => Boolean(
  selectedAiModel.value
  && selectedAiModelIsApi.value
  && selectedProviderSupportsModelDiscovery.value
  && (
    selectedSystemModel.value
    || (
      firstText(selectedAiModel.value.base_url)
      && (firstText(selectedAiModel.value.api_key) || selectedAiModel.value.api_key_configured || (desktopApi.value && desktopShell))
    )
  ),
))
const aiControlsLocked = computed(() => props.modelsReading || props.modelsSaving || aiRequestPending.value || batch.pending)
const modelStatus = computed(() => {
  if (aiRequestPending.value) return aiRequestMessage.value
  if (props.modelsSaving) return '正在保存模型设置'
  return props.modelsReading ? '正在读取模型' : ''
})
const selectedAiModelImageCapable = computed(() => modelHasImageCapability(selectedAiModel.value))

function useCaseBindingGenerationPayload(binding: UnknownRecord): UnknownRecord | null {
  const generation = asRecord(binding.generation)
  const reasoning = asRecord(generation.reasoning)
  const payload: UnknownRecord = {}
  const temperature = firstText(generation.temperature)
  const maxOutputTokens = firstText(generation.max_output_tokens)
  const reasoningMode = firstText(reasoning.mode)
  const reasoningEffort = firstText(reasoning.effort)
  const reasoningBudgetTokens = firstText(reasoning.budget_tokens)
  if (temperature) payload.temperature = temperature
  if (maxOutputTokens) payload.max_output_tokens = maxOutputTokens
  if (reasoningMode || reasoningEffort || reasoningBudgetTokens) {
    payload.reasoning = {
      ...(reasoningMode ? { mode: reasoningMode } : {}),
      ...(reasoningEffort ? { effort: reasoningEffort } : {}),
      ...(reasoningBudgetTokens ? { budget_tokens: reasoningBudgetTokens } : {}),
    }
  }
  return Object.keys(payload).length ? payload : null
}

function formatBindingPayload(source: Record<string, UnknownRecord>) {
  return Object.fromEntries(
    Object.entries(source)
      .filter(([useCaseId]) => bindableUseCases.value.some((useCase) => String(useCase.id || '') === useCaseId))
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([useCaseId, binding]) => [
        useCaseId,
        {
          model_id: firstText(binding.model_id),
          timeout_override_seconds: firstText(binding.timeout_override_seconds),
          ...(useCaseBindingGenerationPayload(binding) ? { generation: useCaseBindingGenerationPayload(binding) } : {}),
        },
      ])
      .filter(([, binding]) => {
        const record = asRecord(binding)
        return Boolean(firstText(record.model_id, record.timeout_override_seconds) || Object.keys(asRecord(record.generation)).length)
      }),
  )
}

function bindingPayload() {
  return formatBindingPayload(aiUseCaseBindings.value)
}

function aiPayload(bindings: UnknownRecord): UnknownRecord {
  return {
    ai_models: aiModels.value.map((model, index) => {
      const row = normalizeAiModelRow(model, index)
      delete row.provider_family
      const copySourceId = firstText(model.copy_source_id)
      if (row.connection_type === API_CONNECTION_TYPE && copySourceId && !firstText(row.api_key)) row.copy_source_id = copySourceId
      if (!Object.keys(asRecord(row.capability_profiles)).length) delete row.capability_profiles
      if (!modelHasImageCapability(row)) {
        delete row.quality
        delete row.size
      }
      if (row.connection_type === CLI_CONNECTION_TYPE) {
        row.provider = cliToolLabel(String(row.cli_tool || 'codex'))
        row.command = firstText(row.command, cliToolDefaultCommand(String(row.cli_tool || 'codex')))
        row.base_url = ''
        row.api_key = ''
        row.api_style = 'openai_compatible'
        row.api_key_configured = false
        row.api_key_masked = ''
        delete row.provider_id
        delete row.browser_provider
        delete row.browser_mode
        delete row.browser_profile
        delete row.browser_port
        delete row.browser_url
        delete row.browser_proxy
        delete row.thinking_level
        delete row.max_concurrency
        delete row.extra
      } else if (row.connection_type === BROWSER_CONNECTION_TYPE) {
        if (row.canvas_managed === true) {
          row.provider = 'Gemini Canvas'
          row.browser_provider = 'gemini'
          row.browser_mode = BROWSER_MODE_MANAGED_PROFILE
          row.browser_profile = firstText(row.browser_profile, 'canvas')
          row.browser_url = firstText(row.canvas_url, row.browser_url)
          delete row.canvas_url
          row.capabilities = ['image_edit']
          if (!firstText(row.thinking_level)) delete row.thinking_level
          const rawMaxConcurrency = firstText(row.max_concurrency)
          if (!rawMaxConcurrency) {
            delete row.max_concurrency
          } else {
            const parsedMaxConcurrency = Number(rawMaxConcurrency)
            if (Number.isInteger(parsedMaxConcurrency) && parsedMaxConcurrency >= 1) {
              row.max_concurrency = parsedMaxConcurrency
            } else {
              delete row.max_concurrency
            }
          }
        } else {
          row.provider = firstText(row.provider, '浏览器 AI')
          row.browser_provider = firstText(row.browser_provider)
          row.browser_mode = firstText(row.browser_mode, BROWSER_MODE_MANAGED_PROFILE)
          delete row.thinking_level
          delete row.max_concurrency
        }
        row.base_url = ''
        row.api_key = ''
        row.api_style = 'openai_compatible'
        row.api_key_configured = false
        row.api_key_masked = ''
        delete row.provider_id
        delete row.cli_tool
        delete row.command
        delete row.extra
        delete row.profile
        delete row.sandbox
      } else {
        const provider = providerOptions.value.find((item) => item.id === firstText(row.provider_id))
        row.provider = provider?.label || firstText(row.provider, row.provider_id)
        delete row.cli_tool
        delete row.command
        delete row.profile
        delete row.sandbox
        delete row.browser_provider
        delete row.browser_mode
        delete row.browser_profile
        delete row.browser_port
        delete row.browser_url
        delete row.browser_proxy
        delete row.thinking_level
        delete row.max_concurrency
      }
      delete row.generation_capabilities
      if (!localOperations.value && row.connection_type !== API_CONNECTION_TYPE) {
        for (const key of ['command', 'profile', 'sandbox', 'browser_mode', 'browser_profile', 'browser_port', 'browser_url', 'browser_proxy']) delete row[key]
      }
      return modelForServer(row)
    }),
    ai_use_case_bindings: bindings,
  }
}

function syncCustomRequestBodyEditor() {
  const modelId = firstText(selectedAiModel.value?.id)
  if (customRequestBodyEditor.modelId === modelId) return
  const extra = asRecord(selectedAiModel.value?.extra)
  const requestBody = asRecord(extra.request_body)
  customRequestBodyEditor.modelId = modelId
  customRequestBodyEditor.text = Object.keys(requestBody).length ? JSON.stringify(requestBody, null, 2) : ''
  customRequestBodyEditor.error = ''
}

function updateCustomRequestBodyText(value: string) {
  customRequestBodyEditor.text = value
  customRequestBodyEditor.error = ''
}

function pruneIncompatibleBindingsForModel(model: UnknownRecord) {
  const modelId = firstText(model.id)
  if (!modelId) return
  for (const [useCaseId, binding] of Object.entries(aiUseCaseBindings.value)) {
    if (firstText(binding.model_id) !== modelId) continue
    const useCase = aiUseCases.value.find((item) => firstText(item.id) === useCaseId)
    if (useCase && modelSupportsUseCase(model, useCase)) continue
    const next: UnknownRecord = { ...binding, model_id: '' }
    if (!firstText(next.model_id, next.timeout_override_seconds) && !useCaseBindingGenerationPayload(next)) {
      delete aiUseCaseBindings.value[useCaseId]
    } else {
      aiUseCaseBindings.value[useCaseId] = next
    }
  }
}

function clearCapabilityProofs(model: UnknownRecord) {
  clearBatch()
  model.capabilities = []
  model.capability_profiles = {}
  pruneIncompatibleBindingsForModel(model)
}

function commitCustomRequestBody(): boolean {
  if (!selectedAiModelIsApi.value || !selectedAiModel.value) return true
  const text = customRequestBodyEditor.text.trim()
  const extra = { ...asRecord(selectedAiModel.value.extra) }
  const previousRequestBody = JSON.stringify(asRecord(extra.request_body))
  if (!text) {
    delete extra.request_body
    selectedAiModel.value.extra = extra
    customRequestBodyEditor.error = ''
    if (previousRequestBody !== '{}') clearCapabilityProofs(selectedAiModel.value)
    return true
  }
  try {
    const parsed: unknown = JSON.parse(text)
    if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') {
      throw new Error('根节点必须是 JSON 对象')
    }
    const forbiddenProtocolFields = new Set([
      'input',
      'instructions',
      'messages',
      'model',
      'parallel_tool_calls',
      'response_format',
      'stream',
      'text',
      'tool_choice',
      'tools',
    ])
    const forbidden = Object.keys(parsed).filter((key) => forbiddenProtocolFields.has(key)).sort()
    if (forbidden.length) {
      throw new Error(`不能在此修改以下请求字段：${forbidden.join(', ')}`)
    }
    if (Object.keys(parsed).length) extra.request_body = parsed
    else delete extra.request_body
    selectedAiModel.value.extra = extra
    customRequestBodyEditor.error = ''
    if (previousRequestBody !== JSON.stringify(asRecord(parsed))) clearCapabilityProofs(selectedAiModel.value)
    return true
  } catch (error) {
    customRequestBodyEditor.error = error instanceof Error ? `自定义请求 JSON 无效：${error.message}` : '自定义请求 JSON 无效'
    return false
  }
}

function ensureBrowserProviderSelected(model?: UnknownRecord): boolean {
  const invalid = (model ? [model] : aiModels.value).find(item =>
    item.connection_type === BROWSER_CONNECTION_TYPE && !firstText(item.browser_provider),
  )
  if (invalid) {
    selectedAiModelIndex.value = aiModels.value.indexOf(invalid)
    activeAuthSettingsTab.value = 'ai_models'
    aiSettingsError.value = `请为网页模型「${firstText(invalid.name, invalid.id)}」选择服务商。`
    return false
  }
  aiSettingsError.value = ''
  return true
}

function saveAiSettings(section: 'models' | 'bindings') {
  if (aiControlsLocked.value) return
  saveFeedback.value = null
  aiSettingsError.value = ''
  emit('clearError')
  const bindings = bindingPayload()
  const savedBindings = normalizeUseCaseBindings(props.aiConfig.ai_use_case_bindings || props.appConfig.ai_use_case_bindings)
  const changedLocalBinding = Object.entries(bindings).some(([id, value]) => {
    const modelId = asRecord(value).model_id
    const model = aiModels.value.find(row => row.id === modelId)
    return model && modelId !== savedBindings[id]?.model_id && model.connection_type !== API_CONNECTION_TYPE
  })
  if (!desktopShell && changedLocalBinding) {
    void launchDesktop({ target: '/?tab=auth&auth_section=ai_bindings', state: { modelSettings: { bindings } } })
    return
  }
  // 新增模型尚未保存时，沿用同一次提交建立模型和绑定。
  const referencesNewModel = Object.values(bindings).some(binding => {
    const id = asRecord(binding).model_id
    return id && aiModels.value.some(row => row.id === id) && !lastIncomingAiModels.some(row => row.id === id)
  })
  const targetTab = activeAuthSettingsTab.value
  const successText = section === 'bindings' ? '功能绑定已保存' : 'AI 模型设置已保存'
  if (section === 'bindings' && !referencesNewModel) {
    pendingSave.value = { tab: targetTab, successText }
    emit('saveAi', { ai_use_case_bindings: bindings })
    return
  }
  const savedModel = lastIncomingAiModels.find(model => model.id === selectedAiModel.value?.id)
  if (!desktopShell && aiModels.value.some(row => row.api_location === 'desktop' && !row.api_connection_id)) {
    selectedAiModelIndex.value = aiModels.value.findIndex(row => row.api_location === 'desktop' && !row.api_connection_id)
    void launchDesktop()
    return
  }
  if (!desktopShell && !selectedAiModelIsApi.value && JSON.stringify(selectedAiModel.value) !== JSON.stringify(savedModel)) {
    void launchDesktop()
    return
  }
  if (commitCustomRequestBody() && ensureBrowserProviderSelected()) {
    pendingSave.value = { tab: targetTab, successText }
    emit('saveAi', aiPayload(bindings))
  }
}

function saveSelectedStore() {
  if (props.loading || isStoreSaving.value || !selectedStoreDirty.value) return
  saveFeedback.value = null
  emit('clearError')
  pendingSave.value = { tab: 'stores', successText: '平台授权已保存' }
  emit('saveStore', selectedStorePayload())
}

function modelField(field: string, fallback = ''): string {
  return String(selectedAiModel.value?.[field] ?? fallback)
}

function apiKeyPlaceholder(): string {
  if (desktopApi.value) return modelField('api_connection_id') ? '已在电脑上配置，留空保持原值' : '无需密钥的服务可留空'
  const masked = modelField('api_key_masked')
  return masked ? `已配置 ${masked}，留空保持原值` : 'API Key'
}

function setModelThinking(value: boolean | null) {
  const model = selectedAiModel.value
  if (!model || aiControlsLocked.value || !selectedModelThinkingSupported.value) return
  if ((model.thinking_enabled ?? null) === value) return
  if (value === null) delete model.thinking_enabled
  else model.thinking_enabled = value
  clearCapabilityProofs(model)
}

const explicitLocation = new WeakSet<UnknownRecord>()

function clearApiCredentials(model: UnknownRecord) {
  delete model.api_connection_id
  delete model.api_device_id
  delete model.api_device_current
  delete model.copy_source_id
  model.api_key = ''
  model.api_key_masked = ''
  model.api_key_configured = false
}

function useCurrentComputer() {
  const model = selectedAiModel.value
  if (!desktopShell || !apiOnOtherDevice.value || !model || aiControlsLocked.value) return
  explicitLocation.add(model)
  clearApiCredentials(model)
  clearCapabilityProofs(model)
}

function setSelectedModelField(field: string, value: string | boolean) {
  if (!selectedAiModel.value) return
  if (aiControlsLocked.value || (selectedSystemModel.value && systemConnectionFields.has(field))) return
  if (!desktopShell && field === 'connection_type' && value !== API_CONNECTION_TYPE) {
    void launchDesktop({ target: '/?tab=auth&auth_section=ai_models', state: { modelSettings: { selectedModelId: modelField('id'), model: handoffModel(), connectionType: value } } })
    return
  }
  const nextValue = field === 'connection_type' && typeof value === 'string'
    ? normalizeConnectionType(value)
    : field === 'provider_id' && typeof value === 'string'
      ? firstText(value).toLowerCase()
      : value
  if (field === 'browser_provider' && !browserProviderOptions.value.some(option => option.value === value)) {
    aiSettingsError.value = '请选择列表中的网页服务商。'
    return
  }
  aiSettingsError.value = ''
  const previous = selectedAiModel.value[field]
  if (previous === nextValue) return
  const desiredCapabilities = capabilitySelection(selectedAiModel.value)
  const previousConnectionType = normalizeConnectionType(selectedAiModel.value.connection_type)
  const previousProviderId = normalizeProviderId(selectedAiModel.value.provider_id)
  const previousProviderSpec = providerOptions.value.find((item) => item.id === previousProviderId)
  const previousBaseUrl = firstText(selectedAiModel.value.base_url)
  const previousModelName = firstText(selectedAiModel.value.model)
  if (field === 'model' && selectedAiModel.value.system_removable && selectedAiModel.value.name === previousModelName) {
    selectedAiModel.value.name = nextValue
  }
  const previousApiStyle = firstText(selectedAiModel.value.api_style, 'openai_compatible')
  const previousInferredApiStyle = inferredApiStyleForModel(previousProviderId, previousBaseUrl, previousModelName)
  const previousCliTool = String(selectedAiModel.value.cli_tool || 'codex')
  const previousCliDefaultCommand = cliToolDefaultCommand(previousCliTool)
  const model = selectedAiModel.value
  const wasDesktop = desktopApi.value
  model[field] = nextValue
  if (field === 'provider_id' && !lastIncomingAiModels.some(row => row.id === model.id) && !explicitLocation.has(model)) {
    model.api_location = nextValue === PROVIDER_ID_OMLX ? 'desktop' : 'server'
  }
  if (field === 'api_location') explicitLocation.add(model)
  if (field === 'connection_type') model.api_location = 'server'
  if (wasDesktop !== desktopApi.value || (wasDesktop && (field === 'base_url' || field === 'provider_id'))) {
    clearApiCredentials(model)
  }
  if (field === 'api_key' && desktopApi.value) clearCapabilityProofs(model)
  if (field === 'id' && typeof previous === 'string' && typeof nextValue === 'string') {
    const previousId = firstText(previous)
    const nextId = firstText(nextValue)
    if (previousId && nextId && previousId !== nextId) {
      for (const [useCaseId, binding] of Object.entries(aiUseCaseBindings.value)) {
        if (firstText(binding.model_id) === previousId) {
          aiUseCaseBindings.value[useCaseId] = { ...binding, model_id: nextId }
        }
      }
    }
  }
  if (field === 'connection_type') {
    if (nextValue === CLI_CONNECTION_TYPE) {
      const cliTool = firstText(selectedAiModel.value.cli_tool, 'codex')
      selectedAiModel.value.cli_tool = cliTool
      selectedAiModel.value.command = firstText(selectedAiModel.value.command, cliToolDefaultCommand(cliTool))
      selectedAiModel.value.provider = cliToolLabel(cliTool)
      selectedAiModel.value.model = ''
      selectedAiModel.value.base_url = ''
      selectedAiModel.value.api_key = ''
      selectedAiModel.value.api_style = 'openai_compatible'
      selectedAiModel.value.provider_id = ''
      selectedAiModel.value.browser_provider = ''
      selectedAiModel.value.browser_mode = ''
      selectedAiModel.value.browser_profile = ''
      selectedAiModel.value.browser_port = ''
      selectedAiModel.value.browser_url = ''
      selectedAiModel.value.browser_proxy = ''
    } else if (nextValue === BROWSER_CONNECTION_TYPE) {
      selectedAiModel.value.provider = '浏览器 AI'
      selectedAiModel.value.browser_provider = firstText(selectedAiModel.value.browser_provider)
      selectedAiModel.value.browser_mode = firstText(selectedAiModel.value.browser_mode, BROWSER_MODE_MANAGED_PROFILE)
      selectedAiModel.value.model = ''
      selectedAiModel.value.base_url = ''
      selectedAiModel.value.api_key = ''
      selectedAiModel.value.api_style = 'openai_compatible'
      selectedAiModel.value.provider_id = ''
      selectedAiModel.value.cli_tool = ''
      selectedAiModel.value.command = ''
      selectedAiModel.value.profile = ''
      selectedAiModel.value.sandbox = ''
    } else {
      selectedAiModel.value.provider_id = previousConnectionType === API_CONNECTION_TYPE
        ? normalizeProviderId(selectedAiModel.value.provider_id)
        : PROVIDER_ID_OPENAI
      const apiProvider = providerOptions.value.find((item) => item.id === selectedAiModel.value?.provider_id)
      selectedAiModel.value.provider = apiProvider?.label || 'OpenAI'
      if (previousConnectionType !== API_CONNECTION_TYPE && apiProvider) {
        selectedAiModel.value.api_style = apiProvider.defaultApiStyle
        selectedAiModel.value.base_url = apiProvider.defaultBaseUrl
      }
    }
  }
  if (field === 'browser_provider' && typeof nextValue === 'string') {
    const preset = browserPresets.value.find(item => item.model.browser_provider === nextValue)
    if (preset) {
      for (const key of ['browser_mode', 'browser_profile', 'browser_port', 'browser_url', 'model']) {
        selectedAiModel.value[key] = firstText(preset.model[key])
      }
      selectedAiModel.value.provider = firstText(preset.model.provider, preset.label)
    }
  }
  if (field === 'provider_id' && typeof nextValue === 'string') {
    const nextProvider = providerOptions.value.find((item) => item.id === nextValue)
    if (nextProvider) {
      selectedAiModel.value.provider = nextProvider.label
      if (
        previousApiStyle === previousProviderSpec?.defaultApiStyle
        || previousApiStyle === previousInferredApiStyle
        || !nextProvider.supportedApiStyles.includes(firstText(selectedAiModel.value.api_style))
      ) {
        selectedAiModel.value.api_style = nextProvider.defaultApiStyle
      }
      if (!previousBaseUrl || previousBaseUrl === previousProviderSpec?.defaultBaseUrl) {
        selectedAiModel.value.base_url = nextProvider.defaultBaseUrl
      }
    }
  }
  if ((field === 'model' || field === 'base_url') && !selectedSystemModel.value && normalizeConnectionType(selectedAiModel.value.connection_type) === API_CONNECTION_TYPE) {
    const currentProviderId = normalizeProviderId(selectedAiModel.value.provider_id)
    if (currentProviderId === PROVIDER_ID_OPENAI && previousApiStyle === previousInferredApiStyle) {
      selectedAiModel.value.api_style = inferredApiStyleForModel(
        currentProviderId,
        firstText(selectedAiModel.value.base_url),
        firstText(selectedAiModel.value.model),
      )
    }
  }
  if ((field === 'provider_id' || field === 'connection_type') && !selectedModelThinkingSupported.value) {
    delete selectedAiModel.value.thinking_enabled
  }
  if (field === 'cli_tool' && typeof value === 'string') {
    selectedAiModel.value.provider = cliToolLabel(value)
    if (!firstText(selectedAiModel.value.command) || firstText(selectedAiModel.value.command) === previousCliDefaultCommand) {
      selectedAiModel.value.command = cliToolDefaultCommand(value)
    }
  }
  if (typeof value === 'string' && modelListDependencyFields.has(field)) {
    selectedAiModel.value.model = ''
  }
  if (typeof value === 'string' && capabilityProbeDependencyFields.has(field)) {
    if (desiredCapabilities.length || Object.keys(asRecord(selectedAiModel.value.capability_profiles)).length) {
      clearCapabilityProofs(selectedAiModel.value)
    }
  }
  if (field === 'enabled' && nextValue === false) {
    pruneIncompatibleBindingsForModel(selectedAiModel.value)
  }
}

function selectedCapabilities(): string[] {
  return asStringArray(selectedAiModel.value?.capabilities)
}

function webSearchRequestMode(): string {
  const extra = asRecord(selectedAiModel.value?.extra)
  const fallback = modelField('provider_id') === PROVIDER_ID_ALIBABA ? 'enable_search' : 'web_search_options'
  const mode = firstText(extra.web_search_request_mode, fallback)
  return ['enable_search', 'web_search_options'].includes(mode) ? mode : fallback
}

function applyWebSearchRequestMode(mode: string) {
  if (!selectedAiModel.value) return
  const extra = { ...asRecord(selectedAiModel.value.extra) }
  if (mode === 'enable_search') delete extra.web_search_request_mode
  else extra.web_search_request_mode = mode
  selectedAiModel.value.extra = extra
}

function setWebSearchRequestMode(mode: string) {
  if (aiControlsLocked.value) return
  const previousMode = webSearchRequestMode()
  applyWebSearchRequestMode(mode)
  if (previousMode !== webSearchRequestMode() && selectedAiModel.value) {
    const capabilities = new Set(selectedCapabilities())
    capabilities.delete('web_search')
    selectedAiModel.value.capabilities = Array.from(capabilities)
    removeCapabilityProfile(selectedAiModel.value, 'web_search')
    pruneIncompatibleBindingsForModel(selectedAiModel.value)
  }
}

watch(() => firstText(selectedAiModel.value?.id), syncCustomRequestBodyEditor, { immediate: true })

function modelHasImageCapability(model: UnknownRecord | null): boolean {
  return asStringArray(model?.capabilities).some((capability) => imageCapabilityValues.has(capability))
}

function modelCapabilities(model: UnknownRecord): string[] {
  return asStringArray(model.capabilities)
}

function useCaseRequiredCapabilities(useCase: UnknownRecord): string[] {
  return asStringArray(useCase.required_capabilities)
}

function modelSupportsUseCase(model: UnknownRecord, useCase: UnknownRecord): boolean {
  if (model.enabled === false) return false
  const capabilities = new Set(modelCapabilities(model))
  return useCaseRequiredCapabilities(useCase).every((capability) => capabilities.has(capability))
}

function compatibleModelsForUseCase(useCase: UnknownRecord): UnknownRecord[] {
  return aiModels.value.filter((model) => modelSupportsUseCase(model, useCase))
}

function effectiveModelForUseCase(useCase: UnknownRecord): UnknownRecord | null {
  const useCaseId = firstText(useCase.id)
  const boundModelId = useCaseBindingField(useCaseId, 'model_id')
  const compatible = compatibleModelsForUseCase(useCase)
  if (boundModelId) return compatible.find((model) => firstText(model.id) === boundModelId) || null
  if (INHERITING_USE_CASE_IDS.has(useCaseId) && defaultGeneralModelId.value) {
    return compatible.find((model) => firstText(model.id) === defaultGeneralModelId.value) || null
  }
  return compatible.find((model) => model.canvas_managed !== true) || compatible[0] || null
}

function derivedGenerationCapabilities(model: UnknownRecord | null): UnknownRecord {
  if (!model || normalizeConnectionType(model.connection_type) !== API_CONNECTION_TYPE) {
    return {
      status: 'unsupported',
      temperature: { status: 'unsupported' },
      max_output_tokens: { status: 'unsupported' },
      reasoning: { status: 'unsupported', modes: [], efforts: [], supports_budget_tokens: false, note: '当前连接没有统一生成参数通道。' },
    }
  }
  const providerId = normalizeProviderId(model.provider_id)
  const providerSpec = providerOptions.value.find((item) => item.id === providerId)
  const providerFamily = providerSpec?.providerFamily || (providerId === PROVIDER_ID_DEEPSEEK ? 'deepseek' : 'generic_openai')
  const apiStyle = firstText(model.api_style, providerDefaultApiStyle(providerId))
  const saved = asRecord(model.generation_capabilities)
  if (
    firstText(saved.provider_id) === providerId
    && firstText(saved.api_style) === apiStyle
  ) return saved
  const base: UnknownRecord = {
    status: 'supported',
    provider_id: providerId,
    api_style: apiStyle,
    temperature: { status: 'supported', minimum: 0, maximum: 2 },
    max_output_tokens: { status: 'supported', minimum: 1 },
  }
  if (providerFamily === 'generic_openai') {
    base.reasoning = { status: 'unknown', modes: [], efforts: [], supports_budget_tokens: false, note: '通用兼容接口没有统一的推理字段；请先选择准确厂商。' }
  } else if (providerFamily === 'openai') {
    base.reasoning = { status: 'supported', modes: ['disabled', 'enabled'], efforts: ['minimal', 'low', 'medium', 'high', 'xhigh'], supports_budget_tokens: false, note: '参数会按所选 API 协议转换，模型是否接受该强度由服务商校验。' }
  } else if (providerFamily === 'anthropic') {
    base.reasoning = { status: 'supported', modes: ['disabled', 'enabled'], efforts: ['minimal', 'low', 'medium', 'high', 'xhigh'], supports_budget_tokens: true, note: '由 Pydantic AI 原生 Anthropic 协议转换思考开关、强度或预算（budget_tokens）。' }
  } else if (providerFamily === 'google') {
    base.reasoning = { status: 'supported', modes: ['disabled', 'enabled'], efforts: ['minimal', 'low', 'medium', 'high', 'xhigh'], supports_budget_tokens: true, note: '由 Pydantic AI 原生 Gemini 协议按模型转换为 thinking_level 或 thinking_budget。' }
  } else if (providerFamily === 'deepseek') {
    base.reasoning = { status: 'supported', modes: ['disabled', 'enabled'], efforts: ['minimal', 'low', 'medium', 'high', 'xhigh'], supports_budget_tokens: false, note: '由 Pydantic AI 统一 Thinking 转换为 reasoning_effort；是否支持关闭思考由模型决定。' }
  } else if (providerFamily === 'omlx') {
    base.reasoning = { status: 'supported', modes: ['disabled', 'enabled'], efforts: [], supports_budget_tokens: false, note: 'oMLX 支持通过模型聊天模板开启或关闭 Thinking。' }
  } else if (apiStyle === 'openai_responses') {
    base.reasoning = { status: 'supported', modes: ['disabled', 'enabled'], efforts: ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'], supports_budget_tokens: false, note: 'Responses 使用 reasoning.effort；关闭推理转换为 effort=none。' }
  } else {
    base.reasoning = { status: 'supported', modes: ['disabled', 'enabled'], efforts: [], supports_budget_tokens: true, note: 'Chat Completions 使用 enable_thinking 和 thinking_budget。' }
  }
  return base
}

function useCaseGenerationCapabilities(useCase: UnknownRecord): UnknownRecord {
  return derivedGenerationCapabilities(effectiveModelForUseCase(useCase))
}

function useCaseReasoningCapabilities(useCase: UnknownRecord): UnknownRecord {
  return asRecord(useCaseGenerationCapabilities(useCase).reasoning)
}

function useCaseSupportsTextGeneration(useCase: UnknownRecord): boolean {
  return useCaseRequiredCapabilities(useCase).includes('chat')
}

function useCaseGenerationFieldSupported(useCase: UnknownRecord, field: 'temperature' | 'max_output_tokens'): boolean {
  return firstText(asRecord(useCaseGenerationCapabilities(useCase)[field]).status) === 'supported'
}

function useCaseReasoningSupported(useCase: UnknownRecord): boolean {
  return firstText(useCaseReasoningCapabilities(useCase).status) === 'supported'
}

function useCaseReasoningEfforts(useCase: UnknownRecord): string[] {
  return asStringArray(useCaseReasoningCapabilities(useCase).efforts)
}

function reasoningEffortLabel(effort: string): string {
  return reasoningEffortLabels[effort] || effort
}

function useCaseReasoningBudgetSupported(useCase: UnknownRecord): boolean {
  return Boolean(useCaseReasoningCapabilities(useCase).supports_budget_tokens)
}

function useCaseGenerationModelText(useCase: UnknownRecord): string {
  const model = effectiveModelForUseCase(useCase)
  if (!model) return '没有可用模型，生成参数不会生效'
  const providerId = normalizeProviderId(model.provider_id)
  const provider = providerOptions.value.find((item) => item.id === providerId)
  return `${firstText(model.name, model.id)} · ${model.system_managed ? 'New API' : provider?.label || providerId}`
}

function useCaseCapabilityText(useCase: UnknownRecord): string {
  const labels = useCaseRequiredCapabilities(useCase).map((capability) => capabilityLabelByValue[capability] || capability)
  return labels.length ? labels.join(' / ') : '无特殊能力要求'
}

function hasCapability(capability: string): boolean {
  return selectedCapabilities().includes(capability)
}

function capabilityStateClass(capability: string): string {
  if (hasCapability(capability)) return 'border-primary-300 bg-primary-50 text-primary-800 dark:border-primary-500/50 dark:bg-primary-500/10 dark:text-primary-100'
  return 'border-accent-200 bg-white text-accent-900 dark:border-dark-700 dark:bg-dark-900 dark:text-accent-100'
}

function capabilitySelection(model: UnknownRecord | null): string[] {
  if (!model) return []
  return asStringArray(model.capabilities)
}

function openCapabilityProbe(capability: string) {
  if (!selectedAiModel.value || !ensureBrowserProviderSelected(selectedAiModel.value)) return
  const originalCapabilities = selectedCapabilities()
  if (selectedAiModel.value) selectedAiModel.value.capabilities = [...originalCapabilities]
  capabilityProbeDialog.open = true
  capabilityProbeDialog.capability = capability
  capabilityProbeDialog.pending = false
  capabilityProbeDialog.error = ''
  capabilityProbeDialog.originalCapabilities = originalCapabilities
}

function restoreCapabilityProbeSelection() {
  if (!selectedAiModel.value) return
  selectedAiModel.value.capabilities = [...capabilityProbeDialog.originalCapabilities]
}

function closeCapabilityProbe(restoreSelection = true) {
  if (capabilityProbeDialog.pending) return
  if (restoreSelection) restoreCapabilityProbeSelection()
  capabilityProbeDialog.open = false
  capabilityProbeDialog.capability = ''
  capabilityProbeDialog.error = ''
  capabilityProbeDialog.originalCapabilities = []
}

function addCapability(model: UnknownRecord, capability: string) {
  const current = new Set(asStringArray(model.capabilities))
  current.add(capability)
  model.capabilities = Array.from(current)
}

function saveCapabilityProfile(model: UnknownRecord, capability: string, value: unknown) {
  const profile = asRecord(value)
  if (!Object.keys(profile).length) return
  model.capability_profiles = {
    ...normalizeCapabilityProfiles(model.capability_profiles),
    [capability]: JSON.parse(JSON.stringify(profile)) as UnknownRecord,
  }
}

function removeCapabilityProfile(model: UnknownRecord, capability: string) {
  const profiles = normalizeCapabilityProfiles(model.capability_profiles)
  delete profiles[capability]
  model.capability_profiles = profiles
}

function setCapability(capability: string, checked: boolean, event?: Event) {
  if (!selectedAiModel.value) return
  if (aiControlsLocked.value || localModelBlocked.value) return
  if (checked && !hasCapability(capability)) {
    const input = event?.target
    if (input instanceof HTMLInputElement) input.checked = false
    openCapabilityProbe(capability)
    return
  }
  const current = new Set(selectedCapabilities())
  if (checked) current.add(capability)
  else {
    current.delete(capability)
    selectedAiModel.value.disabled_capabilities = [...new Set([...asStringArray(selectedAiModel.value.disabled_capabilities), capability])]
  }
  selectedAiModel.value.capabilities = Array.from(current)
  if (!checked) pruneIncompatibleBindingsForModel(selectedAiModel.value)
  if (!modelHasImageCapability(selectedAiModel.value)) {
    selectedAiModel.value.quality = ''
    selectedAiModel.value.size = ''
  }
}

function addAiModel() {
  if (aiControlsLocked.value) return
  aiModels.value.push(defaultAiModelRow(aiModels.value.length))
  selectedAiModelIndex.value = aiModels.value.length - 1
}

function openSystemCatalog() {
  if (!catalogSource.value || aiControlsLocked.value) return
  catalogQuery.value = ''
  addingSystem.value = true
  void catalog.load(String(catalogSource.value.id), true)
}

function addSystemModel(model: string) {
  if (!catalogSource.value || aiControlsLocked.value || !catalog.items.value.some(row => row.id === model)) return
  const random = crypto.getRandomValues(new Uint8Array(16))
  const id = 'erp_newapi_extra_' + Array.from(random, byte => byte.toString(16).padStart(2, '0')).join('')
  aiModels.value.push(normalizeAiModelRow({
    id, name: aiModels.value.some(item => item.name === model) ? uniqueAiModelName(model) : model,
    model, system_managed: true, system_removable: true, provider_id: PROVIDER_ID_OPENAI,
    connection_type: API_CONNECTION_TYPE, api_style: 'openai_compatible', api_key_configured: true, capabilities: [],
  }, aiModels.value.length))
  selectedAiModelIndex.value = aiModels.value.length - 1
  addingSystem.value = false
}

function addBrowserPreset(id: string) {
  const preset = browserPresets.value.find(item => item.id === id)
  if (!preset || aiControlsLocked.value) return
  const existingIndex = aiModels.value.findIndex(model =>
    model.connection_type === BROWSER_CONNECTION_TYPE
    && model.browser_provider === preset.model.browser_provider
    && (model.id === preset.model.id || model.browser_url === preset.model.browser_url),
  )
  if (existingIndex >= 0) {
    selectedAiModelIndex.value = existingIndex
    return
  }
  if (!desktopShell) {
    void launchDesktop({ target: '/?tab=auth&auth_section=ai_models', state: { modelSettings: { browserPresetId: preset.id } } })
    return
  }
  if (!localOperations.value) return
  aiModels.value.push(normalizeAiModelRow({
    ...preset.model,
    id: aiModels.value.some(model => model.id === preset.model.id)
      ? uniqueAiModelId(firstText(preset.model.id)) : preset.model.id,
    capabilities: [],
    capability_profiles: {},
  }, aiModels.value.length))
  selectedAiModelIndex.value = aiModels.value.length - 1
}

function duplicateSelectedAiModel() {
  if (aiControlsLocked.value) return
  const current = selectedAiModel.value
  if (!current || current.canvas_managed === true) return
  const sourceId = firstText(current.id)
  const cloned = normalizeAiModelRow({
    ...current,
    system_managed: false,
    ...(current.system_managed ? { api_key_configured: false, api_key_masked: '', base_url: '' } : {}),
    id: uniqueAiModelId(sourceId || firstText(current.model) || `ai_model_${aiModels.value.length + 1}`),
    name: uniqueAiModelName(firstText(current.name, current.id, `AI 模型 ${aiModels.value.length + 1}`)),
    capabilities: current.system_managed ? [] : asStringArray(current.capabilities),
    capability_profiles: current.system_managed ? {} : normalizeCapabilityProfiles(current.capability_profiles),
  }, aiModels.value.length)
  if (sourceId && !current.system_managed && !firstText(cloned.api_key)) cloned.copy_source_id = sourceId
  aiModels.value.splice(selectedAiModelIndex.value + 1, 0, cloned)
  selectedAiModelIndex.value += 1
}

function removeSelectedAiModel() {
  if (aiControlsLocked.value) return
  const current = selectedAiModel.value
  if (!current || isPinnedAiModel(current) || aiModels.value.length <= 1) return
  const removedId = String(current.id || '')
  aiModels.value.splice(selectedAiModelIndex.value, 1)
  for (const [useCaseId, binding] of Object.entries(aiUseCaseBindings.value)) {
    if (firstText(binding.model_id) === removedId) {
      aiUseCaseBindings.value[useCaseId] = {
        ...binding,
        model_id: '',
      }
    }
  }
  selectedAiModelIndex.value = Math.min(selectedAiModelIndex.value, aiModels.value.length - 1)
}

function useCaseBindingField(useCaseId: string, field: string): string {
  return firstText(aiUseCaseBindings.value[useCaseId]?.[field])
}

function setUseCaseBindingField(useCaseId: string, field: string, value: string) {
  if (aiControlsLocked.value) return
  const next = {
    ...asRecord(aiUseCaseBindings.value[useCaseId]),
    [field]: value,
  }
  if (!firstText(next.model_id, next.timeout_override_seconds) && !useCaseBindingGenerationPayload(next)) delete aiUseCaseBindings.value[useCaseId]
  else aiUseCaseBindings.value[useCaseId] = next
}

function useCaseGenerationField(useCaseId: string, field: string, reasoning = false): string {
  const generation = asRecord(aiUseCaseBindings.value[useCaseId]?.generation)
  return firstText(reasoning ? asRecord(generation.reasoning)[field] : generation[field])
}

function setUseCaseGenerationField(useCaseId: string, field: string, value: string, reasoning = false) {
  if (aiControlsLocked.value) return
  const binding = { ...asRecord(aiUseCaseBindings.value[useCaseId]) }
  const generation = { ...asRecord(binding.generation) }
  if (reasoning) {
    const nextReasoning = { ...asRecord(generation.reasoning), [field]: value }
    if (field === 'mode' && value !== 'enabled') {
      nextReasoning.effort = ''
      nextReasoning.budget_tokens = ''
    } else if (field !== 'mode' && value && !firstText(nextReasoning.mode)) {
      nextReasoning.mode = 'enabled'
    }
    generation.reasoning = nextReasoning
  } else {
    generation[field] = value
  }
  binding.generation = generation
  if (!firstText(binding.model_id, binding.timeout_override_seconds) && !useCaseBindingGenerationPayload(binding)) delete aiUseCaseBindings.value[useCaseId]
  else aiUseCaseBindings.value[useCaseId] = binding
}

function setUseCaseBinding(useCaseId: string, modelId: string) {
  setUseCaseBindingField(useCaseId, 'model_id', modelId)
}

function aiModelPayloadForCheck(): UnknownRecord {
  const model = selectedAiModel.value ? { ...selectedAiModel.value } : {}
  // 显式传 null，避免探测接口合并已保存配置时恢复被清除的开关。
  model.thinking_enabled = typeof model.thinking_enabled === 'boolean' ? model.thinking_enabled : null
  return modelForServer(model)
}

async function loadSelectedModelOptions() {
  if (selectedSystemModel.value) {
    const items = await catalog.load(modelField('id'))
    if (catalog.error.value) throw new Error(catalog.error.value)
    return normalizeModelOptions(items)
  }
  const result = await testAiModel({
    ...aiModelPayloadForCheck(),
    probe_capabilities: false,
    test_trigger: 'manual_model_list',
  })
  if (!result.ok) throw new Error(firstText(result.error, result.message, '加载模型列表失败'))
  return normalizeModelOptions(result.raw?.available_models)
}

function confirmCapabilityProbe() {
  if (!selectedAiModel.value || aiControlsLocked.value || capabilityProbeDialog.pending) return
  if (!desktopShell && desktopApi.value && !modelField('api_connection_id')) { void launchDesktop(); return }
  if (!localOperations.value && !selectedAiModelIsApi.value) { aiSettingsError.value = desktopReason.value; return }
  if (!ensureBrowserProviderSelected(selectedAiModel.value)) return
  const capability = capabilityProbeDialog.capability
  if (!capability) return
  capabilityProbeDialog.pending = true
  capabilityProbeDialog.error = ''
  aiRequestPending.value = true
  aiRequestMessage.value = `正在测试 ${capabilityLabelByValue[capability] || capability}`
  emit('testAi', {
    ...aiModelPayloadForCheck(),
    probe_only_capability: capability,
    probe_capabilities: true,
    test_trigger: 'capability_checkbox',
  })
}

const selectedRecommendations = ref<string[]>([])
const recommendations = computed(() => {
  const model = selectedAiModel.value
  if (!model || model.enabled === false) return []
  const profiles = asRecord(model.capability_profiles)
  return bindableUseCases.value.map(useCase => {
    const id = firstText(useCase.id)
    const bound = useCaseBindingField(id, 'model_id')
    const inherited = INHERITING_USE_CASE_IDS.has(id) && !bound && defaultGeneralModel.value
    const missing = missingCapabilitiesForModel(model, useCase)
    let note = ''
    if (bound) note = bound === model.id ? '已绑定' : '已绑定其他模型'
    else if (inherited && modelSupportsUseCase(inherited, useCase)) note = '跟随通用模型'
    else if (!selectedAiModelIsApi.value && !useCase.desktop_capability) note = '需要 API 模型'
    else if (missing.length) note = '缺少' + missing.join('、')
    else if (useCaseRequiredCapabilities(useCase).some(key => asRecord(profiles[key]).tested !== true)) note = '待验证'
    return { id, label: firstText(useCase.label, id), note }
  })
})

function useRecommendations() {
  if (aiControlsLocked.value || !selectedAiModel.value) return
  for (const item of recommendations.value) {
    if (!item.note && selectedRecommendations.value.includes(item.id)) {
      setUseCaseBinding(item.id, modelField('id'))
    }
  }
  selectedRecommendations.value = []
  const saved = lastIncomingAiModels.find(row => row.id === modelField('id'))
  saveAiSettings(JSON.stringify(saved) === JSON.stringify(selectedAiModel.value) ? 'bindings' : 'models')
}

const batchRetry = computed(() => visibleCapabilityOptions.value
  .filter(item => ['unsupported', 'inconclusive'].includes(firstText(asRecord(batch.results[item.value]).status)))
  .map(item => item.value))
const batchLabels = computed(() => batch.keys.map(key => capabilityLabelByValue[key]).join('、'))
const hasVerifiedCapabilities = computed(() => Object.values(asRecord(selectedAiModel.value?.capability_profiles))
  .some(profile => asRecord(profile).tested === true))
const lastVerifiedAt = computed(() => Object.values(asRecord(selectedAiModel.value?.capability_profiles))
  .map(profile => firstText(asRecord(profile).tested_at)).filter(Boolean).sort().at(-1))
const statusLabels: Record<string, string> = {
  supported: '通过', unsupported: '不支持', inconclusive: '待重试', unavailable: '不可用',
}
function capabilityStatus(key: string) {
  if (batch.pending && batch.keys.includes(key)) {
    const progress = asRecord(batchProgress.value.result)
    if (progress.checking === key) return '检测中'
    return statusLabels[firstText(asRecord(progress.completed)[key])] || '等待检测'
  }
  const receipt = asRecord(batch.results[key])
  if (receipt.error_code === 'CAPABILITY_PROBE_SKIPPED') return '已跳过'
  if (receipt.status && receipt.status !== 'supported') return statusLabels[String(receipt.status)]
  if (asRecord(asRecord(selectedAiModel.value?.capability_profiles)[key]).tested === true) {
    return hasCapability(key) ? '已通过' : '已通过 · 已关闭'
  }
  return '未检测'
}

function clearBatch() {
  if (batch.pending) return
  Object.assign(batch, { confirm: false, modelId: '', conversation: '', summary: '', error: '', results: {}, keys: [] })
  selectedRecommendations.value = []
}
watch([() => modelField('id'), () => modelField('model')], clearBatch)

function openBatch(mode: 'full' | 'retry') {
  if (!selectedAiModel.value || aiControlsLocked.value || !commitCustomRequestBody() || !ensureBrowserProviderSelected(selectedAiModel.value)) return
  if (!desktopShell && desktopApi.value && !modelField('api_connection_id')) { void launchDesktop(); return }
  if (selectedAiModelIsApi.value && !modelField('model').trim()) {
    aiSettingsError.value = '请先选择模型。'
    return
  }
  batch.keys = mode === 'retry' ? batchRetry.value : visibleCapabilityOptions.value.map(item => item.value)
  batch.modelId = modelField('id')
  batch.confirm = !!batch.keys.length
}

function startBatch() {
  if (!batch.confirm || aiControlsLocked.value || batch.modelId !== modelField('id')) return
  batch.confirm = false
  batch.pending = true
  batch.stopping = false
  batch.error = ''
  batch.summary = ''
  batch.conversation = ''
  emit('clearError')
  emit('testAi', {
    ...aiModelPayloadForCheck(), probe_capabilities: [...batch.keys], test_trigger: 'capability_batch',
  }, id => { batch.conversation = id })
}

async function stopBatch() {
  if (!batch.pending || !batch.conversation || batch.stopping) return
  batch.stopping = true
  try {
    const result = await cancelChatRun(batch.conversation, batch.conversation)
    if (!result.ok) throw new Error('无法停止检测')
  } catch {
    batch.stopping = false
    batch.error = '停止请求失败，请重试。'
  }
}

function finishBatch(result: AuthResult) {
  batch.pending = false
  batch.stopping = false
  batch.conversation = ''
  const model = aiModels.value.find(row => row.id === batch.modelId)
  if (!model) return
  if (result.error) {
    batch.error = result.error
    return
  }
  const results = asRecord(result.raw.capability_results)
  batch.results = { ...batch.results, ...results }
  batch.summary = result.message
  if (result.raw.review_required) {
    Object.assign(model, applyCapabilityReceipts(model, results))
    pruneIncompatibleBindingsForModel(model)
  }
  const choices = recommendations.value.filter(row => !row.note)
  const canDefault = choices.some(row => row.id === DEFAULT_GENERAL_USE_CASE_ID)
  selectedRecommendations.value = choices
    .filter(row => !(canDefault && INHERITING_USE_CASE_IDS.has(row.id)))
    .map(row => row.id)
}

function applyAiTestResult(result: AuthResult | null) {
  const raw = asRecord(result?.raw)
  if (raw.channel !== 'ai_model') return
  if (raw.test_trigger === 'capability_batch') {
    if (batch.pending && batch.modelId === raw.model_id) finishBatch(result!)
    return
  }
  aiRequestPending.value = false
  aiRequestMessage.value = ''
  const capabilityResults = asRecord(raw.capability_results)
  const supported = new Set(asStringArray(raw.supported_capabilities))
  const pendingCapability = capabilityProbeDialog.capability
  const isPendingCapabilityProbe = Boolean(
    capabilityProbeDialog.open
    && pendingCapability
    && (capabilityProbeDialog.pending || String(raw.test_trigger || '') === 'capability_checkbox' || pendingCapability in capabilityResults || supported.has(pendingCapability)),
  )
  if (result?.ok === false) {
    if (isPendingCapabilityProbe) {
      restoreCapabilityProbeSelection()
      capabilityProbeDialog.pending = false
      const capabilityResult = asRecord(capabilityResults[pendingCapability])
      capabilityProbeDialog.error = firstText(
        capabilityResult.error,
        result.error,
        result.message,
        '能力测试失败',
      )
    }
    return
  }
  const rawModelId = String(raw.model_id || '').trim()
  const target = aiModels.value.find((model) => String(model.id || '') === rawModelId) || selectedAiModel.value
  if (!target) return
  if (isPendingCapabilityProbe) {
    capabilityProbeDialog.pending = false
    const capabilityResult = asRecord(capabilityResults[pendingCapability])
    if (supported.has(pendingCapability) && capabilityResult.ok !== false) {
      saveCapabilityProfile(target, pendingCapability, capabilityResult.capability_profile)
      target.disabled_capabilities = asStringArray(target.disabled_capabilities).filter(key => key !== pendingCapability)
      delete batch.results[pendingCapability]
      addCapability(target, pendingCapability)
      closeCapabilityProbe(false)
      return
    }
    restoreCapabilityProbeSelection()
    capabilityProbeDialog.error = String(capabilityResult.error || raw.error || result?.error || '能力测试未通过')
  }
}

watch(() => props.lastResult, applyAiTestResult, { deep: true })
watch(() => props.loading, (loading) => {
  if (!loading) {
    aiRequestPending.value = false
    aiRequestMessage.value = ''
    if (capabilityProbeDialog.open && capabilityProbeDialog.pending) {
      restoreCapabilityProbeSelection()
      capabilityProbeDialog.pending = false
      capabilityProbeDialog.error = capabilityProbeDialog.error || '测试已结束，但没有收到完整的能力测试结果。请重新测试或打开 AI 对话查看最新记录。'
    }
  }
})

function storePayload(): UnknownRecord {
  return {
    mercadolibre: { app_id: form.mlAppId, client_secret: form.mlClientSecret, app_secret: form.mlClientSecret, redirect_uri: form.mlRedirectUri },
    yandex: { api_token: form.yandexApiToken, campaign_id: form.yandexCampaignId },
    ozon: { client_id: form.ozonClientId, api_key: form.ozonApiKey },
  }
}

function selectedStorePayload(): UnknownRecord {
  return { [selectedStorePlatform.value]: asRecord(storePayload()[selectedStorePlatform.value]) }
}

function testOzonAuth(scope = ''): void {
  emit('testAuth', 'ozon', scope, selectedStorePayload())
}

function testYandexAuth(): void {
  // 预览测试：提交未保存表单值，后端使用内存副本校验，不落盘。
  emit('testAuth', 'yandex', '', selectedStorePayload())
}

const yandexStoreMeta = computed(() => {
  const store = asRecord(props.storeConfig.yandex)
  const scopes = asStringArray(store.auth_scopes)
  const warehouses = asStringArray(store.warehouse_ids)
  return {
    businessId: firstText(store.business_id),
    shopName: firstText(store.shop_name, store.business_name),
    placementType: firstText(store.placement_type),
    apiAvailability: firstText(store.api_availability),
    apiKeyName: firstText(store.api_key_name),
    scopes,
    onlyDefaultPrice: Boolean(store.only_default_price),
    stockUpdateMode: firstText(store.stock_update_mode),
    warehouses,
    verifiedAt: firstText(store.capabilities_verified_at),
    hasMetadata: Boolean(firstText(store.business_id) || firstText(store.placement_type) || scopes.length),
  }
})

const selectedStorePlatformMeta = computed(() => (
  storePlatforms.value.find((item) => item.key === selectedStorePlatform.value)
  || storePlatforms.value[0]
  || {
    key: selectedStorePlatform.value,
    label: '店铺平台',
    subtitle: '平台配置加载中',
  }
))

const CURRENCY_STATUS_LABELS: Record<string, string> = {
  ready: '已就绪',
  selection_required: '请选择',
  manual_required: '需人工填写',
  refresh_failed: '读取失败',
  unresolved: '未验证',
}
const CURRENCY_SOURCE_LABELS: Record<string, string> = {
  account_api: '平台账户',
  business_settings: 'Business',
  site_api: '站点 API',
  global_selling_contract: 'Global Selling 官方契约',
  manual: '人工配置',
}
const MERCADOLIBRE_USER_PRODUCTS_REQUIRED_ERROR_CODE = 'MERCADOLIBRE_USER_PRODUCTS_REQUIRED'
const MERCADOLIBRE_TRADITIONAL_MODEL_MESSAGE = '当前授权已明确使用传统 CBT 刊登模型（POST /global/items）。该模型与 User Products 模型互斥，是有效刊登路径，并非账号能力缺失。重新验证仅用于刷新远端账户能力结果。'

const currencySelection = ref('')

const mercadoLibreListingModel = computed(() => resolveMercadoLibreListingModel(props.storeConfig))

const storeCurrencyState = computed(() => {
  const store = asRecord(props.storeConfig[selectedStorePlatform.value])
  return {
    listingCurrency: firstText(store.listing_currency),
    allowedCurrencies: asStringArray(store.allowed_currencies),
    mode: firstText(store.currency_mode) || 'unresolved',
    status: firstText(store.currency_status) || 'unresolved',
    source: firstText(store.currency_source),
    verifiedAt: firstText(store.currency_verified_at),
    errorCode: firstText(store.currency_error_code),
    errorMessage: firstText(store.currency_error_message),
  }
})

const isMercadoLibreTraditionalModelNotice = computed(() => (
  selectedStorePlatform.value === 'mercadolibre'
  && mercadoLibreListingModel.value === 'traditional_global_items'
  && storeCurrencyState.value.errorCode === MERCADOLIBRE_USER_PRODUCTS_REQUIRED_ERROR_CODE
))

function currencyStatusLabelFor(status: string): string {
  return CURRENCY_STATUS_LABELS[status] || CURRENCY_STATUS_LABELS.unresolved
}

const storeCurrencyStatusLabel = computed(() => (
  isMercadoLibreTraditionalModelNotice.value
    ? '传统 CBT 刊登模型'
    : currencyStatusLabelFor(storeCurrencyState.value.status)
))

const storeCurrencyStatusClass = computed(() => {
  if (isMercadoLibreTraditionalModelNotice.value) {
    return 'bg-blue-100 text-blue-800 dark:bg-blue-500/15 dark:text-blue-200'
  }
  switch (storeCurrencyState.value.status) {
    case 'ready':
      return 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-200'
    case 'refresh_failed':
      return 'bg-rose-100 text-rose-700 dark:bg-rose-500/15 dark:text-rose-200'
    case 'unresolved':
      return 'bg-slate-200 text-slate-600 dark:bg-dark-700 dark:text-slate-300'
    default:
      return 'bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-200'
  }
})

const storeCurrencySourceLabel = computed(() => {
  const source = storeCurrencyState.value.source
  if (!source) return '-'
  return CURRENCY_SOURCE_LABELS[source] || source
})

const mercadoLibreGlobalSellingMeta = computed(() => ({
  accountSiteId: mercadoLibreAccountSiteId(props.storeConfig),
  bindings: mercadoLibreMarketplaceBindings(props.storeConfig),
  fullyManaged: mercadoLibreHasFullyManagedBinding(props.storeConfig),
  listingModel: mercadoLibreListingModel.value,
}))

const mercadoLibreListingModelLabel = computed(() => {
  if (mercadoLibreListingModel.value === 'user_products') {
    return 'User Products 模型'
  }
  if (mercadoLibreListingModel.value === 'traditional_global_items') {
    return '传统 CBT 刊登模型'
  }
  return '缺失或无效（已阻断）'
})

function mercadoLibreBindingSiteLabel(binding: MercadoLibreMarketplaceBinding): string {
  const platform = props.platformOptions.find((option) => option.key === 'mercadolibre')
  const site = platform?.sites.find((option) => option.code.toUpperCase() === binding.siteId)
  return site ? `${site.label}（${binding.siteId}）` : binding.siteId
}

function mercadoLibreBindingMeta(binding: MercadoLibreMarketplaceBinding): string {
  const operationModel = mercadoLibreListingModel.value === 'traditional_global_items'
    ? '传统 CBT operation'
    : binding.userProduct === false
      ? 'User Products operation 不可用'
      : binding.userProduct === null
        ? 'User Products 能力继承父账号'
        : 'User Products operation'
  return [
    `物流 ${binding.logisticType}`,
    operationModel,
    binding.businessModel ? `业务 ${binding.businessModel}` : '',
    binding.pricingModel ? `计价 ${binding.pricingModel}` : '',
    binding.sellerId ? `Seller ${binding.sellerId}` : '',
  ].filter(Boolean).join(' · ')
}

const currencyPreview = computed(() => {
  const result = selectedLastStoreResult.value
  if (!result) return null
  const raw = asRecord(result.raw)
  if (raw.preview !== true) return null
  const configuration = asRecord(raw.currency_configuration)
  if (!Object.keys(configuration).length) return null
  return {
    listingCurrency: firstText(configuration.listing_currency),
    status: firstText(configuration.currency_status),
  }
})

watch(
  () => [
    selectedStorePlatform.value,
    storeCurrencyState.value.listingCurrency,
    storeCurrencyState.value.allowedCurrencies.join(','),
  ],
  () => {
    currencySelection.value = storeCurrencyState.value.listingCurrency
  },
  { immediate: true },
)

function saveCurrencySelection(): void {
  emit('saveCurrency', selectedStorePlatform.value, currencySelection.value.trim())
}

function retryStoreCurrency(): void {
  // 读取失败后的重试针对已保存配置执行，不提交未保存表单副本。
  emit('testAuth', selectedStorePlatform.value)
}

const selectedStoreSummary = computed(() => asRecord(props.storeAuthSummary[selectedStorePlatform.value]))

const hasStoreSummary = computed(() => Object.keys(selectedStoreSummary.value).length > 0)

const selectedLastStoreResult = computed(() => {
  if (!props.lastResult || props.lastResult.raw?.channel) return null
  const raw = asRecord(props.lastResult.raw)
  const platform = String(raw.platform || '').trim()
  return !platform || platform === selectedStorePlatform.value ? props.lastResult : null
})

const selectedStoreResultDetails = computed(() => {
  if (selectedLastStoreResult.value) {
    const raw = asRecord(selectedLastStoreResult.value.raw)
    const details = { ...raw }
    delete details.storeAuthSummary
    // storeConfig 已用于刷新卡片展示，不在结果详情里重复展示。
    delete details.storeConfig
    return details
  }
  return selectedStoreSummary.value
})

const hasSelectedStoreResult = computed(() => Object.keys(selectedStoreResultDetails.value).length > 0)

const selectedStoreResultStatus = computed(() => {
  if (selectedLastStoreResult.value) return selectedLastStoreResult.value.ok ? '成功' : '失败'
  return String(selectedStoreSummary.value.status || selectedStoreSummary.value.message || '已记录')
})

const selectedStoreResultMessage = computed(() => {
  if (selectedLastStoreResult.value) return selectedLastStoreResult.value.message || selectedLastStoreResult.value.error || ''
  return String(selectedStoreSummary.value.next_action || selectedStoreSummary.value.error_message || selectedStoreSummary.value.masked_account || selectedStoreSummary.value.shop_name || '')
})

const mlCanGenerateLink = computed(() => Boolean(form.mlAppId.trim() && form.mlRedirectUri.trim().startsWith('https://')))
const mlCanExchangeCode = computed(() => Boolean(mlCanGenerateLink.value && form.mlClientSecret.trim() && form.mlCode.trim()))
const mlHasRefreshToken = computed(() => Boolean(props.mercadolibreChecklist?.fields.find((field) => field.key === 'refresh_token')?.ok))

function copy(text: string) {
  if (text) void navigator.clipboard?.writeText(text)
}
let restoringModelHandoff = ''
watch([receivedDesktopHandoff, () => props.modelsReading, () => aiModels.value.length, localOperations], async ([handoff, reading, , connected]) => {
  if (!desktopShell || !handoff?.state.modelSettings || reading || !connected || restoringModelHandoff === handoff.requestId) return
  restoringModelHandoff = handoff.requestId
  try {
    const state = handoff.state.modelSettings
    activeAuthSettingsTab.value = state.bindings ? 'ai_bindings' : 'ai_models'
    if (state.bindings) aiUseCaseBindings.value = normalizeUseCaseBindings(state.bindings)
    let index = aiModels.value.findIndex(model => model.id === state.selectedModelId)
    if (state.model) {
      const model = normalizeAiModelRow(state.model, index >= 0 ? index : aiModels.value.length)
      if (model.api_device_id && model.api_device_id === aiModels.value[index]?.api_device_id) {
        model.api_device_current = aiModels.value[index]?.api_device_current
      }
      if (index >= 0) aiModels.value[index] = model
      else { aiModels.value.push(model); index = aiModels.value.length - 1 }
    }
    if (index >= 0) selectedAiModelIndex.value = index
    if (state.connectionType) setSelectedModelField('connection_type', state.connectionType)
    if (state.browserPresetId) {
      if (!browserPresets.value.some(preset => preset.id === state.browserPresetId)) throw new Error('未能读取对应的网页模型预置，请重新读取模型后重试。')
      addBrowserPreset(state.browserPresetId)
    }
    await acknowledgeDesktopHandoff(handoff.requestId, 'modelSettings')
  } catch (cause) { aiSettingsError.value = cause instanceof Error ? cause.message : '模型设置恢复失败，请重试。' }
  finally { restoringModelHandoff = '' }
}, { flush: 'post', immediate: true })

const customRequestBodyDirty = computed(() => {
  const savedBody = asRecord(asRecord(selectedAiModel.value?.extra).request_body)
  const baselineText = Object.keys(savedBody).length ? JSON.stringify(savedBody, null, 2) : ''
  return customRequestBodyEditor.text.trim() !== baselineText.trim()
})
const aiModelsDirty = computed(() => JSON.stringify(aiModels.value) !== savedAiModelsSnapshot.value || customRequestBodyDirty.value)
const savedBindingsSnapshot = computed(() => JSON.stringify(
  formatBindingPayload(normalizeUseCaseBindings(props.aiConfig.ai_use_case_bindings || props.appConfig.ai_use_case_bindings)),
))
const aiBindingsDirty = computed(() => JSON.stringify(bindingPayload()) !== savedBindingsSnapshot.value)
function storeChanged(platform: Marketplace) {
  const current = platform === 'mercadolibre'
    ? JSON.stringify([form.mlAppId, form.mlClientSecret, form.mlRedirectUri])
    : platform === 'yandex'
      ? JSON.stringify([form.yandexApiToken, form.yandexCampaignId])
      : JSON.stringify([form.ozonClientId, form.ozonApiKey])
  return current !== (savedStoreFormSnapshot.value[platform] ?? '')
}
const selectedStoreDirty = computed(() => storeChanged(selectedStorePlatform.value))
const isStoreSaving = computed(() => (props.storeSaving !== undefined ? props.storeSaving : props.loading))
watch(() => Boolean(props.modelsSaving), (saving, previous) => {
  if (previous && !saving && pendingSave.value && pendingSave.value.tab !== 'stores') {
    const completed = pendingSave.value
    pendingSave.value = null
    if (!props.error && !aiSettingsError.value) {
      saveFeedback.value = { tab: completed.tab, text: completed.successText }
    }
  }
})
watch(isStoreSaving, (saving, previous) => {
  if (previous && !saving && pendingSave.value?.tab === 'stores') {
    const completed = pendingSave.value
    pendingSave.value = null
    if (!props.error) {
      saveFeedback.value = { tab: completed.tab, text: completed.successText }
    }
  }
})
watch(() => props.error, (value) => {
  if (value) saveFeedback.value = null
})
watch(activeAuthSettingsTab, () => {
  saveFeedback.value = null
  aiSettingsError.value = ''
  emit('clearError')
})
watch(selectedStorePlatform, () => {
  if (saveFeedback.value?.tab === 'stores') saveFeedback.value = null
})
watch(aiModelsDirty, (dirty) => {
  if (dirty && saveFeedback.value?.tab === 'ai_models') saveFeedback.value = null
})
watch(aiBindingsDirty, (dirty) => {
  if (dirty && saveFeedback.value?.tab === 'ai_bindings') saveFeedback.value = null
})
watch(selectedStoreDirty, (dirty) => {
  if (dirty && saveFeedback.value?.tab === 'stores') saveFeedback.value = null
})

const activeAiModelsError = computed(() => aiSettingsError.value || customRequestBodyEditor.error || (activeAuthSettingsTab.value === 'ai_models' ? (props.error || '') : ''))
const activeAiBindingsError = computed(() => aiSettingsError.value || (activeAuthSettingsTab.value === 'ai_bindings' ? (props.error || '') : ''))
const activeStoresError = computed(() => (activeAuthSettingsTab.value === 'stores' ? (props.error || '') : ''))

const { action: childSaveAction } = providePageSaveAction()
const pageSaveAction = computed<PageSaveAction | null>(() => {
  if (activeAuthSettingsTab.value === 'ai_models') {
    const busy = Boolean(props.modelsSaving)
    const feedbackError = activeAiModelsError.value
    const feedbackSuccess = saveFeedback.value?.tab === 'ai_models' ? saveFeedback.value.text : ''
    return {
      label: busy ? '保存中…' : '保存 AI 设置',
      disabled: aiControlsLocked.value || !(aiModelsDirty.value || aiBindingsDirty.value),
      busy,
      title: busy ? '正在保存 AI 设置' : !(aiModelsDirty.value || aiBindingsDirty.value) && !aiControlsLocked.value ? '当前没有未保存的修改' : undefined,
      feedback: feedbackError || feedbackSuccess || undefined,
      feedbackTone: feedbackError ? 'error' : feedbackSuccess ? 'success' : undefined,
      onClick: () => saveAiSettings('models'),
    }
  }
  if (activeAuthSettingsTab.value === 'ai_bindings') {
    const busy = Boolean(props.modelsSaving)
    const feedbackError = activeAiBindingsError.value
    const feedbackSuccess = saveFeedback.value?.tab === 'ai_bindings' ? saveFeedback.value.text : ''
    return {
      label: busy ? '保存中…' : '保存功能绑定',
      disabled: aiControlsLocked.value || !aiBindingsDirty.value,
      busy,
      title: busy ? '正在保存功能绑定' : !aiBindingsDirty.value && !aiControlsLocked.value ? '当前没有未保存的修改' : undefined,
      feedback: feedbackError || feedbackSuccess || undefined,
      feedbackTone: feedbackError ? 'error' : feedbackSuccess ? 'success' : undefined,
      testId: 'save-ai-bindings',
      onClick: () => saveAiSettings('bindings'),
    }
  }
  if (activeAuthSettingsTab.value === 'stores') {
    const busy = isStoreSaving.value
    const feedbackError = activeStoresError.value
    const feedbackSuccess = saveFeedback.value?.tab === 'stores' ? saveFeedback.value.text : ''
    return {
      label: busy ? '保存中…' : '保存当前平台授权',
      disabled: props.loading || busy || !selectedStoreDirty.value,
      busy,
      title: busy ? '正在保存平台授权' : !selectedStoreDirty.value && !props.loading ? '当前没有未保存的修改' : undefined,
      feedback: feedbackError || feedbackSuccess || undefined,
      feedbackTone: feedbackError ? 'error' : feedbackSuccess ? 'success' : undefined,
      onClick: () => saveSelectedStore(),
    }
  }
  if (activeAuthSettingsTab.value === 'crossborderbus') {
    return childSaveAction.value
  }
  return null
})
const dirty = computed(() => aiModelsDirty.value || aiBindingsDirty.value || !!childSaveAction.value?.dirty ||
  (['mercadolibre', 'yandex', 'ozon'] as Marketplace[]).some(storeChanged))
const busy = computed(() => !!props.modelsSaving || isStoreSaving.value || !!childSaveAction.value?.busy)
const losesSection = computed(() => !!childSaveAction.value?.dirty)
defineExpose({ dirty, busy, losesSection })
function switchSection(next: AuthSettingsTab) {
  if (next === activeAuthSettingsTab.value || busy.value) return
  if (losesSection.value && !window.confirm('当前授权设置尚未保存，切换后将放弃修改。继续切换？')) return
  if (preference) preference.section = next
  activeAuthSettingsTab.value = next
}
</script>

<template>
  <div class="space-y-3">
    <PageHeader sticky title="授权配置" :aria-description="activeAuthSettingsTabMeta.summary">
      <template v-if="pageSaveAction" #actions>
        <PageSaveButton :action="pageSaveAction" show-feedback />
      </template>
    </PageHeader>
    <WorkspaceDialog :open="addingSystem" title="添加系统模型" width="34rem" :modal="false" @close="addingSystem = false">
      <input v-model="catalogQuery" class="input" placeholder="搜索模型" aria-label="搜索模型" />
      <p v-if="catalog.loading.value" role="status">正在获取可用模型…</p>
      <p v-else-if="catalog.error.value" role="alert">{{ catalog.error.value }} <button type="button" class="btn btn-outline" @click="openSystemCatalog">重试</button></p>
      <p v-else-if="!catalogMatches.length" class="muted">没有匹配的可用模型。</p>
      <div v-else class="max-h-80 overflow-y-auto">
        <button v-for="item in catalogMatches" :key="item.id" class="block w-full break-all rounded-md px-3 py-2 text-left text-sm hover:bg-accent-50 dark:hover:bg-dark-800" type="button" @click="addSystemModel(item.id)">
          {{ item.id }}
        </button>
      </div>
    </WorkspaceDialog>
    <WorkspaceDialog :open="batch.confirm" title="检测模型能力" width="32rem" :modal="false" data-testid="batch-probe-dialog" @close="batch.confirm = false">
      <p class="text-sm font-semibold">{{ firstText(selectedAiModel?.name, selectedAiModel?.id, '未命名模型') }}</p>
      <p class="mt-2 text-sm">{{ batchLabels }}</p>
      <p class="muted mt-3">检测将实际调用模型，可能产生费用。通过的能力将自动勾选并保存当前模型。已手动关闭的能力保持关闭，影响现有绑定的变更需核对后保存。</p>
      <p v-if="batch.keys.some(key => imageCapabilityValues.has(key))" class="mt-2 text-sm text-amber-700 dark:text-amber-300">包含图片调用，可能按张计费。</p>
      <template #footer>
        <div class="flex justify-end gap-2">
          <button type="button" class="btn btn-outline" @click="batch.confirm = false">取消</button>
          <button type="button" class="btn btn-primary" :disabled="aiControlsLocked" @click="startBatch">开始检测（{{ batch.keys.length }} 项）</button>
        </div>
      </template>
    </WorkspaceDialog>
    <WorkspaceDialog
      :open="capabilityProbeDialog.open"
      :title="`测试 ${capabilityProbeLabel}`"
      width="42rem"
      :modal="false"
      :close-disabled="capabilityProbeDialog.pending"
      data-testid="capability-probe-dialog"
      @close="closeCapabilityProbe()"
    >
      <template #header="{ titleId }">
        <div>
          <h3 :id="titleId" class="font-semibold text-accent-950 dark:text-white">测试 {{ capabilityProbeLabel }}</h3>
          <p class="mt-1 text-sm text-accent-500 dark:text-accent-400">确认成功后会启用该能力。</p>
        </div>
      </template>
      <p class="text-sm" data-testid="capability-probe-description">{{ CAPABILITY_PROBE_DESCRIPTIONS[capabilityProbeDialog.capability] }}</p>
      <div v-if="capabilityProbeDialog.error" class="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-100">
        {{ capabilityProbeDialog.error }}
      </div>
      <template #footer>
        <div class="flex flex-wrap items-center justify-end gap-2">
          <p v-if="localModelBlocked" role="status" class="muted mr-auto">{{ desktopReason }}</p>
          <button class="btn btn-outline py-1.5 text-sm" type="button" :disabled="capabilityProbeDialog.pending" @click="closeCapabilityProbe()">取消</button>
          <button v-desktop="!selectedAiModelIsApi" class="btn btn-primary py-1.5 text-sm" type="button" :disabled="capabilityProbeDialog.pending || localModelBlocked" @click="confirmCapabilityProbe">
            {{ capabilityProbeDialog.pending ? '测试中' : '确定测试' }}
          </button>
        </div>
      </template>
    </WorkspaceDialog>

    <section class="min-w-0">
      <nav class="list-tabs !mb-0 border-b border-accent-200 dark:border-dark-700" role="tablist" aria-label="授权配置分类" @keydown="focusTab">
        <button
          v-for="tab in authSettingsTabs"
          :key="tab.key"
          type="button"
          :title="tab.summary"
          role="tab"
          v-bind="tabState(activeAuthSettingsTab === tab.key)"
          :data-testid="`auth-settings-tab-${tab.key}`"
          @click="switchSection(tab.key)"
        >
          <span class="font-semibold">{{ tab.label }}</span>
          <span
            v-if="tab.key === 'ai_models' && expiredCanvasAccounts.length"
            data-testid="auth-tab-canvas-expired-badge"
            class="ml-1.5 inline-flex items-center rounded-full bg-amber-100 px-1.5 py-0.5 text-caption font-semibold text-amber-900 dark:bg-amber-500/20 dark:text-amber-200"
          >
            {{ expiredCanvasAccounts.length }} 个待验证
          </span>
        </button>
      </nav>

      <div
        v-if="expiredCanvasAccounts.length && !(activeAuthSettingsTab === 'ai_models' && selectedFixedCanvas)"
        role="alert"
        data-testid="auth-canvas-expired-banner"
        class="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-300 bg-amber-50 px-3.5 py-2.5 text-sm text-amber-950 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-100"
      >
        <p class="min-w-0 flex-1">
          <span class="font-semibold">Gemini Canvas 有 {{ expiredCanvasAccounts.length }} 个 Google 账号需登录或验证：</span>
          <span>{{ expiredCanvasAccountLabels }}。修图时会优先使用可用账号。</span>
        </p>
        <button
          type="button"
          data-testid="auth-canvas-expired-goto"
          class="btn btn-primary shrink-0 py-1 text-xs"
          @click="focusGeminiCanvasSettings"
        >
          前往重新登录
        </button>
      </div>

      <div class="mt-3">
        <section v-show="activeAuthSettingsTab === 'ai_models'" class="relative rounded-lg border border-accent-200 bg-accent-50 p-4 dark:border-dark-700 dark:bg-dark-950/70">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h3 class="font-semibold text-accent-950 dark:text-white">AI Provider / 模型</h3>
              <p class="mt-1 text-sm text-accent-500 dark:text-accent-400" role="status">{{ modelStatus || `${aiModels.length} 个模型，维护连接、模型名和能力。` }}</p>
            </div>
            <div class="flex flex-wrap gap-2">
              <button v-if="catalogSource" class="btn btn-primary py-1.5 text-sm" type="button" :disabled="aiControlsLocked" @click="openSystemCatalog">添加系统模型</button>
              <button class="btn btn-outline py-1.5 text-sm" type="button" :disabled="aiControlsLocked" @click="addAiModel">添加模型</button>
              <button v-desktop="!selectedAiModelIsApi" class="btn btn-outline py-1.5 text-sm" type="button" :disabled="aiControlsLocked || !selectedAiModel || selectedFixedCanvas || localModelBlocked" @click="duplicateSelectedAiModel">复制当前模型</button>
              <button v-desktop="!selectedAiModelIsApi" class="btn btn-outline py-1.5 text-sm text-rose-700" type="button" :disabled="aiControlsLocked || !selectedAiModel || isPinnedAiModel(selectedAiModel) || localModelBlocked || aiModels.length <= 1" @click="removeSelectedAiModel">删除当前模型</button>
            </div>
          </div>

          <div class="mt-4 grid gap-4 lg:grid-cols-[220px_minmax(0,1fr)]">
            <div class="space-y-2">
              <button
                v-for="entry in orderedAiModelEntries"
                :key="String(entry.model.id || entry.index)"
                type="button"
                class="w-full rounded-lg border px-3 py-2 text-left text-sm transition"
                :class="aiModelTabClass(entry)"
                :disabled="aiControlsLocked"
                :data-pinned="isPinnedAiModel(entry.model) ? 'true' : undefined"
                :data-testid="entry.model.canvas_managed === true ? 'model-tab-gemini-canvas' : undefined"
                @click="selectedAiModelIndex = entry.index"
              >
                <span class="block break-all font-semibold" :title="firstText(entry.model.name, entry.model.id, '未命名模型')">{{ firstText(entry.model.name, entry.model.id, '未命名模型') }}</span>
                <span
                  class="mt-1 block truncate text-xs"
                  :class="entry.model.canvas_managed === true && expiredCanvasAccounts.length
                    ? 'font-medium text-amber-700 dark:text-amber-300'
                    : 'text-accent-500 dark:text-accent-400'"
                >
                  {{ entry.model.canvas_managed === true ? canvasSidebarSummary() : `${entry.model.system_managed ? '系统 · New API' : aiModelProviderLabel(entry.model)} · ${entry.model.model || '未选模型'}` }}
                </span>
              </button>
            </div>

            <div v-if="selectedAiModel && selectedFixedCanvas" class="min-w-0 space-y-3">
              <div class="flex flex-wrap items-center gap-2">
                <button v-if="!batch.pending" v-desktop="true" class="btn btn-outline text-sm" type="button" :disabled="aiControlsLocked || localModelBlocked" @click="openBatch('full')">检测图像编辑能力</button>
                <button v-else class="btn btn-outline text-sm" type="button" :disabled="!batch.conversation || batch.stopping" @click="stopBatch">停止检测</button>
                <span role="status" class="muted">{{ batch.pending ? '正在检测图像编辑…' : batch.error || asRecord(batch.results.image_edit).error || batch.summary || capabilityStatus('image_edit') }}</span>
              </div>
              <GeminiCanvasSettingsCard
                :active="activeAuthSettingsTab === 'ai_models'"
                :model="selectedAiModel"
                :canvas-status="canvasStatus"
                :canvas-image-models="canvasImageModels"
                :canvas-thinking-levels="canvasThinkingLevels"
                :is-bound-to-image-translate="isCanvasBoundToImageTranslate"
                :desktop-shell="desktopShell"
                :local-operations="localOperations"
                :desktop-reason="desktopReason"
                :locked="aiControlsLocked"
                :is-admin="Boolean(accountStore?.isAdmin)"
                @update-field="handleCanvasFieldUpdate"
                @accounts-updated="handleCanvasAccountsUpdated"
                @bind-image-translate="handleCanvasBindImageTranslate"
                @handoff-desktop="handleCanvasHandoffDesktop"
              />
            </div>

            <fieldset v-else-if="selectedAiModel" v-desktop="!selectedAiModelIsApi" class="ai-model-form min-w-0 space-y-3" :disabled="localModelBlocked">
              <p v-if="desktopShell && !localOperations && !selectedAiModelIsApi" role="status" class="text-sm text-amber-700 dark:text-amber-300">{{ desktopReason }}</p>
              <p v-if="aiSettingsError || (activeAuthSettingsTab === 'ai_models' && props.error)" role="alert" class="text-sm text-rose-700 dark:text-rose-300">{{ aiSettingsError || props.error }}</p>
              <div class="grid gap-3 md:grid-cols-2">
                <label class="block">
                  <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">模型 ID</span>
                  <input class="input" :value="modelField('id')" :disabled="selectedSystemModel || aiControlsLocked" placeholder="例如 deepseek_text" @input="setSelectedModelField('id', eventText($event))" />
                </label>
                <label class="block">
                  <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">显示名称</span>
                  <input class="input" :value="modelField('name')" :disabled="aiControlsLocked" placeholder="例如 DeepSeek 文本模型" @input="setSelectedModelField('name', eventText($event))" />
                </label>
                <label class="block">
                  <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">接入方式</span>
                  <select data-testid="ai-connection-type" class="input" :value="modelField('connection_type', 'api')" :disabled="selectedSystemModel || aiControlsLocked" @change="setSelectedModelField('connection_type', eventText($event))">
                    <option v-for="option in connectionTypeOptions" :key="option.value" :value="option.value" :disabled="desktopShell && !localOperations && option.value !== API_CONNECTION_TYPE">{{ option.label }}</option>
                  </select>
                </label>
                <label v-if="selectedAiModelIsApi" class="block">
                  <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">服务商</span>
                  <select data-testid="ai-provider-id" class="input" :value="modelField('provider_id')" :disabled="selectedSystemModel || aiControlsLocked || apiAddressLocked" @change="setSelectedModelField('provider_id', eventText($event))">
                    <option value="" disabled>请选择服务商</option>
                    <option v-if="modelField('provider_id') && !selectedProviderIsListed" :value="modelField('provider_id')" disabled>{{ providerLabel(modelField('provider_id')) }}（已保存配置）</option>
                    <option v-for="option in providerOptions" :key="option.id" :value="option.id">{{ option.label }}</option>
                  </select>
                </label>
                <label v-else-if="selectedAiModelIsCli" class="block">
                  <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">CLI 工具</span>
                  <select class="input" :value="modelField('cli_tool', 'codex')" :disabled="aiControlsLocked || (desktopShell && !localOperations)" @change="setSelectedModelField('cli_tool', eventText($event))">
                    <option v-for="tool in cliToolOptions" :key="tool.value" :value="tool.value">{{ tool.label }}{{ tool.installed ? '（已安装）' : '' }}</option>
                  </select>
                </label>
                <label v-else class="block">
                  <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">网页服务商</span>
                  <select data-testid="web-provider-id" class="input" :value="modelField('browser_provider')" :disabled="aiControlsLocked || (desktopShell && !localOperations)" @change="setSelectedModelField('browser_provider', eventText($event))">
                    <option value="" disabled>请选择网页服务商</option>
                    <option v-if="modelField('browser_provider') && !browserProviderIsListed" :value="modelField('browser_provider')" disabled>{{ modelField('browser_provider') }}（已保存配置）</option>
                    <option v-for="option in browserProviderOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
                  </select>
                </label>
                <template v-if="selectedAiModelIsApi">
                  <label class="block">
                    <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">连接位置</span>
                    <select data-testid="ai-api-location" class="input" :value="modelField('api_location', 'server')" :disabled="selectedSystemModel || aiControlsLocked" @change="setSelectedModelField('api_location', eventText($event))">
                      <option value="server">ERP 服务器</option>
                      <option v-if="!selectedSystemModel" value="desktop">我的电脑</option>
                    </select>
                  </label>
                  <div class="self-end text-xs leading-relaxed text-accent-500 dark:text-accent-400">
                    <template v-if="desktopApi">
                      <p v-if="!desktopShell && !modelField('api_connection_id')">请在要使用的电脑上配置地址和密钥。</p>
                      <p v-else>{{ apiOnOtherDevice ? '由保存此连接的电脑发送请求。' : '由这台电脑发送请求，密钥仅在本机保存。' }}使用时请保持桌面端在线。</p>
                      <p v-if="desktopShell && !modelField('api_connection_id')">如需密钥，请在这台电脑上填写。</p>
                      <button v-if="!desktopShell" class="btn btn-outline mt-1 text-xs" type="button" @click="launchDesktop()">在桌面端配置</button>
                      <button v-else-if="apiOnOtherDevice" class="btn btn-outline mt-1 text-xs" type="button" :disabled="aiControlsLocked" @click="useCurrentComputer">改用这台电脑</button>
                    </template>
                    <p v-else-if="selectedSystemModel">系统模型由 ERP 服务器连接。</p>
                    <p v-else>由服务器发送请求，关闭桌面端后仍可使用。127.0.0.1 指向服务器自身。</p>
                  </div>
                  <label class="block md:col-span-2">
                    <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">Base URL</span>
                    <input class="input" :value="modelField('base_url')" :disabled="selectedSystemModel || aiControlsLocked || !selectedProviderBaseUrlEditable || apiAddressLocked" :placeholder="selectedSystemModel ? '由 New API 管理' : 'https://api.example.com/v1'" @input="setSelectedModelField('base_url', eventText($event))" />
                    <span v-if="!selectedProviderBaseUrlEditable" class="mt-1 block text-xs text-accent-500 dark:text-accent-400">该服务商使用固定官方地址。</span>
                  </label>
                  <label class="block md:col-span-2">
                    <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">API Key</span>
                    <input type="password" class="input" :value="modelField('api_key')" :disabled="selectedSystemModel || aiControlsLocked || apiAddressLocked" :placeholder="selectedSystemModel ? '当前账号托管密钥' : apiKeyPlaceholder()" autocomplete="off" spellcheck="false" @input="setSelectedModelField('api_key', eventText($event))" />
                  </label>
                  <ApiModelPicker
                    :key="modelField('id') + ':' + modelField('api_location')" class="md:col-span-2" :value="modelField('model')"
                    :disabled="aiControlsLocked" :can-load="selectedModelListReady"
                    :load-options="loadSelectedModelOptions" @change="setSelectedModelField('model', $event)"
                  />
                </template>
                <template v-else-if="selectedAiModelIsCli">
                  <label class="block">
                    <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">CLI 命令</span>
                    <input class="input" :value="modelField('command')" :disabled="aiControlsLocked || (desktopShell && !localOperations)" placeholder="例如 codex" @input="setSelectedModelField('command', eventText($event))" />
                  </label>
                  <label class="block">
                    <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">模型</span>
                    <input class="input" :value="modelField('model')" :disabled="selectedSystemModel || aiControlsLocked" placeholder="可留空使用 CLI 默认" @input="setSelectedModelField('model', eventText($event))" />
                  </label>
                  <div class="md:col-span-2 rounded-lg border border-accent-200 bg-white px-3 py-2 text-sm text-accent-600 dark:border-dark-700 dark:bg-dark-900 dark:text-accent-300">
                    {{ selectedCliStatusText }}
                  </div>
                </template>
                <template v-else>
                  <label class="block">
                    <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">网页模型</span>
                    <input class="input" :value="modelField('model')" :disabled="selectedSystemModel || aiControlsLocked" placeholder="可选" @input="setSelectedModelField('model', eventText($event))" />
                  </label>
                </template>
                <label v-if="selectedAiModelImageCapable" class="block">
                  <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">图片质量</span>
                  <select
                    class="input"
                    :value="modelField('quality', 'auto')"
                    :disabled="aiControlsLocked"
                    title="选择生成图片的质量"
                    @change="setSelectedModelField('quality', eventText($event))"
                  >
                    <option v-for="option in imageQualityOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
                  </select>
                </label>
                <label class="block">
                  <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">超时秒数</span>
                  <input class="input" :value="modelField('timeout_seconds')" :disabled="aiControlsLocked" placeholder="可选" @input="setSelectedModelField('timeout_seconds', eventText($event))" />
                </label>
                <div v-if="selectedAiModelIsApi" class="md:col-span-2 rounded-lg border border-accent-200 bg-white px-3 py-2 dark:border-dark-700 dark:bg-dark-900">
                  <div class="flex items-center justify-between gap-3">
                    <label class="flex items-center gap-2 text-sm text-accent-900 dark:text-accent-100">
                      <input
                        data-testid="ai-model-thinking"
                        type="checkbox"
                        :checked="selectedAiModel.thinking_enabled === true"
                        :indeterminate="selectedModelThinkingSupported && !selectedModelThinkingExplicit"
                        :disabled="aiControlsLocked || !selectedModelThinkingSupported"
                        @change="setModelThinking(eventChecked($event))"
                      />
                      <span>启用 Thinking（深度思考）</span>
                    </label>
                    <button v-if="selectedModelThinkingSupported && selectedModelThinkingExplicit" type="button" data-testid="reset-ai-model-thinking" class="text-xs text-accent-500 hover:text-accent-700 dark:text-accent-400" :disabled="aiControlsLocked" @click="setModelThinking(null)">恢复默认</button>
                  </div>
                  <p class="mt-1 text-xs text-accent-500 dark:text-accent-400">
                    <template v-if="!selectedModelThinkingSupported">当前服务商尚未接入 Thinking 控制，不发送开关参数；是否思考由服务商决定。</template>
                    <template v-else>
                      {{ !selectedModelThinkingExplicit ? '未设置：沿用高级配置或服务商默认。' : selectedAiModel.thinking_enabled ? '已勾选：请求开启思考。' : '未勾选：请求关闭思考。' }}
                      能力探测直接使用此设置；正式请求可由功能绑定覆盖。更改后请重新探测能力。
                    </template>
                  </p>
                  <p v-if="modelField('provider_id') === PROVIDER_ID_OPENAI" class="mt-1 text-xs text-accent-500 dark:text-accent-400">OpenAI / 兼容协议的推理参数取决于模型支持情况；连接阿里云百炼或 oMLX 时请选择对应服务商。</p>
                  <p v-if="modelField('provider_id') === PROVIDER_ID_OMLX && modelField('api_style') === 'openai_responses'" class="mt-1 text-xs text-amber-700 dark:text-amber-300">部分 oMLX 版本的 Responses 流会在关闭思考后仍把正文标为思考；建议使用 Chat Completions。</p>
                </div>
                <details data-testid="ai-model-advanced" class="md:col-span-2 rounded-lg border border-dashed border-accent-200 bg-white px-3 py-2 text-sm dark:border-dark-700 dark:bg-dark-900">
                  <summary class="cursor-pointer font-semibold text-accent-700 dark:text-accent-200">高级配置</summary>
                  <div v-if="selectedAiModelIsApi" class="mt-3 grid gap-3 md:grid-cols-2">
                    <label class="block md:col-span-2">
                      <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">API 协议（自动匹配，一般无需修改）</span>
                      <select data-testid="ai-api-style" class="input" :value="modelField('api_style', providerDefaultApiStyle(modelField('provider_id')))" :disabled="selectedSystemModel || aiControlsLocked" @change="setSelectedModelField('api_style', eventText($event))">
                        <option v-for="apiStyle in selectedProviderApiStyleOptions" :key="apiStyle" :value="apiStyle">{{ apiStyleLabel(apiStyle) }}</option>
                      </select>
                      <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">默认自动匹配：DeepSeek、Qwen 等第三方模型与中转站走 Chat Completions；OpenAI 官方 GPT-5 / o3 / Codex 走 Responses。</span>
                    </label>
                    <label class="block md:col-span-2">
                      <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">自定义请求 JSON</span>
                      <textarea
                        v-model="customRequestBodyEditor.text"
                        class="input min-h-28 resize-y font-mono text-xs leading-5"
                        :disabled="aiControlsLocked"
                        placeholder="例如 {&quot;top_p&quot;: 0.8, &quot;enable_thinking&quot;: true}"
                        spellcheck="false"
                        @input="updateCustomRequestBodyText(eventText($event))"
                        @blur="commitCustomRequestBody"
                      ></textarea>
                      <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">填写服务商支持的额外参数，格式为 JSON 对象。messages、model、tools、stream 等字段由系统管理，不能在这里修改。各功能单独设置的参数优先。</span>
                      <span v-if="customRequestBodyEditor.error" class="mt-1 block text-xs text-rose-600 dark:text-rose-300">{{ customRequestBodyEditor.error }}</span>
                    </label>
                    <label v-if="modelField('api_style', 'openai_compatible') === 'openai_compatible'" class="block md:col-span-2">
                      <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">联网搜索请求格式</span>
                      <select class="input" :value="webSearchRequestMode()" :disabled="aiControlsLocked" @change="setWebSearchRequestMode(eventText($event))">
                        <option value="enable_search">enable_search + 强制搜索（通义或兼容网关）</option>
                        <option value="web_search_options">web_search_options（兼容网关）</option>
                      </select>
                      <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">仅在使用联网搜索时生效，请按服务商要求选择请求格式。</span>
                    </label>
                    <span v-else class="block md:col-span-2 text-xs text-accent-500 dark:text-accent-400">联网搜索是否可用，取决于所选模型和服务商。</span>
                  </div>
                  <div v-else-if="selectedAiModelIsCli" class="mt-3 grid gap-3 md:grid-cols-2">
                    <label class="block">
                      <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">CLI Profile</span>
                      <input class="input" :value="modelField('profile')" :disabled="aiControlsLocked || (desktopShell && !localOperations)" placeholder="可选" @input="setSelectedModelField('profile', eventText($event))" />
                    </label>
                    <label class="block">
                      <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">Sandbox</span>
                      <select class="input" :value="modelField('sandbox', 'read-only')" :disabled="aiControlsLocked || (desktopShell && !localOperations)" @change="setSelectedModelField('sandbox', eventText($event))">
                        <option v-for="option in cliSandboxOptions" :key="option" :value="option">{{ option }}</option>
                      </select>
                    </label>
                  </div>
                  <div v-else class="mt-3 grid gap-3 md:grid-cols-2">
                    <label v-if="!selectedCanvas" class="block">
                      <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">浏览器模式</span>
                      <select class="input" :value="modelField('browser_mode', BROWSER_MODE_MANAGED_PROFILE)" :disabled="aiControlsLocked || (desktopShell && !localOperations)" @change="setSelectedModelField('browser_mode', eventText($event))">
                        <option v-for="option in browserModeOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
                      </select>
                    </label>
                    <label class="block">
                      <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">{{ selectedCanvas ? '登录会话名称' : '浏览器 Profile' }}</span>
                      <input class="input" :value="modelField('browser_profile')" :disabled="aiControlsLocked || (desktopShell && !localOperations)" placeholder="留空使用 default" @input="setSelectedModelField('browser_profile', eventText($event))" />
                    </label>
                    <label v-if="!selectedCanvas" class="block">
                      <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">远程调试端口</span>
                      <input class="input" :value="modelField('browser_port')" :disabled="aiControlsLocked || (desktopShell && !localOperations)" placeholder="可选" @input="setSelectedModelField('browser_port', eventText($event))" />
                    </label>
                    <label v-if="selectedCanvas || modelField('browser_mode', BROWSER_MODE_MANAGED_PROFILE) === BROWSER_MODE_MANAGED_PROFILE" class="block md:col-span-2">
                      <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">浏览器代理</span>
                      <input class="input" :value="modelField('browser_proxy')" :disabled="aiControlsLocked || (desktopShell && !localOperations)" placeholder="可选，例如 http://127.0.0.1:7890" @input="setSelectedModelField('browser_proxy', eventText($event))" />
                      <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">支持 HTTP、HTTPS 和 SOCKS5，地址中不填写账号密码。修改后请重新测试连接。</span>
                    </label>
                    <label class="block">
                      <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">网页 URL</span>
                      <input class="input" :value="modelField('browser_url')" :disabled="aiControlsLocked || (desktopShell && !localOperations)" placeholder="可选" @input="setSelectedModelField('browser_url', eventText($event))" />
                    </label>
                  </div>
                </details>
              </div>

              <div class="flex flex-wrap items-center gap-2 border-t border-accent-200 pt-3 dark:border-dark-700">
                <strong class="mr-auto text-sm">模型能力</strong>
                <span v-if="!batch.pending && lastVerifiedAt" class="muted text-xs">最近通过 {{ formatDateTime(lastVerifiedAt) }}</span>
                <template v-if="!batch.pending">
                  <button type="button" class="btn btn-primary text-sm" :disabled="aiControlsLocked" @click="openBatch('full')">一键检测全部能力</button>
                  <button v-if="batchRetry.length" type="button" class="btn btn-outline text-sm" :disabled="aiControlsLocked" @click="openBatch('retry')">重试未通过项</button>
                </template>
                <template v-else>
                  <span role="status" class="muted">{{ batch.stopping ? '正在停止后续检测…' : batchProgress.message || '正在检测模型能力…' }}</span>
                  <button class="btn btn-outline text-sm" type="button" :disabled="!batch.conversation || batch.stopping" @click="stopBatch">停止检测</button>
                </template>
              </div>
              <p v-if="batch.summary" role="status" class="text-sm">{{ batch.summary }}</p>
              <p v-if="batch.error" role="alert" class="text-sm text-rose-700 dark:text-rose-300">{{ batch.error }}</p>
              <div class="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
                <div v-for="capability in visibleCapabilityOptions" :key="capability.value" class="min-w-0 rounded-lg border px-3 py-2 text-sm" :class="capabilityStateClass(capability.value)">
                  <div class="flex flex-wrap items-center justify-between gap-1">
                    <label class="flex cursor-pointer items-center gap-2">
                      <input type="checkbox" :checked="hasCapability(capability.value)" :disabled="aiControlsLocked" @change="setCapability(capability.value, eventChecked($event), $event)" />
                      <span>{{ capability.label }}</span>
                    </label>
                    <span class="text-xs">{{ capabilityStatus(capability.value) }}</span>
                  </div>
                  <p v-if="asRecord(batch.results[capability.value]).error" class="mt-1 break-words text-xs text-amber-700 dark:text-amber-300">{{ asRecord(batch.results[capability.value]).error }}</p>
                </div>
                <label class="flex items-center gap-2 rounded-lg border border-accent-200 bg-white px-3 py-2 text-sm dark:border-dark-700 dark:bg-dark-900">
                  <input type="checkbox" :checked="selectedAiModel.enabled !== false" :disabled="aiControlsLocked" @change="setSelectedModelField('enabled', eventChecked($event))" />
                  <span>启用</span>
                </label>
              </div>
              <div v-if="!batch.pending && recommendations.length && (batch.summary || hasVerifiedCapabilities)" class="space-y-2 border-t border-accent-200 pt-3 dark:border-dark-700" data-testid="ai-recommendations">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <strong class="text-sm">推荐功能</strong>
                  <button class="btn btn-outline text-sm" type="button" :disabled="aiControlsLocked || !recommendations.some(row => !row.note && selectedRecommendations.includes(row.id))" @click="useRecommendations">绑定所选功能并保存</button>
                </div>
                <p v-if="selectedRecommendations.includes(DEFAULT_GENERAL_USE_CASE_ID)" class="muted">选择全局 AI 后，未单独绑定的文案、翻译和类目匹配会跟随它。缺少 JSON 模式时，请为这些功能单独指定模型。</p>
                <div class="flex flex-wrap gap-x-4 gap-y-2">
                  <label v-for="item in recommendations" :key="item.id" class="flex items-center gap-1 text-sm">
                    <input v-model="selectedRecommendations" type="checkbox" :disabled="aiControlsLocked || !!item.note" :value="item.id" />
                    {{ item.label }}<span v-if="item.note" class="muted">（{{ item.note }}）</span>
                  </label>
                </div>
              </div>
            </fieldset>
          </div>
        </section>

        <section v-show="activeAuthSettingsTab === 'ai_bindings'" data-testid="ai-bindings-section" class="rounded-lg border border-accent-200 bg-accent-50 p-4 dark:border-dark-700 dark:bg-dark-950/70">
          <div>
            <h3 class="font-semibold text-accent-950 dark:text-white">功能绑定</h3>
            <p class="mt-1 text-sm text-accent-500 dark:text-accent-400">只需配置默认通用模型与图片翻译/重绘模型；文本与类目等子功能默认继承通用模型，按需在下方高级区单独覆盖。</p>
          </div>
          <p v-if="activeAiBindingsError" role="alert" class="mt-3 text-sm text-rose-700 dark:text-rose-300">{{ activeAiBindingsError }}</p>
          <template v-if="bindableUseCases.length">
            <!-- 主视图：仅突出 2 个核心槽位 -->
            <div v-if="primaryBindableUseCases.length" class="mt-4 grid gap-3 xl:grid-cols-2" data-testid="ai-bindings-primary">
              <div
                v-for="useCase in primaryBindableUseCases"
                :key="String(useCase.id)"
                :data-testid="`primary-binding-card-${String(useCase.id)}`"
                class="rounded-lg border border-accent-200 bg-white p-4 dark:border-dark-700 dark:bg-dark-900"
              >
                <div class="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <span class="block text-sm font-semibold text-accent-950 dark:text-white">{{ primaryUseCaseTitle(useCase) }}</span>
                    <span v-if="primaryUseCaseDescription(useCase)" class="mt-1 block text-xs text-accent-500 dark:text-accent-400">{{ primaryUseCaseDescription(useCase) }}</span>
                    <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">需要：{{ useCaseCapabilityText(useCase) }}</span>
                  </div>
                  <span class="badge-muted">{{ useCase.id }}</span>
                </div>
                <label class="mt-3 block">
                  <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">模型</span>
                  <select
                    class="input"
                    :data-testid="`binding-model-${String(useCase.id || '')}`"
                    :value="useCaseBindingField(String(useCase.id || ''), 'model_id')"
                    @change="setUseCaseBinding(String(useCase.id || ''), eventText($event))"
                  >
                    <option value="">{{ useCaseDefaultOptionLabel(useCase) }}</option>
                    <option v-for="model in compatibleModelsForUseCase(useCase)" :key="String(model.id)" :disabled="model.connection_type !== API_CONNECTION_TYPE && ((desktopShell && !localOperations) || !useCase.desktop_capability)" :value="String(model.id)">{{ firstText(model.name, model.id) }} · {{ model.system_managed ? 'New API' : model.provider }}</option>
                  </select>
                </label>
                <p v-if="modelOperationReason(String(useCase.id))" role="status" class="muted mt-2">{{ modelOperationReason(String(useCase.id)) }}</p>
                <div
                  v-if="String(useCase.id) === DEFAULT_GENERAL_USE_CASE_ID && defaultGeneralCapabilityGaps.length"
                  class="mt-3 rounded-md border border-amber-200 bg-amber-50/80 px-3 py-2 text-xs text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
                  data-testid="default-model-capability-gaps"
                >
                  <p v-for="gap in defaultGeneralCapabilityGaps" :key="gap.id">
                    「{{ gap.label }}」需 {{ gap.missing.join('、') }}，当前默认模型未启用，请在下方「高级：按功能单独覆盖」中单独指定。
                  </p>
                </div>
              </div>
            </div>

            <!-- 折叠区：按功能单独覆盖模型与超时/生成参数 -->
            <details
              data-testid="ai-bindings-advanced"
              class="mt-4 rounded-lg border border-dashed border-accent-300 bg-white/80 p-4 dark:border-dark-600 dark:bg-dark-900/70"
            >
              <summary class="flex cursor-pointer flex-wrap items-center justify-between gap-2 text-sm font-semibold text-accent-800 dark:text-accent-100">
                <span class="flex flex-wrap items-center gap-2">
                  <span>高级：按功能单独覆盖</span>
                  <span
                    class="rounded px-2 py-0.5 text-xs font-normal"
                    :class="activeModelOverrideCount > 0 ? 'bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200' : 'bg-accent-100 text-accent-600 dark:bg-dark-800 dark:text-accent-300'"
                    data-testid="ai-bindings-advanced-summary"
                  >
                    {{ advancedOverrideSummary }}
                  </span>
                </span>
                <button
                  v-if="activeModelOverrideCount > 0"
                  type="button"
                  class="btn btn-outline py-1 text-xs font-normal"
                  data-testid="reset-all-model-overrides"
                  :disabled="aiControlsLocked"
                  @click.stop.prevent="resetAllModelOverrides"
                >
                  全部恢复跟随默认
                </button>
              </summary>

              <div v-if="overrideBindableUseCases.length" class="mt-4 grid gap-3 xl:grid-cols-2" data-testid="ai-bindings-overrides">
                <div v-for="useCase in overrideBindableUseCases" :key="String(useCase.id)" class="rounded-lg border border-accent-200 bg-white p-3 dark:border-dark-700 dark:bg-dark-900">
                  <div class="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <span class="block text-sm font-semibold text-accent-950 dark:text-white">{{ useCase.label || useCase.id }}</span>
                      <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">需要：{{ useCaseCapabilityText(useCase) }}</span>
                    </div>
                    <span class="badge-muted">{{ useCase.id }}</span>
                  </div>
                  <label class="mt-3 block">
                    <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">模型</span>
                    <select
                      class="input"
                      :data-testid="`binding-model-${String(useCase.id || '')}`"
                      :value="useCaseBindingField(String(useCase.id || ''), 'model_id')"
                      @change="setUseCaseBinding(String(useCase.id || ''), eventText($event))"
                    >
                      <option value="">{{ useCaseDefaultOptionLabel(useCase) }}</option>
                      <option v-for="model in compatibleModelsForUseCase(useCase)" :key="String(model.id)" :disabled="model.connection_type !== API_CONNECTION_TYPE && ((desktopShell && !localOperations) || !useCase.desktop_capability)" :value="String(model.id)">{{ firstText(model.name, model.id) }} · {{ model.system_managed ? 'New API' : model.provider }}</option>
                    </select>
                  </label>
                  <p v-if="inheritedCapabilityGapText(useCase)" role="status" class="mt-2 text-xs text-amber-700 dark:text-amber-300">{{ inheritedCapabilityGapText(useCase) }}</p>
                  <p v-if="modelOperationReason(String(useCase.id))" role="status" class="muted mt-2">{{ modelOperationReason(String(useCase.id)) }}</p>
                  <label class="mt-3 block">
                    <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">超时覆盖（秒）</span>
                    <input
                      class="input"
                      type="number"
                      min="1"
                      step="1"
                      placeholder="留空继承模型设置"
                      :value="useCaseBindingField(String(useCase.id || ''), 'timeout_override_seconds')"
                      @input="setUseCaseBindingField(String(useCase.id || ''), 'timeout_override_seconds', eventText($event))"
                    />
                  </label>
                  <details v-if="useCaseSupportsTextGeneration(useCase)" :data-testid="`generation-settings-${String(useCase.id || '')}`" class="mt-3 rounded-lg border border-dashed border-accent-200 bg-accent-50/60 px-3 py-2 text-sm dark:border-dark-700 dark:bg-dark-950/50">
                    <summary class="cursor-pointer font-semibold text-accent-700 dark:text-accent-200">高级生成设置</summary>
                    <div class="mt-2 text-xs text-accent-500 dark:text-accent-400">当前：{{ useCaseGenerationModelText(useCase) }}。留空表示继承业务默认值。</div>
                    <div class="mt-3 grid gap-3 sm:grid-cols-2">
                      <label class="block">
                        <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">Temperature</span>
                        <input
                          class="input"
                          type="number"
                          min="0"
                          max="2"
                          step="0.1"
                          placeholder="继承"
                          :data-testid="`generation-temperature-${String(useCase.id || '')}`"
                          :disabled="aiControlsLocked || !useCaseGenerationFieldSupported(useCase, 'temperature')"
                          :value="useCaseGenerationField(String(useCase.id || ''), 'temperature')"
                          @input="setUseCaseGenerationField(String(useCase.id || ''), 'temperature', eventText($event))"
                        />
                      </label>
                      <label class="block">
                        <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">最大输出 Token</span>
                        <input
                          class="input"
                          type="number"
                          min="1"
                          step="1"
                          placeholder="继承"
                          :data-testid="`generation-max-output-${String(useCase.id || '')}`"
                          :disabled="aiControlsLocked || !useCaseGenerationFieldSupported(useCase, 'max_output_tokens')"
                          :value="useCaseGenerationField(String(useCase.id || ''), 'max_output_tokens')"
                          @input="setUseCaseGenerationField(String(useCase.id || ''), 'max_output_tokens', eventText($event))"
                        />
                      </label>
                      <label class="block">
                        <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">推理开关</span>
                        <select
                          class="input"
                          :data-testid="`generation-reasoning-mode-${String(useCase.id || '')}`"
                          :disabled="aiControlsLocked || !useCaseReasoningSupported(useCase)"
                          :value="useCaseGenerationField(String(useCase.id || ''), 'mode', true)"
                          @change="setUseCaseGenerationField(String(useCase.id || ''), 'mode', eventText($event), true)"
                        >
                          <option value="">继承模型默认</option>
                          <option value="disabled">关闭</option>
                          <option value="enabled">开启</option>
                        </select>
                      </label>
                      <label v-if="useCaseReasoningEfforts(useCase).length" class="block">
                        <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">推理强度</span>
                        <select
                          class="input"
                          :data-testid="`generation-reasoning-effort-${String(useCase.id || '')}`"
                          :disabled="aiControlsLocked || useCaseGenerationField(String(useCase.id || ''), 'mode', true) === 'disabled'"
                          :value="useCaseGenerationField(String(useCase.id || ''), 'effort', true)"
                          @change="setUseCaseGenerationField(String(useCase.id || ''), 'effort', eventText($event), true)"
                        >
                          <option value="">厂商默认（转换为 medium）</option>
                          <option v-for="effort in useCaseReasoningEfforts(useCase)" :key="effort" :value="effort">{{ reasoningEffortLabel(effort) }}</option>
                        </select>
                      </label>
                      <label v-if="useCaseReasoningBudgetSupported(useCase)" class="block">
                        <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">推理预算 Token</span>
                        <input
                          class="input"
                          type="number"
                          min="1"
                          step="1"
                          placeholder="厂商默认"
                          :disabled="aiControlsLocked || useCaseGenerationField(String(useCase.id || ''), 'mode', true) === 'disabled'"
                          :value="useCaseGenerationField(String(useCase.id || ''), 'budget_tokens', true)"
                          @input="setUseCaseGenerationField(String(useCase.id || ''), 'budget_tokens', eventText($event), true)"
                        />
                      </label>
                    </div>
                    <p class="mt-3 text-xs text-accent-500 dark:text-accent-400">{{ useCaseReasoningCapabilities(useCase).note || '当前模型未声明推理参数映射。' }}</p>
                    <p class="mt-1 text-xs text-amber-700 dark:text-amber-300">关闭推理通常能降低首字延迟，但不能保证翻译准确率；温度设为 0 也只提高稳定性，不等于结果必然正确。</p>
                  </details>
                </div>
              </div>

              <!-- 主槽位的超时与生成参数也收纳在高级区，保持主视图简洁 -->
              <div v-if="primaryBindableUseCases.length" class="mt-4 border-t border-accent-200 pt-4 dark:border-dark-700">
                <p class="text-xs font-semibold text-accent-600 dark:text-accent-300">主槽位超时与生成参数</p>
                <div class="mt-3 grid gap-3 xl:grid-cols-2">
                  <div v-for="useCase in primaryBindableUseCases" :key="`adv-${String(useCase.id)}`" class="rounded-lg border border-accent-200 bg-white p-3 dark:border-dark-700 dark:bg-dark-900">
                    <div class="flex flex-wrap items-center justify-between gap-2">
                      <span class="text-sm font-semibold text-accent-950 dark:text-white">{{ primaryUseCaseTitle(useCase) }}</span>
                      <span class="badge-muted">{{ useCase.id }}</span>
                    </div>
                    <label class="mt-3 block">
                      <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">超时覆盖（秒）</span>
                      <input
                        class="input"
                        type="number"
                        min="1"
                        step="1"
                        placeholder="留空继承模型设置"
                        :value="useCaseBindingField(String(useCase.id || ''), 'timeout_override_seconds')"
                        @input="setUseCaseBindingField(String(useCase.id || ''), 'timeout_override_seconds', eventText($event))"
                      />
                    </label>
                    <details v-if="useCaseSupportsTextGeneration(useCase)" :data-testid="`generation-settings-${String(useCase.id || '')}`" class="mt-3 rounded-lg border border-dashed border-accent-200 bg-accent-50/60 px-3 py-2 text-sm dark:border-dark-700 dark:bg-dark-950/50">
                      <summary class="cursor-pointer font-semibold text-accent-700 dark:text-accent-200">高级生成设置</summary>
                      <div class="mt-2 text-xs text-accent-500 dark:text-accent-400">当前：{{ useCaseGenerationModelText(useCase) }}。留空表示继承业务默认值。</div>
                      <div class="mt-3 grid gap-3 sm:grid-cols-2">
                        <label class="block">
                          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">Temperature</span>
                          <input
                            class="input"
                            type="number"
                            min="0"
                            max="2"
                            step="0.1"
                            placeholder="继承"
                            :data-testid="`generation-temperature-${String(useCase.id || '')}`"
                            :disabled="aiControlsLocked || !useCaseGenerationFieldSupported(useCase, 'temperature')"
                            :value="useCaseGenerationField(String(useCase.id || ''), 'temperature')"
                            @input="setUseCaseGenerationField(String(useCase.id || ''), 'temperature', eventText($event))"
                          />
                        </label>
                        <label class="block">
                          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">最大输出 Token</span>
                          <input
                            class="input"
                            type="number"
                            min="1"
                            step="1"
                            placeholder="继承"
                            :data-testid="`generation-max-output-${String(useCase.id || '')}`"
                            :disabled="aiControlsLocked || !useCaseGenerationFieldSupported(useCase, 'max_output_tokens')"
                            :value="useCaseGenerationField(String(useCase.id || ''), 'max_output_tokens')"
                            @input="setUseCaseGenerationField(String(useCase.id || ''), 'max_output_tokens', eventText($event))"
                          />
                        </label>
                        <label class="block">
                          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">推理开关</span>
                          <select
                            class="input"
                            :data-testid="`generation-reasoning-mode-${String(useCase.id || '')}`"
                            :disabled="aiControlsLocked || !useCaseReasoningSupported(useCase)"
                            :value="useCaseGenerationField(String(useCase.id || ''), 'mode', true)"
                            @change="setUseCaseGenerationField(String(useCase.id || ''), 'mode', eventText($event), true)"
                          >
                            <option value="">继承模型默认</option>
                            <option value="disabled">关闭</option>
                            <option value="enabled">开启</option>
                          </select>
                        </label>
                        <label v-if="useCaseReasoningEfforts(useCase).length" class="block">
                          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">推理强度</span>
                          <select
                            class="input"
                            :data-testid="`generation-reasoning-effort-${String(useCase.id || '')}`"
                            :disabled="aiControlsLocked || useCaseGenerationField(String(useCase.id || ''), 'mode', true) === 'disabled'"
                            :value="useCaseGenerationField(String(useCase.id || ''), 'effort', true)"
                            @change="setUseCaseGenerationField(String(useCase.id || ''), 'effort', eventText($event), true)"
                          >
                            <option value="">厂商默认（转换为 medium）</option>
                            <option v-for="effort in useCaseReasoningEfforts(useCase)" :key="effort" :value="effort">{{ reasoningEffortLabel(effort) }}</option>
                          </select>
                        </label>
                        <label v-if="useCaseReasoningBudgetSupported(useCase)" class="block">
                          <span class="mb-1 block text-xs font-semibold text-accent-600 dark:text-accent-300">推理预算 Token</span>
                          <input
                            class="input"
                            type="number"
                            min="1"
                            step="1"
                            placeholder="厂商默认"
                            :disabled="aiControlsLocked || useCaseGenerationField(String(useCase.id || ''), 'mode', true) === 'disabled'"
                            :value="useCaseGenerationField(String(useCase.id || ''), 'budget_tokens', true)"
                            @input="setUseCaseGenerationField(String(useCase.id || ''), 'budget_tokens', eventText($event), true)"
                          />
                        </label>
                      </div>
                      <p class="mt-3 text-xs text-accent-500 dark:text-accent-400">{{ useCaseReasoningCapabilities(useCase).note || '当前模型未声明推理参数映射。' }}</p>
                      <p class="mt-1 text-xs text-amber-700 dark:text-amber-300">关闭推理通常能降低首字延迟，但不能保证翻译准确率；温度设为 0 也只提高稳定性，不等于结果必然正确。</p>
                    </details>
                  </div>
                </div>
              </div>
            </details>
          </template>
          <div v-else class="mt-4 rounded-lg border border-dashed border-accent-300 bg-white p-6 text-center text-sm text-accent-500 dark:border-dark-600 dark:bg-dark-900 dark:text-accent-300">
            当前没有可配置的 AI 功能。
          </div>
        </section>

        <section v-show="activeAuthSettingsTab === 'stores'" class="rounded-lg border border-accent-200 bg-accent-50 p-4 dark:border-dark-700 dark:bg-dark-950/70">
          <div class="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 class="font-semibold text-accent-950 dark:text-white">店铺授权</h3>
              <p class="mt-1 text-sm text-accent-500 dark:text-accent-400">选择一个平台，只显示该平台的授权配置和检测结果。</p>
            </div>
            <div class="flex flex-wrap gap-2">
              <select v-model="selectedStorePlatform" aria-label="店铺平台" data-testid="store-platform-select" class="input w-64">
                <option v-for="platform in storePlatforms" :key="platform.key" :value="platform.key">{{ platform.label }}</option>
              </select>
            </div>
          </div>

          <p v-if="activeStoresError" role="alert" class="mt-3 text-sm text-rose-700 dark:text-rose-300">{{ activeStoresError }}</p>

          <div class="mt-5 rounded-lg border border-accent-200 bg-white p-4 dark:border-dark-700 dark:bg-dark-900">
            <div class="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h4 class="font-semibold text-accent-950 dark:text-white">{{ selectedStorePlatformMeta.label }}</h4>
                <p class="mt-1 text-sm text-accent-500 dark:text-accent-400">{{ selectedStorePlatformMeta.subtitle }}</p>
              </div>
              <div v-if="hasStoreSummary" class="rounded-lg bg-slate-900/80 px-3 py-2 text-sm text-slate-100 ring-1 ring-slate-600">
                <span class="font-semibold text-white">授权测试：</span>
                <span class="text-slate-100">{{ selectedStoreSummary.status || selectedStoreSummary.message || '已记录' }}</span>
              </div>
            </div>

            <template v-if="selectedStorePlatform === 'mercadolibre'">
              <label class="mt-3 block">
                <span class="field-label">App ID</span>
                <input v-model="form.mlAppId" class="input mt-1" placeholder="App ID" />
              </label>
              <label class="mt-3 block">
                <span class="field-label">Client Secret</span>
                <input v-model="form.mlClientSecret" type="password" class="input mt-1" placeholder="Client Secret" />
              </label>
              <label class="mt-3 block">
                <span class="field-label">回调地址</span>
                <input v-model="form.mlRedirectUri" class="input mt-1" placeholder="Redirect URI" />
              </label>
              <label class="mt-3 block">
                <span class="field-label">授权回调地址或授权码</span>
                <input v-model="form.mlCode" class="input mt-1" placeholder="回跳 URL 或 code=TG-xxxx" />
              </label>
              <label class="mt-3 block">
                <span class="field-label">测试类目 ID</span>
                <input v-model="form.mlCategoryId" class="input mt-1" placeholder="真实类目 ID，可用于 07D 类目测试" />
              </label>
              <div class="mt-3 flex flex-wrap gap-2">
                <button class="btn btn-outline py-1.5" :disabled="props.loading" @click="emit('refreshChecklist')">刷新清单</button>
                <button class="btn btn-outline py-1.5" :disabled="props.loading || !mlCanGenerateLink" title="需要 App ID 和 https:// Redirect URI" @click="emit('generateMlLink', form.mlAppId, form.mlRedirectUri)">生成授权链接</button>
                <button v-if="localOperations" class="btn btn-outline py-1.5" :disabled="props.loading || !props.authLink" @click="emit('openMlLink', props.authLink)">打开授权链接</button>
                <a v-else-if="props.authLink && /^https?:\/\//i.test(props.authLink)" :href="props.authLink" class="btn btn-outline py-1.5" target="_blank" rel="noopener noreferrer">打开授权链接</a>
                <button class="btn btn-outline py-1.5" :disabled="props.loading || !mlCanExchangeCode" title="需要 App ID、Client Secret、https:// Redirect URI 和回跳 code" @click="emit('exchangeMlCode', form.mlCode, { app_id: form.mlAppId, client_secret: form.mlClientSecret, redirect_uri: form.mlRedirectUri })">用 code 换 token</button>
                <button class="btn btn-outline py-1.5" :disabled="props.loading || !mlHasRefreshToken" title="需要先用 code 换到 Refresh Token" @click="emit('refreshMlToken', { app_id: form.mlAppId, client_secret: form.mlClientSecret })">刷新 token</button>
                <button data-testid="test-mercadolibre-auth" class="btn btn-outline py-1.5" :disabled="props.loading" @click="emit('testAuth', 'mercadolibre')">重新验证并刷新账户能力</button>
                <button class="btn btn-outline py-1.5" :disabled="props.loading" @click="emit('realMlTest', 'category_attrs', form.mlCategoryId)">07D 类目属性</button>
                <button class="btn btn-outline py-1.5" :disabled="props.loading" @click="emit('realMlTest', 'payload_generate')">07D Payload</button>
                <button class="btn btn-outline py-1.5 text-rose-700" :disabled="props.loading" @click="emit('clearAuth', 'mercadolibre')">清除 ML 授权</button>
              </div>
              <div v-if="props.authLink" class="mt-3 rounded-lg bg-blue-50 p-3 text-xs text-blue-900 ring-1 ring-blue-100 dark:bg-blue-500/10 dark:text-blue-100 dark:ring-blue-500/30">
                <div class="font-semibold">授权链接</div>
                <div class="mt-1 break-all">{{ props.authLink }}</div>
                <button class="btn btn-outline mt-2 py-1.5 text-xs" @click="copy(props.authLink)">复制链接</button>
              </div>
              <div v-if="props.mercadolibreChecklist" class="mt-3 rounded-lg bg-slate-900/80 p-3 text-xs text-slate-100 ring-1 ring-slate-600 dark:bg-dark-900 dark:ring-dark-700">
                <div class="flex items-center justify-between gap-2">
                  <div class="font-semibold">授权清单：{{ props.mercadolibreChecklist.tokenReady ? 'Token 已保存' : props.mercadolibreChecklist.readyForAuthLink ? '可生成授权链接' : '配置不完整' }}</div>
                  <button class="btn btn-outline py-1 text-xs" @click="copy(props.mercadolibreChecklist.copyText)">复制清单</button>
                </div>
                <ul class="mt-2 space-y-1">
                  <li v-for="field in props.mercadolibreChecklist.fields" :key="field.key" class="flex items-center justify-between gap-2">
                    <span>{{ field.label }}</span>
                    <span :class="field.ok ? 'text-emerald-700' : 'text-amber-700'">{{ field.ok ? 'OK' : '需检查' }} · {{ field.value }}</span>
                  </li>
                </ul>
                <div class="mt-2 text-blue-700 dark:text-blue-200">下一步：{{ props.mercadolibreChecklist.nextAction }}</div>
              </div>
              <div
                v-if="mercadoLibreGlobalSellingMeta.accountSiteId === 'CBT'"
                data-testid="ml-global-selling-capabilities"
                class="mt-3 rounded-lg border border-blue-200 bg-blue-50 p-3 text-sm text-blue-950 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-100"
              >
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <div class="font-semibold">CBT Global Selling 能力</div>
                  <div class="flex flex-wrap gap-2">
                    <span data-testid="ml-listing-model" class="rounded bg-white/80 px-2 py-0.5 text-xs dark:bg-dark-900/70">刊登模型：{{ mercadoLibreListingModelLabel }}</span>
                    <span class="rounded bg-white/80 px-2 py-0.5 text-xs dark:bg-dark-900/70">已同步 {{ mercadoLibreGlobalSellingMeta.bindings.length }} 个子市场/物流组合</span>
                  </div>
                </div>
                <p v-if="mercadoLibreGlobalSellingMeta.listingModel === 'user_products' && mercadoLibreGlobalSellingMeta.fullyManaged" data-testid="ml-fully-managed-warning" class="mt-2 rounded bg-amber-50 p-2 text-xs font-semibold text-amber-800 ring-1 ring-amber-200 dark:bg-amber-500/10 dark:text-amber-200 dark:ring-amber-500/30">
                  {{ MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED_MESSAGE }}
                </p>
                <p v-if="mercadoLibreGlobalSellingMeta.listingModel === 'traditional_global_items'" data-testid="ml-traditional-listing-model-notice" class="mt-2 rounded bg-blue-50 p-2 text-xs font-semibold text-blue-800 ring-1 ring-blue-200 dark:bg-blue-500/10 dark:text-blue-200 dark:ring-blue-500/30">
                  {{ MERCADOLIBRE_TRADITIONAL_MODEL_MESSAGE }}
                </p>
                <div v-if="mercadoLibreGlobalSellingMeta.bindings.length" class="mt-2 grid gap-2 sm:grid-cols-2">
                  <div
                    v-for="binding in mercadoLibreGlobalSellingMeta.bindings"
                    :key="`${binding.siteId}:${binding.logisticType}`"
                    data-testid="ml-marketplace-binding"
                    class="rounded bg-white/80 px-2.5 py-2 ring-1 ring-blue-100 dark:bg-dark-900/70 dark:ring-blue-500/20"
                  >
                    <div class="font-semibold">{{ mercadoLibreBindingSiteLabel(binding) }}</div>
                    <div class="mt-0.5 text-xs text-blue-700 dark:text-blue-200">{{ mercadoLibreBindingMeta(binding) }}</div>
                  </div>
                </div>
                <p v-else-if="mercadoLibreGlobalSellingMeta.listingModel === 'user_products'" class="mt-2 text-xs text-amber-700 dark:text-amber-200">尚未同步到可用子市场。请重新验证并刷新账户能力；同步完成前不能为 CBT 草稿选择销售国家。</p>
                <p v-else class="mt-2 text-xs text-accent-500 dark:text-accent-300">尚未验证账户刊登模型，请刷新账户能力。</p>
              </div>
            </template>

            <template v-else-if="selectedStorePlatform === 'yandex'">
              <label class="mt-3 block">
                <span class="field-label">Yandex API-Key Token</span>
                <input v-model="form.yandexApiToken" data-testid="yandex-api-token" type="password" class="input mt-1" placeholder="Yandex API-Key Token" autocomplete="off" />
              </label>
              <label class="mt-3 block">
                <span class="field-label">Campaign ID（店铺 ID）</span>
                <input v-model="form.yandexCampaignId" data-testid="yandex-campaign-id" class="input mt-1" placeholder="Campaign ID，例如 123456" />
              </label>
              <p data-testid="yandex-campaign-id-hint" class="mt-1 text-xs text-accent-500 dark:text-accent-400">请填写 Campaign ID（店铺 ID），不要填写 Business ID（柜台 ID）。可在 Yandex 卖家后台 → 设置 → API 和模块中查看。</p>
              <div class="mt-3 flex flex-wrap gap-2">
                <button data-testid="test-yandex-auth" class="btn btn-outline py-1.5" :disabled="props.loading" @click="testYandexAuth()">测试授权并读取发布货币</button>
                <button class="btn btn-outline py-1.5 text-rose-700" :disabled="props.loading" @click="emit('clearAuth', 'yandex')">清除授权</button>
              </div>
              <p class="mt-2 text-xs text-accent-500">保存前可直接测试未保存的 Token 与 Campaign ID；预览结果不落库，界面会标注“预览，尚未保存”。可信授权与发布货币状态只能通过在线测试结果写入。</p>
              <div v-if="yandexStoreMeta.hasMetadata" class="mt-3 rounded-lg border border-accent-200 bg-accent-50 p-3 text-sm dark:border-dark-700 dark:bg-dark-950/60">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <div class="font-semibold text-accent-950 dark:text-white">已验证店铺信息</div>
                  <span v-if="yandexStoreMeta.verifiedAt" class="text-xs text-accent-500 dark:text-accent-400">验证于 {{ formatDateTime(yandexStoreMeta.verifiedAt) }}</span>
                </div>
                <dl class="mt-2 grid gap-x-8 gap-y-1.5 text-xs text-accent-700 dark:text-accent-200 sm:grid-cols-2">
                  <div class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">Business ID</dt><dd class="font-mono">{{ yandexStoreMeta.businessId || '-' }}</dd></div>
                  <div class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">店铺名</dt><dd class="truncate">{{ yandexStoreMeta.shopName || '-' }}</dd></div>
                  <div class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">投放模型</dt><dd>{{ yandexStoreMeta.placementType || '-' }}</dd></div>
                  <div class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">API 可用状态</dt><dd>{{ yandexStoreMeta.apiAvailability || '-' }}</dd></div>
                  <div class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">价格模式</dt><dd>{{ yandexStoreMeta.onlyDefaultPrice ? 'Business 级默认价' : 'Campaign 级价格' }}</dd></div>
                  <div class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">库存更新</dt><dd>{{ yandexStoreMeta.stockUpdateMode || '-' }}{{ yandexStoreMeta.warehouses.length ? `（仓库 ${yandexStoreMeta.warehouses.join('、')}）` : '' }}</dd></div>
                  <div class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">Token 名称</dt><dd class="truncate">{{ yandexStoreMeta.apiKeyName || '-' }}</dd></div>
                  <div class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">Scope 检查</dt><dd class="truncate" :title="yandexStoreMeta.scopes.join('、')">{{ yandexStoreMeta.scopes.length ? yandexStoreMeta.scopes.join('、') : '-' }}</dd></div>
                </dl>
              </div>
            </template>

            <template v-else>
              <label class="mt-3 block">
                <span class="field-label">Ozon Client ID</span>
                <input v-model="form.ozonClientId" data-testid="ozon-client-id" class="input mt-1" placeholder="Client ID" />
              </label>
              <label class="mt-3 block">
                <span class="field-label">Ozon API Key</span>
                <input v-model="form.ozonApiKey" data-testid="ozon-api-key" type="password" class="input mt-1" placeholder="API Key" />
              </label>
              <div class="mt-3 flex flex-wrap gap-2">
                <button data-testid="test-ozon-auth" class="btn btn-outline py-1.5" :disabled="props.loading" @click="testOzonAuth()">测试授权并读取发布货币</button>
                <button data-testid="test-ozon-category-auth" class="btn btn-outline py-1.5" :disabled="props.loading" @click="testOzonAuth('category')">读取类目测试</button>
                <button class="btn btn-outline py-1.5 text-rose-700" :disabled="props.loading" @click="emit('clearAuth', 'ozon')">清除授权</button>
              </div>
            </template>

            <div data-testid="store-currency-block" class="mt-4 rounded-lg border border-accent-200 bg-accent-50 p-3 dark:border-dark-700 dark:bg-dark-950/60">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="font-semibold text-accent-950 dark:text-white">发布货币</div>
                <span data-testid="store-currency-status" class="rounded px-2 py-0.5 text-xs" :class="storeCurrencyStatusClass">{{ storeCurrencyStatusLabel }}</span>
              </div>
              <dl class="mt-2 grid gap-x-8 gap-y-1.5 text-xs text-accent-700 dark:text-accent-200 sm:grid-cols-2">
                <div class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">当前发布货币</dt><dd data-testid="store-currency-value" class="font-mono">{{ storeCurrencyState.listingCurrency || '-' }}</dd></div>
                <div class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">来源</dt><dd data-testid="store-currency-source">{{ storeCurrencySourceLabel }}</dd></div>
                <div class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">最近验证时间</dt><dd>{{ formatDateTime(storeCurrencyState.verifiedAt) }}</dd></div>
                <div v-if="storeCurrencyState.allowedCurrencies.length" class="flex items-center justify-between gap-2"><dt class="text-accent-500 dark:text-accent-400">允许币种</dt><dd>{{ storeCurrencyState.allowedCurrencies.join('、') }}</dd></div>
              </dl>

              <div v-if="isMercadoLibreTraditionalModelNotice" class="mt-2 rounded bg-blue-50 p-2 text-xs text-blue-800 ring-1 ring-blue-100 dark:bg-blue-500/10 dark:text-blue-200 dark:ring-blue-500/30">
                {{ MERCADOLIBRE_TRADITIONAL_MODEL_MESSAGE }}
                <button data-testid="store-currency-retry" class="btn btn-outline ml-2 py-1 text-xs" :disabled="props.loading" @click="retryStoreCurrency()">重新验证并刷新账户能力</button>
              </div>

              <div v-else-if="storeCurrencyState.status === 'refresh_failed'" class="mt-2 rounded bg-rose-50 p-2 text-xs text-rose-700 ring-1 ring-rose-100 dark:bg-rose-500/10 dark:text-rose-200 dark:ring-rose-500/30">
                读取失败：{{ storeCurrencyState.errorMessage || storeCurrencyState.errorCode || '远端未返回可用币种' }}。上次读取值仅供参考，核价与发布已阻断。
                <button data-testid="store-currency-retry" class="btn btn-outline ml-2 py-1 text-xs" :disabled="props.loading" @click="retryStoreCurrency()">重新验证授权并读取币种</button>
              </div>

              <div v-else-if="storeCurrencyState.mode === 'selectable'" class="control-row mt-2 flex flex-wrap items-center gap-2">
                <select v-model="currencySelection" aria-label="发布货币" data-testid="store-currency-select" class="input w-48" :disabled="props.loading">
                  <option value="" disabled>请选择发布货币</option>
                  <option v-for="code in storeCurrencyState.allowedCurrencies" :key="code" :value="code">{{ code }}</option>
                </select>
                <button data-testid="store-currency-save" class="btn btn-outline" :disabled="props.loading || !currencySelection" @click="saveCurrencySelection()">保存选择</button>
                <span v-if="storeCurrencyState.status === 'selection_required'" class="text-xs text-amber-700 dark:text-amber-300">必须从允许币种中选择后才能核价与发布。</span>
              </div>

              <div v-else-if="storeCurrencyState.mode === 'manual'" class="control-row mt-2 flex flex-wrap items-center gap-2">
                <input v-model="currencySelection" aria-label="发布货币代码" data-testid="store-currency-manual" class="input w-56" placeholder="ISO 4217 三位代码，例如 USD" :disabled="props.loading" />
                <button data-testid="store-currency-save" class="btn btn-outline" :disabled="props.loading || !currencySelection.trim()" @click="saveCurrencySelection()">保存发布货币</button>
                <span v-if="storeCurrencyState.status === 'ready'" class="text-xs text-accent-500 dark:text-accent-400">修改后旧核价将失效，需要重新核价。</span>
                <span v-else class="text-xs text-accent-500 dark:text-accent-400">平台不提供币种查询能力，请人工填写。</span>
              </div>

              <div v-else-if="storeCurrencyState.mode === 'locked'" class="mt-2 text-xs text-accent-500 dark:text-accent-400">
                发布货币由平台账户锁定，不允许修改。
              </div>

              <div v-else class="mt-2 text-xs text-accent-500 dark:text-accent-400">
                请先测试授权并读取发布货币；未就绪前不能核价与发布。
              </div>

              <div v-if="currencyPreview" data-testid="store-currency-preview" class="mt-2 rounded bg-blue-50 p-2 text-xs text-blue-900 ring-1 ring-blue-100 dark:bg-blue-500/10 dark:text-blue-100 dark:ring-blue-500/30">
                预览，尚未保存：{{ currencyPreview.listingCurrency || '无可用币种' }}（{{ currencyStatusLabelFor(currencyPreview.status) }}）。保存凭据后重新测试才会落库。
              </div>
            </div>

            <div v-if="hasSelectedStoreResult" class="mt-4 rounded-lg bg-slate-900/80 p-3 text-sm text-slate-100 ring-1 ring-slate-600 dark:bg-dark-900 dark:ring-dark-700">
              <div class="font-semibold text-white">授权测试结果：{{ selectedStoreResultStatus }}</div>
              <div v-if="selectedStoreResultMessage" class="mt-1 text-slate-200">{{ selectedStoreResultMessage }}</div>
              <pre class="mt-2 max-h-52 overflow-auto rounded bg-slate-950 p-3 text-xs text-slate-100">{{ JSON.stringify(selectedStoreResultDetails, null, 2) }}</pre>
            </div>
          </div>
          <OrderIntegrationSettings v-if="activeAuthSettingsTab === 'stores'" class="mt-4" />
        </section>

        <template v-if="activeAuthSettingsTab === 'alibaba'">
          <div class="space-y-4">
            <AlibabaSettingsPanel v-if="isAdmin" provider="alibaba" />
            <AlibabaSettingsPanel v-if="isAdmin" provider="alibaba_crossborder" />
            <AlibabaSettingsPanel provider="onebound" />
          </div>
        </template>

        <CrossborderBusSettingsPanel v-if="activeAuthSettingsTab === 'crossborderbus'" />
      </div>
    </section>
  </div>
</template>

<style scoped>
.ai-model-form input.input,
.ai-model-form select.input {
  height: 2.5rem;
}
</style>
