<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import type { ImageAsset, ProductSku, ProductSkuBundleComponent } from '@/types/workflow'

export interface BundleSkuFormResult {
  sku_id: string
  name: string
  bundle_components: ProductSkuBundleComponent[]
  weight_override: boolean
  weight_kg?: number
  package_dimensions?: {
    length_cm?: number
    width_cm?: number
    height_cm?: number
  }
  barcode: string
  active: boolean
  selected: boolean
}

const props = withDefaults(
  defineProps<{
    open: boolean
    skus: ProductSku[]
    images?: ImageAsset[]
    editingSku?: ProductSku | null
    editingSelected?: boolean
    locked?: boolean
    saving?: boolean
    error?: string
    showSelectedToggle?: boolean
  }>(),
  {
    images: () => [],
    editingSku: null,
    editingSelected: true,
    locked: false,
    saving: false,
    error: '',
    showSelectedToggle: true,
  },
)

const emit = defineEmits<{
  close: []
  submit: [payload: BundleSkuFormResult]
}>()

const name = ref('')
const isManualName = ref(false)
const quantities = ref<Record<string, number>>({})
const weightOverride = ref(false)
const customWeight = ref('')
const lengthCm = ref('')
const widthCm = ref('')
const heightCm = ref('')
const barcode = ref('')
const active = ref(true)
const selected = ref(true)
const localError = ref('')

const atomicSkus = computed(() =>
  props.skus.filter(sku => !(sku.bundle_components && sku.bundle_components.length > 0)),
)

const imageMap = computed(() => {
  const map = new Map<string, string>()
  for (const img of props.images || []) {
    const url = img.previewUrl || img.url || ''
    if (img.id && url) map.set(img.id, url)
  }
  return map
})

function formatBundleName(items: Array<{ sku: ProductSku; quantity: number }>): string {
  if (!items.length) return ''
  if (items.length === 1) {
    const only = items[0]!
    return `${only.sku.name || only.sku.id}×${only.quantity}`
  }
  return items
    .map(({ sku, quantity }) => (quantity > 1 ? `${sku.name || sku.id}×${quantity}` : sku.name || sku.id))
    .join(' + ')
}

function resetForm() {
  localError.value = ''
  const target = props.editingSku
  if (target) {
    const next: Record<string, number> = {}
    for (const comp of target.bundle_components || []) {
      if (comp.sku_id && comp.quantity > 0) next[comp.sku_id] = comp.quantity
    }
    quantities.value = next
    const existingName = (target.name || '').trim()
    const autoName = formatBundleName(
      atomicSkus.value
        .filter(sku => (next[sku.id] || 0) > 0)
        .map(sku => ({ sku, quantity: next[sku.id] || 1 })),
    )
    name.value = existingName || autoName
    isManualName.value = Boolean(existingName) && existingName !== autoName
    weightOverride.value = target.weight_override === true
    customWeight.value = target.weight_override ? String(target.package_dimensions?.weight_kg || '') : ''
    lengthCm.value = String(target.package_dimensions?.length_cm || '')
    widthCm.value = String(target.package_dimensions?.width_cm || '')
    heightCm.value = String(target.package_dimensions?.height_cm || '')
    barcode.value = String(target.barcode || '')
    active.value = target.active !== false
    selected.value = props.editingSelected
  } else {
    name.value = ''
    isManualName.value = false
    quantities.value = {}
    weightOverride.value = false
    customWeight.value = ''
    lengthCm.value = ''
    widthCm.value = ''
    heightCm.value = ''
    barcode.value = ''
    active.value = true
    selected.value = true
  }
}

watch(
  () => [props.open, props.editingSku?.id] as const,
  ([isOpen]) => {
    if (isOpen) resetForm()
  },
  { immediate: true },
)

function toggleComponent(skuId: string, checked: boolean) {
  if (props.locked) return
  const next = { ...quantities.value }
  if (checked) next[skuId] = Math.max(1, next[skuId] || 1)
  else delete next[skuId]
  quantities.value = next
}

