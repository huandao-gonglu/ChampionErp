<script setup lang="ts">
import { focusTab, tabState } from '@/utils/tabNavigation'
import { modelOperationReason } from '@/utils/desktop'
import type { DesktopImageSetAction } from '@/utils/desktopHandoff'
import { computed, inject, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { routerKey } from 'vue-router'
import {
  PhArrowCounterClockwise,
  PhArrowLeft,
  PhArrowRight,
  PhArrowSquareOut,
  PhArrowsLeftRight,
  PhEye,
  PhImages,
  PhMagnifyingGlassPlus,
  PhWarningCircle,
} from '@phosphor-icons/vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { filterUnresolvedMissingSkuGroups, handleImageFallback, imageFallbackUrl, imageOriginalUrl, imagePreviewUrl, imageThumbUrl, type SkuImageAssignment } from '@/utils/draftImages'
import type { DraftDetail, DraftImageRef, ImageAsset } from '@/types/workflow'
import type { ImageSetCommonStrategy, ImageSetPlan, SkuVisualSpec } from '@/api/draftImages'
import { fetchImagePresets, type ImageStylePreset } from '@/api/imagePresets'
import type { DraftImageWorkbenchController } from '@/composables/useDraftImageWorkbench'

export type ImageSetDialogScope = 'all' | 'common' | 'sku' | 'missing_only'

const props = defineProps<{
  open: boolean
  initialScope?: ImageSetDialogScope
  draft: DraftDetail
  images: ImageAsset[]
  referenceIds: string[]
  controller: DraftImageWorkbenchController
  loading?: boolean
  skus?: SkuImageAssignment[]
}>()
const emit = defineEmits<{ close: [] }>()
const router = inject(routerKey, null)

const QUICK_PROMPT_CHIPS = [
  '去掉全部装饰文字与角标',
  '整体偏暖浅米色棚拍光',
  '突出材质细节与真实质感',
  '首图严格纯白底，副图再加简短卖点',
] as const

const BUILTIN_PRESET_LABELS: Record<string, string> = {
  clean_white_ecom: '极简白底高转化',
  yandex_vertical_info: '俄语竖版卖点信息图',
  studio_premium: '柔和影棚高级质感',
  lifestyle_scene: '自然生活场景风',
}

const strategyOptions: Array<{ value: ImageSetCommonStrategy; label: string; hint: string }> = [
  { value: 'preset_slots', label: '按模板固定槽位直出', hint: '按当前风格预设配置的固定主图与副图槽位自动编排（默认）' },
  { value: 'redraw_each', label: '按原图 1 对 1 换风', hint: '保留所选参考原图的视角与卖点分工，逐张统一换风并本地化文字' },
]

const scope = ref<ImageSetDialogScope>('all')
const commonStrategy = ref<ImageSetCommonStrategy>('preset_slots')
const strategyTouched = ref(false)
const countTouched = ref(false)
const presets = ref<ImageStylePreset[]>([])
const defaultPresetMap = ref<Record<string, string>>({})
const presetId = ref('')
const count = ref(6)
const prompt = ref('')
const sourceIds = ref<string[]>([])
const skuSourceIds = ref<string[]>([])
const missingFactKeys = ref<string[]>([])
const ambiguousChecked = reactive<Record<string, boolean>>({})
const ambiguousDesc = reactive<Record<string, string>>({})
const ambiguousRefId = reactive<Record<string, string>>({})
const plan = ref<ImageSetPlan | null>(null)
const planVersion = ref('')
const planningNew = ref(false)
const chosen = ref<string[]>([])
const selectionTouched = ref(false)
const planFormRef = ref<HTMLFormElement | null>(null)

const busy = computed(() => props.loading || props.controller.busy.value)
const batch = computed(() => props.controller.batch.value)
const skuInspection = computed(() => props.controller.skuInspection?.value || null)
const resultPlan = computed(() => (planningNew.value ? null : batch.value?.image_set))
const byId = computed(() => new Map(props.images.map(image => [image.id, image])))
const candidates = computed(() =>
  props.referenceIds.map(id => byId.value.get(id)).filter((image): image is ImageAsset => Boolean(image)),
)
const selectedPreset = computed(() => presets.value.find(item => item.id === presetId.value) || presets.value[0] || null)
const presetSlots = computed(() => selectedPreset.value?.slots || [])
const maxSlotCount = computed(() => Math.min(8, Math.max(2, presetSlots.value.length || 6)))
const slotCountOptions = computed(() => Array.from({ length: maxSlotCount.value - 1 }, (_, idx) => idx + 2))
const activeSlots = computed(() => presetSlots.value.slice(0, commonPlannedCount.value))

const skuGroups = computed(() => {
  const groups = new Map<string, SkuImageAssignment[]>()
  for (const sku of props.skus || []) {
    if (!sku.selected || !sku.imageAssetId) continue
    const groupKey = sku.bundleKey ? `${sku.imageAssetId}|bundle:${sku.bundleKey}` : sku.imageAssetId
    groups.set(groupKey, [...(groups.get(groupKey) || []), sku])
  }
  return [...groups].map(([groupKey, skus]) => ({
    groupKey,
    assetId: skus[0]!.imageAssetId,
    isBundle: Boolean(skus[0]!.isBundle),
    skus,
    image: byId.value.get(skus[0]!.imageAssetId),
  }))
})
const availableSkuGroups = computed(() => skuGroups.value.filter(group => group.image))
const missingWithFacts = computed(() =>
  filterUnresolvedMissingSkuGroups(skuInspection.value?.missing_with_facts, props.draft, props.skus || [], byId.value),
)
const missingNeedsFacts = computed(() =>
  filterUnresolvedMissingSkuGroups(skuInspection.value?.missing_needs_visual_fact, props.draft, props.skus || [], byId.value),
)
const missingGroupTotal = computed(() => missingWithFacts.value.length + missingNeedsFacts.value.length)
const hasMissingTargets = computed(() => missingGroupTotal.value > 0)
const hasAnySkuTargets = computed(() => availableSkuGroups.value.length > 0 || hasMissingTargets.value)

const includeCommon = computed(() => scope.value === 'all' || scope.value === 'common')
const includeBoundSku = computed(() => scope.value === 'all' || scope.value === 'sku')
const includeMissingSku = computed(() => scope.value === 'all' || scope.value === 'sku' || scope.value === 'missing_only')

const scopeOptions = computed(() => {
  const base: Array<{ value: ImageSetDialogScope; label: string; disabled: boolean }> = [
    { value: 'all', label: '全部生成', disabled: !hasAnySkuTargets.value || !candidates.value.length },
    { value: 'common', label: '只生成共用主图', disabled: !candidates.value.length },
    { value: 'sku', label: '只生成 SKU 图', disabled: !hasAnySkuTargets.value },
  ]
  if (hasMissingTargets.value) {
    base.push({ value: 'missing_only', label: `仅补画缺图 SKU (${missingGroupTotal.value})`, disabled: false })
  }
  return base
})

const selectedGroups = computed(() =>
  includeBoundSku.value ? availableSkuGroups.value.filter(group => skuSourceIds.value.includes(group.groupKey)) : [],
)
const selectedMissingFactGroups = computed(() =>
  includeMissingSku.value ? missingWithFacts.value.filter(group => missingFactKeys.value.includes(group.group_key)) : [],
)
const selectedAmbiguousSpecs = computed<SkuVisualSpec[]>(() => {
  if (!includeMissingSku.value) return []
  const specs: SkuVisualSpec[] = []
  for (const group of missingNeedsFacts.value) {
    if (!ambiguousChecked[group.group_key]) continue
    const desc = (ambiguousDesc[group.group_key] || '').trim()
    const refId = ambiguousRefId[group.group_key] || group.candidate_reference_ids[0] || candidates.value[0]?.id || ''
    if (desc.length >= 2 && refId) {
      specs.push({ sku_ids: [...group.sku_ids], reference_image_ids: [refId], visual_description: desc })
    }
  }
  return specs
})
const hasIncompleteAmbiguous = computed(
  () =>
    includeMissingSku.value &&
    missingNeedsFacts.value.some(group => {
      if (!ambiguousChecked[group.group_key]) return false
      const desc = (ambiguousDesc[group.group_key] || '').trim()
      const refId = ambiguousRefId[group.group_key] || group.candidate_reference_ids[0] || candidates.value[0]?.id || ''
      return desc.length < 2 || !refId
    }),
)

const selectedSkuIds = computed(() => [
  ...selectedGroups.value.flatMap(group => group.skus.map(sku => sku.skuId)),
  ...selectedMissingFactGroups.value.flatMap(group => group.sku_ids),
])
const commonPlannedCount = computed(() => {
  if (!includeCommon.value) return 0
  if (commonStrategy.value === 'preset_slots') {
    const safeCount = Number.isFinite(count.value) ? count.value : maxSlotCount.value
    return Math.min(Math.max(2, safeCount), maxSlotCount.value)
  }
  return Math.min(sourceIds.value.length, 8)
})
const missingPlannedCount = computed(() => selectedMissingFactGroups.value.length + selectedAmbiguousSpecs.value.length)
const total = computed(() => commonPlannedCount.value + selectedGroups.value.length + missingPlannedCount.value)

const commonIsOneToOne = computed(() => {
  const planValue = resultPlan.value
  if (!planValue) return false
  if (planValue.common_strategy === 'redraw_each') return true
  if (planValue.common_strategy === 'preset_slots') return false
  // 兼容历史批次与自定义方案：仅当全部共用页都严格绑定 1 张互不重复的原图时才视为 1 对 1。
  const commonPages = planValue.pages.filter(page => page.scope !== 'sku')
  if (!commonPages.length) return false
  if (!commonPages.every(page => (page.source_image_ids || []).length === 1)) return false
  return new Set(commonPages.map(page => page.source_image_ids[0])).size === commonPages.length
})

const results = computed(
  () =>
    resultPlan.value?.pages.map(page => {
      const item = batch.value?.items.find(item => item.source_id === page.key)
      const asset = item?.status === 'success' ? byId.value.get(item.result_asset_ids?.[0] || '') : undefined
      const seenRef = new Set<string>()
      const refAssets = (page.source_image_ids || [])
        .filter(id => {
          if (!id || seenRef.has(id)) return false
          seenRef.add(id)
          return true
        })
        .map(id => byId.value.get(id))
        .filter((candidate): candidate is ImageAsset => Boolean(candidate))
      const refAsset = refAssets[0] || (page.scope !== 'sku' ? byId.value.get(props.referenceIds[0] || '') : undefined)
      const isOneToOne = page.scope === 'sku'
        ? page.sku_source_mode !== 'synthesized' && refAssets.length === 1
        : commonIsOneToOne.value && refAssets.length === 1
      const assetMissing = Boolean(item?.status === 'success' && !asset && batch.value?.terminal && !busy.value)
      return {
        page,
        item,
        asset,
        assetMissing,
        refAsset,
        refAssets: refAssets.length ? refAssets : (refAsset ? [refAsset] : []),
        isOneToOne,
      }
    }) || [],
)
const hasOneToOneResults = computed(() => results.value.some(result => result.isOneToOne && result.refAsset))
const hasNonOneToOneResults = computed(() => results.value.some(result => !result.isOneToOne))
const globalOriginalAssets = computed<ImageAsset[]>(() => {
  const seen = new Set<string>()
  const list: ImageAsset[] = []
  const push = (asset?: ImageAsset) => {
    if (!asset || seen.has(asset.id)) return
    seen.add(asset.id)
    list.push(asset)
  }
  for (const result of results.value) {
    if (result.isOneToOne) continue
    for (const ref of result.refAssets) push(ref)
  }
  for (const id of props.referenceIds) {
    push(byId.value.get(id))
  }
  return list
})
const showGlobalOriginals = ref(false)
const globalOriginalPreview = ref<ImageAsset | null>(null)
const resultCompareHint = computed(() => {
  if (hasOneToOneResults.value && hasNonOneToOneResults.value) {
    return '1 对 1 页面支持单卡按住「查看原图」，非 1 对 1 页面请用上方全局「查看原图」'
  }
  if (hasNonOneToOneResults.value) {
    return '非 1 对 1 生成 · 可点上方全局「查看原图」对照全部原图，或点卡片查看本页参考素材'
  }
  return '点击图片可站内并排对照 · 按住「查看原图」快速切换'
})
// 单卡按住查看原图：严格只作用于当前按住的那一张卡片，松开或失焦立即恢复生成图。
const holdingOriginalPageKey = ref('')
function isHoldingOriginal(pageKey: string) {
  return holdingOriginalPageKey.value === pageKey
}
function startHoldOriginal(pageKey: string, event?: PointerEvent) {
  if (event && typeof event.button === 'number' && event.button !== 0) return
  holdingOriginalPageKey.value = pageKey
}
function stopHoldOriginal(pageKey?: string) {
  if (!pageKey || holdingOriginalPageKey.value === pageKey) {
    holdingOriginalPageKey.value = ''
  }
}
function handleGlobalPointerRelease() {
  if (holdingOriginalPageKey.value) holdingOriginalPageKey.value = ''
}
const selectedRefs = computed<DraftImageRef[]>(() =>
  chosen.value
    .flatMap(key => {
      const result = results.value.find(result => result.page.key === key)
      return result?.asset && result.page.scope !== 'sku'
        ? [{ assetId: result.asset.id, role: result.page.role, order: 0, label: result.page.title }]
        : []
    })
    .map((ref, order) => ({ ...ref, order, role: order === 0 ? 'main' : ref.role === 'main' ? 'detail' : ref.role })),
)
const selectedSkuKeys = computed(() =>
  chosen.value.filter(key => results.value.some(result => result.page.key === key && result.page.scope === 'sku' && result.asset)),
)
const commonOrder = computed(() =>
  chosen.value.filter(key => results.value.some(result => result.page.key === key && result.page.scope !== 'sku')),
)
const selectedCount = computed(() => selectedRefs.value.length + selectedSkuKeys.value.length)
const failedPageKeys = computed(() => results.value.filter(result => result.item?.status === 'failed').map(result => result.page.key))

type ResultFilter = 'all' | 'common' | 'sku_bound' | 'sku_synthesized' | 'failed'
const resultFilter = ref<ResultFilter>('all')
const comparePageKey = ref('')
const compareMode = ref<'side' | 'single'>('side')

const commonResultsCount = computed(() => results.value.filter(result => result.page.scope !== 'sku').length)
const boundSkuResultsCount = computed(() => results.value.filter(result => result.page.scope === 'sku' && result.page.sku_source_mode !== 'synthesized').length)
const synthesizedSkuResultsCount = computed(() => results.value.filter(result => result.page.scope === 'sku' && result.page.sku_source_mode === 'synthesized').length)

const resultFilterTabs = computed<Array<{ value: ResultFilter; label: string; count: number; tone?: 'warning' | 'danger' }>>(() => {
  const tabs: Array<{ value: ResultFilter; label: string; count: number; tone?: 'warning' | 'danger' }> = [
    { value: 'all', label: '全部', count: results.value.length },
  ]
  if (commonResultsCount.value > 0) tabs.push({ value: 'common', label: '共用主图', count: commonResultsCount.value })
  if (boundSkuResultsCount.value > 0) tabs.push({ value: 'sku_bound', label: 'SKU 换风', count: boundSkuResultsCount.value })
  if (synthesizedSkuResultsCount.value > 0) tabs.push({ value: 'sku_synthesized', label: 'SKU 缺图合成', count: synthesizedSkuResultsCount.value, tone: 'warning' })
  if (failedPageKeys.value.length > 0) tabs.push({ value: 'failed', label: '失败项', count: failedPageKeys.value.length, tone: 'danger' })
  return tabs
})

const filteredResults = computed(() => {
  if (resultFilter.value === 'common') return results.value.filter(result => result.page.scope !== 'sku')
  if (resultFilter.value === 'sku_bound') return results.value.filter(result => result.page.scope === 'sku' && result.page.sku_source_mode !== 'synthesized')
  if (resultFilter.value === 'sku_synthesized') return results.value.filter(result => result.page.scope === 'sku' && result.page.sku_source_mode === 'synthesized')
  if (resultFilter.value === 'failed') return results.value.filter(result => result.item?.status === 'failed')
  return results.value
})

const adoptedCommonItems = computed(() =>
  commonOrder.value
    .map(key => results.value.find(result => result.page.key === key))
    .filter((result): result is (typeof results.value)[number] => Boolean(result?.asset)),
)

const compareResult = computed(() => results.value.find(result => result.page.key === comparePageKey.value) || null)
const compareRefIndex = ref(0)
const activeCompareRef = computed(() => {
  const list = compareResult.value?.refAssets || []
  return list[compareRefIndex.value] || list[0] || compareResult.value?.refAsset || null
})
const batchProgressPercent = computed(() => {
  const totalCount = batch.value?.total || 0
  if (!totalCount) return 0
  return Math.min(100, Math.round(((batch.value?.completed || 0) / totalCount) * 100))
})

function openCompare(pageKey: string, preferSide = true) {
  const target = results.value.find(result => result.page.key === pageKey)
  if (!target?.asset) return
  comparePageKey.value = pageKey
  compareRefIndex.value = 0
  compareMode.value = preferSide && target.refAssets.length > 0 ? 'side' : 'single'
}
function selectCompareRef(index: number) {
  compareRefIndex.value = index
}

const stageLabel = computed(() => {
  if (resultPlan.value) return batch.value?.terminal ? `生成结束 · ${batch.value.success}/${batch.value.total} 成功` : '正在生成套图'
  if (plan.value) return '预览微调 · 确认后生成'
  return '预设直出 · 零规划等待'
})

function ratioLabel(ratio: string) {
  return ratio === 'auto' ? '自适应比例' : ratio
}

function summarizePlanMeta(target: ImageSetPlan | null | undefined) {
  if (!target) return null
  const rawPresetId = String(target.preset_id || '').trim()
  const matchedPreset = rawPresetId ? presets.value.find(item => item.id === rawPresetId) : null
  const presetLabel = matchedPreset?.name || (rawPresetId ? BUILTIN_PRESET_LABELS[rawPresetId] || rawPresetId : '')
  const hasCommon = target.pages.some(page => page.scope !== 'sku')
  const hasSku = target.pages.some(page => page.scope === 'sku')
  let strategyLabel = ''
  if (target.mode === 'custom_plan') {
    strategyLabel = '自定义方案'
  } else if (target.common_strategy === 'preset_slots') {
    strategyLabel = '固定槽位直出'
  } else if (target.common_strategy === 'redraw_each') {
    strategyLabel = '原图 1 对 1 换风'
  } else if (!hasCommon && hasSku) {
    strategyLabel = '仅 SKU 图'
  }
  const ratio = target.aspect_ratio && target.aspect_ratio !== 'auto' ? target.aspect_ratio : ''
  const mainTextLabel = target.allow_main_image_text
    ? '主图含组合文案'
    : (typeof target.allow_main_image_text === 'boolean' && (presetLabel || strategyLabel || ratio) ? '主图纯实物' : '')
  const userPrompt = String(target.user_prompt || '').trim()
  return {
    presetLabel,
    strategyLabel,
    ratio,
    mainTextLabel,
    userPrompt,
    hasBadges: Boolean(presetLabel || strategyLabel || ratio || mainTextLabel),
  }
}

const resultPlanMeta = computed(() => summarizePlanMeta(resultPlan.value))
const previewPlanMeta = computed(() => summarizePlanMeta(plan.value))

function presetPreviewKind(id: string): 'white' | 'info' | 'studio' | 'scene' {
  if (id === 'clean_white_ecom') return 'white'
  if (id === 'yandex_vertical_info') return 'info'
  if (id === 'studio_premium') return 'studio'
  if (id === 'lifestyle_scene') return 'scene'
  return 'info'
}

function ambiguousCandidates(candidateIds: string[]): ImageAsset[] {
  const ids = candidateIds.length ? candidateIds : props.referenceIds
  const seen = new Set<string>()
  const list: ImageAsset[] = []
  for (const id of ids) {
    if (seen.has(id)) continue
    seen.add(id)
    const asset = byId.value.get(id)
    if (asset) list.push(asset)
  }
  return list
}

function appendPromptChip(chip: string) {
  const currentText = prompt.value.trim()
  if (currentText.includes(chip)) return
  prompt.value = currentText ? `${currentText}；${chip}` : chip
}

function openPresetSettings() {
  if (!router) return
  emit('close')
  void router.push('/settings?settings_section=image_presets')
}

function targetLabel(page: ImageSetPlan['pages'][number]) {
  if (page.scope !== 'sku') return '共用图'
  const prefix = page.sku_source_mode === 'synthesized' ? 'SKU 合成图' : 'SKU 图'
  return `${prefix} · ${(page.sku_ids || []).map(id => props.skus?.find(sku => sku.skuId === id)?.name || id).join('、')}`
}

function syncPresetDefaults(preset: ImageStylePreset | null) {
  if (!preset) return
  const nextMax = Math.min(8, Math.max(2, preset.slots.length || 6))
  if (!strategyTouched.value) {
    commonStrategy.value = preset.default_common_strategy || 'preset_slots'
  }
  if (!countTouched.value || count.value > nextMax) {
    count.value = nextMax
  }
}

async function loadPresets() {
  try {
    const view = await fetchImagePresets()
    presets.value = view.presets
    defaultPresetMap.value = view.default_preset_by_platform
    const platformDefault = view.default_preset_by_platform[props.draft.platform] || view.presets[0]?.id || ''
    if (!presetId.value || !view.presets.some(item => item.id === presetId.value)) {
      presetId.value = platformDefault
    }
    syncPresetDefaults(selectedPreset.value)
  } catch {
    // 预设读取失败时仍允许后端自动回退默认内置预设。
  }
}

watch(selectedPreset, preset => {
  syncPresetDefaults(preset)
})

onMounted(() => {
  void loadPresets()
  if (typeof window !== 'undefined') {
    window.addEventListener('pointerup', handleGlobalPointerRelease)
    window.addEventListener('pointercancel', handleGlobalPointerRelease)
    window.addEventListener('blur', handleGlobalPointerRelease)
  }
})

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('pointerup', handleGlobalPointerRelease)
    window.removeEventListener('pointercancel', handleGlobalPointerRelease)
    window.removeEventListener('blur', handleGlobalPointerRelease)
  }
})

