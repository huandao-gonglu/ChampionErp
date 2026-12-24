<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import {
  PhArrowCounterClockwise,
  PhBarcode,
  PhCaretDown,
  PhImage,
  PhPlus,
  PhProhibit,
  PhTrash,
  PhWarningCircle,
} from '@phosphor-icons/vue'
import BundleSkuDialog, { type BundleSkuFormResult } from './BundleSkuDialog.vue'
import ProductAttributesEditor from './ProductAttributesEditor.vue'
import SkuImagePicker from './SkuImagePicker.vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import { imageUrl } from '@/utils/draftImages'
import type { BackendSkuOcrRow } from '@/types/workflow.generated'
import type { ImageAsset, ProductSku } from '@/types/workflow'

const rows = defineModel<ProductSku[]>({ required: true })
const props = defineProps<{
  disabled?: boolean
  images?: ImageAsset[]
  publishedSkuIds?: string[]
  ocrRows?: Map<string, BackendSkuOcrRow>
  focusSkuId?: string
  showAssignUpc?: boolean
  assignUpcDisabled?: boolean
}>()
const emit = defineEmits<{
  assignUpc: []
  confirmMeasured: [payload: { skuIds: string[]; fields?: string[] }]
}>()

const expanded = ref('')
const skuFilter = ref<'all' | 'missing' | 'inactive'>('all')
const showProductDimensions = ref(false)
const preview = ref<{ url: string; name: string } | null>(null)
const bundleDialogOpen = ref(false)
const editingBundleId = ref('')
const editingBundleSku = computed(() =>
  editingBundleId.value ? rows.value.find(r => r.id === editingBundleId.value) || null : null,
)
const publishedSkuIdSet = computed(() => new Set(props.publishedSkuIds || []))
const pendingDeleteIds = ref<string[]>([])

function isPublishedSku(row: ProductSku) {
  return publishedSkuIdSet.value.has(row.id)
}

function skuDisplayName(row: ProductSku) {
  return String(row.name || '').trim() || row.source_sku_id || row.id
}

const deletePlan = computed(() => {
  const requestedSet = new Set(pendingDeleteIds.value)
  const requestedRows = rows.value.filter(row => requestedSet.has(row.id))
  const publishedBlocked = requestedRows.filter(row => isPublishedSku(row))
  const deletableRows = requestedRows.filter(row => !isPublishedSku(row))
  const deletableIds = new Set(deletableRows.map(row => row.id))
  const byId = new Map(rows.value.map(row => [row.id, row]))
  const bundleBlockers = rows.value
    .filter(row => isBundleRow(row) && !deletableIds.has(row.id))
    .map(bundle => {
      const children = (bundle.bundle_components || [])
        .filter(comp => deletableIds.has(comp.sku_id))
        .map(comp => byId.get(comp.sku_id))
        .filter((item): item is ProductSku => Boolean(item))
      return { bundle, children, published: isPublishedSku(bundle) }
    })
    .filter(item => item.children.length > 0)
  return {
    requestedRows,
    publishedBlocked,
    deletableRows,
    bundleBlockers,
    canIncludeBundles: bundleBlockers.length > 0 && bundleBlockers.every(item => !item.published),
    canConfirm: deletableRows.length > 0 && bundleBlockers.length === 0,
  }
})

function requestDeleteSkus(ids: string[]) {
  if (props.disabled) return
  const existingIds = new Set(rows.value.map(row => row.id))
  const unique = Array.from(new Set(ids)).filter(id => existingIds.has(id))
  if (!unique.length) return
  pendingDeleteIds.value = unique
}

function includeBlockingBundles() {
  const extraIds = deletePlan.value.bundleBlockers
    .filter(item => !item.published)
    .map(item => item.bundle.id)
  if (!extraIds.length) return
  pendingDeleteIds.value = Array.from(new Set([...pendingDeleteIds.value, ...extraIds]))
}

function confirmDeleteSkus() {
  if (props.disabled || !deletePlan.value.canConfirm) return
  const removeSet = new Set(deletePlan.value.deletableRows.map(row => row.id))
  for (let i = rows.value.length - 1; i >= 0; i--) {
    if (removeSet.has(rows.value[i].id)) rows.value.splice(i, 1)
  }
  selected.value = selected.value.filter(id => !removeSet.has(id))
  if (expanded.value && removeSet.has(expanded.value)) expanded.value = ''
  if (editingBundleId.value && removeSet.has(editingBundleId.value)) {
    editingBundleId.value = ''
    bundleDialogOpen.value = false
  }
  pendingDeleteIds.value = []
}

function isBundleRow(row: ProductSku) {
  return Boolean(row.bundle_components && row.bundle_components.length > 0)
}

function bundleUnits(row: ProductSku) {
  return (row.bundle_components || []).reduce((sum, c) => sum + (c.quantity || 0), 0)
}

function bundleSummary(row: ProductSku) {
  return (row.bundle_components || []).map(c => {
    const child = rows.value.find(item => item.id === c.sku_id)
    return `${child?.name || c.sku_id}×${c.quantity}`
  }).join(' + ')
}

function formatDerived(val: number): string {
  const s = val.toFixed(4).replace(/\.?0+$/, '')
  return s === '' || s === '-0' ? '0' : s
}

