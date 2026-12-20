<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { PhImage, PhMagnifyingGlass, PhX } from '@phosphor-icons/vue'
import { fetchDraftBundleSimulation, type BundleSimulationView } from '@/api/bundleSimulations'
import SkuImagePicker from './SkuImagePicker.vue'
import SkuCollapsibleSection from './SkuCollapsibleSection.vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { barcodeAttributes } from '@/utils/barcodePolicy'
import { handleImageFallback, imageFallbackUrl, imageOriginalUrl, imageThumbUrl } from '@/utils/draftImages'
import type { CategorySelection } from '@/types/workflow'
import { useAiPageContext } from '@/composables/useAiPageContext'
import { useDraftSystemUpdate } from '@/composables/useDraftSystemUpdate'
import type { DraftDetail, DraftSku, ImageAsset, ProductSku, UnknownRecord } from '@/types/workflow'

const props = defineProps<{ draft: DraftDetail; skus: ProductSku[]; images?: ImageAsset[]; loading: boolean; categories?: Record<string, CategorySelection | null> }>()
const emit = defineEmits<{ editProduct: [skuId: string]; addBundleSku: []; editBundleSku: [skuId: string] }>()
const runSystemUpdate = useDraftSystemUpdate()
const expanded = ref('')
const searchQuery = ref('')
const preview = ref<{ asset: ImageAsset; name: string } | null>(null)
const failedImages = ref(new Set<string>())
const simulation = ref<BundleSimulationView | null>(null)
const simulationExpanded = ref(false)
const simulationLoading = ref(false)
const packageSourceLabels: Record<string, string> = {
  product_measured: '实测包装',
  product_estimate: '商品估算',
  derived_from_body: '本体派生',
  child_package_reference: '子件包装参考',
  temp_estimate: '临时估算',
  missing: '缺尺寸',
}
let simLoadSeq = 0
async function loadBundleSimulation(draftId: string) {
  const seq = ++simLoadSeq
  if (!draftId) {
    simulation.value = null
    return
  }
  simulationLoading.value = true
  try {
    const data = await fetchDraftBundleSimulation(draftId)
    if (seq === simLoadSeq) {
      simulation.value = data
    }
  } catch {
    if (seq === simLoadSeq) simulation.value = null
  } finally {
    if (seq === simLoadSeq) simulationLoading.value = false
  }
}
const skuById = computed(() => new Map(props.skus.map(sku => [sku.id, sku])))
const imageById = computed(() => new Map((props.images || []).map(image => [image.id, image])))
function skuImageAssetId(row: DraftSku, sku: ProductSku) {
  return String(row.overrides?.image_asset_id ?? sku.image_asset_id ?? '').trim()
}
function skuImageFailureKey(asset: ImageAsset) {
  return `${imageThumbUrl(asset)}|${imageFallbackUrl(asset, 'thumb')}`
}
function onSkuImageError(event: Event, asset: ImageAsset) {
  const img = event.target as HTMLImageElement | null
  const fallback = imageFallbackUrl(asset, 'thumb').trim()
  const currentAttr = img?.getAttribute('src') || ''
  if (img && fallback && img.dataset.fallbackApplied !== fallback && currentAttr !== fallback && img.src !== fallback) {
    handleImageFallback(event, fallback)
    return
  }
  failedImages.value.add(skuImageFailureKey(asset))
}
function skuImageTitle(row: DraftSku) {
  return row.overrides?.image_asset_id !== undefined ? '草稿单独指定的销售图片（点击预览）' : '沿用商品默认图（点击预览）'
}
function skuImagePlaceholder(row: DraftSku, assetId: string) {
  if (assetId) return '图片不可用'
  if (row.overrides?.image_asset_id === '') return '公共图'
  return '未设置图片'
}
function skuImagePlaceholderTitle(row: DraftSku, assetId: string) {
  if (assetId) return '关联图片不可用或已移出图片池，请展开「属性 / 详情」重新选择'
  if (row.overrides?.image_asset_id === '') return '已设为使用公共发布图片'
  return '未设置 SKU 专属图片，发布时使用公共发布图片'
}
function isBundleSku(sku: ProductSku) { return Boolean(sku.bundle_components && sku.bundle_components.length > 0) }
function bundleUnits(sku: ProductSku) { return (sku.bundle_components || []).reduce((sum, item) => sum + (item.quantity || 0), 0) }
function bundleSummary(sku: ProductSku) {
  return (sku.bundle_components || []).map(item => {
    const child = skuById.value.get(item.sku_id)
    return `${child?.name || item.sku_id}×${item.quantity}${child && !child.active ? '(已停用)' : ''}`
  }).join(' + ')
}
function hasInactiveBundleChild(sku: ProductSku) {
  return (sku.bundle_components || []).some(item => {
    const child = skuById.value.get(item.sku_id)
    return !child || !child.active
  })
}
const targetKey = ref('')
const showBarcode = computed(() => {
  const target = props.draft.targetSites.find(item => `${item.platform}:${item.site}`.toLowerCase() === targetKey.value)
  return Boolean(target && barcodeAttributes(target.platform, props.categories?.[targetKey.value]).length)
})
useAiPageContext(() => {
  const target = props.draft.targetSites.find(item => `${item.platform}:${item.site}`.toLowerCase() === targetKey.value)
  return {
    page: 'draft_editor', section: 'skus',
    draft_id: props.draft.draftId || undefined, product_id: props.draft.productId || undefined,
    platform: target?.platform, site: target?.site || undefined,
    sku_id: props.draft.skuItems.some(row => row.sku_id === expanded.value) ? expanded.value : undefined,
  }
}, 10)
watch(() => [props.draft.draftId, props.draft.skuItems, props.skus.map(row => [row.id, row.supplier_stock, row.active])], () => {
  runSystemUpdate('draft', () => {
    for (const sku of props.skus) {
      const row = props.draft.skuItems.find(row => row.sku_id === sku.id)
      if (!sku.active) {
        if (row) row.selected = false
        continue
      }
      const supplierStock = String(sku.supplier_stock ?? '').trim()
      if (!row) {
        props.draft.skuItems.push({ sku_id: sku.id, selected: !isBundleSku(sku), sku: '', title: '', stock: supplierStock, overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} })
      } else if (!String(row.stock ?? '').trim()) {
        row.stock = supplierStock
      }
    }
  })
  if (!props.draft.targetSites.some(target => `${target.platform}:${target.site}`.toLowerCase() === targetKey.value)) {
    targetKey.value = `${props.draft.targetSites[0]?.platform}:${props.draft.targetSites[0]?.site}`.toLowerCase()
  }
}, { immediate: true })
watch(
  () => ({
    draftId: props.draft.draftId,
    overrides: props.draft.skuItems.map(row => [row.sku_id, JSON.stringify(row.pricing_overrides ?? {})] as const),
  }),
  (next, previous) => {
    if (!previous || props.loading || next.draftId !== previous.draftId) return
    const prevMap = new Map(previous.overrides)
    const overrideChanged = next.overrides.some(([skuId, sig]) => prevMap.has(skuId) && prevMap.get(skuId) !== sig)
    if (overrideChanged) {
      for (const row of props.draft.skuItems) row.pricing.applied = false
    }
  },
  { flush: 'sync' },
)
watch(() => props.draft.draftId, (draftId) => {
  searchQuery.value = ''
  preview.value = null
  simulationExpanded.value = false
  void loadBundleSimulation(draftId)
}, { immediate: true })
const statusLabels: Record<string, string> = { published: '已发布', failed: '失败', dispatching: '正在发送', outcome_unknown: '结果待核对', pending_confirmation: '等待平台确认', confirmed: '已确认组合', mismatch: '平台分组不一致', awaiting_remote_confirmation: '组合结果待确认', not_requested: '独立刊登' }
function statusLabel(status: unknown) { return statusLabels[String(status)] || String(status || '等待确认') }
const searchTokens = computed(() => searchQuery.value.trim().toLowerCase().split(/\s+/).filter(Boolean))
const hasSearchFilter = computed(() => searchTokens.value.length > 0)
function skuSearchText(row: DraftSku, sku: ProductSku) {
  const publications = Object.entries(row.publications || {})
  const pubParts = publications.length
    ? publications.flatMap(([key, pub]) => [key, statusLabel(pub.status), pub.external_id, pub.item_id, pub.offer_id, pub.error])
    : ['未发布']
  return [
    sku.name,
    ...Object.entries(sku.options || {}).flat(),
    isBundleSku(sku) ? bundleSummary(sku) : '',
    row.sku,
    row.sku_id,
    sku.master_sku,
    sku.barcode,
    sku.source_sku_id,
    ...pubParts,
  ]
    .filter(value => value != null && value !== '')
    .join(' ')
    .toLowerCase()
}
const pairs = computed(() =>
  props.draft.skuItems
    .map(row => ({ row, sku: skuById.value.get(row.sku_id) }))
    .filter((pair): pair is { row: DraftSku; sku: ProductSku } => Boolean(pair.sku?.active))
    .map(pair => {
      const assetId = skuImageAssetId(pair.row, pair.sku)
      const imageAsset = assetId ? imageById.value.get(assetId) || null : null
      return { ...pair, assetId, imageAsset }
    }),
)
const filteredPairs = computed(() => {
  const tokens = searchTokens.value
  if (!tokens.length) return pairs.value
  return pairs.value.filter(({ row, sku }) => {
    const haystack = skuSearchText(row, sku)
    return tokens.every(token => haystack.includes(token))
  })
})
const selectedCount = computed(() => pairs.value.filter(pair => pair.row.selected).length)
const visibleSelectedCount = computed(() => filteredPairs.value.filter(pair => pair.row.selected).length)
const allSelected = computed(() => filteredPairs.value.length > 0 && visibleSelectedCount.value === filteredPairs.value.length)
const partiallySelected = computed(() => visibleSelectedCount.value > 0 && !allSelected.value)
function setAllSelected(selected: boolean) {
  for (const { row } of pairs.value) row.selected = selected
}
function toggleAllSelected(event: Event) {
  const checked = (event.target as HTMLInputElement).checked
  for (const { row } of filteredPairs.value) row.selected = checked
}
function dimensions(sku: ProductSku) { return sku.package_dimensions }
function fee(row: DraftSku, key: string) { return (row.pricing_overrides?.common as UnknownRecord || {})[key] }
function setFee(row: DraftSku, key: string, value: string) {
  const common = { ...(row.pricing_overrides?.common as UnknownRecord || {}) }
  if (value === '') delete common[key]; else common[key] = value
  row.pricing_overrides = { ...row.pricing_overrides, common }
  row.pricing = {}
}
function targetFee(row: DraftSku) { return ((row.pricing_overrides?.targets as Record<string, UnknownRecord> || {})[targetKey.value] || {}) }
function quoteCurrency(row: DraftSku) { return String(((row.pricing.targets as Record<string, UnknownRecord> || {})[targetKey.value] || {}).listing_currency || '') }
function setTargetFee(row: DraftSku, key: string, value: unknown) {
  const own = { ...targetFee(row) }
  if (value === '' || value == null) delete own[key]; else own[key] = value
  row.pricing_overrides = { ...row.pricing_overrides, targets: { ...(row.pricing_overrides?.targets as UnknownRecord || {}), [targetKey.value]: own } }
  row.pricing.applied = false
}
const groupingResults = computed(() => ((props.draft.raw.target_sites as UnknownRecord[]) || []).map(target => ({ target: `${target.platform}:${target.site}`, grouping: ((target.last_publish_task as UnknownRecord || {}).grouping as UnknownRecord) })).filter(item => item.grouping))
</script>