function setQuantity(skuId: string, raw: string) {
  if (props.locked) return
  const parsed = Math.floor(Number(raw))
  if (!Number.isFinite(parsed) || parsed < 1) return
  quantities.value = { ...quantities.value, [skuId]: Math.min(1000, parsed) }
}

const selectedComponents = computed(() =>
  atomicSkus.value
    .filter(sku => (quantities.value[sku.id] || 0) > 0)
    .map(sku => ({ sku, quantity: quantities.value[sku.id] || 1 })),
)

const totalUnits = computed(() =>
  selectedComponents.value.reduce((sum, item) => sum + item.quantity, 0),
)

const componentsChanged = computed(() => {
  if (!props.editingSku) return false
  const norm = (list: ProductSkuBundleComponent[]) =>
    JSON.stringify([...list].sort((a, b) => a.sku_id.localeCompare(b.sku_id)).map(c => [c.sku_id, c.quantity]))
  const prev = props.editingSku.bundle_components || []
  const curr = selectedComponents.value.map(item => ({ sku_id: item.sku.id, quantity: item.quantity }))
  return norm(prev) !== norm(curr)
})

const hasOldEdges = computed(() => {
  const dims = props.editingSku?.package_dimensions || {}
  return Boolean(dims.length_cm || dims.width_cm || dims.height_cm)
})

function formatNum(value: number): string {
  const text = value.toFixed(4).replace(/\.?0+$/, '')
  return text === '' || text === '-0' ? '0' : text
}

const derivedCost = computed(() => {
  if (!selectedComponents.value.length) return { value: '', formula: '' }
  let sum = 0
  const parts: string[] = []
  for (const { sku, quantity } of selectedComponents.value) {
    const raw = String(sku.cost_cny ?? '').trim()
    const num = Number(raw)
    if (!raw || !Number.isFinite(num) || num < 0) {
      return { value: '', formula: `「${sku.name || sku.id}」缺少采购价` }
    }
    sum += num * quantity
    parts.push(`${sku.name || sku.id} ¥${raw}×${quantity}`)
  }
  const value = formatNum(sum)
  return { value, formula: `${parts.join(' + ')} = ¥${value}` }
})

const derivedWeight = computed(() => {
  if (!selectedComponents.value.length) return ''
  let sum = 0
  for (const { sku, quantity } of selectedComponents.value) {
    const raw = String(sku.package_dimensions?.weight_kg ?? '').trim()
    const num = Number(raw)
    if (!raw || !Number.isFinite(num) || num <= 0) return ''
    sum += num * quantity
  }
  return formatNum(sum)
})

const derivedStock = computed(() => {
  if (!selectedComponents.value.length) return ''
  let minSets = Infinity
  for (const { sku, quantity } of selectedComponents.value) {
    const raw = String(sku.supplier_stock ?? '').trim()
    if (!/^\d+$/.test(raw)) return ''
    minSets = Math.min(minSets, Math.floor(Number(raw) / quantity))
  }
  return Number.isFinite(minSets) ? String(minSets) : ''
})

const derivedBattery = computed(() => selectedComponents.value.some(item => item.sku.battery === true))
const derivedLiquid = computed(() => selectedComponents.value.some(item => item.sku.liquid === true))

const suggestedName = computed(() => formatBundleName(selectedComponents.value))

watch(suggestedName, (next) => {
  if (!isManualName.value) {
    name.value = next
  }
})

function onNameInput(event: Event) {
  const value = (event.target as HTMLInputElement).value
  name.value = value
  isManualName.value = value.trim() !== suggestedName.value
}

function resetToSuggestedName() {
  if (!suggestedName.value) return
  isManualName.value = false
  name.value = suggestedName.value
}