function applyBundleForm(form: BundleSkuFormResult) {
  const byId = new Map(rows.value.map(item => [item.id, item]))
  let costSum = 0
  let costOk = true
  let weightSum = 0
  let weightOk = true
  let minStock = Infinity
  let stockOk = true
  let battery = false
  let liquid = false
  for (const comp of form.bundle_components) {
    const child = byId.get(comp.sku_id)
    if (!child) { costOk = false; weightOk = false; stockOk = false; continue }
    const c = Number(child.cost_cny)
    if (String(child.cost_cny || '').trim() === '' || !Number.isFinite(c) || c < 0) costOk = false
    else costSum += c * comp.quantity
    const w = Number(child.package_dimensions?.weight_kg)
    if (!String(child.package_dimensions?.weight_kg || '').trim() || !Number.isFinite(w) || w <= 0) weightOk = false
    else weightSum += w * comp.quantity
    const st = String(child.supplier_stock || '').trim()
    if (!/^\d+$/.test(st)) stockOk = false
    else minStock = Math.min(minStock, Math.floor(Number(st) / comp.quantity))
    if (child.battery) battery = true
    if (child.liquid) liquid = true
  }
  const weightText = form.weight_override && form.weight_kg !== undefined
    ? String(form.weight_kg)
    : (weightOk ? formatDerived(weightSum) : '')
  if (form.sku_id) {
    const target = rows.value.find(item => item.id === form.sku_id)
    if (target) {
      target.name = form.name
      target.bundle_components = form.bundle_components
      target.weight_override = form.weight_override || undefined
      target.cost_cny = costOk ? formatDerived(costSum) : ''
      target.supplier_stock = stockOk && Number.isFinite(minStock) ? String(minStock) : ''
      target.battery = battery
      target.liquid = liquid
      target.barcode = form.barcode
      target.active = form.active
      target.package_dimensions = {
        length_cm: form.package_dimensions?.length_cm !== undefined ? String(form.package_dimensions.length_cm) : '',
        width_cm: form.package_dimensions?.width_cm !== undefined ? String(form.package_dimensions.width_cm) : '',
        height_cm: form.package_dimensions?.height_cm !== undefined ? String(form.package_dimensions.height_cm) : '',
        weight_kg: weightText,
      }
    }
  } else {
    const id = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID().replace(/-/g, '')
      : `bundle_${Date.now()}`
    rows.value.push({
      id,
      source_sku_id: '',
      name: form.name,
      options: {},
      cost_cny: costOk ? formatDerived(costSum) : '',
      supplier_stock: stockOk && Number.isFinite(minStock) ? String(minStock) : '',
      image_asset_id: '',
      barcode: form.barcode,
      package_dimensions: {
        length_cm: form.package_dimensions?.length_cm !== undefined ? String(form.package_dimensions.length_cm) : '',
        width_cm: form.package_dimensions?.width_cm !== undefined ? String(form.package_dimensions.width_cm) : '',
        height_cm: form.package_dimensions?.height_cm !== undefined ? String(form.package_dimensions.height_cm) : '',
        weight_kg: weightText,
      },
      battery,
      liquid,
      active: form.active,
      source_snapshot: {},
      bundle_components: form.bundle_components,
      ...(form.weight_override ? { weight_override: true } : {}),
    })
    expanded.value = id
  }
  bundleDialogOpen.value = false
}
const expandedOcr = computed(() => {
  const row = rows.value.find(item => item.id === expanded.value)
  if (!row || !row.image_asset_id || isBundleRow(row)) return
  const evidence = props.ocrRows?.get(row.id)
  const image = props.images?.find(item => item.id === row.image_asset_id)
  if (!image || !evidence || evidence.sku_id !== row.id || evidence.asset_id !== image.id) return
  if (image.contentSha256 && image.contentSha256 !== evidence.sha256) return
  return evidence
})

const failedImages = ref(new Set<string>())
const skuImageUrls = computed(() => new Map((props.images || []).map(image => [image.id, imageUrl(image)])))
function skuImageUrl(row: ProductSku) { return skuImageUrls.value.get(row.image_asset_id) || '' }

const selected = ref<string[]>([])
const batchField = ref('cost_cny')
const batchValue = ref('')
const batchFields = [
  ['cost_cny', '采购成本 CNY'],
  ['length_cm', '包装长 cm'],
  ['width_cm', '包装宽 cm'],
  ['height_cm', '包装高 cm'],
  ['weight_kg', '包装重量 kg'],
  ['product:length_cm', '产品长 cm'],
  ['product:width_cm', '产品宽 cm'],
  ['product:height_cm', '产品高 cm'],
  ['product:weight_kg', '产品净重 kg'],
  ['package_mode', '包装计算方式'],
  ['packaging_profile', '包材模板'],
  ['supplier_stock', '供应商库存'],
  ['battery', '含电池'],
  ['liquid', '含液体'],
]
const productFields = [
  ['length_cm', '产品长', 'cm'],
  ['width_cm', '产品宽', 'cm'],
  ['height_cm', '产品高', 'cm'],
  ['diameter_cm', '产品直径', 'cm'],
  ['thickness_cm', '产品厚度', 'cm'],
  ['depth_cm', '产品深度', 'cm'],
  ['weight_kg', '产品净重', 'kg'],
] as const
const fields = [
  ['length_cm', '包装长 cm'],
  ['width_cm', '包装宽 cm'],
  ['height_cm', '包装高 cm'],
  ['weight_kg', '包装重 kg'],
] as const
const packagingProfileOptions = [
  { value: 'auto', label: '默认（纸箱）' },
  { value: 'soft_bag', label: '软袋/快递袋' },
  { value: 'carton', label: '普通纸箱' },
  { value: 'fragile', label: '易碎缓冲' },
  { value: 'retail_box', label: '自带彩盒' },
] as const
const packageModeOptions = [
  { value: 'derived', label: '按本体推算' },
  { value: 'independent', label: '独立估算' },
  { value: 'manual', label: '手动填写' },
] as const

const batchBoolean = computed(() => ['battery', 'liquid'].includes(batchField.value))
const batchOptions = computed(() => {
  if (batchField.value === 'packaging_profile') return packagingProfileOptions
  if (batchField.value === 'package_mode') return packageModeOptions
  return null
})
const batchValid = computed(() => {
  if (batchValue.value === '') return false
  if (batchBoolean.value) return ['true', 'false'].includes(batchValue.value)
  if (batchOptions.value) return batchOptions.value.some(opt => opt.value === batchValue.value)
  const num = Number(batchValue.value)
  if (!Number.isFinite(num) || num < 0) return false
  const isMeasurement = ['length_cm', 'width_cm', 'height_cm', 'weight_kg'].includes(batchField.value)
    || batchField.value.startsWith('product:')
  if (isMeasurement && num <= 0) return false
  if (batchField.value === 'supplier_stock' && !Number.isInteger(num)) return false
  return true
})

type PackageFieldState = 'measured' | 'derived' | 'supplier' | 'ai' | 'missing'

