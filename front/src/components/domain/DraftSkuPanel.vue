<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import SkuImagePicker from './SkuImagePicker.vue'
import SkuCollapsibleSection from './SkuCollapsibleSection.vue'
import { barcodeAttributes } from '@/utils/barcodePolicy'
import type { CategorySelection } from '@/types/workflow'
import { useAiPageContext } from '@/composables/useAiPageContext'
import { useDraftSystemUpdate } from '@/composables/useDraftSystemUpdate'
import type { DraftDetail, DraftSku, ImageAsset, ProductSku, UnknownRecord } from '@/types/workflow'

const props = defineProps<{ draft: DraftDetail; skus: ProductSku[]; images?: ImageAsset[]; loading: boolean; categories?: Record<string, CategorySelection | null> }>()
const emit = defineEmits<{ editProduct: [skuId: string]; addBundleSku: []; editBundleSku: [skuId: string] }>()
const runSystemUpdate = useDraftSystemUpdate()
const expanded = ref('')
const skuById = computed(() => new Map(props.skus.map(sku => [sku.id, sku])))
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
        props.draft.skuItems.push({ sku_id: sku.id, selected: true, sku: '', stock: supplierStock, overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} })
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
const pairs = computed(() => props.draft.skuItems.map(row => ({ row, sku: props.skus.find(sku => sku.id === row.sku_id) })).filter((pair): pair is { row: DraftSku; sku: ProductSku } => Boolean(pair.sku?.active)))
const selectedCount = computed(() => pairs.value.filter(pair => pair.row.selected).length)
const allSelected = computed(() => pairs.value.length > 0 && selectedCount.value === pairs.value.length)
const partiallySelected = computed(() => selectedCount.value > 0 && !allSelected.value)
function setAllSelected(selected: boolean) {
  for (const { row } of pairs.value) row.selected = selected
}
function toggleAllSelected(event: Event) {
  setAllSelected((event.target as HTMLInputElement).checked)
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
const statusLabels: Record<string, string> = { published: '已发布', failed: '失败', dispatching: '正在发送', outcome_unknown: '结果待核对', pending_confirmation: '等待平台确认', confirmed: '已确认组合', mismatch: '平台分组不一致', awaiting_remote_confirmation: '组合结果待确认', not_requested: '独立刊登' }
function statusLabel(status: unknown) { return statusLabels[String(status)] || String(status || '等待确认') }
const groupingResults = computed(() => ((props.draft.raw.target_sites as UnknownRecord[]) || []).map(target => ({ target: `${target.platform}:${target.site}`, grouping: ((target.last_publish_task as UnknownRecord || {}).grouping as UnknownRecord) })).filter(item => item.grouping))
</script>

<template>
  <SkuCollapsibleSection title="发布 SKU" :summary="`已选择 ${selectedCount} / ${pairs.length}`">
    <div class="space-y-4">
      <div class="flex flex-wrap items-center justify-between gap-3"><p class="muted">启用规格默认全选，可取消不刊登的规格。修改只影响当前草稿。可售库存默认填写供应商库存，可手动调整。采购成本、包装及运输属性统一在商品中维护。</p><div class="flex flex-wrap gap-2"><button type="button" class="btn btn-primary" :disabled="loading || !skus.some(s => !(s.bundle_components && s.bundle_components.length))" @click="emit('addBundleSku')">添加组合 SKU</button><button class="btn btn-outline" :disabled="loading" @click="setAllSelected(true)">全选启用规格</button><button class="btn btn-outline" :disabled="loading" @click="setAllSelected(false)">取消全选</button></div></div>
      <div class="flex flex-wrap gap-4"><label class="text-sm">发布组织方式<select v-model="draft.grouping.mode" :disabled="loading" class="input mt-1"><option value="combined">组合展示</option><option value="separate">独立刊登</option></select></label><label class="grow text-sm">平台组名<input v-model="draft.grouping.name" class="input mt-1" :placeholder="draft.title" :disabled="loading || draft.grouping.mode === 'separate'" /></label></div>
      <p v-for="item in groupingResults" :key="item.target" class="text-sm">{{ item.target }}：{{ statusLabel(item.grouping.status) }}</p>
      <p v-if="!pairs.length" class="rounded-lg bg-slate-50 p-5 text-sm dark:bg-dark-900">暂无启用的 SKU，请先在商品的“规格与 SKU”中启用或添加规格。</p>
      <label class="block text-sm">目标市场<select v-model="targetKey" :disabled="loading" class="input mt-1"><option v-for="target in draft.targetSites" :key="`${target.platform}:${target.site}`" :value="`${target.platform}:${target.site}`.toLowerCase()">{{ target.platform }} · {{ target.site }}</option></select></label>
      <fieldset :disabled="loading" class="min-w-0 overflow-x-auto">
        <table v-if="pairs.length" class="w-full min-w-[750px] text-left text-sm">
          <thead class="text-xs text-slate-500"><tr><th class="p-2"><label class="inline-flex items-center gap-2"><input
            type="checkbox" aria-label="全选启用 SKU" :checked="allSelected" :indeterminate="partiallySelected"
            :disabled="loading || !pairs.length" @change="toggleAllSelected"
          /><span>发布</span></label></th><th>商品规格</th><th>平台卖家编码</th><th>可售库存</th><th>采购成本 CNY</th><th>包装 cm / kg</th><th>远端状态</th><th /></tr></thead><tbody>
            <template v-for="{row, sku} in pairs" :key="row.sku_id">
              <tr class="border-t border-accent-100 dark:border-dark-700"><td class="p-2"><input v-model="row.selected" type="checkbox" :disabled="loading" :aria-label="`发布 ${sku.name}`" /></td><td class="p-2"><div class="flex flex-wrap items-center gap-1.5"><span>{{ sku.name || '无规格信息' }}</span><span v-if="isBundleSku(sku)" class="rounded bg-primary-100 px-1.5 py-0.5 text-[10px] font-semibold text-primary-700 dark:bg-primary-500/20 dark:text-primary-300">组合 · {{ bundleUnits(sku) }} 件</span><span v-if="isBundleSku(sku) && hasInactiveBundleChild(sku)" class="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-semibold text-red-700 dark:bg-red-500/20 dark:text-red-300">含停用子件</span></div><p v-if="isBundleSku(sku)" class="text-xs text-primary-700/80 dark:text-primary-300/80">含：{{ bundleSummary(sku) }}</p><p v-if="Object.values(sku.options).length" class="text-xs text-slate-500">{{ Object.values(sku.options).join(' / ') }}</p></td><td class="max-w-40 p-1"><input v-model="row.sku" :disabled="Object.keys(row.publications).length > 0" class="input !py-1.5" placeholder="保存后生成" aria-label="平台卖家编码" /></td><td class="w-24 p-1"><input v-model="row.stock" class="input !py-1.5" min="0" type="number" aria-label="可售库存" /></td><td class="p-2">{{ sku.cost_cny }}</td><td class="p-2 text-xs">{{ ['length_cm','width_cm','height_cm'].map(k => dimensions(sku)[k] || '—').join(' × ') }} / {{ dimensions(sku).weight_kg || '—' }}</td><td class="p-2 text-xs"><div v-for="(publication, key) in row.publications" :key="key">{{ key }}：{{ statusLabel(publication.status) }}<p class="font-mono">{{ publication.external_id || publication.item_id || publication.offer_id }}</p><p class="text-red-500">{{ publication.error }}</p></div><span v-if="!Object.keys(row.publications).length">未发布</span></td><td class="whitespace-nowrap"><div class="flex items-center gap-1"><button v-if="isBundleSku(sku)" type="button" class="btn btn-outline !px-2 !py-1" :disabled="loading" @click="emit('editBundleSku', row.sku_id)">编辑组合</button><button class="btn btn-outline !px-2 !py-1" @click="expanded = expanded === row.sku_id ? '' : row.sku_id">{{ expanded === row.sku_id ? '收起' : '属性 / 详情' }}</button></div></td></tr>
              <tr v-if="expanded === row.sku_id">
                <td colspan="8" class="bg-slate-50 p-4 dark:bg-dark-950">
                  <div class="mb-3 flex items-center justify-between"><span class="text-sm font-semibold">商品资料</span><button type="button" class="btn btn-outline" :disabled="loading" @click="emit('editProduct', row.sku_id)">去商品修改</button></div>
                  <p class="mb-3 text-sm"><span v-if="showBarcode">条码：{{ sku.barcode || '未填写' }} · </span>{{ sku.battery ? '含电池' : '不含电池' }} · {{ sku.liquid ? '含液体' : '不含液体' }}</p>
                  <SkuImagePicker :model-value="String(row.overrides.image_asset_id ?? sku.image_asset_id)" :images="images" :disabled="loading" :label="`${sku.name} 的销售图片`" allow-inherit :inherited="row.overrides.image_asset_id === undefined" @update:model-value="row.overrides.image_asset_id = $event" @inherit="delete row.overrides.image_asset_id" />
                  <div class="my-3 grid gap-3 md:grid-cols-3"><label v-for="[key, label] in [['domestic_freight_cny', '国内运费 CNY'], ['packaging_cost_cny', '包装耗材 CNY'], ['other_cost_cny', '其他固定费用 CNY']]" :key="key" class="text-xs">{{ label }}<input :value="fee(row, key)" class="input mt-1" type="number" min="0" step="any" placeholder="沿用核价共用模板" @input="setFee(row, key, ($event.target as HTMLInputElement).value)" /></label></div>
                  <div class="my-3 grid gap-3 md:grid-cols-2"><label class="text-xs">此目标的国际运费（使用核价页物流币种）<input :value="targetFee(row).shipping_amount" class="input mt-1" type="number" min="0" step="any" placeholder="沿用共用物流报价" @input="setTargetFee(row, 'shipping_amount', ($event.target as HTMLInputElement).value)" /></label><label class="text-xs">此目标的手动售价 {{ quoteCurrency(row) }}<input :value="(targetFee(row).manual_price as UnknownRecord)?.amount" class="input mt-1" type="number" min="0" step="any" :disabled="!quoteCurrency(row)" placeholder="先核价以确认币种；留空使用共用规则" @input="setTargetFee(row, 'manual_price', ($event.target as HTMLInputElement).value ? {amount: ($event.target as HTMLInputElement).value, currency: quoteCurrency(row)} : null)" /></label></div>
                  <slot name="attributes" :row="row" :sku="sku" :target-key="targetKey" />
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </fieldset>
    </div>
  </SkuCollapsibleSection>
</template>