watch(
  () => props.open,
  open => {
    if (!open) {
      holdingOriginalPageKey.value = ''
      comparePageKey.value = ''
      showGlobalOriginals.value = false
      globalOriginalPreview.value = null
      return
    }
    if (open) {
      if (!presets.value.length) void loadPresets()
      if (props.initialScope === 'missing_only' && hasMissingTargets.value) {
        planningNew.value = Boolean(batch.value?.image_set)
        plan.value = null
        resetSelection('missing_only')
      } else if (!plan.value) {
        resetSelection(props.initialScope)
      }
    }
  },
  { immediate: true },
)
watch(
  () => props.draft.draftId,
  () => {
    plan.value = null
    prompt.value = ''
    planningNew.value = false
    chosen.value = []
    resultFilter.value = 'all'
    comparePageKey.value = ''
    showGlobalOriginals.value = false
    globalOriginalPreview.value = null
  },
)
watch(
  () => props.draft.platform,
  platform => {
    const next = defaultPresetMap.value[platform]
    if (next) presetId.value = next
  },
)
watch(
  () => batch.value?.conversation_id,
  () => {
    if (batch.value?.image_set) {
      planningNew.value = false
      plan.value = null
      chosen.value = []
      selectionTouched.value = false
      resultFilter.value = 'all'
      comparePageKey.value = ''
    }
  },
)
watch(resultFilterTabs, tabs => {
  if (!tabs.some(tab => tab.value === resultFilter.value)) {
    resultFilter.value = 'all'
  }
})
watch(skuInspection, () => {
  if (!plan.value && props.open) syncMissingDefaults()
})
watch(missingWithFacts, groups => {
  const valid = new Set(groups.map(group => group.group_key))
  missingFactKeys.value = missingFactKeys.value.filter(key => valid.has(key))
})
watch(
  results,
  values => {
    // 完成项按方案顺序加入候选；用户随后可以取消采用或调整顺序。
    chosen.value = selectionTouched.value
      ? chosen.value.filter(key => values.some(value => value.page.key === key && value.asset))
      : values.filter(value => value.asset).map(value => value.page.key)
  },
  { immediate: true },
)