function packageFieldState(row: ProductSku, key: string): PackageFieldState {
  if (!isPositiveNumber(row.package_dimensions?.[key])) return 'missing'
  const est = row.package_estimates?.[key]
  if (est && Number(row.package_dimensions[key]) === est.suggested) {
    return est.origin || 'ai'
  }
  return 'measured'
}

function packageStateLabel(state: PackageFieldState): string {
  return ({
    measured: '实测',
    derived: '规则派生',
    supplier: '供应商申报',
    ai: 'AI 估算',
    missing: '缺失',
  })[state]
}

function rowHasActiveEstimates(row: ProductSku): boolean {
  return fields.some(([key]) => {
    const state = packageFieldState(row, key)
    return state === 'derived' || state === 'supplier' || state === 'ai'
  })
}

function setRigidCapacity(row: ProductSku, event: Event) {
  const input = event.target as HTMLInputElement
  row.rigid_capacity_ml = input.value === '' ? undefined : input.valueAsNumber
}

function setProductDimension(row: ProductSku, key: string, value: string) {
  if (!row.product_dimensions) row.product_dimensions = {}
  row.product_dimensions[key] = value
}

const sourceLabels = { image: '本款原图', ocr: '本款原图 OCR', group: '同组推断', reference: '规格资料' }

function sourceLabel(row: ProductSku, key: string) {
  const source = row.product_dimension_sources?.[key]
  if (!source) return ''
  if (source.kind === 'ocr') {
    const current = props.ocrRows?.get(row.id)
    if (source.asset_id !== row.image_asset_id || (current?.sha256 && source.sha256 !== current.sha256)) {
      return '历史原图 · 待核对'
    }
  }
  return sourceLabels[source.kind]
}

function sourceTitle(row: ProductSku, key: string) {
  const source = row.product_dimension_sources?.[key]
  if (!source) return ''
  const name = rows.value.find(candidate => candidate.id === source.source_sku_id)?.name
  return [name || source.source_sku_id, source.asset_id, source.basis].filter(Boolean).join(' · ')
}

function confirmFieldMeasured(row: ProductSku, fieldKey: string) {
  emit('confirmMeasured', { skuIds: [row.id], fields: [fieldKey] })
}

function confirmRowMeasured(row: ProductSku) {
  const targetFields = fields
    .map(([key]) => key)
    .filter(key => {
      const state = packageFieldState(row, key)
      return state === 'derived' || state === 'supplier' || state === 'ai'
    })
  if (!targetFields.length) return
  emit('confirmMeasured', { skuIds: [row.id], fields: targetFields })
}

function isPositiveNumber(value: unknown) {
  const text = String(value ?? '').trim()
  if (!text) return false
  const num = Number(text)
  return Number.isFinite(num) && num > 0
}

function skuMissingFields(row: ProductSku): string[] {
  if (!row.active) return []
  const missing: string[] = []
  if (!isPositiveNumber(row.cost_cny)) missing.push('采购成本')
  for (const [key, label] of fields) {
    if (!isPositiveNumber(row.package_dimensions?.[key])) missing.push(label)
  }
  return missing
}

const missingCount = computed(() => rows.value.filter(row => skuMissingFields(row).length > 0).length)
const inactiveCount = computed(() => rows.value.filter(row => !row.active).length)
const missingBarcodeCount = computed(() => rows.value.filter(row => row.active && !row.barcode).length)

const keyword = ref('')
const visibleRows = computed(() => {
  const term = keyword.value.trim().toLowerCase()
  return rows.value.filter(row => {
    if (skuFilter.value === 'missing' && !skuMissingFields(row).length) return false
    if (skuFilter.value === 'inactive' && row.active) return false
    return !term || [row.name, row.id, row.source_sku_id, row.barcode, ...Object.values(row.options || {})]
      .some(value => String(value || '').toLowerCase().includes(term))
  })
})
watch(visibleRows, visible => {
  const ids = new Set(visible.map(row => row.id))
  selected.value = selected.value.filter(id => ids.has(id))
})

const selectedVisibleCount = computed(() => visibleRows.value.filter(row => selected.value.includes(row.id)).length)
const allVisibleSelected = computed(() => visibleRows.value.length > 0 && selectedVisibleCount.value === visibleRows.value.length)
const selectedDeletableCount = computed(() => selected.value.filter(id => !publishedSkuIdSet.value.has(id)).length)

function toggleSelectAll(checked: boolean) {
  const visibleIds = visibleRows.value.map(row => row.id)
  if (checked) {
    selected.value = Array.from(new Set([...selected.value, ...visibleIds]))
  } else {
    selected.value = selected.value.filter(id => !visibleIds.includes(id))
  }
}

watch(batchField, () => { batchValue.value = '' })
watch(() => props.focusSkuId, async id => {
  if (!id) return
  keyword.value = ''
  skuFilter.value = 'all'
  expanded.value = id
  selected.value = [id]
  await nextTick()
  document.getElementById(`product-sku-${id}`)?.scrollIntoView?.({ block: 'center' })
}, { immediate: true })

function applyBatch() {
  if (props.disabled || !batchValid.value || !selected.value.length) return
  for (const row of rows.value.filter(row => selected.value.includes(row.id))) {
    if (batchField.value.startsWith('product:')) {
      const key = batchField.value.slice('product:'.length)
      setProductDimension(row, key, String(batchValue.value))
    } else if (batchField.value === 'package_mode') {
      row.package_mode = batchValue.value as ProductSku['package_mode']
    } else if (batchField.value === 'packaging_profile') {
      row.packaging_profile = batchValue.value as ProductSku['packaging_profile']
    } else if (['length_cm', 'width_cm', 'height_cm', 'weight_kg'].includes(batchField.value)) {
      row.package_dimensions[batchField.value] = String(batchValue.value)
    } else {
      row[batchField.value] = batchBoolean.value ? batchValue.value === 'true' : String(batchValue.value)
    }
  }
}

function add() {
  const id = crypto.randomUUID()
  keyword.value = ''
  skuFilter.value = 'all'
  rows.value.push({
    id,
    source_sku_id: '',
    name: '',
    options: {},
    cost_cny: '',
    supplier_stock: '',
    image_asset_id: '',
    barcode: '',
    package_dimensions: {},
    battery: false,
    liquid: false,
    active: true,
    source_snapshot: {},
  })
  expanded.value = id
}
</script>

