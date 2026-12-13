import { computed, reactive, toRefs, watch } from 'vue'
import { createWorkflowCategoryActions, type WorkflowCategoryActionsPort } from '../actions/category'
import { createWorkflowPublishPrecheckActions, type WorkflowPublishPrecheckActionsPort } from '../actions/publishPrecheck'
import { normalizePublishPrecheck } from '@/api/workflow/normalizers'
import type { WorkflowRuntime } from './runtime'
import type {
  CategoryAttributeTranslations,
  CategoryPrecheckResult,
  CategoryResultTranslations,
  CategorySearchResult,
  CategorySelection,
  DraftDetail,
  DraftPublishOperation,
  MarketplaceTargetSite,
  PayloadPreviewState,
  PublishPrecheck,
  UnknownRecord,
} from '@/types/workflow'

const listingDefaults = {
  categoryId: '', descriptionCategoryId: '', categoryPath: '', attributes: {},
  validationErrors: [], publishStatus: '', status: 'pending', lastPrecheck: {}, lastPrecheckTarget: {},
} satisfies Partial<DraftDetail>

const HEAVY_PRICING_TARGET_KEYS = new Set(['shipping_candidates', 'calculation_basis', 'raw'])

function compactRecordExcluding(source: unknown, excluded: Set<string>): unknown {
  if (!source || typeof source !== 'object' || Array.isArray(source)) return source
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(source as Record<string, unknown>)) {
    if (!excluded.has(k)) out[k] = v
  }
  return out
}

function projectPricingForFingerprint(pricing: unknown, targetKey: string): unknown {
  if (!pricing || typeof pricing !== 'object' || Array.isArray(pricing)) return pricing
  const record = pricing as Record<string, unknown>
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(record)) {
    if (k === 'exchange_rates' && v && typeof v === 'object' && !Array.isArray(v)) {
      const rates = v as Record<string, unknown>
      out[k] = { source: rates.source, fetched_at: rates.fetched_at, cached: rates.cached, ok: rates.ok }
    } else if (k === 'targets' && v && typeof v === 'object' && !Array.isArray(v)) {
      const targets = v as Record<string, unknown>
      const slice = targets[targetKey] ?? targets[targetKey.toLowerCase()]
      out[k] = slice === undefined ? undefined : compactRecordExcluding(slice, HEAVY_PRICING_TARGET_KEYS)
    } else {
      out[k] = v
    }
  }
  return out
}

function projectSkuForPrecheckFingerprint(row: DraftDetail['skuItems'][number], targetKey: string): unknown {
  return {
    sku_id: row.sku_id,
    selected: row.selected,
    sku: row.sku,
    stock: row.stock,
    overrides: row.overrides,
    pricing_overrides: row.pricing_overrides,
    attributes: row.attributes_by_target?.[targetKey],
    custom_attributes: row.custom_attributes_by_target?.[targetKey],
    pricing: projectPricingForFingerprint(row.pricing, targetKey),
  }
}

/**
 * 方案 A：每个目标持有独立编辑状态与独立并发锁（state.busy），不再锁定全局 runtime.loading。
 * 保留 editor.draft 视图以平稳支持发布预检工作区复用，同时为类目/属性区提供直接的 target 切片访问。
 */