const generateReason = computed(() => modelOperationReason('image.translate'))
const canPrepare = computed(
  () =>
    !busy.value &&
    !hasIncompleteAmbiguous.value &&
    (!includeCommon.value || (sourceIds.value.length > 0 && sourceIds.value.length <= 12)) &&
    (!includeBoundSku.value && !includeMissingSku.value
      ? true
      : selectedGroups.value.length + selectedMissingFactGroups.value.length + selectedAmbiguousSpecs.value.length > 0) &&
    total.value > 0,
)

function syncMissingDefaults() {
  missingFactKeys.value = missingWithFacts.value.map(group => group.group_key)
  for (const group of missingNeedsFacts.value) {
    if (!ambiguousRefId[group.group_key]) {
      ambiguousRefId[group.group_key] = group.candidate_reference_ids[0] || candidates.value[0]?.id || ''
    }
  }
}

function resetSelection(preferredScope?: ImageSetDialogScope) {
  strategyTouched.value = false
  countTouched.value = false
  syncPresetDefaults(selectedPreset.value)
  sourceIds.value = candidates.value.slice(0, 8).map(image => image.id)
  skuSourceIds.value = availableSkuGroups.value.map(group => group.groupKey)
  syncMissingDefaults()
  if (preferredScope === 'missing_only' && hasMissingTargets.value) {
    scope.value = 'missing_only'
  } else if (preferredScope === 'common' && candidates.value.length) {
    scope.value = 'common'
  } else if (preferredScope === 'sku' && hasAnySkuTargets.value) {
    scope.value = 'sku'
  } else {
    scope.value = !hasAnySkuTargets.value ? 'common' : candidates.value.length ? 'all' : 'sku'
  }
}

function newPlan() {
  planningNew.value = true
  plan.value = null
  resetSelection()
}

async function prepare(directGenerate = false) {
  if (!canPrepare.value) return
  if (directGenerate && generateReason.value) return
  const commonCount = includeCommon.value ? commonPlannedCount.value : undefined
  const result = await props.controller.planSet(
    includeCommon.value ? [...sourceIds.value] : [],
    commonCount,
    prompt.value.trim(),
    selectedSkuIds.value,
    {
      presetId: presetId.value || undefined,
      commonStrategy: commonStrategy.value,
      skuVisualSpecs: selectedAmbiguousSpecs.value,
    },
  )
  if (!result) return
  if (directGenerate) {
    await props.controller.generateSet(result.plan, result.updated_at)
    return
  }
  plan.value = result.plan
  planVersion.value = result.updated_at
}

function submitPlanForm() {
  if (!plan.value || busy.value || generateReason.value) return
  if (planFormRef.value && !planFormRef.value.checkValidity()) {
    planFormRef.value.reportValidity()
    return
  }
  void props.controller.generateSet(plan.value, planVersion.value)
}

function move(key: string, step: number) {
  const from = commonOrder.value.indexOf(key)
  const to = from + step
  if (from < 0 || to < 0 || to >= commonOrder.value.length) return
  selectionTouched.value = true
  const target = commonOrder.value[to]
  const sourceIndex = chosen.value.indexOf(key)
  const targetIndex = chosen.value.indexOf(target)
  chosen.value.splice(sourceIndex, 1)
  chosen.value.splice(targetIndex, 0, key)
}
function toggle(key: string, checked: boolean) {
  selectionTouched.value = true
  chosen.value = checked ? [...chosen.value, key] : chosen.value.filter(value => value !== key)
}
function applySelection() {
  if (selectedSkuKeys.value.length) void props.controller.applySet(selectedRefs.value, selectedSkuKeys.value)
  else void props.controller.applySet(selectedRefs.value)
}
function restoreAction(action: DesktopImageSetAction) {
  if (action.plan && batch.value?.conversation_id !== action.requestId) {
    planningNew.value = true
    plan.value = JSON.parse(JSON.stringify(action.plan)) as ImageSetPlan
    planVersion.value = props.draft.updatedAt
  } else {
    planningNew.value = false
    plan.value = null
  }
}
defineExpose({ restoreAction })
</script>