function parseOptionalPositive(raw: string, label: string): number | undefined {
  const cleaned = raw.trim()
  if (!cleaned) return undefined
  const num = Number(cleaned)
  if (!Number.isFinite(num) || num <= 0) {
    throw new Error(`${label}必须大于 0`)
  }
  return num
}

function handleSubmit() {
  localError.value = ''
  const trimmedName = name.value.trim()
  if (!trimmedName) {
    localError.value = '请填写组合 SKU 名称。'
    return
  }
  if (totalUnits.value < 2) {
    localError.value = '请至少选择 2 件商品（支持单 SKU 数量 ≥ 2 或多个 SKU 混搭）。'
    return
  }
  let parsedWeight: number | undefined
  let dims: { length_cm?: number; width_cm?: number; height_cm?: number } | undefined
  try {
    if (weightOverride.value) {
      parsedWeight = parseOptionalPositive(customWeight.value, '手动微调重量')
      if (parsedWeight === undefined) {
        localError.value = '开启手动微调重量时，请填写大于 0 的重量（kg）。'
        return
      }
    }
    const l = parseOptionalPositive(lengthCm.value, '包装长')
    const w = parseOptionalPositive(widthCm.value, '包装宽')
    const h = parseOptionalPositive(heightCm.value, '包装高')
    const edgesChangedFromOld =
      !props.editingSku
      || String(props.editingSku.package_dimensions?.length_cm || '') !== lengthCm.value.trim()
      || String(props.editingSku.package_dimensions?.width_cm || '') !== widthCm.value.trim()
      || String(props.editingSku.package_dimensions?.height_cm || '') !== heightCm.value.trim()
    if ((l !== undefined || w !== undefined || h !== undefined) && (!componentsChanged.value || edgesChangedFromOld)) {
      dims = {}
      if (l !== undefined) dims.length_cm = l
      if (w !== undefined) dims.width_cm = w
      if (h !== undefined) dims.height_cm = h
    }
  } catch (err) {
    localError.value = err instanceof Error ? err.message : '包装尺寸格式无效'
    return
  }
  emit('submit', {
    sku_id: props.editingSku?.id || '',
    name: trimmedName,
    bundle_components: selectedComponents.value.map(item => ({
      sku_id: item.sku.id,
      quantity: item.quantity,
    })),
    weight_override: weightOverride.value,
    ...(parsedWeight !== undefined ? { weight_kg: parsedWeight } : {}),
    ...(dims ? { package_dimensions: dims } : {}),
    barcode: barcode.value.trim(),
    active: active.value,
    selected: active.value && selected.value,
  })
}
</script>

