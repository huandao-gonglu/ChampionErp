import { ref } from 'vue'
import { defineStore } from 'pinia'
import {
  buildMercadoLibreAuthLink,
  clearStoreAuth,
  exchangeMercadoLibreCode,
  fetchAiConfig,
  fetchMercadoLibreAuthChecklist,
  openAuthLink,
  refreshMercadoLibreToken,
  runMercadoLibreRealAuthTest,
  saveAiConfig,
  saveStoreCurrency as saveStoreCurrencyRequest,
  saveStoreSettings,
  testAiModel,
  testApiConfig,
  testStoreAuth,
} from '@/api/workflow/settings'
import { useWorkflowActivityStore } from '@/stores/workflow/activity'
import { useWorkflowCatalogStore } from '@/stores/workflow/catalog'
import { useWorkflowCollectionStore } from '@/stores/workflow/collection'
import { withAiConversation } from '@/services/withAiConversation'
import { affectedBindings, applyCapabilityReceipts, verifiedReceipt } from '@/services/aiCapabilityChecks'
import type { AuthResult, Marketplace, MercadoLibreAuthChecklist, MercadoLibreTestMode, UnknownRecord } from '@/types/workflow'
import { sanitizePublicAppConfig } from '@/utils/configSecurity'

function isRecord(value: unknown): value is UnknownRecord {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function authSummary(raw: UnknownRecord): UnknownRecord | null {
  const value = raw.storeAuthSummary
  return isRecord(value) ? value : null
}

function authResultError(result: AuthResult, fallback: string): string {
  return result.error || result.message || result.nextAction || fallback
}

function publicSafeAiModel(model: UnknownRecord): UnknownRecord {
  const safe = { ...model }
  if (safe.api_key) {
    delete safe.api_key
    safe.api_key_configured = true
  }
  return safe
}

function mergeAiConfigWithSubmitted(publicConfig: UnknownRecord, submittedConfig: UnknownRecord): UnknownRecord {
  const safePublicConfig = sanitizePublicAppConfig(publicConfig)
  const safeSubmittedConfig = sanitizePublicAppConfig(submittedConfig)
  const merged: UnknownRecord = { ...safePublicConfig }
  if (Array.isArray(submittedConfig.ai_models)) {
    const publicModels = Array.isArray(safePublicConfig.ai_models) ? safePublicConfig.ai_models.filter(isRecord) : []
    const publicById = new Map(publicModels.map((model) => [String(model.id || ''), publicSafeAiModel(model)]))
    const rawSubmittedModels = submittedConfig.ai_models.filter(isRecord)
    const rawSubmittedById = new Map(rawSubmittedModels.map((model) => [String(model.id || ''), model]))
    const submittedModels = Array.isArray(safeSubmittedConfig.ai_models) ? safeSubmittedConfig.ai_models : []
    merged.ai_models = submittedModels
      .filter(isRecord)
      .map((model, index) => {
        const modelId = String(model.id || '')
        const publicModel = publicById.get(modelId) || {}
        const rawSubmittedModel = rawSubmittedById.get(modelId) || rawSubmittedModels[index] || {}
        // 本机连接引用由桌面主进程生成，保存后以服务端回读为准。
        if (publicModel.api_location === 'desktop') return publicModel
        const mergedModel = { ...publicModel, ...model }
        if (publicModel.api_key_configured !== undefined) {
          mergedModel.api_key_configured = Boolean(publicModel.api_key_configured)
        } else if (String(rawSubmittedModel.api_key || '').trim()) {
          mergedModel.api_key_configured = true
        }
        if (publicModel.api_key_masked !== undefined) {
          mergedModel.api_key_masked = publicModel.api_key_masked
        }
        return publicSafeAiModel(mergedModel)
      })
  }
  if (isRecord(safePublicConfig.ai_use_case_bindings)) {
    merged.ai_use_case_bindings = safePublicConfig.ai_use_case_bindings
  } else if (isRecord(safeSubmittedConfig.ai_use_case_bindings)) {
    merged.ai_use_case_bindings = safeSubmittedConfig.ai_use_case_bindings
  }
  return sanitizePublicAppConfig(merged)
}

export const useWorkflowSettingsStore = defineStore('workflow-settings', () => {
  const appConfig = ref<UnknownRecord>({})
  const aiConfig = ref<UnknownRecord>({})
  const storeConfig = ref<UnknownRecord>({})
  const storeAuthSummary = ref<UnknownRecord>({})
  const mercadolibreAuthChecklist = ref<MercadoLibreAuthChecklist | null>(null)
  const lastAuthResult = ref<AuthResult | null>(null)
  const authLink = ref('')

  const activity = useWorkflowActivityStore()

  const modelsReading = ref(false)
  const modelsSaving = ref(false)
  const storeSaving = ref(false)
  let modelRead: Promise<void> | undefined
  let modelsLoadedAt = 0

  function syncAiUseCaseBindings(bindings: UnknownRecord): void {
    if (Object.keys(aiConfig.value).length > 0) {
      aiConfig.value = sanitizePublicAppConfig({
        ...aiConfig.value,
        ai_use_case_bindings: bindings,
      })
    }
    if (Object.keys(appConfig.value).length > 0) {
      appConfig.value = sanitizePublicAppConfig({
        ...appConfig.value,
        ai_use_case_bindings: bindings,
      })
    }
    modelsLoadedAt = 0
  }

  function loadAiConfig() {
    if (modelRead) return modelRead
    if (modelsLoadedAt && Date.now() - modelsLoadedAt < 60_000 && Array.isArray(aiConfig.value.ai_use_cases)) return
    modelsReading.value = true
    activity.setError('')
    modelRead = fetchAiConfig().then(result => {
      aiConfig.value = sanitizePublicAppConfig(result.raw)
      modelsLoadedAt = Date.now()
      activity.addLog('AI 配置已读取。')
    }).catch(exc => {
      activity.setError(exc instanceof Error ? exc.message : '读取 AI 配置失败')
    }).finally(() => {
      modelsReading.value = false
      modelRead = undefined
    })
    return modelRead
  }

  async function saveAiSettings(config: UnknownRecord): Promise<boolean> {
    modelsSaving.value = true
    activity.loading = true
    activity.setError('')
    try {
      const result = await saveAiConfig(config)
      aiConfig.value = mergeAiConfigWithSubmitted(result.raw, config)
      appConfig.value = mergeAiConfigWithSubmitted({ ...appConfig.value, ...result.raw }, config)
      useWorkflowCollectionStore().fillFormFromState(appConfig.value)
      activity.addLog('平台授权设置已保存。')
      return true
    } catch (exc) {
      activity.setError(exc instanceof Error ? exc.message : '保存平台授权设置失败')
      return false
    } finally {
      modelsSaving.value = false
      activity.loading = false
    }
  }

  async function testAndSaveModel(model: UnknownRecord, conversationId: string, onStart?: (id: string) => void): Promise<AuthResult> {
    const batch = model.test_trigger === 'capability_batch'
    const snapshot = (config: UnknownRecord) => JSON.stringify(
      Array.isArray(config.ai_models) ? config.ai_models.filter(isRecord).find(row => row.id === model.id) : undefined,
    )
    const before = batch ? snapshot((await fetchAiConfig()).raw) : undefined
    onStart?.(conversationId)
    const result = await testAiModel(model, conversationId)
    if (!batch && (!result.ok || model.test_trigger !== 'capability_checkbox')) return result
    const capability = String(model.probe_only_capability || '')
    const supported = Array.isArray(result.raw?.supported_capabilities) ? result.raw.supported_capabilities : []
    const results = isRecord(result.raw?.capability_results) ? result.raw.capability_results : {}
    if (batch) {
      const requested = Array.isArray(model.probe_capabilities) ? model.probe_capabilities : []
      if (result.raw.model_id !== model.id || (result.raw.model && result.raw.model !== String(model.model || '').trim())
        || !requested.length || requested.some(key => !isRecord(results[key]))
        || supported.some(key => !requested.includes(key))
        || Object.entries(results).some(([key, item]) => !requested.includes(key) || !isRecord(item)
          || !['supported', 'unsupported', 'unavailable', 'inconclusive'].includes(String(item.status))
          || verifiedReceipt(item) !== supported.includes(key) || (item.status === 'supported' && !verifiedReceipt(item)))) {
        throw new Error('模型或能力检测回执不匹配，未自动保存。请重新检测。')
      }
      const skipped = Object.values(results).filter(item => isRecord(item) && item.error_code === 'CAPABILITY_PROBE_SKIPPED').length
      result.message = '已通过 ' + supported.length + ' / ' + requested.length + ' 项检测' + (skipped ? '，跳过 ' + skipped + ' 项' : '')
    }
    const receipt = isRecord(results[capability]) ? results[capability] : {}
    if (!batch && (!supported.includes(capability) || !verifiedReceipt(receipt))) {
      throw new Error('能力测试缺少有效回执，未自动保存。')
    }
    const delta = applyCapabilityReceipts(model, batch ? results : { [capability]: receipt }, !batch)
    if (batch && !supported.length && JSON.stringify(delta.capabilities) === JSON.stringify(model.capabilities)) return result
    try {
      // 只保存刚测试的模型；其他模型及功能绑定沿用服务器最新配置。
      const latest = await fetchAiConfig()
      if (batch && before !== snapshot(latest.raw)) throw new Error('该模型已在其他位置修改，请刷新后重新检测。')
      const rows = Array.isArray(latest.raw.ai_models) ? latest.raw.ai_models.filter(isRecord) : []
      const current = rows.find(row => row.id === model.id) || {}
      const tested: UnknownRecord = { ...current, ...model, ...delta }
      for (const key of Object.keys(tested)) {
        if (key.startsWith('probe_') || key === 'test_trigger') delete tested[key]
      }
      const affected = affectedBindings(latest.raw, tested)
      if (batch && (affected.length || !supported.length)) {
        const reason = affected.length ? '将解除绑定的功能有' + affected.join('、') + '。' : ''
        return { ...result, message: result.message + '。' + reason + '请核对后在页面顶部保存。', raw: { ...result.raw, review_required: true } }
      }
      const models = rows.some(row => row.id === model.id)
        ? rows.map(row => row.id === model.id ? tested : row) : [...rows, tested]
      const saved = await saveAiConfig({ ai_models: models })
      aiConfig.value = sanitizePublicAppConfig(saved.raw)
      appConfig.value = sanitizePublicAppConfig({ ...appConfig.value, ...saved.raw })
      return { ...result, message: `${result.message || '能力测试通过'}，已自动保存。`, nextAction: '', raw: { ...result.raw, saved: true } }
    } catch (error) {
      throw new Error(`能力测试通过，但自动保存失败：${error instanceof Error ? error.message : '请重试保存'}`)
    }
  }

  async function testAiSettings(model: UnknownRecord, onStart?: (id: string) => void) {
    activity.loading = true
    activity.setError('')
    try {
      const modelLabel = String(model.name || model.model || model.id || 'AI 模型').trim()
      const result = model.probe_capabilities === false
        ? await testAiModel(model)
        : await withAiConversation(`测试 AI 模型 · ${modelLabel}`, id => testAndSaveModel(model, id, onStart))
      lastAuthResult.value = result
      activity.addLog(`AI 模型测试：${result.message || result.error || '完成'}`)
    } catch (exc) {
      const message = exc instanceof Error ? exc.message : '测试 AI 失败'
      lastAuthResult.value = {
        ok: false,
        message: '',
        error: message,
        errorCode: '',
        nextAction: '请检查 API Key、Base URL 和模型名，然后再试一次。',
        raw: {
          ok: false,
          error: message,
          channel: 'ai_model',
          model_id: model.id,
          test_trigger: model.test_trigger,
          probe_only_capability: model.probe_only_capability,
        },
      }
      activity.setError(message)
    } finally {
      activity.loading = false
    }
  }

  async function testPlatformApiConfig(kind: 'exchange_rate' | '1688', config: UnknownRecord, testValue = '') {
    activity.loading = true
    activity.setError('')
    try {
      lastAuthResult.value = await testApiConfig(kind, config, testValue)
      activity.addLog(`${kind} API 测试：${lastAuthResult.value.message || lastAuthResult.value.error || '完成'}`)
    } catch (exc) {
      const message = exc instanceof Error ? exc.message : '测试 API 配置失败'
      lastAuthResult.value = {
        ok: false,
        message: '',
        error: message,
        errorCode: '',
        nextAction: '请检查当前卡片里的配置后再试一次。',
        raw: { ok: false, error: message, channel: kind },
      }
      activity.setError(message)
    } finally {
      activity.loading = false
    }
  }

  async function saveStoreConfig(config: UnknownRecord): Promise<boolean> {
    storeSaving.value = true
    activity.loading = true
    activity.setError('')
    try {
      const saved = await saveStoreSettings(config)
      storeConfig.value = saved.storeConfig
      storeAuthSummary.value = saved.storeAuthSummary
      mercadolibreAuthChecklist.value = await fetchMercadoLibreAuthChecklist()
      activity.addLog('平台授权配置已保存。')
      return true
      // 保存凭据本身不伪造成功态；可信授权与发布币种状态只能通过
      // “测试授权并读取发布货币”的在线测试结果写入。
    } catch (exc) {
      activity.setError(exc instanceof Error ? exc.message : '保存平台授权失败')
      return false
    } finally {
      storeSaving.value = false
      activity.loading = false
    }
  }

  async function testAuth(platform: Marketplace, scope = '', config: UnknownRecord = {}) {
    activity.loading = true
    activity.setError('')
    try {
      lastAuthResult.value = await testStoreAuth(platform, scope, config)
      // 是否刷新持久化展示以后端返回的 preview 标志为准：后端在“提交的凭据
      // 与已保存配置一致”时会按已保存配置测试并落库（preview 缺省）；只有
      // 真正改动了未保存凭据的预览测试才带 preview=true，不更新持久化展示。
      const raw = lastAuthResult.value.raw
      if (raw.preview !== true) {
        const summary = authSummary(raw)
        if (summary) storeAuthSummary.value = summary
        const nextStoreConfig = raw.storeConfig
        if (isRecord(nextStoreConfig)) storeConfig.value = nextStoreConfig
      }
      if (!lastAuthResult.value.ok) throw new Error(authResultError(lastAuthResult.value, '测试授权失败'))
      activity.addLog(`${platform} 授权测试：${lastAuthResult.value.message || lastAuthResult.value.error || '完成'}`)
    } catch (exc) {
      activity.setError(exc instanceof Error ? exc.message : '测试授权失败')
    } finally {
      activity.loading = false
    }
  }

  async function saveStoreCurrency(platform: Marketplace, listingCurrency: string) {
    activity.loading = true
    activity.setError('')
    try {
      const saved = await saveStoreCurrencyRequest(platform, listingCurrency)
      storeConfig.value = saved.storeConfig
      storeAuthSummary.value = saved.storeAuthSummary
      activity.addLog(`${platform} 发布货币已更新为 ${listingCurrency.toUpperCase()}。`)
    } catch (exc) {
      activity.setError(exc instanceof Error ? exc.message : '保存发布货币失败')
    } finally {
      activity.loading = false
    }
  }

  async function loadMercadoLibreChecklist() {
    activity.loading = true
    activity.setError('')
    try {
      mercadolibreAuthChecklist.value = await fetchMercadoLibreAuthChecklist()
      activity.addLog('Mercado Libre 授权检查清单已刷新。')
    } catch (exc) {
      activity.setError(exc instanceof Error ? exc.message : '读取 Mercado Libre 授权清单失败')
    } finally {
      activity.loading = false
    }
  }

  async function generateMercadoLibreAuthLink(appId: string, redirectUri: string) {
    activity.loading = true
    activity.setError('')
    try {
      authLink.value = await buildMercadoLibreAuthLink(appId, redirectUri)
      mercadolibreAuthChecklist.value = await fetchMercadoLibreAuthChecklist()
      activity.addLog('Mercado Libre 授权链接已生成。')
    } catch (exc) {
      activity.setError(exc instanceof Error ? exc.message : '生成 Mercado Libre 授权链接失败')
    } finally {
      activity.loading = false
    }
  }

  async function openMercadoLibreAuth(url: string, browser = 'default') {
    activity.loading = true
    activity.setError('')
    try {
      lastAuthResult.value = await openAuthLink(url, browser)
      if (!lastAuthResult.value.ok) throw new Error(authResultError(lastAuthResult.value, '打开授权链接失败'))
      activity.addLog(lastAuthResult.value.message || '已打开授权链接。')
    } catch (exc) {
      activity.setError(exc instanceof Error ? exc.message : '打开授权链接失败')
    } finally {
      activity.loading = false
    }
  }

  async function refreshMercadoLibreAuthToken(params: UnknownRecord = {}) {
    activity.loading = true
    activity.setError('')
    try {
      lastAuthResult.value = await refreshMercadoLibreToken(params)
      const summary = authSummary(lastAuthResult.value.raw)
      if (summary) storeAuthSummary.value = summary
      mercadolibreAuthChecklist.value = await fetchMercadoLibreAuthChecklist()
      if (!lastAuthResult.value.ok) throw new Error(authResultError(lastAuthResult.value, '刷新 Mercado Libre token 失败'))
      activity.addLog(`Mercado Libre token 刷新：${lastAuthResult.value.message || lastAuthResult.value.error || '完成'}`)
    } catch (exc) {
      activity.setError(exc instanceof Error ? exc.message : '刷新 Mercado Libre token 失败')
    } finally {
      activity.loading = false
    }
  }

  async function runMercadoLibreAuthTest(mode: MercadoLibreTestMode, categoryId = '') {
    activity.loading = true
    activity.setError('')
    try {
      lastAuthResult.value = await runMercadoLibreRealAuthTest(useWorkflowCatalogStore().product, mode, categoryId)
      const summary = authSummary(lastAuthResult.value.raw)
      if (summary) storeAuthSummary.value = summary
      mercadolibreAuthChecklist.value = await fetchMercadoLibreAuthChecklist()
      if (!lastAuthResult.value.ok) throw new Error(authResultError(lastAuthResult.value, 'Mercado Libre 真实接口测试失败'))
      activity.addLog(`Mercado Libre 真实接口测试 ${mode}：${lastAuthResult.value.message || lastAuthResult.value.error || lastAuthResult.value.raw.status || '完成'}`)
    } catch (exc) {
      activity.setError(exc instanceof Error ? exc.message : 'Mercado Libre 真实接口测试失败')
    } finally {
      activity.loading = false
    }
  }

  async function exchangeMlCode(codeOrUrl: string, params: UnknownRecord = {}) {
    activity.loading = true
    activity.setError('')
    try {
      lastAuthResult.value = await exchangeMercadoLibreCode(codeOrUrl, params)
      mercadolibreAuthChecklist.value = await fetchMercadoLibreAuthChecklist()
      if (!lastAuthResult.value.ok) throw new Error(authResultError(lastAuthResult.value, 'Mercado Libre 换 token 失败'))
      activity.addLog(`Mercado Libre 换 token：${lastAuthResult.value.message || '完成'}`)
    } catch (exc) {
      activity.setError(exc instanceof Error ? exc.message : 'Mercado Libre 换 token 失败')
    } finally {
      activity.loading = false
    }
  }

  async function clearPlatformAuth(platform: Marketplace) {
    activity.loading = true
    activity.setError('')
    try {
      const cleared = await clearStoreAuth(platform)
      storeConfig.value = cleared.storeConfig
      storeAuthSummary.value = cleared.storeAuthSummary
      if (platform === 'mercadolibre') mercadolibreAuthChecklist.value = await fetchMercadoLibreAuthChecklist()
      activity.addLog(`${platform} 授权已清除。`)
    } catch (exc) {
      activity.setError(exc instanceof Error ? exc.message : '清除授权失败')
    } finally {
      activity.loading = false
    }
  }

  return {
    appConfig,
    aiConfig,
    storeConfig,
    storeAuthSummary,
    mercadolibreAuthChecklist,
    lastAuthResult,
    authLink,
    modelsReading,
    modelsSaving,
    storeSaving,
    loadAiConfig,
    syncAiUseCaseBindings,
    saveAiSettings,
    testAiSettings,
    testPlatformApiConfig,
    saveStoreConfig,
    saveStoreCurrency,
    testAuth,
    loadMercadoLibreChecklist,
    generateMercadoLibreAuthLink,
    openMercadoLibreAuth,
    refreshMercadoLibreAuthToken,
    runMercadoLibreAuthTest,
    exchangeMlCode,
    clearPlatformAuth,
  }
})