<template>
  <SkuCollapsibleSection title="发布 SKU" :summary="`已选择 ${selectedCount} / ${pairs.length}`">
    <div class="space-y-4">
      <div class="flex flex-wrap items-center justify-between gap-3"><p class="muted">普通启用规格默认全选，其他草稿创建的组合 SKU 默认不勾选，可按需勾选或取消。修改只影响当前草稿。可售库存默认填写供应商库存，可手动调整。采购成本、包装及运输属性统一在商品中维护。</p><div class="flex flex-wrap gap-2"><button type="button" class="btn btn-primary" :disabled="loading || !skus.some(s => !(s.bundle_components && s.bundle_components.length))" @click="emit('addBundleSku')">添加组合 SKU</button><button class="btn btn-outline" :disabled="loading" @click="setAllSelected(true)">全选启用规格</button><button class="btn btn-outline" :disabled="loading" @click="setAllSelected(false)">取消全选</button></div></div>
      <div class="flex flex-wrap gap-4"><label class="text-sm">发布组织方式<select v-model="draft.grouping.mode" :disabled="loading" class="input mt-1"><option value="combined">组合展示</option><option value="separate">独立刊登</option></select></label><label class="grow text-sm">平台组名<input v-model="draft.grouping.name" class="input mt-1" :placeholder="draft.title" :disabled="loading || draft.grouping.mode === 'separate'" /></label></div>
      <p v-for="item in groupingResults" :key="item.target" class="text-sm">{{ item.target }}：{{ statusLabel(item.grouping.status) }}</p>
      <p v-if="!pairs.length" class="rounded-lg bg-slate-50 p-5 text-sm dark:bg-dark-900">暂无启用的 SKU，请先在商品的“规格与 SKU”中启用或添加规格。</p>
      <div class="flex flex-wrap items-end gap-4">
        <label class="min-w-52 grow text-sm">目标市场<select v-model="targetKey" :disabled="loading" class="input mt-1"><option v-for="target in draft.targetSites" :key="`${target.platform}:${target.site}`" :value="`${target.platform}:${target.site}`.toLowerCase()">{{ target.platform }} · {{ target.site }}</option></select></label>
        <div v-if="pairs.length" class="w-full sm:w-80">
          <div class="flex items-center justify-between gap-2 text-sm">
            <span>搜索 SKU</span>
            <span v-if="hasSearchFilter" class="text-xs tabular-nums text-accent-500 dark:text-accent-400">匹配 {{ filteredPairs.length }} / {{ pairs.length }}</span>
          </div>
          <div class="relative mt-1">
            <PhMagnifyingGlass :size="15" aria-hidden="true" class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-accent-400" />
            <input
              v-model="searchQuery"
              type="text"
              aria-label="搜索 SKU"
              placeholder="搜索规格、编码、货号、条码（空格分词）"
              class="input !pl-8 !pr-7"
              @keydown.esc="searchQuery = ''"
            />
            <button
              v-if="searchQuery"
              type="button"
              aria-label="清空 SKU 搜索"
              class="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-md p-0.5 text-accent-400 hover:bg-accent-100 hover:text-accent-700 dark:hover:bg-dark-800 dark:hover:text-accent-200"
              @click="searchQuery = ''"
            >
              <PhX :size="12" aria-hidden="true" />
            </button>
          </div>
        </div>
      </div>
      <div v-if="pairs.length && !filteredPairs.length" class="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-slate-50 p-5 text-sm dark:bg-dark-900">
        <span>没有匹配的 SKU，请调整搜索关键词。</span>
        <button type="button" class="btn btn-outline !px-3 !py-1 text-xs" @click="searchQuery = ''">清空搜索</button>
      </div>
      <fieldset v-if="filteredPairs.length" :disabled="loading" class="min-w-0 overflow-x-auto">
        <table class="w-full min-w-[840px] text-left text-sm">
          <thead class="text-xs text-slate-500">
            <tr>
              <th class="w-16 whitespace-nowrap p-2">
                <label class="inline-flex items-center gap-2"><input
                  type="checkbox"
                  :aria-label="hasSearchFilter ? '全选当前匹配 SKU' : '全选启用 SKU'"
                  :title="hasSearchFilter ? '仅切换当前搜索结果中的 SKU' : undefined"
                  :checked="allSelected"
                  :indeterminate="partiallySelected"
                  :disabled="loading || !filteredPairs.length"
                  @change="toggleAllSelected"
                /><span>发布</span></label>
              </th>
              <th class="w-20 whitespace-nowrap p-2">图片</th>
              <th class="p-2">商品规格</th>
              <th class="whitespace-nowrap p-2">平台卖家编码</th>
              <th class="whitespace-nowrap p-2">可售库存</th>
              <th class="whitespace-nowrap p-2">采购成本 CNY</th>
              <th class="whitespace-nowrap p-2">包装 cm / kg</th>
              <th class="whitespace-nowrap p-2">远端状态</th>
              <th />
            </tr>
          </thead>
          <tbody>
            <template v-for="{ row, sku, assetId, imageAsset } in filteredPairs" :key="row.sku_id">
              <tr :id="`draft-sku-${row.sku_id}`" class="border-t border-accent-100 align-middle dark:border-dark-700">
                <td class="p-2"><input v-model="row.selected" type="checkbox" :disabled="loading" :aria-label="`发布 ${sku.name}`" /></td>
                <td class="w-20 p-2">
                  <button
                    v-if="imageAsset && imageThumbUrl(imageAsset) && !failedImages.has(skuImageFailureKey(imageAsset))"
                    type="button"
                    class="block size-14 overflow-hidden rounded-lg border border-accent-200 bg-white transition hover:border-primary-400 focus-visible:ring-2 focus-visible:ring-primary-500 dark:border-dark-600 dark:bg-dark-900"
                    :aria-label="`预览 ${sku.name || '无规格信息'} 的图片`"
                    :title="skuImageTitle(row)"
                    @click="preview = { asset: imageAsset, name: sku.name }"
                  >
                    <img
                      :key="skuImageFailureKey(imageAsset)"
                      :src="imageThumbUrl(imageAsset)"
                      loading="lazy"
                      decoding="async"
                      referrerpolicy="no-referrer"
                      :alt="`${sku.name || '无规格信息'} 的图片`"
                      class="size-full object-contain"
                      @error="onSkuImageError($event, imageAsset)"
                    />
                  </button>
                  <span
                    v-else
                    class="flex size-14 flex-col items-center justify-center gap-0.5 rounded-lg border border-dashed border-accent-300 bg-accent-50/70 p-1 text-center text-caption leading-tight text-accent-500 dark:border-dark-600 dark:bg-dark-900/50 dark:text-accent-400"
                    :title="skuImagePlaceholderTitle(row, assetId)"
                  >
                    <PhImage :size="14" aria-hidden="true" />
                    <span>{{ skuImagePlaceholder(row, assetId) }}</span>
                  </span>
                </td>
                <td class="p-2"><div class="flex flex-wrap items-center gap-1.5"><span>{{ sku.name || '无规格信息' }}</span><span v-if="isBundleSku(sku)" class="rounded bg-primary-100 px-1.5 py-0.5 text-caption font-semibold text-primary-700 dark:bg-primary-500/20 dark:text-primary-300">组合 · {{ bundleUnits(sku) }} 件</span><span v-if="isBundleSku(sku) && hasInactiveBundleChild(sku)" class="rounded bg-red-100 px-1.5 py-0.5 text-caption font-semibold text-red-700 dark:bg-red-500/20 dark:text-red-300">含停用子件</span></div><p v-if="isBundleSku(sku)" class="text-xs text-primary-700/80 dark:text-primary-300/80">含：{{ bundleSummary(sku) }}</p><p v-if="Object.values(sku.options).length" class="text-xs text-slate-500">{{ Object.values(sku.options).join(' / ') }}</p></td>
                <td class="max-w-40 p-1"><input v-model="row.sku" :disabled="Object.keys(row.publications).length > 0" class="input !py-1.5" placeholder="保存后生成" aria-label="平台卖家编码" /></td>
                <td class="w-24 p-1"><input v-model="row.stock" class="input !py-1.5" min="0" type="number" aria-label="可售库存" /></td>
                <td class="p-2">{{ sku.cost_cny }}</td>
                <td class="p-2 text-xs">{{ ['length_cm','width_cm','height_cm'].map(k => dimensions(sku)[k] || '—').join(' × ') }} / {{ dimensions(sku).weight_kg || '—' }}</td>
                <td class="p-2 text-xs"><div v-for="(publication, key) in row.publications" :key="key">{{ key }}：{{ statusLabel(publication.status) }}<p class="font-mono">{{ publication.external_id || publication.item_id || publication.offer_id }}</p><p class="text-red-500">{{ publication.error }}</p></div><span v-if="!Object.keys(row.publications).length" class="whitespace-nowrap">未发布</span></td>
                <td class="whitespace-nowrap p-1"><div class="flex items-center gap-1"><button v-if="isBundleSku(sku)" type="button" class="btn btn-outline !px-2 !py-1" :disabled="loading" @click="emit('editBundleSku', row.sku_id)">编辑组合</button><button class="btn btn-outline !px-2 !py-1" @click="expanded = expanded === row.sku_id ? '' : row.sku_id">{{ expanded === row.sku_id ? '收起' : '属性 / 详情' }}</button></div></td>
              </tr>
              <tr v-if="expanded === row.sku_id">
                <td colspan="9" class="bg-slate-50 p-4 dark:bg-dark-950">
                  <div class="mb-3 flex items-center justify-between"><span class="text-sm font-semibold">商品资料</span><button type="button" class="btn btn-outline" :disabled="loading" @click="emit('editProduct', row.sku_id)">去商品修改</button></div>
                  <p class="mb-3 text-sm"><span v-if="showBarcode">条码：{{ sku.barcode || '未填写' }} · </span>{{ sku.battery ? '含电池' : '不含电池' }} · {{ sku.liquid ? '含液体' : '不含液体' }}</p>
                  <SkuImagePicker :model-value="assetId" :images="images" :disabled="loading" :label="`${sku.name} 的销售图片`" allow-inherit :inherited="row.overrides.image_asset_id === undefined" @update:model-value="row.overrides.image_asset_id = $event" @inherit="delete row.overrides.image_asset_id" />
                  <div class="my-3 grid gap-3 md:grid-cols-3"><label v-for="[key, label] in [['domestic_freight_cny', '国内运费 CNY'], ['packaging_cost_cny', '包装耗材 CNY'], ['other_cost_cny', '其他固定费用 CNY']]" :key="key" class="text-xs">{{ label }}<input :value="fee(row, key)" class="input mt-1" type="number" min="0" step="any" placeholder="沿用核价共用模板" @input="setFee(row, key, ($event.target as HTMLInputElement).value)" /></label></div>
                  <div class="my-3 grid gap-3 md:grid-cols-2"><label class="text-xs">此目标的国际运费（使用核价页物流币种）<input :value="targetFee(row).shipping_amount" class="input mt-1" type="number" min="0" step="any" placeholder="沿用共用物流报价" @input="setTargetFee(row, 'shipping_amount', ($event.target as HTMLInputElement).value)" /></label><label class="text-xs">此目标的手动售价 {{ quoteCurrency(row) }}<input :value="(targetFee(row).manual_price as UnknownRecord)?.amount" class="input mt-1" type="number" min="0" step="any" :disabled="!quoteCurrency(row)" placeholder="先核价以确认币种；留空使用共用规则" @input="setTargetFee(row, 'manual_price', ($event.target as HTMLInputElement).value ? {amount: ($event.target as HTMLInputElement).value, currency: quoteCurrency(row)} : null)" /></label></div>
                  <slot name="attributes" :row="row" :sku="sku" :target-key="targetKey" />
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </fieldset>
      <div
        v-if="simulation?.has_simulation"
        class="rounded-lg border border-slate-200 bg-slate-50/70 p-3 dark:border-dark-700 dark:bg-dark-900/50"
        data-testid="bundle-simulation-panel"
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex flex-wrap items-center gap-2 text-xs">
            <span class="font-semibold text-slate-800 dark:text-slate-100">AI 组合试算记录</span>
            <span class="text-slate-500 dark:text-accent-400">共 {{ simulation.candidates.length }} 个候选</span>
            <span
              v-if="simulation.stale"
              class="status-badge bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200"
              data-testid="bundle-simulation-stale-badge"
            >
              记录已过期{{ simulation.stale_reasons.length ? `：${simulation.stale_reasons.join('、')}` : '' }}
            </span>
          </div>
          <div class="flex items-center gap-2">
            <button
              type="button"
              class="ws-row-btn"
              :disabled="simulationLoading"
              @click="loadBundleSimulation(draft.draftId)"
            >
              刷新
            </button>
            <button
              type="button"
              class="ws-row-btn"
              data-testid="bundle-simulation-toggle"
              @click="simulationExpanded = !simulationExpanded"
            >
              {{ simulationExpanded ? '收起' : '展开明细' }}
            </button>
          </div>
        </div>
        <div v-if="simulationExpanded" class="mt-3 overflow-x-auto">
          <table class="ws-table w-full text-xs">
            <thead>
              <tr>
                <th>候选方案</th>
                <th>可比单位</th>
                <th>成本</th>
                <th>可售套数</th>
                <th>包装来源</th>
                <th>总价</th>
                <th>均价</th>
                <th>单件利润</th>
                <th>订单利润</th>
                <th>运费</th>
                <th>结论 / 排除依据</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="cand in simulation.candidates" :key="cand.candidate_id">
                <td class="font-medium">{{ cand.name }}</td>
                <td>{{ cand.comparable_units }} {{ cand.comparable_unit_label }}</td>
                <td>{{ cand.cost_cny ?? '—' }}</td>
                <td>{{ cand.available_stock ?? '—' }}</td>
                <td :title="cand.package_basis">{{ packageSourceLabels[cand.package_source] || cand.package_source }}</td>
                <template v-if="cand.quotes.length">
                  <td>{{ cand.quotes[0].total_price ?? '—' }} {{ cand.quotes[0].currency }}</td>
                  <td>{{ cand.quotes[0].unit_price ?? '—' }}</td>
                  <td>{{ cand.quotes[0].unit_profit_cny ?? '—' }}</td>
                  <td>{{ cand.quotes[0].order_profit_cny ?? '—' }}</td>
                  <td>{{ cand.quotes[0].shipping_cost_cny ?? '—' }}</td>
                </template>
                <template v-else>
                  <td>—</td><td>—</td><td>—</td><td>—</td><td>—</td>
                </template>
                <td>
                  <span v-if="!cand.feasible" class="text-rose-600 dark:text-rose-300">{{ cand.excluded_reason }}</span>
                  <span v-else-if="cand.quotes[0]?.crosses_tier" :title="cand.quotes[0]?.estimate_check_reason" class="text-amber-700 dark:text-amber-300">可行（跨运费档，建议核实尺寸）</span>
                  <span v-else-if="cand.quotes[0]?.estimate_needs_review" :title="cand.quotes[0]?.estimate_check_reason" class="text-amber-700 dark:text-amber-300">可行（同档估算价差待核实）</span>
                  <span v-else class="text-emerald-700 dark:text-emerald-300">可行</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </SkuCollapsibleSection>

  <WorkspaceDialog :open="Boolean(preview)" title="SKU 图片预览" @close="preview = null">
    <img
      v-if="preview"
      :src="imageOriginalUrl(preview.asset) || imageThumbUrl(preview.asset)"
      decoding="async"
      referrerpolicy="no-referrer"
      :alt="`${preview.name || '无规格信息'} 的图片完整预览`"
      class="mx-auto max-h-[70dvh] max-w-full object-contain"
      @error="handleImageFallback($event, imageFallbackUrl(preview.asset, 'preview'))"
    />
  </WorkspaceDialog>
</template>