<template>
  <WorkspaceDialog
    :open="open"
    :title="editingSku ? '编辑组合 SKU' : '添加组合 SKU'"
    width="680px"
    :close-disabled="saving"
    @close="emit('close')"
  >
    <div class="space-y-4 text-sm">
      <p
        v-if="locked"
        class="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200"
      >
        该组合 SKU 已有平台发布记录，子 SKU 构成已锁定不可修改（避免老订单买错货）。如需更换配比，请停用后新建组合 SKU。
      </p>

      <div>
        <div class="flex items-center justify-between gap-2">
          <label class="font-medium text-accent-800 dark:text-accent-100">组合 SKU 名称</label>
          <button
            type="button"
            class="text-xs text-primary-600 hover:underline disabled:opacity-40 dark:text-primary-400"
            :disabled="saving || !suggestedName || (!isManualName && name.trim() === suggestedName)"
            @click="resetToSuggestedName"
          >
            重置为自动名称
          </button>
        </div>
        <input
          aria-label="组合 SKU 名称"
          :value="name"
          type="text"
          class="input mt-1"
          placeholder="勾选子件后自动生成，例如：2.5L×3 + 1.75L×3"
          :disabled="saving"
          @input="onNameInput"
        />
        <p class="mt-1 text-caption text-accent-500">
          仅用于 ERP 内部辨认，不会作为买家可见规格发给平台；真实构成以所选子件与数量为准。
        </p>
      </div>

      <div>
        <div class="mb-1.5 flex items-center justify-between">
          <span class="font-medium text-accent-800 dark:text-accent-100">选择要组合的现有 SKU（同商品内，总件数 ≥ 2）</span>
          <span class="text-xs text-accent-500 tabular-nums">已选 {{ selectedComponents.length }} 种 · 共 {{ totalUnits }} 件</span>
        </div>
        <div class="max-h-56 divide-y divide-accent-100 overflow-y-auto rounded-xl border border-accent-200 dark:divide-dark-700 dark:border-dark-700">
          <div
            v-for="sku in atomicSkus"
            :key="sku.id"
            class="flex items-center gap-3 px-3 py-2"
            :class="(quantities[sku.id] || 0) > 0 ? 'bg-primary-50/50 dark:bg-primary-500/10' : ''"
          >
            <input
              type="checkbox"
              class="size-4 accent-primary-600"
              :checked="(quantities[sku.id] || 0) > 0"
              :disabled="saving || locked"
              :aria-label="`选择子 SKU ${sku.name || sku.id}`"
              @change="toggleComponent(sku.id, ($event.target as HTMLInputElement).checked)"
            />
            <img
              v-if="sku.image_asset_id && imageMap.get(sku.image_asset_id)"
              :src="imageMap.get(sku.image_asset_id)"
              alt=""
              class="size-9 shrink-0 rounded-lg border border-accent-200 object-cover dark:border-dark-600"
            />
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-1.5">
                <span class="truncate font-medium">{{ sku.name || sku.id }}</span>
                <span v-if="!sku.active" class="rounded bg-red-100 px-1 py-0.5 text-caption text-red-700 dark:bg-red-500/20 dark:text-red-300">已停用</span>
                <span v-if="sku.battery" class="rounded bg-amber-100 px-1 py-0.5 text-caption text-amber-800 dark:bg-amber-500/20 dark:text-amber-300">含电</span>
                <span v-if="sku.liquid" class="rounded bg-sky-100 px-1 py-0.5 text-caption text-sky-800 dark:bg-sky-500/20 dark:text-sky-300">含液</span>
              </div>
              <p class="truncate text-xs text-accent-500">
                成本 ¥{{ sku.cost_cny || '—' }} · 重量 {{ sku.package_dimensions?.weight_kg || '—' }} kg · 库存 {{ sku.supplier_stock || '—' }}
              </p>
            </div>
            <label v-if="(quantities[sku.id] || 0) > 0" class="flex items-center gap-1 text-xs">
              <span>×</span>
              <input
                type="number"
                min="1"
                max="1000"
                step="1"
                class="input !h-8 w-16 !px-2 !py-0 text-center tabular-nums"
                :value="quantities[sku.id]"
                :disabled="saving || locked"
                :aria-label="`${sku.name || sku.id} 数量`"
                @input="setQuantity(sku.id, ($event.target as HTMLInputElement).value)"
              />
            </label>
          </div>
          <p v-if="!atomicSkus.length" class="p-4 text-center text-xs text-accent-500">
            当前商品暂无可组合的单品 SKU。
          </p>
        </div>
      </div>

      <div class="rounded-xl bg-accent-50 p-3 text-xs dark:bg-dark-900">
        <div class="grid gap-2 sm:grid-cols-2">
          <div>
            <span class="text-accent-500">自动派生采购价：</span>
            <strong class="tabular-nums">{{ derivedCost.value ? `¥${derivedCost.value}` : '待补齐子件成本' }}</strong>
            <p v-if="derivedCost.formula" class="mt-0.5 text-caption text-accent-500">{{ derivedCost.formula }}</p>
          </div>
          <div>
            <span class="text-accent-500">自动求和重量：</span>
            <strong class="tabular-nums">{{ derivedWeight ? `${derivedWeight} kg` : '待补齐子件重量' }}</strong>
            <p class="mt-0.5 text-caption text-accent-500">
              参考库存 {{ derivedStock || '—' }} · {{ derivedBattery ? '含电池' : '不含电池' }} · {{ derivedLiquid ? '含液体' : '不含液体' }}
            </p>
          </div>
        </div>
      </div>

      <div class="space-y-2">
        <label class="inline-flex cursor-pointer items-center gap-2 text-xs">
          <input v-model="weightOverride" type="checkbox" class="size-4 accent-primary-600" :disabled="saving" />
          <span>手动微调打包后毛重（如额外增加外箱/袋子重量）</span>
        </label>
        <div v-if="weightOverride" class="max-w-48">
          <input
            v-model="customWeight"
            aria-label="打包毛重（kg）"
            type="number"
            min="0"
            step="any"
            class="input !h-8 text-xs tabular-nums"
            placeholder="打包毛重 kg"
            :disabled="saving"
          />
        </div>
      </div>

      <div>
        <div class="mb-1 flex items-center justify-between text-xs">
          <span class="font-medium text-accent-700 dark:text-accent-200">外箱包装尺寸 cm（可留空，交由 AI 根据叠放/并排特征估算）</span>
        </div>
        <p
          v-if="componentsChanged && hasOldEdges"
          class="mb-2 rounded-lg bg-amber-50 px-2.5 py-1.5 text-caption text-amber-800 dark:bg-amber-500/15 dark:text-amber-300"
        >
          组合构成已变化：若未修改下方长宽高，保存后将自动清空旧三边尺寸及估算标记，方便重新估算。
        </p>
        <div class="grid grid-cols-3 gap-2">
          <label class="text-xs">长 cm<input v-model="lengthCm" type="number" min="0" step="any" class="input mt-1 !h-8 text-xs tabular-nums" placeholder="可留空" :disabled="saving" /></label>
          <label class="text-xs">宽 cm<input v-model="widthCm" type="number" min="0" step="any" class="input mt-1 !h-8 text-xs tabular-nums" placeholder="可留空" :disabled="saving" /></label>
          <label class="text-xs">高 cm<input v-model="heightCm" type="number" min="0" step="any" class="input mt-1 !h-8 text-xs tabular-nums" placeholder="可留空" :disabled="saving" /></label>
        </div>
      </div>

      <div class="grid gap-3 sm:grid-cols-2">
        <label class="text-xs">独立条码 / UPC（留空可稍后统一分配）
          <input v-model="barcode" type="text" class="input mt-1 !h-8 text-xs" placeholder="不得与子 SKU 重复" :disabled="saving" />
        </label>
        <div class="flex flex-wrap items-end gap-4 pb-1 text-xs">
          <label v-if="editingSku" class="inline-flex cursor-pointer items-center gap-1.5">
            <input v-model="active" type="checkbox" class="size-4 accent-primary-600" :disabled="saving" />
            <span>启用该组合 SKU</span>
          </label>
          <label v-if="showSelectedToggle" class="inline-flex cursor-pointer items-center gap-1.5">
            <input v-model="selected" type="checkbox" class="size-4 accent-primary-600" :disabled="saving || !active" />
            <span>在当前草稿勾选发布</span>
          </label>
        </div>
      </div>

      <p v-if="localError || error" class="rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700 dark:bg-red-500/15 dark:text-red-300">
        {{ localError || error }}
      </p>
    </div>

    <template #footer>
      <div class="flex justify-end gap-2">
        <button type="button" class="btn btn-outline" :disabled="saving" @click="emit('close')">取消</button>
        <button type="button" class="btn btn-primary" :disabled="saving || totalUnits < 2" @click="handleSubmit">
          {{ saving ? '保存中…' : (editingSku ? '保存修改' : '创建组合 SKU') }}
        </button>
      </div>
    </template>
  </WorkspaceDialog>
</template>