export function createDraftTargetEditors(runtime: WorkflowRuntime) {
  const editors = new Map<string, ReturnType<typeof createEditor>>()

  function createEditor(identity: MarketplaceTargetSite) {
    let disposed = false
    const draftId = runtime.currentDraft.value.draftId
    const key = runtime.targetSiteKey(identity)
    const state = reactive({
      category: null as CategorySelection | null,
      categoryQuery: '',
      categoryResults: [] as CategorySearchResult[],
      categoryRecommendations: {} as Record<string, { query: string; translatedQuery?: string; results: CategorySearchResult[]; error: string }>,
      categoryAutoMatching: false,
      categoryAutoMatchMessage: '',
      categoryAutoMatchCurrent: 0,
      categoryAutoMatchTotal: 0,
      categoryAutoMatchProductName: '',
      categoryAttributeTranslations: {} as CategoryAttributeTranslations,
      categoryAttributeTranslationsSource: '',
      categoryAttributeTranslating: false,
      categoryAttributeLoading: false,
      categoryAttributeError: '',
      categoryResultTranslations: {} as CategoryResultTranslations,
      categoryResultTranslationsSource: '',
      categoryResultTranslating: false,
      categoryPrecheck: null as CategoryPrecheckResult | null,
      precheck: null as PublishPrecheck | null,
      precheckResults: {} as UnknownRecord,
      payloadPreview: null as PayloadPreviewState | null,
      publishFailure: null as { operation: DraftPublishOperation; message: string } | null,
      queuedPublishJobId: '',
      loading: false,
      error: '',
      busy: false,
    })
    const requestSequence = {
      categoryAttributeTranslation: 0,
      categoryResultTranslation: 0,
      categoryAttributeLoad: 0,
    }
    const attached = () => !disposed && runtime.currentDraft.value.draftId === draftId
      && runtime.currentDraft.value.targetSites.some((item) => runtime.targetSiteKey(item) === key)
    function targetRecord() {
      if (!attached()) throw new Error('草稿或目标市场已改变，请在当前草稿中重新操作。')
      return runtime.currentDraft.value.targetSites.find((item) => runtime.targetSiteKey(item) === key)!
    }
    const target = computed(() => targetRecord())
    const isPublishTarget = () => runtime.targetSiteKey(runtime.selectedPublishTarget.value) === key

    function syncPublishProjection() {
      if (attached() && isPublishTarget()) {
        const record = targetRecord()
        Object.assign(runtime.currentDraft.value, Object.fromEntries(
          Object.entries(listingDefaults).map(([field, fallback]) => [field, record[field as keyof MarketplaceTargetSite] ?? structuredClone(fallback)]),
        ))
        runtime.categoryPrecheck.value = state.categoryPrecheck
        runtime.precheck.value = state.precheck
        runtime.payloadPreview.value = state.payloadPreview
      }
    }

    // 保留 editor.draft 投影视图供发布预检工作区平稳复用；属性编辑区优先直接面向 target 切片。
    const draft = computed<DraftDetail>({
      get: () => new Proxy(runtime.currentDraft.value, {
        get(root, field, receiver) {
          const record = targetRecord()
          if (field === 'platform' || field === 'site') return record[field]
          if (Object.hasOwn(listingDefaults, field)) {
            const name = field as keyof typeof listingDefaults
            if (record[name] === undefined) Object.assign(record, { [name]: structuredClone(listingDefaults[name]) })
            return record[name]
          }
          return Reflect.get(root, field, receiver)
        },
        set(root, field, value) {
          if (Object.hasOwn(listingDefaults, field)) {
            Object.assign(targetRecord(), { [field]: value })
            if (isPublishTarget()) Reflect.set(root, field, value)
            return true
          }
          return Reflect.set(root, field, value)
        },
      }),
      set: (value) => {
        if (!attached() || value.draftId !== draftId) return
        const selected = runtime.selectedPublishTarget.value
        runtime.currentDraft.value = value
        runtime.syncActivePublishTarget(selected)
      },
    })
    state.categoryPrecheck = runtime.categoryPrecheckFromTarget(target.value.categoryPrecheck)
    if (target.value.categoryId) {
      state.category = {
        platform: identity.platform,
        categoryId: target.value.categoryId,
        descriptionCategoryId: target.value.descriptionCategoryId || undefined,
        categoryPath: target.value.categoryPath || '',
        requiredAttributes: [],
        optionalAttributes: [],
      }
    }
    const port: WorkflowCategoryActionsPort & WorkflowPublishPrecheckActionsPort = {
      ...runtime,
      ...toRefs(state),
      isCurrent: attached,
      currentDraft: draft,
      currentDraftProductContext: computed({
        get: () => runtime.currentDraftProductContext.value,
        set: (value) => { if (attached()) runtime.currentDraftProductContext.value = value },
      }),
      currentPublishTargets: computed(() => [target.value]),
      selectedPublishTarget: target,
      requestSequence,
      setError: (message) => { state.error = message; if (message && attached()) runtime.setError(message, `draft:${draftId}`) },
      applyCategoryRecommendationForTarget: () => {
        const recommendation = state.categoryRecommendations[key]
        state.categoryQuery = recommendation?.query || ''
        state.categoryResults = recommendation?.results || []
      },
      setCategoryRecommendation: (_, query, results, error = '', translatedQuery = '') => {
        state.categoryRecommendations[key] = {
          query,
          ...(translatedQuery ? { translatedQuery } : {}),
          results,
          error,
        }
        state.categoryQuery = query
        state.categoryResults = results
      },
      invalidateCategoryAttributeLoad: () => {
        requestSequence.categoryAttributeLoad += 1
        state.categoryAttributeLoading = false
        state.categoryAttributeError = ''
      },
      persistActiveTargetListingFields: (extra = {}) => {
        Object.assign(targetRecord(), extra)
        syncPublishProjection()
      },
      syncActivePublishTarget: () => syncPublishProjection(),
      persistCurrentDraftForPublish: async () => {
        targetRecord()
        syncPublishProjection()
        await runtime.persistCurrentDraftForPublish()
        return draft.value
      },
    }
    const categoryPort: WorkflowCategoryActionsPort = {
      ...port,
      setError: (message) => {
        state.error = message
        if (message && attached()) runtime.setError(message, `draft:${draftId}:category`)
      },
    }
    const precheckPort: WorkflowPublishPrecheckActionsPort = {
      ...port,
      setError: (message) => {
        state.error = message
        if (message && attached()) runtime.setError(message, `draft:${draftId}:precheck`)
      },
    }
    const actions = {
      ...createWorkflowCategoryActions(categoryPort),
      ...createWorkflowPublishPrecheckActions(precheckPort),
    }
    const savedPrecheck = target.value.lastPrecheck
    if (savedPrecheck && Object.keys(savedPrecheck).length) {
      state.precheck = normalizePublishPrecheck(savedPrecheck, {
        requireLayeredScopes: target.value.platform === 'mercadolibre',
        expectedMarkets: target.value.sitesToSell,
      })
    }
    const stopWatching = watch(() => {
      // 无有效预检或预览时直接短路，避免大草稿（含百余 SKU 核价快照）在初始化和日常编辑时做全量序列化。
      if (!attached() || (!state.precheck && !state.payloadPreview)) return ''
      const value = draft.value
      return JSON.stringify({
        title: value.title, globalTitle: value.globalTitle, description: value.description,
        language: value.language,
        skuItems: value.skuItems.map((row) => projectSkuForPrecheckFingerprint(row, key)),
        grouping: value.grouping, images: value.images, videoAssetIds: value.videoAssetIds,
        pricing: projectPricingForFingerprint(value.pricing, key),
        saleTerms: identity.platform === 'mercadolibre' ? value.saleTerms : undefined,
        guaranteePeriod: identity.platform === 'yandex' ? value.guaranteePeriod : undefined,
        allowGtinExemption: identity.platform === 'mercadolibre' ? value.allowGtinExemption : undefined,
        categoryId: value.categoryId, descriptionCategoryId: value.descriptionCategoryId,
        categoryPath: value.categoryPath, attributes: value.attributes,
        listingCurrency: target.value.listingCurrency, currencyFingerprint: target.value.currencyFingerprint,
        sitesToSell: target.value.sitesToSell,
      })
    }, (next, prev) => {
      if (!prev || !next) return
      state.precheck = null
      state.payloadPreview = null
    }, { flush: 'sync' })

    async function execute<T>(operation: () => T | Promise<T>) {
      if (!attached()) return
      state.busy = true
      try {
        return await operation()
      } catch (error) {
        if (attached()) port.setError(error instanceof Error ? error.message : '目标市场操作失败。')
      } finally {
        syncPublishProjection()
        state.busy = false
      }
    }

    /** 仅锁定当前目标市场（state.busy），三平台可真正并行搜索、匹配、加载属性与预检。 */
    async function run<T>(operation: () => T | Promise<T>) {
      if (state.busy || !attached()) return
      return await execute(operation)
    }

    return reactive({
      key,
      draft,
      target,
      state,
      actions,
      run,
      execute,
      attached,
      dispose: () => { disposed = true; stopWatching() },
    })
  }

  watch(() => runtime.currentDraft.value.draftId, () => {
    editors.forEach((editor) => editor.dispose())
    editors.clear()
  }, { flush: 'sync' })

  return computed(() => {
    const targets = runtime.currentPublishTargets.value
    const keys = new Set(targets.map(runtime.targetSiteKey))
    for (const [key, editor] of editors) {
      if (!keys.has(key)) { editor.dispose(); editors.delete(key) }
    }
    return targets.map((target) => {
      const key = runtime.targetSiteKey(target)
      if (!editors.has(key)) editors.set(key, createEditor(target))
      return editors.get(key)!
    })
  })
}

export type DraftTargetEditorsRef = ReturnType<typeof createDraftTargetEditors>