<template>
  <section class="rounded-2xl border border-accent-200/90 bg-white p-4 shadow-sm dark:border-dark-700 dark:bg-dark-800/70">
    <!-- 顶部栏：标题 + 状态筛选 + 添加/分配 UPC -->
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex flex-wrap items-center gap-2">
        <h3 class="text-sm font-bold text-accent-950 dark:text-white">
          规格与 SKU
          <span class="ml-1 rounded-full bg-accent-100 px-2 py-0.5 text-xs font-semibold tabular-nums text-accent-600 dark:bg-dark-700 dark:text-accent-200">{{ rows.length }}</span>
        </h3>
        <div class="control-row flex flex-wrap items-end gap-2">
          <input v-model="keyword" class="input" type="search" aria-label="查找商品 SKU" placeholder="规格名称、货号或条码" @keydown.esc="keyword = ''" @keydown.enter.prevent />
          <button class="btn btn-outline" type="button" @click="keyword = ''; skuFilter = 'all'">重置</button>
        </div>
        <div class="flex items-center gap-1 text-xs" role="group" aria-label="按 SKU 完整度筛选">
          <button type="button" class="sku-filter-pill" :aria-pressed="skuFilter === 'all'" @click="skuFilter = 'all'">
            全部 {{ rows.length }}
          </button>
          <button
            type="button"
            class="sku-filter-pill"
            :class="missingCount ? 'sku-filter-pill--warn' : ''"
            :aria-pressed="skuFilter === 'missing'"
            @click="skuFilter = 'missing'"
          >
            缺资料 {{ missingCount }}
          </button>
          <button
            v-if="inactiveCount"
            type="button"
            class="sku-filter-pill"
            :aria-pressed="skuFilter === 'inactive'"
            @click="skuFilter = 'inactive'"
          >
            已停用 {{ inactiveCount }}
          </button>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button"
          class="btn btn-outline !min-h-8 !rounded-xl !px-3 !py-1 text-xs"
          :aria-pressed="showProductDimensions"
          data-testid="toggle-product-dimensions"
          @click="showProductDimensions = !showProductDimensions"
        >
          {{ showProductDimensions ? '隐藏产品本体尺寸' : '显示产品本体尺寸' }}
        </button>
        <button
          v-if="showAssignUpc"
          type="button"
          class="btn btn-outline !min-h-8 !rounded-xl !px-3 !py-1 text-xs"
          :disabled="disabled || assignUpcDisabled || !missingBarcodeCount"
          @click="emit('assignUpc')"
        >
          <PhBarcode :size="14" aria-hidden="true" />为缺条码 SKU 分配 UPC<span v-if="missingBarcodeCount" class="tabular-nums">（{{ missingBarcodeCount }}）</span>
        </button>
        <button
          type="button"
          class="btn btn-outline !min-h-8 !rounded-xl !px-3 !py-1 text-xs"
          :disabled="disabled || !rows.some(r => !isBundleRow(r))"
          @click="editingBundleId = ''; bundleDialogOpen = true"
        >
          <PhPlus :size="14" weight="bold" aria-hidden="true" />添加组合 SKU
        </button>
        <button
          type="button"
          class="btn btn-outline !min-h-8 !rounded-xl !px-3 !py-1 text-xs"
          :disabled="disabled"
          @click="add"
        >
          <PhPlus :size="14" weight="bold" aria-hidden="true" />添加 SKU
        </button>
      </div>
    </div>

    <p class="mt-1.5 text-xs text-accent-500 dark:text-accent-400">
      每个规格维护独立采购成本与包装尺寸，保存后同步给所有引用草稿；成本或包装变更后需重新核价。
    </p>

    <!-- 批量编辑工具栏 -->
    <fieldset
      :disabled="disabled"
      class="mt-3 flex flex-wrap items-center gap-2 rounded-xl border border-accent-200/80 bg-accent-50/70 px-3 py-2 text-xs dark:border-dark-700 dark:bg-dark-900/50"
    >
      <label class="inline-flex cursor-pointer items-center gap-1.5 font-medium text-accent-700 dark:text-accent-200">
        <input
          type="checkbox"
          class="size-4 cursor-pointer accent-primary-600"
          aria-label="全选批量编辑 SKU"
          :checked="allVisibleSelected"
          :indeterminate="selectedVisibleCount > 0 && !allVisibleSelected"
          @change="toggleSelectAll(($event.target as HTMLInputElement).checked)"
        />
        全选
      </label>
      <span class="h-4 w-px bg-accent-200 dark:bg-dark-700" aria-hidden="true" />
      <select v-model="batchField" class="input h-8 !w-auto !rounded-lg !py-0 text-xs" aria-label="批量修改字段">
        <option v-for="[key, label] in batchFields" :key="key" :value="key">{{ label }}</option>
      </select>
      <select v-if="batchBoolean" v-model="batchValue" class="input h-8 !w-auto !rounded-lg !py-0 text-xs" aria-label="批量设置值">
        <option value="">请选择</option>
        <option value="true">是</option>
        <option value="false">否</option>
      </select>
      <select v-else-if="batchOptions" v-model="batchValue" class="input h-8 !w-auto !rounded-lg !py-0 text-xs" aria-label="批量设置值">
        <option value="">请选择</option>
        <option v-for="opt in batchOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
      </select>
      <input
        v-else
        v-model="batchValue"
        type="number"
        min="0"
        step="any"
        placeholder="输入数值"
        class="input h-8 !w-28 !rounded-lg !py-0 text-xs tabular-nums"
        aria-label="批量设置值"
      />
      <button
        type="button"
        class="btn btn-outline !min-h-8 !rounded-lg !px-2.5 !py-1 text-xs"
        :disabled="!selected.length || !batchValid"
        @click="applyBatch"
      >
        应用到选中 {{ selected.length }} 个 SKU
      </button>
      <button
        type="button"
        class="btn btn-outline !min-h-8 !rounded-lg !px-2.5 !py-1 text-xs !border-rose-200 !text-rose-700 hover:!bg-rose-50 dark:!border-rose-500/30 dark:!text-rose-300 dark:hover:!bg-rose-500/10"
        data-testid="batch-delete-skus"
        :disabled="!selectedDeletableCount"
        :title="selected.length && !selectedDeletableCount ? '所选 SKU 均已有平台发布记录，不能删除，请改为停用' : '删除选中的 SKU'"
        @click="requestDeleteSkus(selected)"
      >
        <PhTrash :size="13" aria-hidden="true" />删除选中<span v-if="selectedDeletableCount" class="tabular-nums"> {{ selectedDeletableCount }}</span>
      </button>
      <span class="ml-auto text-caption text-accent-500 dark:text-accent-400">修改后点击顶部「保存商品」生效</span>
    </fieldset>

    <!-- SKU 表格 -->
    <p v-if="!rows.length" class="py-8 text-center text-sm text-accent-500 dark:text-accent-400">暂无 SKU，请采集商品或添加一个规格。</p>
    <p v-else-if="!visibleRows.length" class="py-8 text-center text-sm text-accent-500 dark:text-accent-400">当前筛选下没有匹配的 SKU。</p>
    <div v-else class="mt-3 overflow-x-auto rounded-xl border border-accent-200/90 dark:border-dark-700">
      <table class="w-full text-left text-xs" :class="showProductDimensions ? 'min-w-[1740px]' : 'min-w-[1120px]'">
        <thead class="border-b border-accent-200/80 bg-accent-50/90 text-xs font-semibold text-accent-600 dark:border-dark-700 dark:bg-dark-900/80 dark:text-accent-300">
          <tr>
            <th class="w-9 px-2 py-2.5 text-center">选择</th>
            <th class="w-12 px-2 py-2.5 text-center">启用</th>
            <th class="w-20 px-2 py-2.5">图片</th>
            <th class="min-w-48 px-2 py-2.5">名称 / 规格</th>
            <th class="w-28 min-w-[6.5rem] px-1.5 py-2.5">采购成本 CNY</th>
            <th class="w-24 min-w-[6rem] px-1.5 py-2.5">供应商库存</th>
            <template v-if="showProductDimensions">
              <th v-for="field in productFields" :key="`prod-${field[0]}`" class="w-24 min-w-[5.5rem] px-1.5 py-2.5 whitespace-nowrap">{{ field[1] }} {{ field[2] }}</th>
            </template>
            <th class="w-32 min-w-[7.5rem] px-1.5 py-2.5 whitespace-nowrap">包装计算方式</th>
            <th class="w-32 min-w-[7.5rem] px-1.5 py-2.5 whitespace-nowrap">包材模板</th>
            <th v-for="field in fields" :key="field[0]" class="w-32 min-w-[7rem] px-1.5 py-2.5 whitespace-nowrap">{{ field[1] }}</th>
            <th class="w-28 px-2 py-2.5 text-right whitespace-nowrap">详情</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-accent-200/70 dark:divide-dark-700/70">
          <template v-for="row in visibleRows" :key="row.id">
            <tr
              :id="`product-sku-${row.id}`"
              class="align-middle transition-colors hover:bg-accent-50/70 dark:hover:bg-white/[0.03]"
              :class="!row.active ? 'bg-accent-50/70 opacity-60 dark:bg-dark-900/60' : selected.includes(row.id) ? 'bg-primary-50/40 dark:bg-primary-500/10' : ''"
            >
              <td class="px-2 py-2 text-center">
                <input
                  v-model="selected"
                  type="checkbox"
                  class="size-4 cursor-pointer accent-primary-600"
                  :value="row.id"
                  :aria-label="`批量选择 ${row.name}`"
                  :disabled="disabled"
                />
              </td>
              <td class="px-2 py-2 text-center">
                <input
                  v-model="row.active"
                  type="checkbox"
                  class="size-4 cursor-pointer accent-primary-600"
                  :disabled="disabled"
                  :aria-label="`启用 ${row.name}`"
                />
              </td>
              <td class="w-20 px-2 py-2">
                <button
                  v-if="skuImageUrl(row) && !failedImages.has(skuImageUrl(row))"
                  type="button"
                  class="block size-14 overflow-hidden rounded-xl border border-accent-200 bg-white transition hover:border-primary-400 focus-visible:ring-2 focus-visible:ring-primary-500 dark:border-dark-600 dark:bg-dark-900"
                  :aria-label="`预览 ${row.name} 的图片`"
                  @click="preview = { url: skuImageUrl(row), name: row.name }"
                >
                  <img :key="skuImageUrl(row)" :src="skuImageUrl(row)" referrerpolicy="no-referrer" :alt="`${row.name} 的图片`" loading="lazy" class="size-full object-contain" @error="failedImages.add(skuImageUrl(row))" />
                </button>
                <span
                  v-else
                  class="flex size-14 flex-col items-center justify-center gap-0.5 rounded-xl border border-dashed border-accent-300 bg-accent-50/70 p-1 text-center text-caption leading-tight text-accent-500 dark:border-dark-600 dark:bg-dark-900/50 dark:text-accent-400"
                >
                  <PhImage :size="14" aria-hidden="true" />
                  <span>{{ row.image_asset_id ? '图片不可用' : '未设置图片' }}</span>
                </span>
              </td>
              <td class="min-w-48 px-2 py-2">
                <input v-model="row.name" class="input h-8 !rounded-lg !py-0 text-xs font-medium" aria-label="SKU 名称" :disabled="disabled" />
                <div class="mt-1 flex flex-wrap items-center gap-1.5 text-caption text-accent-500 dark:text-accent-400">
                  <span v-if="isBundleRow(row)" class="rounded bg-primary-100 px-1.5 py-0.5 text-caption font-semibold text-primary-700 dark:bg-primary-500/20 dark:text-primary-300">组合 · {{ bundleUnits(row) }} 件</span>
                  <span v-if="isBundleRow(row)" class="truncate text-primary-700/80 dark:text-primary-300/80" :title="bundleSummary(row)">含：{{ bundleSummary(row) }}</span>
                  <span v-if="Object.values(row.options || {}).length" class="truncate">{{ Object.values(row.options || {}).join(' / ') }}</span>
                  <span v-if="!row.active" class="rounded bg-accent-200 px-1.5 py-0.5 text-caption font-semibold text-accent-700 dark:bg-dark-700 dark:text-accent-300">已停用</span>
                  <span
                    v-else-if="skuMissingFields(row).length"
                    class="inline-flex items-center gap-0.5 rounded bg-amber-100/90 px-1.5 py-0.5 text-caption font-medium text-amber-800 dark:bg-amber-500/15 dark:text-amber-300"
                    :title="`缺失：${skuMissingFields(row).join('、')}`"
                  >
                    <PhWarningCircle :size="11" aria-hidden="true" />缺 {{ skuMissingFields(row).length }} 项
                  </span>
                </div>
              </td>
              <td class="w-28 px-1.5 py-2">
                <input
                  v-model="row.cost_cny"
                  class="input h-8 !rounded-lg !py-0 text-xs tabular-nums"
                  :class="row.active && !isPositiveNumber(row.cost_cny) ? '!border-amber-400 dark:!border-amber-500/60' : ''"
                  type="number"
                  min="0"
                  step="0.01"
                  aria-label="采购成本 CNY"
                  :title="isBundleRow(row) ? `由子 SKU 自动求和派生：${bundleSummary(row)}` : undefined"
                  :disabled="disabled || isBundleRow(row)"
                />
              </td>
              <td class="w-24 px-1.5 py-2">
                <input v-model="row.supplier_stock" class="input h-8 !rounded-lg !py-0 text-xs tabular-nums" aria-label="供应商库存" :disabled="disabled" />
              </td>
              <template v-if="showProductDimensions">
                <td v-for="field in productFields" :key="`prod-${field[0]}`" class="w-24 min-w-[5.5rem] px-1.5 py-2">
                  <input
                    :value="row.product_dimensions?.[field[0]] ?? ''"
                    class="input h-8 !rounded-lg !py-0 text-xs tabular-nums"
                    type="number"
                    min="0"
                    step="any"
                    :aria-label="`${field[1]} ${field[2]}`"
                    :disabled="disabled || (isBundleRow(row) && field[0] === 'weight_kg')"
                    @input="setProductDimension(row, field[0], ($event.target as HTMLInputElement).value)"
                  />
                  <span
                    v-if="row.product_dimension_sources?.[field[0]]?.value === Number(row.product_dimensions?.[field[0]])"
                    class="block text-caption"
                    :class="row.product_dimension_sources[field[0]].kind === 'group' ? 'text-amber-700 dark:text-amber-300' : 'text-slate-500 dark:text-accent-300'"
                    :title="sourceTitle(row, field[0])"
                  >{{ sourceLabel(row, field[0]) }}</span>
                </td>
              </template>
              <td class="w-32 min-w-[7.5rem] px-1.5 py-2">
                <select
                  :value="row.package_mode || 'derived'"
                  class="input h-8 !rounded-lg !py-0 text-xs"
                  aria-label="包装计算方式"
                  title="独立估算只按净重推算毛重，手动填写停用包材模板。"
                  :disabled="disabled"
                  @change="row.package_mode = ($event.target as HTMLSelectElement).value as ProductSku['package_mode']"
                >
                  <option v-for="opt in packageModeOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
                </select>
              </td>
              <td class="w-32 min-w-[7.5rem] px-1.5 py-2">
                <select
                  :value="row.packaging_profile || 'auto'"
                  class="input h-8 !rounded-lg !py-0 text-xs"
                  aria-label="包材模板"
                  :disabled="disabled || row.package_mode === 'manual'"
                  @change="row.packaging_profile = ($event.target as HTMLSelectElement).value as ProductSku['packaging_profile']"
                >
                  <option v-for="opt in packagingProfileOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
                </select>
              </td>
              <td v-for="field in fields" :key="field[0]" class="w-32 min-w-[7rem] px-1.5 py-2">
                <input
                  v-model="row.package_dimensions[field[0]]"
                  class="input h-8 !rounded-lg !py-0 text-xs tabular-nums"
                  :class="row.active && !isPositiveNumber(row.package_dimensions?.[field[0]]) ? '!border-amber-400 dark:!border-amber-500/60' : ''"
                  type="number"
                  min="0"
                  step="any"
                  :aria-label="field[1]"
                  :disabled="disabled"
                  @input="() => { if (isBundleRow(row) && field[0] === 'weight_kg') row.weight_override = true }"
                />
                <small
                  v-if="isBundleRow(row) && field[0] === 'weight_kg'"
                  class="mt-0.5 block text-caption leading-tight text-accent-500 dark:text-accent-400"
                >
                  {{ row.weight_override ? '手动微调' : packageFieldState(row, field[0]) === 'derived' ? '单包派生' : '自动求和' }}
                </small>
                <div class="mt-1 flex flex-col items-start gap-0.5 text-caption leading-tight">
                  <span
                    class="whitespace-nowrap tabular-nums"
                    :class="packageFieldState(row, field[0]) === 'measured'
                      ? 'text-primary-700 dark:text-primary-300'
                      : 'text-amber-700 dark:text-amber-300'"
                    :title="row.package_estimates?.[field[0]]?.basis"
                    :data-testid="`pkg-state-${row.id}-${field[0]}`"
                  >
                    {{ packageStateLabel(packageFieldState(row, field[0])) }}<span v-if="packageFieldState(row, field[0]) !== 'measured' && packageFieldState(row, field[0]) !== 'missing' && row.package_estimates?.[field[0]]" class="ml-1 opacity-85">{{ row.package_estimates[field[0]].low }}–{{ row.package_estimates[field[0]].high }}</span>
                  </span>
                  <button
                    v-if="packageFieldState(row, field[0]) !== 'measured' && packageFieldState(row, field[0]) !== 'missing'"
                    type="button"
                    class="whitespace-nowrap underline text-primary-700 hover:text-primary-900 dark:text-primary-300"
                    :disabled="disabled"
                    :data-testid="`confirm-measured-${row.id}-${field[0]}`"
                    @click="confirmFieldMeasured(row, field[0])"
                  >
                    确认为实测
                  </button>
                </div>
              </td>
              <td class="whitespace-nowrap px-2 py-2 text-right">
                <div class="inline-flex items-center gap-1">
                  <button
                    v-if="rowHasActiveEstimates(row)"
                    type="button"
                    class="btn btn-outline !h-7 !rounded-lg !px-2 !py-0 text-caption"
                    :disabled="disabled"
                    :data-testid="`confirm-row-measured-${row.id}`"
                    @click="confirmRowMeasured(row)"
                  >
                    整行实测
                  </button>
                  <button
                    v-if="isBundleRow(row)"
                    type="button"
                    class="btn btn-outline !h-7 !rounded-lg !px-2 !py-0 text-caption"
                    :disabled="disabled"
                    @click="editingBundleId = row.id; bundleDialogOpen = true"
                  >
                    配比
                  </button>
                  <button
                    type="button"
                    class="grid size-7 place-items-center rounded-lg border border-accent-200 bg-white text-accent-600 transition hover:bg-accent-100 hover:text-accent-950 dark:border-dark-600 dark:bg-dark-800 dark:text-accent-300 dark:hover:bg-dark-700"
                    :aria-label="`编辑 ${row.name} 详情`"
                    :aria-expanded="expanded === row.id"
                    title="展开 SKU 详情（图片、条码、电池/液体、规格属性）"
                    @click="expanded = expanded === row.id ? '' : row.id"
                  >
                    <PhCaretDown :size="14" class="transition-transform" :class="expanded === row.id ? 'rotate-180 text-primary-600 dark:text-primary-400' : ''" aria-hidden="true" />
                  </button>
                  <button
                    v-if="!row.source_sku_id"
                    type="button"
                    class="grid size-7 place-items-center rounded-lg border border-accent-200 bg-white transition disabled:opacity-40 dark:border-dark-600 dark:bg-dark-800"
                    :class="row.active ? 'text-amber-600 hover:border-amber-300 hover:bg-amber-50 dark:text-amber-400 dark:hover:bg-amber-500/10' : 'text-primary-600 hover:border-primary-300 hover:bg-primary-50 dark:text-primary-400 dark:hover:bg-primary-500/10'"
                    :aria-label="row.active ? '停用 SKU' : '重新启用 SKU'"
                    :title="row.active ? '停用 SKU' : '重新启用 SKU'"
                    :disabled="disabled"
                    @click="row.active = !row.active"
                  >
                    <PhProhibit v-if="row.active" :size="14" aria-hidden="true" />
                    <PhArrowCounterClockwise v-else :size="14" aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    class="grid size-7 place-items-center rounded-lg border border-accent-200 bg-white text-rose-600 transition hover:border-rose-300 hover:bg-rose-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-dark-600 dark:bg-dark-800 dark:text-rose-400 dark:hover:bg-rose-500/10"
                    :data-testid="`delete-sku-${row.id}`"
                    :aria-label="`删除 SKU ${skuDisplayName(row)}`"
                    :title="isPublishedSku(row) ? '已有平台发布或待确认记录，不能删除，请改为停用' : '删除 SKU'"
                    :disabled="disabled || isPublishedSku(row)"
                    @click="requestDeleteSkus([row.id])"
                  >
                    <PhTrash :size="14" aria-hidden="true" />
                  </button>
                </div>
              </td>
            </tr>
            <tr v-if="expanded === row.id">
              <td :colspan="13 + (showProductDimensions ? productFields.length : 0)" class="bg-accent-50/70 p-4 dark:bg-dark-950/70">
                <div class="grid gap-3 md:grid-cols-3">
                  <SkuImagePicker v-model="row.image_asset_id" :images="images" :disabled="disabled" :label="`${row.name} 的图片`" />
                  <label class="block text-xs font-medium text-accent-700 dark:text-accent-200">
                    统一货号（跨平台共享）
                    <input v-model="row.master_sku" class="input mt-1.5 h-9 !rounded-lg font-mono text-xs" placeholder="保存后自动生成稳定货号" :disabled="disabled" />
                  </label>
                  <label class="block text-xs font-medium text-accent-700 dark:text-accent-200">
                    商品条码（UPC / EAN）
                    <input v-model="row.barcode" class="input mt-1.5 h-9 !rounded-lg font-mono text-xs" placeholder="未分配条码" :disabled="disabled" />
                  </label>
                </div>
                <div class="mt-3 flex flex-wrap items-center gap-5 text-xs text-accent-700 dark:text-accent-200">
                  <label class="inline-flex cursor-pointer items-center gap-1.5">
                    <input v-model="row.battery" type="checkbox" class="size-4 accent-primary-600" :disabled="disabled" />含电池
                  </label>
                  <label class="inline-flex cursor-pointer items-center gap-1.5">
                    <input v-model="row.liquid" type="checkbox" class="size-4 accent-primary-600" :disabled="disabled" />含液体
                  </label>
                  <label class="inline-flex items-center gap-1.5" title="仅填本款发货时不可压缩的容器总容量。单卖配件、适配容量或未确认时留空。">
                    刚性容量 mL
                    <input
                      :value="row.rigid_capacity_ml"
                      class="input h-8 !w-32 !rounded-lg !py-0 text-xs"
                      type="number" min="0" step="any" placeholder="未确认留空"
                      :disabled="disabled" aria-label="刚性容量 mL"
                      @input="setRigidCapacity(row, $event)"
                    />
                  </label>
                  <span v-if="row.source_sku_id" class="ml-auto font-mono text-caption text-accent-500 dark:text-accent-400">来源 SKU：{{ row.source_sku_id }}</span>
                </div>
                <p v-if="row.product_dimension_basis" class="mt-3 break-words text-xs text-accent-700 dark:text-accent-200">
                  <strong>本体资料依据</strong> {{ row.product_dimension_basis }}
                </p>
                <div v-if="expandedOcr && ['ready', 'empty'].includes(expandedOcr.status)" class="mt-3 text-xs leading-6 text-accent-700 dark:text-accent-200">
                  <span v-if="expandedOcr.status === 'empty'">本款原图未识别到文字</span>
                  <template v-else>
                    <strong>原图标注</strong>
                    <template v-for="[key, label, unit] in productFields" :key="key">
                      <span v-if="expandedOcr.candidates[key]" class="ml-3">{{ label }} {{ expandedOcr.candidates[key] }} {{ unit }}</span>
                    </template>
                    <span v-if="!Object.keys(expandedOcr.candidates).length" class="ml-3">请核对原图</span>
                    <ul class="max-h-36 overflow-y-auto break-all whitespace-normal">
                      <li v-for="(line, index) in expandedOcr.lines" :key="index">
                        {{ line.text }} <span class="ml-2 text-accent-500 dark:text-accent-400">置信度 {{ (line.score * 100).toFixed(1) }}%</span>
                      </li>
                    </ul>
                  </template>
                </div>
                <ProductAttributesEditor
                  v-model="row.options"
                  empty-message="尚未设置属性"
                  title="规格属性"
                  description="按实际商品填写颜色、尺寸等维度；不会自动生成不存在的组合。"
                  :disabled="disabled"
                />
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
  </section>

  <WorkspaceDialog :open="Boolean(preview)" title="SKU 图片预览" @close="preview = null">
    <img v-if="preview" :src="preview.url" referrerpolicy="no-referrer" :alt="`${preview.name} 的图片完整预览`" class="mx-auto max-h-[70dvh] max-w-full object-contain" />
  </WorkspaceDialog>

  <WorkspaceDialog
    :open="pendingDeleteIds.length > 0"
    title="确认删除 SKU"
    width="480px"
    data-testid="sku-delete-dialog"
    @close="pendingDeleteIds = []"
  >
    <div class="space-y-3 text-sm text-accent-700 dark:text-accent-200">
      <p v-if="deletePlan.deletableRows.length">
        确定删除以下 <strong>{{ deletePlan.deletableRows.length }}</strong> 个 SKU 吗？
      </p>
      <ul v-if="deletePlan.deletableRows.length" class="max-h-40 space-y-1 overflow-y-auto rounded-lg border border-accent-200/80 bg-accent-50/70 px-3 py-2 text-xs dark:border-dark-700 dark:bg-dark-900/60">
        <li v-for="item in deletePlan.deletableRows.slice(0, 8)" :key="item.id" class="flex items-center justify-between gap-2">
          <span class="truncate font-medium text-accent-900 dark:text-white">{{ skuDisplayName(item) }}</span>
          <span v-if="isBundleRow(item)" class="shrink-0 rounded bg-primary-100 px-1.5 py-0.5 text-caption text-primary-700 dark:bg-primary-500/20 dark:text-primary-300">组合</span>
        </li>
        <li v-if="deletePlan.deletableRows.length > 8" class="text-caption text-accent-500 dark:text-accent-400">
          等共 {{ deletePlan.deletableRows.length }} 个 SKU
        </li>
      </ul>
      <div
        v-if="deletePlan.publishedBlocked.length"
        class="rounded-lg border border-amber-200 bg-amber-50/80 px-3 py-2 text-xs text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
      >
        以下 {{ deletePlan.publishedBlocked.length }} 个 SKU 已有平台发布或待确认记录，将保留不被删除（可改为停用）：
        {{ deletePlan.publishedBlocked.map(skuDisplayName).join('、') }}
      </div>
      <div
        v-if="deletePlan.bundleBlockers.length"
        role="alert"
        class="space-y-2 rounded-lg border border-rose-200 bg-rose-50/80 px-3 py-2.5 text-xs text-rose-800 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200"
      >
        <p class="font-semibold">存在正在引用待删 SKU 的组合 SKU，无法单独删除：</p>
        <ul class="list-disc space-y-1 pl-4">
          <li v-for="blocker in deletePlan.bundleBlockers" :key="blocker.bundle.id">
            组合「{{ skuDisplayName(blocker.bundle) }}」引用了 {{ blocker.children.map(skuDisplayName).join('、') }}
            <span v-if="blocker.published">（该组合已有发布记录，不能删除）</span>
          </li>
        </ul>
        <button
          v-if="deletePlan.canIncludeBundles"
          type="button"
          class="btn btn-outline !min-h-7 !rounded-lg !px-2.5 !py-1 text-xs !border-rose-300 !text-rose-700 hover:!bg-rose-100 dark:!border-rose-500/40 dark:!text-rose-200"
          data-testid="include-blocking-bundles"
          @click="includeBlockingBundles"
        >
          一并删除以上 {{ deletePlan.bundleBlockers.length }} 个组合 SKU
        </button>
      </div>
      <p class="text-xs text-accent-500 dark:text-accent-400">
        删除后将同步从尚未发布该规格的草稿中移除；点击顶部「保存商品」后生效（保存前刷新可恢复）。
      </p>
    </div>
    <template #footer>
      <div class="flex justify-end gap-2">
        <button type="button" class="btn btn-outline" @click="pendingDeleteIds = []">取消</button>
        <button
          type="button"
          class="btn !border-rose-600 !bg-rose-600 !text-white hover:!bg-rose-700 disabled:opacity-40"
          data-testid="confirm-delete-skus"
          :disabled="!deletePlan.canConfirm"
          @click="confirmDeleteSkus"
        >
          确认删除
        </button>
      </div>
    </template>
  </WorkspaceDialog>

  <BundleSkuDialog
    :open="bundleDialogOpen"
    :skus="rows"
    :images="images"
    :editing-sku="editingBundleSku"
    :show-selected-toggle="false"
    @close="bundleDialogOpen = false"
    @submit="applyBundleForm"
  />
</template>

<style scoped>
.sku-filter-pill {
  @apply rounded-lg px-2 py-1 font-medium text-accent-600 transition hover:bg-accent-100 hover:text-accent-950 dark:text-accent-300 dark:hover:bg-white/5 dark:hover:text-white;
}
.sku-filter-pill[aria-pressed='true'] {
  @apply bg-primary-50 font-semibold text-primary-700 dark:bg-primary-500/15 dark:text-primary-300;
}
.sku-filter-pill--warn {
  @apply text-amber-700 dark:text-amber-300;
}
</style>