<template>
  <section
    v-if="open"
    class="space-y-5"
    aria-label="生成套图"
    data-testid="image-set-dialog"
  >
    <header class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent-200 bg-white px-4 py-3 shadow-sm dark:border-dark-700 dark:bg-dark-900">
      <div class="flex min-w-0 flex-wrap items-center gap-2.5">
        <button
          type="button"
          data-testid="image-set-back"
          class="btn btn-outline !min-h-9 shrink-0 !rounded-xl !px-3 !py-1.5 text-sm"
          @click="emit('close')"
        >
          <PhArrowLeft :size="15" aria-hidden="true" />返回图片列表
        </button>
        <span class="h-5 w-px shrink-0 bg-accent-200 dark:bg-dark-700" aria-hidden="true" />
        <h3 class="text-base font-bold text-accent-950 dark:text-white">生成套图</h3>
        <span class="status-badge">{{ draft.platform || '通用' }} · {{ draft.language }}</span>
        <span class="status-badge" data-tone="success">{{ stageLabel }}</span>
      </div>
      <div class="flex shrink-0 items-center gap-2">
        <button v-if="planningNew && batch?.image_set" class="btn btn-outline btn-sm" type="button" :disabled="busy" @click="planningNew = false">返回上次套图</button>
      </div>
    </header>

    <div class="space-y-5">
      <p v-if="generateReason" role="status" class="rounded-lg border border-warning-200 bg-warning-50 px-3 py-2 text-xs text-warning-800 dark:border-warning-500/30 dark:bg-warning-500/10 dark:text-warning-200">{{ generateReason }}</p>
      <p v-if="controller.notice.value" role="status" class="rounded-lg border border-accent-200 bg-accent-50 px-3 py-2.5 text-sm dark:border-dark-700 dark:bg-dark-800">{{ controller.notice.value }}</p>

      <!-- 状态 ③：结果验收与合成图基准对照（方案 A：分区筛选 + 全画幅卡片 + 悬浮基准角标 + 顺序胶片条） -->
      <template v-if="resultPlan">
        <!-- 顶部结果摘要与实时进度条 -->
        <div class="space-y-2.5 rounded-xl border border-accent-200 bg-accent-50 px-4 py-3 dark:border-dark-700 dark:bg-dark-800/70">
          <div class="flex flex-wrap items-start justify-between gap-3">
            <div class="min-w-0 flex-1 space-y-1.5">
              <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
                <p role="status" class="text-sm font-semibold text-accent-950 dark:text-white">
                  {{ batch?.terminal ? '生成结束' : '正在生成套图' }} · {{ batch?.completed }} / {{ batch?.total }} 张<span v-if="batch?.failed" class="text-danger-600 dark:text-danger-300"> · {{ batch.failed }} 张未完成</span>
                </p>
                <div v-if="resultPlanMeta?.hasBadges" data-testid="image-set-result-meta" class="flex flex-wrap items-center gap-1.5">
                  <span v-if="resultPlanMeta.presetLabel" class="status-badge" data-tone="info">模板：{{ resultPlanMeta.presetLabel }}</span>
                  <span v-if="resultPlanMeta.strategyLabel" class="status-badge">{{ resultPlanMeta.strategyLabel }}</span>
                  <span v-if="resultPlanMeta.ratio" class="status-badge">{{ resultPlanMeta.ratio }}</span>
                  <span v-if="resultPlanMeta.mainTextLabel" class="status-badge" :data-tone="resultPlan?.allow_main_image_text ? 'info' : undefined">{{ resultPlanMeta.mainTextLabel }}</span>
                </div>
              </div>
              <p v-if="resultPlanMeta?.userPrompt" data-testid="image-set-result-user-prompt" class="truncate text-xs text-accent-700 dark:text-accent-200" :title="resultPlanMeta.userPrompt">
                补充要求：{{ resultPlanMeta.userPrompt }}
              </p>
              <p class="muted truncate text-xs" :title="resultPlan.style">统一风格：{{ resultPlan.style }}</p>
            </div>
            <div class="flex shrink-0 flex-wrap gap-2">
              <button
                v-if="hasNonOneToOneResults && globalOriginalAssets.length"
                data-testid="toggle-global-originals"
                type="button"
                class="btn btn-outline btn-sm"
                :class="showGlobalOriginals ? 'border-primary-500 bg-primary-50 text-primary-700 dark:border-primary-400 dark:bg-primary-500/20 dark:text-primary-200' : ''"
                :aria-expanded="showGlobalOriginals"
                @click="showGlobalOriginals = !showGlobalOriginals"
              >
                <PhImages :size="14" aria-hidden="true" />{{ showGlobalOriginals ? '收起原图' : `查看原图（${globalOriginalAssets.length}）` }}
              </button>
              <button
                v-if="batch?.terminal && failedPageKeys.length"
                data-testid="retry-all-failed-pages"
                class="btn btn-primary btn-sm"
                type="button"
                :disabled="busy || !!generateReason"
                @click="controller.generateSet(undefined, draft.updatedAt, failedPageKeys)"
              >
                重试全部失败项（{{ failedPageKeys.length }}）
              </button>
              <button class="btn btn-outline btn-sm" type="button" :disabled="busy" @click="newPlan">新建套图</button>
            </div>
          </div>
          <div v-if="batch && !batch.terminal" class="h-1.5 w-full overflow-hidden rounded-full bg-accent-200 dark:bg-dark-700" aria-hidden="true">
            <div class="h-full rounded-full bg-primary-600 transition-all duration-300" :style="{ width: `${batchProgressPercent}%` }" />
          </div>
        </div>

        <!-- 全局原图参考面板（非 1 对 1 生成时展开，与下方套图同屏对照） -->
        <section
          v-if="hasNonOneToOneResults && showGlobalOriginals && globalOriginalAssets.length"
          data-testid="global-originals-panel"
          aria-label="全局原图参考"
          class="space-y-2.5 rounded-xl border border-primary-200 bg-primary-50/40 p-3 dark:border-primary-500/30 dark:bg-primary-500/10"
        >
          <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div class="flex items-center gap-2">
              <span class="font-semibold text-accent-950 dark:text-white">全局原图参考（{{ globalOriginalAssets.length }} 张）</span>
              <span class="muted text-xs">非 1 对 1 生成按多张参考素材重新构图；点击任意原图可放大核对细节</span>
            </div>
            <button type="button" class="text-xs font-medium text-accent-600 hover:underline dark:text-accent-300" @click="showGlobalOriginals = false">
              收起
            </button>
          </div>
          <div class="flex items-center gap-2.5 overflow-x-auto pb-1">
            <button
              v-for="(asset, idx) in globalOriginalAssets"
              :key="asset.id"
              type="button"
              data-testid="global-original-thumb"
              :aria-label="`放大查看全局原图 ${idx + 1}`"
              class="group relative size-20 shrink-0 overflow-hidden rounded-lg border border-accent-200 bg-white p-1 transition hover:border-primary-500 dark:border-dark-700 dark:bg-dark-900"
              @click="globalOriginalPreview = asset"
            >
              <img :src="imageThumbUrl(asset)" loading="lazy" decoding="async" referrerpolicy="no-referrer" :alt="`原图 ${idx + 1}`" class="h-full w-full object-contain transition-transform group-hover:scale-105" @error="handleImageFallback($event, imageFallbackUrl(asset, 'thumb'))" />
              <span class="pointer-events-none absolute left-1 top-1 rounded-sm bg-accent-950/75 px-1 py-0.5 text-caption font-semibold leading-none text-white">
                {{ idx === 0 ? '原图 #1' : `#${idx + 1}` }}
              </span>
            </button>
          </div>
        </section>

        <!-- 分区筛选条 -->
        <div class="flex flex-wrap items-center justify-between gap-2.5">
          <div
            v-if="resultFilterTabs.length > 2"
            data-testid="result-filter-tabs"
            class="inline-flex flex-wrap items-center gap-1 rounded-lg border border-accent-200 bg-accent-50 p-0.5 text-xs dark:border-dark-700 dark:bg-dark-800"
            role="tablist"
            aria-label="套图结果分类筛选"
            @keydown="focusTab"
          >
            <button
              v-for="tab in resultFilterTabs"
              :key="tab.value"
              type="button"
              role="tab"
              v-bind="tabState(resultFilter === tab.value)"
              class="rounded-md px-2.5 py-1 transition"
              :class="resultFilter === tab.value
                ? 'bg-primary-600 font-semibold text-white shadow-sm'
                : tab.tone === 'danger'
                  ? 'text-danger-600 hover:text-danger-700 dark:text-danger-300'
                  : tab.tone === 'warning'
                    ? 'text-warning-700 hover:text-warning-800 dark:text-warning-300'
                    : 'text-accent-600 hover:text-accent-950 dark:text-accent-300 dark:hover:text-white'"
              @click="resultFilter = tab.value"
            >
              {{ tab.label }} ({{ tab.count }})
            </button>
          </div>
          <p class="muted ml-auto text-xs">{{ resultCompareHint }}</p>
        </div>

        <!-- 全画幅结果卡片网格 -->
        <div class="grid gap-3.5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          <article
            v-for="result in filteredResults"
            :key="result.page.key"
            class="group flex min-w-0 flex-col justify-between overflow-hidden rounded-2xl border bg-white transition dark:bg-dark-900"
            :class="chosen.includes(result.page.key)
              ? 'border-primary-500 ring-2 ring-primary-200/80 dark:border-primary-500 dark:ring-primary-500/30'
              : 'border-accent-200 hover:border-accent-300 dark:border-dark-700 dark:hover:border-dark-600'"
            :data-set-page="result.page.key"
          >
            <div>
              <!-- 统一 1:1 全画幅主图区（合成 SKU 图用右下角悬浮基准缩略角标，不再挤压主图） -->
              <div
                class="relative aspect-square bg-accent-50 dark:bg-dark-800"
                :data-testid="result.page.sku_source_mode === 'synthesized' ? 'synthesized-comparison' : undefined"
              >
                <button
                  v-if="result.asset"
                  type="button"
                  :aria-label="`查看套图 ${result.page.title}`"
                  class="block h-full w-full overflow-hidden p-1.5 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary-500"
                  @click="openCompare(result.page.key, true)"
                >
                  <img
                    :src="imagePreviewUrl(result.isOneToOne && isHoldingOriginal(result.page.key) && result.refAsset ? result.refAsset : result.asset)"
                    loading="lazy"
                    decoding="async"
                    referrerpolicy="no-referrer"
                    :alt="result.isOneToOne && isHoldingOriginal(result.page.key) && result.refAsset ? `${result.page.title} 原图` : result.page.title"
                    class="h-full w-full object-contain transition-transform duration-200 group-hover:scale-[1.02]"
                    @error="handleImageFallback($event, imageFallbackUrl(result.isOneToOne && isHoldingOriginal(result.page.key) && result.refAsset ? result.refAsset : result.asset, 'preview'))"
                  />
                </button>
                <div
                  v-else
                  class="flex h-full flex-col items-center justify-center gap-2 p-4 text-center"
                >
                  <PhWarningCircle
                    v-if="result.item?.status === 'failed' || result.item?.outcome_unknown || result.assetMissing"
                    :size="22"
                    class="text-danger-500 dark:text-danger-300"
                    aria-hidden="true"
                  />
                  <span
                    class="status-badge"
                    :data-tone="result.item?.status === 'failed' || result.assetMissing ? 'danger' : result.item?.outcome_unknown ? 'warning' : 'info'"
                  >
                    {{ result.item?.outcome_unknown ? '结果待核对' : result.item?.status === 'failed' ? '生成失败' : result.item?.status === 'running' ? '生成中…' : result.assetMissing ? '结果素材缺失' : result.item?.status === 'success' ? '正在读取结果…' : '等待生成' }}
                  </span>
                  <p v-if="result.item?.status === 'failed' && result.item.error" class="line-clamp-3 text-xs text-accent-600 dark:text-accent-300">
                    {{ result.item.error }}
                  </p>
                  <p v-else-if="result.assetMissing" class="text-xs text-accent-600 dark:text-accent-300">
                    该结果已不在商品素材池中，可重做此图。
                  </p>
                  <button
                    v-if="result.item?.status === 'failed'"
                    type="button"
                    class="btn btn-primary btn-xs mt-1"
                    :disabled="busy || !!generateReason"
                    @click="controller.generateSet(undefined, draft.updatedAt, [result.page.key])"
                  >
                    重试此图
                  </button>
                </div>

                <!-- 左上角：采用勾选框 + 共用图采用顺序徽标 -->
                <div v-if="result.asset" class="absolute left-2 top-2 flex items-center gap-1.5">
                  <label class="grid size-6 cursor-pointer place-items-center rounded-lg border border-accent-200/90 bg-white/95 shadow-sm backdrop-blur-sm transition hover:border-primary-400 dark:border-dark-600 dark:bg-dark-900/90">
                    <input
                      type="checkbox"
                      class="size-3.5 cursor-pointer accent-primary-600"
                      :checked="chosen.includes(result.page.key)"
                      :disabled="busy"
                      :aria-label="`采用 ${result.page.title}`"
                      @change="toggle(result.page.key, ($event.target as HTMLInputElement).checked)"
                    />
                  </label>
                  <span
                    v-if="result.page.scope !== 'sku' && commonOrder.includes(result.page.key)"
                    class="rounded-sm px-1.5 py-0.5 text-caption font-semibold leading-tight shadow-sm"
                    :class="commonOrder.indexOf(result.page.key) === 0 ? 'bg-primary-600 text-white' : 'bg-accent-950/70 text-white'"
                  >
                    {{ commonOrder.indexOf(result.page.key) === 0 ? '主图 #1' : `#${commonOrder.indexOf(result.page.key) + 1}` }}
                  </span>
                </div>

                <!-- 右上角：按住原图标记 / 合成图核对徽标 -->
                <span
                  v-if="result.asset && result.isOneToOne && isHoldingOriginal(result.page.key) && result.refAsset"
                  data-testid="holding-original-badge"
                  class="pointer-events-none absolute right-2 top-2 rounded-sm bg-accent-950/85 px-2 py-0.5 text-caption font-semibold text-white shadow-sm"
                >
                  原图
                </span>
                <span
                  v-else-if="result.page.sku_source_mode === 'synthesized'"
                  class="pointer-events-none absolute right-2 top-2 status-badge shadow-sm"
                  data-tone="warning"
                >
                  <span class="status-dot" aria-hidden="true" />
                  由基准图按规格合成
                </span>

                <!-- 合成 SKU 图专属：右下角悬浮基准图画中画（点击直达并排对照灯箱） -->
                <button
                  v-if="result.page.sku_source_mode === 'synthesized' && result.refAsset && !isHoldingOriginal(result.page.key)"
                  type="button"
                  data-testid="synthesized-ref-pip"
                  class="absolute bottom-2 right-2 size-14 overflow-hidden rounded-lg border-2 border-warning-400 bg-white p-0.5 shadow-md transition-transform hover:scale-105 dark:border-warning-400 dark:bg-dark-900"
                  :disabled="!result.asset"
                  title="点击并排放大核对参考基准图"
                  :aria-label="`对照基准参考图 ${result.page.title}`"
                  @click="openCompare(result.page.key, true)"
                >
                  <img
                    :src="imageThumbUrl(result.refAsset)"
                    loading="lazy"
                    decoding="async"
                    referrerpolicy="no-referrer"
                    alt="基准参考图"
                    class="h-full w-full object-contain"
                    @error="handleImageFallback($event, imageFallbackUrl(result.refAsset, 'thumb'))"
                  />
                  <span class="pointer-events-none absolute inset-x-0 bottom-0 bg-warning-800 text-center text-caption font-semibold leading-tight text-white">
                    参考基准
                  </span>
                </button>
              </div>

              <!-- 卡片信息区 -->
              <div class="space-y-1.5 p-2.5">
                <div class="min-w-0">
                  <p class="truncate text-xs font-semibold text-accent-950 dark:text-white" :title="result.page.title">{{ result.page.title }}</p>
                  <p class="mt-0.5 truncate text-caption text-accent-500 dark:text-accent-400" :title="targetLabel(result.page)">{{ targetLabel(result.page) }}</p>
                </div>
                <p
                  v-if="result.page.sku_source_mode === 'synthesized' && result.page.visual_description"
                  class="line-clamp-2 rounded-md border border-warning-200/80 bg-warning-50/75 px-2 py-1 text-caption text-accent-700 dark:border-warning-500/30 dark:bg-warning-500/10 dark:text-accent-200"
                  :title="`依据事实：${result.page.visual_description}`"
                >
                  依据事实：{{ result.page.visual_description }}
                </p>
              </div>
            </div>

            <!-- 精简底部操作行：仅 1 对 1 生成提供单卡按住「查看原图」 -->
            <div class="flex items-center justify-between gap-1.5 border-t border-accent-100 px-2.5 py-2 dark:border-dark-800">
              <div class="flex items-center gap-1">
                <button
                  v-if="result.asset && result.isOneToOne && result.refAsset"
                  type="button"
                  data-testid="hold-view-original"
                  :data-page-key="result.page.key"
                  class="btn btn-outline btn-xs select-none touch-none !px-2"
                  :class="isHoldingOriginal(result.page.key) ? 'border-primary-500 bg-primary-50 text-primary-700 dark:border-primary-400 dark:bg-primary-500/20 dark:text-primary-200' : ''"
                  :aria-label="`按住查看 ${result.page.title} 原图`"
                  :aria-pressed="isHoldingOriginal(result.page.key)"
                  title="按住查看对应原图，松开恢复生成图"
                  @pointerdown="startHoldOriginal(result.page.key, $event)"
                  @pointerup="stopHoldOriginal(result.page.key)"
                  @pointercancel="stopHoldOriginal(result.page.key)"
                  @pointerleave="stopHoldOriginal(result.page.key)"
                  @keydown.space.prevent="startHoldOriginal(result.page.key)"
                  @keydown.enter.prevent="startHoldOriginal(result.page.key)"
                  @keyup.space="stopHoldOriginal(result.page.key)"
                  @keyup.enter="stopHoldOriginal(result.page.key)"
                  @blur="stopHoldOriginal(result.page.key)"
                >
                  <PhEye :size="12" aria-hidden="true" />查看原图
                </button>
                <button
                  v-if="result.asset"
                  type="button"
                  data-testid="open-compare-lightbox"
                  class="btn btn-outline btn-xs !px-2"
                  :aria-label="`对照放大 ${result.page.title}`"
                  @click="openCompare(result.page.key, true)"
                >
                  <PhArrowsLeftRight v-if="result.refAssets.length" :size="12" aria-hidden="true" />
                  <PhMagnifyingGlassPlus v-else :size="12" aria-hidden="true" />
                  {{ result.refAssets.length ? '对照' : '放大' }}
                </button>
              </div>
              <button
                class="btn btn-outline btn-xs !px-2"
                type="button"
                :disabled="busy || !!generateReason"
                :aria-label="`重做 ${result.page.title}`"
                @click="controller.generateSet(undefined, draft.updatedAt, [result.page.key])"
              >
                <PhArrowCounterClockwise :size="12" aria-hidden="true" />重做此图
              </button>
            </div>
          </article>
        </div>

        <!-- 底部可视化采用顺序胶片条（Filmstrip） -->
        <div
          v-if="selectedRefs.length"
          data-testid="adoption-filmstrip"
          class="space-y-2.5 rounded-xl border border-accent-200 bg-accent-50/80 p-3 text-xs dark:border-dark-700 dark:bg-dark-800/70"
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <p class="font-semibold text-accent-900 dark:text-white">
              采用顺序：{{ selectedRefs.map((image, index) => `${index + 1}. ${image.label}`).join(' → ') }}
            </p>
            <span class="muted text-xs">第 1 张作为共用主图，点击箭头微调顺序</span>
          </div>
          <div class="flex items-center gap-2 overflow-x-auto pb-0.5">
            <div
              v-for="(item, index) in adoptedCommonItems"
              :key="item.page.key"
              class="flex shrink-0 items-center gap-2 rounded-lg border bg-white p-1.5 pr-2 dark:bg-dark-900"
              :class="index === 0 ? 'border-primary-500 ring-1 ring-primary-200 dark:ring-primary-500/30' : 'border-accent-200 dark:border-dark-700'"
            >
              <button
                type="button"
                class="size-10 shrink-0 overflow-hidden rounded border border-accent-200 bg-accent-50 p-0.5 dark:border-dark-700 dark:bg-dark-800"
                :aria-label="`预览已选顺序第 ${index + 1} 张 ${item.page.title}`"
                @click="openCompare(item.page.key, true)"
              >
                <img
                  v-if="item.asset"
                  :src="imageThumbUrl(item.asset)"
                  loading="lazy"
                  decoding="async"
                  referrerpolicy="no-referrer"
                  :alt="item.page.title"
                  class="h-full w-full object-contain"
                  @error="handleImageFallback($event, imageFallbackUrl(item.asset, 'thumb'))"
                />
              </button>
              <div class="min-w-0 max-w-24">
                <p class="text-caption font-bold leading-tight" :class="index === 0 ? 'text-primary-700 dark:text-primary-300' : 'text-accent-600 dark:text-accent-300'">
                  {{ index === 0 ? '主图 #1' : `#${index + 1}` }}
                </p>
                <p class="truncate text-caption text-accent-700 dark:text-accent-200" :title="item.page.title">{{ item.page.title }}</p>
              </div>
              <div class="flex items-center gap-0.5 pl-0.5">
                <button
                  class="btn btn-outline btn-xs !min-h-6 !px-1.5"
                  type="button"
                  :disabled="busy || index === 0"
                  :aria-label="`前移 ${item.page.title}`"
                  title="调整采用顺序：前移一位（第 1 张将作为主图）"
                  @click="move(item.page.key, -1)"
                >
                  <PhArrowLeft :size="11" aria-hidden="true" />
                </button>
                <button
                  class="btn btn-outline btn-xs !min-h-6 !px-1.5"
                  type="button"
                  :disabled="busy || index === adoptedCommonItems.length - 1"
                  :aria-label="`后移 ${item.page.title}`"
                  title="调整采用顺序：后移一位"
                  @click="move(item.page.key, 1)"
                >
                  <PhArrowRight :size="11" aria-hidden="true" />
                </button>
              </div>
            </div>
          </div>
          <p class="muted text-caption">请核对商品颜色、结构和文案是否准确，是否适用于当前各 SKU。</p>
        </div>
        <p v-if="selectedSkuKeys.length" class="muted text-xs">采用 {{ selectedSkuKeys.length }} 张 SKU 图，更新对应规格；未采用或生成失败的规格继续使用当前图片。</p>
      </template>

      <!-- 状态 ②：预览 / 微调方案 -->
      <form v-else-if="plan" ref="planFormRef" class="space-y-4" @submit.prevent="submitPlanForm">
        <div
          v-if="previewPlanMeta?.hasBadges"
          data-testid="image-set-preview-meta"
          class="flex flex-wrap items-center gap-1.5 rounded-xl border border-accent-200 bg-accent-50 px-3.5 py-2 text-xs dark:border-dark-700 dark:bg-dark-800/70"
        >
          <span v-if="previewPlanMeta.presetLabel" class="status-badge" data-tone="info">模板：{{ previewPlanMeta.presetLabel }}</span>
          <span v-if="previewPlanMeta.strategyLabel" class="status-badge">{{ previewPlanMeta.strategyLabel }}</span>
          <span v-if="previewPlanMeta.ratio" class="status-badge">{{ previewPlanMeta.ratio }}</span>
          <span v-if="previewPlanMeta.mainTextLabel" class="status-badge" :data-tone="plan?.allow_main_image_text ? 'info' : undefined">{{ previewPlanMeta.mainTextLabel }}</span>
        </div>
        <div class="grid gap-3 sm:grid-cols-2">
          <label class="block text-xs font-semibold text-accent-700 dark:text-accent-200">
            统一视觉风格
            <textarea v-model="plan.style" class="input mt-1.5 text-sm" rows="3" maxlength="2000" required :disabled="busy" />
          </label>
          <label class="block text-xs font-semibold text-accent-700 dark:text-accent-200">
            用户补充 / 覆写要求（可选）
            <textarea v-model="plan.user_prompt" class="input mt-1.5 text-sm" rows="3" maxlength="4000" placeholder="可补充或覆盖色调、构图与文案要求" :disabled="busy" />
          </label>
        </div>
        <div class="space-y-3">
          <article
            v-for="(page, index) in plan.pages"
            :key="page.key"
            class="grid gap-3.5 rounded-2xl border border-accent-200 bg-accent-50/40 p-3.5 sm:grid-cols-[5.5rem_1fr] dark:border-dark-700 dark:bg-dark-800/40"
          >
            <div class="space-y-1.5">
              <div class="flex flex-wrap gap-1.5">
                <img
                  v-for="id in page.source_image_ids"
                  :key="id"
                  :src="byId.has(id) ? imageThumbUrl(byId.get(id)!) : ''"
                  loading="lazy"
                  decoding="async"
                  referrerpolicy="no-referrer"
                  alt="本页参考素材"
                  class="aspect-square w-full rounded-lg border border-accent-200 bg-white object-contain p-0.5 dark:border-dark-700 dark:bg-dark-900"
                  @error="byId.has(id) && handleImageFallback($event, imageFallbackUrl(byId.get(id)!, 'thumb'))"
                />
              </div>
              <p class="text-center text-xs text-accent-500 dark:text-accent-400">参考素材</p>
            </div>
            <div class="space-y-2.5">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-xs font-semibold">第 {{ index + 1 }} 张</span>
                <span class="status-badge" :data-tone="page.sku_source_mode === 'synthesized' ? 'warning' : 'info'">{{ targetLabel(page) }}{{ page.role === 'main' ? ' · 主图' : '' }}</span>
              </div>
              <label class="block text-xs font-medium text-accent-600 dark:text-accent-300">
                页面标题
                <input v-model="page.title" class="input mt-1 text-sm" maxlength="100" required :disabled="busy" />
              </label>
              <label class="block text-xs font-medium text-accent-600 dark:text-accent-300">
                设计内容
                <textarea v-model="page.prompt" class="input mt-1 text-sm" rows="2" maxlength="4000" required :disabled="busy" />
              </label>
              <label v-if="page.sku_source_mode === 'synthesized'" class="block text-xs font-medium text-warning-700 dark:text-warning-200">
                缺图 SKU 外观事实描述（必填）
                <textarea v-model="page.visual_description" class="input mt-1 text-sm" rows="2" maxlength="2000" required :disabled="busy" />
              </label>
            </div>
          </article>
        </div>
      </form>

      <!-- 状态 ①：配置与预设直出 -->
      <form v-else class="space-y-5" @submit.prevent="prepare(false)">
        <fieldset :disabled="busy" class="space-y-5">
          <!-- 1. 可视化风格预设卡片网格 -->
          <section v-if="presets.length" class="space-y-2.5">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h4 class="text-sm font-semibold text-accent-950 dark:text-white">1. 选择视觉风格预设</h4>
              <button
                v-if="router"
                type="button"
                class="text-xs font-medium text-primary-700 hover:underline dark:text-primary-300"
                @click="openPresetSettings"
              >
                管理 / 自定义预设 →
              </button>
            </div>
            <div class="grid gap-2.5 sm:grid-cols-2" role="radiogroup" aria-label="视觉风格预设">
              <button
                v-for="preset in presets"
                :key="preset.id"
                type="button"
                role="radio"
                :aria-checked="presetId === preset.id"
                data-testid="image-preset-card"
                :data-preset-id="preset.id"
                class="flex items-start gap-3 rounded-xl border p-3 text-left transition"
                :class="presetId === preset.id ? 'border-primary-500 bg-primary-50/70 ring-1 ring-primary-400 dark:border-primary-500 dark:bg-primary-500/10' : 'border-accent-200 bg-white hover:border-primary-300 dark:border-dark-700 dark:bg-dark-900 dark:hover:border-primary-500/50'"
                @click="presetId = preset.id; strategyTouched = false; countTouched = false; syncPresetDefaults(preset)"
              >
                <svg viewBox="0 0 64 48" class="h-11 w-14 shrink-0 rounded border border-accent-200 bg-accent-50 dark:border-dark-700 dark:bg-dark-800" aria-hidden="true">
                  <template v-if="presetPreviewKind(preset.id) === 'white'">
                    <rect x="23" y="9" width="18" height="28" rx="3" class="fill-primary-500/25 stroke-primary-600" stroke-width="1.5" />
                    <ellipse cx="32" cy="41" rx="12" ry="2" class="fill-accent-400/30" />
                  </template>
                  <template v-else-if="presetPreviewKind(preset.id) === 'info'">
                    <rect x="7" y="8" width="22" height="32" rx="3" class="fill-primary-500/25 stroke-primary-600" stroke-width="1.3" />
                    <rect x="33" y="9" width="23" height="7" rx="2" class="fill-accent-400/45" />
                    <rect x="33" y="20" width="18" height="5" rx="1.5" class="fill-accent-400/30" />
                    <rect x="33" y="29" width="23" height="10" rx="2" class="fill-primary-500/20" />
                  </template>
                  <template v-else-if="presetPreviewKind(preset.id) === 'studio'">
                    <circle cx="32" cy="14" r="15" class="fill-accent-400/15" />
                    <rect x="23" y="10" width="18" height="26" rx="4" class="fill-accent-500/40" />
                    <rect x="14" y="36" width="36" height="5" rx="2" class="fill-accent-400/25" />
                  </template>
                  <template v-else>
                    <rect x="0" y="31" width="64" height="17" class="fill-accent-400/15" />
                    <circle cx="50" cy="12" r="6" class="fill-warning-400/40" />
                    <rect x="23" y="13" width="16" height="24" rx="3" class="fill-info-500/35" />
                  </template>
                </svg>
                <div class="min-w-0 flex-1 space-y-1">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <span class="truncate text-xs font-semibold text-accent-950 dark:text-white">{{ preset.name }}</span>
                    <span class="status-badge">{{ ratioLabel(preset.aspect_ratio) }}</span>
                    <span v-if="preset.allow_main_image_text" class="status-badge" data-tone="info">主图含组合文案</span>
                    <span v-if="defaultPresetMap[draft.platform] === preset.id" class="status-badge" data-tone="success">平台默认</span>
                  </div>
                  <p class="line-clamp-2 text-xs leading-relaxed text-accent-500 dark:text-accent-300">{{ preset.description || preset.style_prompt }}</p>
                </div>
              </button>
            </div>
          </section>

          <!-- 2. 用户补充 / 覆写要求 + 快捷标签 -->
          <section class="space-y-2">
            <label class="block text-sm font-semibold text-accent-950 dark:text-white">
              2. 补充或修改要求
              <span class="ml-1 text-xs font-normal text-accent-500 dark:text-accent-400">（可选，优先覆盖预设风格；商品外观事实自动保持一致）</span>
              <textarea
                v-model="prompt"
                class="input mt-2 text-sm font-normal"
                rows="2"
                maxlength="4000"
                placeholder="例如：整体偏暖浅米色棚拍光，去掉全部装饰文字，突出不锈钢拉丝质感。"
              />
            </label>
            <div class="flex flex-wrap items-center gap-1.5">
              <span class="text-xs text-accent-500 dark:text-accent-400">快捷追加：</span>
              <button
                v-for="chip in QUICK_PROMPT_CHIPS"
                :key="chip"
                type="button"
                class="rounded-md border border-accent-200 bg-accent-50 px-2 py-0.5 text-xs text-accent-600 transition hover:border-primary-400 hover:text-accent-950 dark:border-dark-700 dark:bg-dark-800 dark:text-accent-300 dark:hover:text-white"
                @click="appendPromptChip(chip)"
              >
                + {{ chip }}
              </button>
            </div>
          </section>

          <!-- 3. 生成范围与目标 -->
          <section class="space-y-4 border-t border-accent-200 pt-4 dark:border-dark-700">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h4 class="text-sm font-semibold text-accent-950 dark:text-white">3. 生成范围与目标</h4>
              <div class="inline-flex flex-wrap gap-1 rounded-lg border border-accent-200 bg-accent-50 p-0.5 dark:border-dark-700 dark:bg-dark-800">
                <label
                  v-for="option in scopeOptions"
                  :key="option.value"
                  class="cursor-pointer rounded-md px-2.5 py-1 text-xs transition"
                  :class="[
                    scope === option.value ? 'bg-white font-semibold text-accent-950 shadow-sm dark:bg-dark-900 dark:text-white' : 'text-accent-600 hover:text-accent-950 dark:text-accent-300',
                    option.disabled ? 'cursor-not-allowed opacity-45' : '',
                  ]"
                >
                  <input
                    v-model="scope"
                    type="radio"
                    name="image-set-scope"
                    class="sr-only"
                    :value="option.value"
                    :disabled="option.disabled"
                  />
                  {{ option.label }}
                </label>
              </div>
            </div>

            <p v-if="!hasAnySkuTargets" class="muted text-xs">当前草稿已启用的 SKU 没有可用的图片或可补画规格。</p>

            <!-- 共用图配置 -->
            <fieldset v-if="includeCommon" class="space-y-3 rounded-xl border border-accent-200 bg-accent-50/50 p-3.5 dark:border-dark-700 dark:bg-dark-800/40">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <legend class="text-xs font-semibold text-accent-950 dark:text-white">共用主图参考素材（已选 {{ sourceIds.length }} / {{ candidates.length }}）</legend>
              </div>
              <div class="grid gap-2 sm:grid-cols-2">
                <label
                  v-for="item in strategyOptions"
                  :key="item.value"
                  class="flex cursor-pointer items-start gap-2 rounded-lg border p-2.5 text-xs transition"
                  :class="commonStrategy === item.value ? 'border-primary-500 bg-white dark:border-primary-500 dark:bg-dark-900' : 'border-accent-200 bg-white/70 dark:border-dark-700 dark:bg-dark-900/60'"
                >
                  <input v-model="commonStrategy" type="radio" name="image-set-common-strategy" :value="item.value" class="mt-0.5 accent-primary-600" @change="strategyTouched = true" />
                  <span>
                    <strong class="block font-semibold text-accent-950 dark:text-white">{{ item.label }}</strong>
                    <span class="muted mt-0.5 block text-xs">{{ item.hint }}</span>
                  </span>
                </label>
              </div>
              <div v-if="commonStrategy === 'preset_slots'" class="space-y-2 rounded-lg border border-accent-200 bg-white p-2.5 text-xs dark:border-dark-700 dark:bg-dark-900">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <span class="font-semibold text-accent-900 dark:text-white">将按当前模板槽位生成（{{ commonPlannedCount }} / {{ maxSlotCount }} 张）</span>
                  <label class="inline-flex items-center gap-1.5 text-xs font-medium text-accent-600 dark:text-accent-300">
                    <span>生成张数</span>
                    <select v-model.number="count" data-testid="image-set-count" class="input w-24 py-1 text-xs" @change="countTouched = true">
                      <option v-for="number in slotCountOptions" :key="number" :value="number">{{ number }} 张</option>
                    </select>
                  </label>
                </div>
                <div v-if="activeSlots.length" class="flex flex-wrap gap-1.5" data-testid="active-preset-slots">
                  <span v-for="(slot, idx) in activeSlots" :key="slot.key" class="status-badge">
                    {{ idx + 1 }}. {{ slot.title }}
                  </span>
                </div>
              </div>
              <div class="grid grid-cols-3 gap-2.5 sm:grid-cols-5">
                <label
                  v-for="image in candidates"
                  :key="image.id"
                  class="relative cursor-pointer rounded-lg border bg-white p-1 transition dark:bg-dark-900"
                  :class="sourceIds.includes(image.id) ? 'border-primary-500 ring-1 ring-primary-300' : 'border-accent-200 opacity-65 hover:opacity-100 dark:border-dark-700'"
                >
                  <img :src="imageThumbUrl(image)" loading="lazy" decoding="async" referrerpolicy="no-referrer" alt="套图参考素材" class="aspect-square w-full object-contain" @error="handleImageFallback($event, imageFallbackUrl(image, 'thumb'))" />
                  <input v-model="sourceIds" type="checkbox" :value="image.id" :aria-label="`套图参考 ${image.id}`" class="absolute left-2 top-2 h-4 w-4 accent-primary-600" />
                </label>
              </div>
            </fieldset>

            <!-- 已有原图 SKU -->
            <div v-if="includeBoundSku && skuGroups.length" class="space-y-2.5 rounded-xl border border-accent-200 p-3.5 dark:border-dark-700">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <p class="text-xs font-semibold text-accent-950 dark:text-white">已有原图 SKU（已选 {{ selectedGroups.length }} / {{ skuGroups.length }} 组）</p>
                <span class="muted text-xs">共用同一原图的 SKU 自动合并生成一次</span>
              </div>
              <div class="grid max-h-60 grid-cols-1 gap-2.5 overflow-y-auto sm:grid-cols-2">
                <label
                  v-for="group in skuGroups"
                  :key="group.groupKey"
                  class="flex cursor-pointer items-center gap-3 rounded-lg border p-2 text-xs transition"
                  :class="skuSourceIds.includes(group.groupKey) ? 'border-primary-400 bg-primary-50/40 dark:border-primary-500/60 dark:bg-primary-500/10' : 'border-accent-200 dark:border-dark-700'"
                >
                  <input v-model="skuSourceIds" type="checkbox" class="h-4 w-4 accent-primary-600" :value="group.groupKey" :disabled="!group.image" :aria-label="`生成 SKU 图 ${group.assetId}`" />
                  <img v-if="group.image" :src="imageThumbUrl(group.image)" loading="lazy" decoding="async" referrerpolicy="no-referrer" alt="SKU 原图" class="h-12 w-12 shrink-0 rounded border border-accent-200 bg-white object-contain dark:border-dark-700 dark:bg-dark-900" @error="handleImageFallback($event, imageFallbackUrl(group.image, 'thumb'))" />
                  <span class="min-w-0 flex-1 font-medium text-accent-900 dark:text-white">
                    <span class="line-clamp-2">{{ group.skus.map(sku => sku.name).join('、') }}</span>
                    <span v-if="group.isBundle" class="mt-0.5 inline-block rounded bg-primary-50 px-1 py-0.5 text-caption font-medium text-primary-700 dark:bg-primary-500/15 dark:text-primary-300">组合 SKU</span>
                    <span v-if="!group.image" class="block text-danger-600">素材缺失</span>
                  </span>
                </label>
              </div>
            </div>

            <!-- 缺图 SKU · 规格明确 -->
            <div v-if="includeMissingSku && missingWithFacts.length" class="space-y-2.5 rounded-xl border border-success-200 bg-success-50/50 p-3.5 dark:border-success-500/30 dark:bg-success-500/10">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <p class="text-xs font-semibold text-success-800 dark:text-success-200">缺图 SKU · 规格明确，可按预设自动合成（已选 {{ selectedMissingFactGroups.length }} 组）</p>
                <span class="status-badge" data-tone="success">尺码已去重</span>
              </div>
              <div class="space-y-2">
                <label
                  v-for="group in missingWithFacts"
                  :key="group.group_key"
                  class="flex cursor-pointer items-start gap-2.5 rounded-lg border border-accent-200 bg-white p-2.5 text-xs dark:border-dark-700 dark:bg-dark-900"
                >
                  <input v-model="missingFactKeys" type="checkbox" class="mt-0.5 h-4 w-4 accent-primary-600" :value="group.group_key" :aria-label="`自动合成缺图 SKU ${group.names.join('、')}`" />
                  <span class="min-w-0 flex-1">
                    <strong class="font-semibold text-accent-950 dark:text-white">{{ group.names.join('、') }}</strong>
                    <span class="muted mt-0.5 block text-xs">{{ group.auto_description }}</span>
                  </span>
                </label>
              </div>
            </div>

            <!-- 缺图 SKU · 外观模糊（可视化缩略图基准参考图选择器） -->
            <div v-if="includeMissingSku && missingNeedsFacts.length" class="space-y-3 rounded-xl border border-warning-200 bg-warning-50/60 p-3.5 dark:border-warning-500/30 dark:bg-warning-500/10">
              <p class="text-xs font-semibold text-warning-800 dark:text-warning-200">缺图 SKU · 规格名不足以确认外观（选基准图并补充外观描述后合成，不勾选则安全跳过）</p>
              <div
                v-for="group in missingNeedsFacts"
                :key="group.group_key"
                class="space-y-3 rounded-lg border border-warning-200/80 bg-white p-3 text-xs dark:border-dark-700 dark:bg-dark-900"
              >
                <label class="flex cursor-pointer items-center gap-2 font-semibold text-accent-950 dark:text-white">
                  <input v-model="ambiguousChecked[group.group_key]" type="checkbox" class="h-4 w-4 accent-primary-600" :aria-label="`合成缺图 SKU ${group.names.join('、')}`" />
                  <span>{{ group.names.join('、') }}</span>
                  <span class="status-badge" data-tone="warning">需确认外观</span>
                </label>

                <div v-if="ambiguousChecked[group.group_key]" class="space-y-3 pl-6">
                  <div class="space-y-1.5">
                    <p class="font-medium text-accent-700 dark:text-accent-200">选择基准参考图</p>
                    <div class="flex flex-wrap gap-2" role="group" :aria-label="`基准参考图 ${group.names.join('、')}`">
                      <button
                        v-for="asset in ambiguousCandidates(group.candidate_reference_ids)"
                        :key="asset.id"
                        type="button"
                        data-testid="ambiguous-ref-option"
                        :aria-pressed="ambiguousRefId[group.group_key] === asset.id"
                        :aria-label="`选择基准图 ${asset.id}`"
                        class="relative w-16 rounded-lg border p-1 transition"
                        :class="ambiguousRefId[group.group_key] === asset.id ? 'border-primary-500 bg-primary-50/60 ring-1 ring-primary-400 dark:border-primary-500 dark:bg-primary-500/15' : 'border-accent-200 bg-accent-50 hover:border-primary-300 dark:border-dark-700 dark:bg-dark-800'"
                        @click="ambiguousRefId[group.group_key] = asset.id"
                      >
                        <img :src="imageThumbUrl(asset)" loading="lazy" decoding="async" referrerpolicy="no-referrer" :alt="`基准参考图 ${asset.id}`" class="aspect-square w-full rounded object-contain" @error="handleImageFallback($event, imageFallbackUrl(asset, 'thumb'))" />
                        <span
                          v-if="ambiguousRefId[group.group_key] === asset.id"
                          class="absolute -right-1 -top-1 flex h-4 w-4 items-center justify-center rounded-full bg-primary-600 text-caption font-bold text-white"
                          aria-hidden="true"
                        >✓</span>
                      </button>
                    </div>
                  </div>

                  <label class="block space-y-1">
                    <span class="font-medium text-accent-700 dark:text-accent-200">外观事实描述 <span class="text-danger-600">*</span></span>
                    <input
                      v-model="ambiguousDesc[group.group_key]"
                      type="text"
                      class="input text-xs"
                      maxlength="500"
                      :aria-label="`外观描述 ${group.names.join('、')}`"
                      placeholder="描述颜色、数量或配置，如：深蓝色主体，含 2 个替换刷头"
                    />
                  </label>
                </div>
              </div>
              <p v-if="hasIncompleteAmbiguous" class="text-xs text-warning-700 dark:text-warning-300">已勾选的外观模糊缺图 SKU 需要选定基准图并填写至少 2 字外观描述。</p>
            </div>
          </section>
        </fieldset>
      </form>
    </div>

    <!-- 吸底固定操作栏（始终可见，右侧留白避让悬浮 AI 助手气泡） -->
    <footer class="sticky bottom-0 z-10 rounded-xl border border-accent-200 bg-white/95 px-4 py-3 shadow-sm backdrop-blur-sm dark:border-dark-700 dark:bg-dark-900/95">
      <div v-if="resultPlan" class="flex flex-wrap items-center justify-between gap-3 pr-20">
        <p class="muted text-xs">
          已选采用 {{ selectedCount }} 张<span v-if="selectedRefs.length || selectedSkuKeys.length">（共用 {{ selectedRefs.length }} 张 · SKU {{ selectedSkuKeys.length }} 张）</span>
        </p>
        <div class="flex flex-wrap items-center gap-2">
          <button type="button" class="btn btn-outline btn-sm" @click="emit('close')">关闭</button>
          <button type="button" class="btn btn-primary btn-sm" :disabled="busy || !selectedCount" @click="applySelection">
            {{ selectedSkuKeys.length ? `采用 ${selectedCount} 张并更新图片` : `采用 ${selectedRefs.length} 张并替换共用图` }}
          </button>
        </div>
      </div>

      <div v-else-if="plan" class="flex flex-wrap items-center justify-between gap-3 pr-20">
        <p class="muted text-xs">
          生成 {{ plan.pages.length }} 张新图（共用 {{ plan.pages.filter(page => page.scope !== 'sku').length }} 张，SKU {{ plan.pages.filter(page => page.scope === 'sku').length }} 张），不立即替换当前草稿图片。
        </p>
        <div class="flex flex-wrap items-center gap-2">
          <button class="btn btn-outline btn-sm" type="button" :disabled="busy" @click="plan = null">返回调整</button>
          <button class="btn btn-primary btn-sm" type="button" :disabled="busy || !!generateReason" @click="submitPlanForm">
            {{ busy ? '正在提交…' : `开始生成 ${plan.pages.length} 张` }}
          </button>
        </div>
      </div>

      <div v-else class="flex flex-wrap items-center justify-between gap-3 pr-20">
        <div class="space-y-0.5 text-xs">
          <p class="font-semibold text-accent-950 dark:text-white">
            预计生成 {{ total }} 张图片
            <span class="font-normal text-accent-500 dark:text-accent-400">（共用 {{ commonPlannedCount }} · 有图 SKU {{ selectedGroups.length }} · 缺图合成 {{ missingPlannedCount }}）</span>
          </p>
          <p class="muted text-xs">
            目标语言：{{ draft.language }}<span v-if="selectedPreset"> · 预设：{{ selectedPreset.name }}</span>
          </p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <button type="button" class="btn btn-outline btn-sm" :disabled="!canPrepare" @click="prepare(false)">
            {{ busy ? '正在组装…' : '预览/微调方案' }}
          </button>
          <button type="button" class="btn btn-primary btn-sm" data-testid="direct-generate-set" :disabled="!canPrepare || !!generateReason" @click="prepare(true)">
            {{ busy ? '正在提交…' : `按预设直出 ${total} 张` }}
          </button>
        </div>
      </div>
    </footer>
  </section>

  <!-- 站内并排对照灯箱（替代直接跳出新标签页，支持查看原图/基准图与生成结果细节） -->
  <WorkspaceDialog
    :open="Boolean(compareResult?.asset)"
    :title="compareResult ? `套图对照 · ${compareResult.page.title}` : '套图对照'"
    width="60rem"
    :modal="false"
    :z-index="60"
    @close="comparePageKey = ''"
  >
    <template #header="{ titleId }">
      <div v-if="compareResult?.asset" class="flex min-w-0 flex-wrap items-center gap-2">
        <h3 :id="titleId" class="truncate text-base font-bold text-accent-950 dark:text-white">{{ compareResult.page.title }}</h3>
        <span class="status-badge" :data-tone="compareResult.page.sku_source_mode === 'synthesized' ? 'warning' : 'info'">
          {{ targetLabel(compareResult.page) }}
        </span>
      </div>
      <h3 v-else :id="titleId" class="text-base font-bold text-accent-950 dark:text-white">套图对照</h3>
    </template>

    <div v-if="compareResult?.asset" class="space-y-4" data-testid="image-set-compare-lightbox">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div
          v-if="compareResult.refAsset"
          class="inline-flex rounded-lg border border-accent-200 bg-accent-50 p-0.5 text-xs dark:border-dark-700 dark:bg-dark-800"
        >
          <button
            type="button"
            class="rounded-md px-2.5 py-1 transition"
            :class="compareMode === 'side' ? 'bg-primary-600 font-semibold text-white' : 'text-accent-600 dark:text-accent-300'"
            @click="compareMode = 'side'"
          >
            左右并排对照
          </button>
          <button
            type="button"
            class="rounded-md px-2.5 py-1 transition"
            :class="compareMode === 'single' ? 'bg-primary-600 font-semibold text-white' : 'text-accent-600 dark:text-accent-300'"
            @click="compareMode = 'single'"
          >
            单图放大
          </button>
        </div>
        <a
          :href="imageOriginalUrl(compareResult.asset)"
          target="_blank"
          rel="noopener noreferrer"
          class="btn btn-outline btn-xs ml-auto"
        >
          <PhArrowSquareOut :size="13" aria-hidden="true" />新窗口打开原尺寸
        </a>
      </div>

      <div v-if="compareMode === 'side' && activeCompareRef" class="grid gap-3.5 sm:grid-cols-2">
        <div class="space-y-2">
          <div class="flex items-center justify-between gap-2">
            <p class="text-xs font-semibold text-accent-600 dark:text-accent-300">
              {{ compareResult.page.sku_source_mode === 'synthesized'
                ? '参考基准图'
                : compareResult.isOneToOne
                  ? '处理前原图'
                  : '本页参考素材' }}
              <span v-if="compareResult.refAssets.length > 1" class="font-normal text-accent-500">（{{ compareRefIndex + 1 }} / {{ compareResult.refAssets.length }}）</span>
            </p>
          </div>
          <div class="flex aspect-square items-center justify-center overflow-hidden rounded-xl border border-accent-200 bg-accent-50 p-2 dark:border-dark-700 dark:bg-dark-800">
            <img :src="imageOriginalUrl(activeCompareRef)" decoding="async" referrerpolicy="no-referrer" alt="参考基准图" class="h-full w-full object-contain" @error="handleImageFallback($event, imageFallbackUrl(activeCompareRef, 'preview'))" />
          </div>
          <div
            v-if="compareResult.refAssets.length > 1"
            data-testid="compare-ref-switcher"
            class="flex flex-wrap items-center gap-1.5"
          >
            <button
              v-for="(refItem, rIdx) in compareResult.refAssets"
              :key="refItem.id"
              type="button"
              :aria-pressed="compareRefIndex === rIdx"
              class="flex items-center gap-1.5 rounded-lg border p-1 pr-2 text-caption transition"
              :class="compareRefIndex === rIdx
                ? 'border-primary-500 bg-primary-50 font-semibold text-primary-700 dark:border-primary-400 dark:bg-primary-500/20 dark:text-primary-200'
                : 'border-accent-200 bg-white text-accent-600 hover:border-accent-300 dark:border-dark-700 dark:bg-dark-900 dark:text-accent-300'"
              @click="selectCompareRef(rIdx)"
            >
              <img :src="imageThumbUrl(refItem)" loading="lazy" decoding="async" referrerpolicy="no-referrer" :alt="`参考素材 ${rIdx + 1}`" class="size-7 rounded object-contain bg-accent-50 dark:bg-dark-800" @error="handleImageFallback($event, imageFallbackUrl(refItem, 'thumb'))" />
              <span>参考 {{ rIdx + 1 }}</span>
            </button>
          </div>
        </div>
        <div class="space-y-2">
          <p class="text-xs font-semibold text-primary-700 dark:text-primary-300">新生成结果图</p>
          <div class="flex aspect-square items-center justify-center overflow-hidden rounded-xl border border-primary-400 bg-accent-50 p-2 dark:border-primary-500/60 dark:bg-dark-800">
            <img :src="imageOriginalUrl(compareResult.asset)" decoding="async" referrerpolicy="no-referrer" :alt="compareResult.page.title" class="h-full w-full object-contain" @error="handleImageFallback($event, imageFallbackUrl(compareResult.asset, 'preview'))" />
          </div>
        </div>
      </div>
      <div v-else class="flex items-center justify-center rounded-xl border border-accent-200 bg-accent-50 p-3 dark:border-dark-700 dark:bg-dark-800">
        <img :src="imageOriginalUrl(compareResult.asset)" decoding="async" referrerpolicy="no-referrer" :alt="compareResult.page.title" class="mx-auto max-h-[62dvh] max-w-full object-contain" @error="handleImageFallback($event, imageFallbackUrl(compareResult.asset, 'preview'))" />
      </div>

      <p
        v-if="compareResult.page.visual_description"
        class="rounded-lg border border-warning-200 bg-warning-50/75 px-3 py-2 text-xs text-accent-800 dark:border-warning-500/30 dark:bg-warning-500/10 dark:text-accent-100"
      >
        依据事实：{{ compareResult.page.visual_description }}
      </p>
      <p
        v-else-if="compareResult.page.prompt"
        class="rounded-lg border border-accent-200 bg-accent-50 px-3 py-2 text-xs text-accent-600 dark:border-dark-700 dark:bg-dark-800 dark:text-accent-300"
      >
        设计说明：{{ compareResult.page.prompt }}
      </p>
    </div>

    <template #footer>
      <div v-if="compareResult?.asset" class="flex flex-wrap items-center justify-between gap-3">
        <label class="flex cursor-pointer items-center gap-2 text-xs font-semibold">
          <input
            type="checkbox"
            class="size-4 accent-primary-600"
            :checked="chosen.includes(compareResult.page.key)"
            :disabled="busy"
            @change="toggle(compareResult.page.key, ($event.target as HTMLInputElement).checked)"
          />
          采用此图
        </label>
        <div class="flex items-center gap-2">
          <button
            type="button"
            class="btn btn-outline btn-sm"
            :disabled="busy || !!generateReason"
            @click="controller.generateSet(undefined, draft.updatedAt, [compareResult.page.key]); comparePageKey = ''"
          >
            <PhArrowCounterClockwise :size="14" aria-hidden="true" />重做此图
          </button>
          <button type="button" class="btn btn-primary btn-sm" @click="comparePageKey = ''">完成核对</button>
        </div>
      </div>
    </template>
  </WorkspaceDialog>

  <!-- 全局原图单张放大预览 -->
  <WorkspaceDialog
    :open="Boolean(globalOriginalPreview)"
    title="全局原图预览"
    :modal="false"
    :z-index="60"
    @close="globalOriginalPreview = null"
  >
    <div v-if="globalOriginalPreview" class="flex items-center justify-center rounded-xl border border-accent-200 bg-accent-50 p-3 dark:border-dark-700 dark:bg-dark-800">
      <img
        :src="imageOriginalUrl(globalOriginalPreview)"
        decoding="async"
        referrerpolicy="no-referrer"
        alt="全局原图完整预览"
        @error="handleImageFallback($event, imageFallbackUrl(globalOriginalPreview, 'preview'))"
        class="mx-auto max-h-[68dvh] max-w-full object-contain"
      />
    </div>
  </WorkspaceDialog>
</template>
