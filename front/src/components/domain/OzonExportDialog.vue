<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { PhArrowLeft, PhCalculator, PhCaretDown, PhCaretUp, PhSparkle } from '@phosphor-icons/vue'
import OzonCommissionPanel from './OzonCommissionPanel.vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import {
  aiFillOzonExport,
  generateOzonExport,
  previewOzonExport,
  type OzonExportPreview,
  type OzonExportPricingMode,
  type OzonExportPricingRequest,
  type OzonExportRequest,
  type OzonExportRow,
  type OzonExportTemplateAttribute,
} from '@/api/ozonExport'
import type { BackendOzonExportDownload } from '@/types/workflow.generated'

const props = defineProps<{ open: boolean; listingIds: string[]; accountId: string }>()
const emit = defineEmits<{ close: [] }>()

const step = ref(0)
const busy = ref(false)
const error = ref('')
const downloadNotice = ref('')
const templateName = ref('')
const templateBase64 = ref('')
const preview = ref<OzonExportPreview | null>(null)
const file = ref<BackendOzonExportDownload | null>(null)
const overrides = ref<OzonExportRequest['overrides']>({})
const editing = ref<OzonExportRow | null>(null)
const editValues = ref<Record<string, string>>({})
const showTitles = ref(false)
const showOptionalAttributes = ref(true)
const aiFilling = ref(false)
const aiNotice = ref('')
const aiFilledCols = ref<Record<string, string[]>>({})

const pricingMode = ref<OzonExportPricingMode>('recalculate')
const showAdvancedPricing = ref(false)
const pricingForm = ref(defaultPricingForm())
const commissionBandLabels = ['≤ 1,500 ₽', '1,500.01–5,000 ₽', '> 5,000 ₽']
const previewPricingKey = ref('')
const pricingDirty = computed(() => !!preview.value && previewPricingKey.value !== JSON.stringify(pricingPayload()))

const marginPresets = [
  { label: '亏损 -5%', value: '-5' },
  { label: '保本 0%', value: '0' },
  { label: '盈利 5%', value: '5' },
  { label: '盈利 15%', value: '15' },
] as const
const strategy = computed(() => {
  const margin = Number(pricingForm.value.target_margin_percent)
  if (!Number.isFinite(margin)) return '请核对利润率'
  return margin < 0 ? '亏损' : margin > 0 ? '盈利' : '保本'
})
const manualRows = computed(() => preview.value?.rows.filter(hasManualPriceOverride) ?? [])

let epoch = 0
const downloadUrls = new Set<string>()
const previewQuery = ref('')
const previewRows = computed(() => {
  const q = previewQuery.value.trim().toLowerCase()
  return (preview.value?.rows || []).filter(row => !q || [row.seller_sku, row.fields.variant, row.fields.size_cm, row.title_before]
    .some(value => String(value || '').toLowerCase().includes(q)))
})
const changedTitles = computed(() => preview.value?.rows.filter(row => row.title_changed) || [])
const isRecalculate = computed(() => pricingMode.value === 'recalculate')
const pricingSummary = computed(() => preview.value?.pricing || null)

const baseFields = [
  ['title', '商品名称'],
  ['price', '价格 CNY'],
  ['brand', '品牌'],
  ['model', '型号名称（用于合并商品卡片）'],
  ['weight_g', '毛重 g'],
  ['width_mm', '包装宽度 mm'],
  ['height_mm', '包装高度 mm'],
  ['length_mm', '包装长度 mm'],
  ['barcode', '条码'],
] as const

const editFields = computed(() => {
  const fields: Array<readonly [string, string]> = isRecalculate.value
    ? [['title', '商品名称'], ['cost_cny', '采购成本 CNY'], ...baseFields.slice(1)]
    : [...baseFields]
  return [...fields, ...Object.entries(preview.value?.template.extra_fields || {})]
})

const templateAttributes = computed<OzonExportTemplateAttribute[]>(() => preview.value?.template.attributes || [])
const attributeByColumn = computed<Record<string, OzonExportTemplateAttribute>>(() =>
  Object.fromEntries(templateAttributes.value.map(attr => [attr.column, attr])),
)
const optionalAttributes = computed<OzonExportTemplateAttribute[]>(() => {
  const requiredExtra = preview.value?.template.extra_fields || {}
  return templateAttributes.value.filter(attr => !Object.hasOwn(requiredExtra, attr.column))
})
const hasAiFillableAttributes = computed(() =>
  templateAttributes.value.some(attr => attr.ai_fillable)
  || Boolean(preview.value?.template.type_options.length),
)

function filledAttributeCount(row: OzonExportRow): number {
  return templateAttributes.value.filter(attr => Boolean(row.fields[attr.column]?.trim())).length
}

function attributeSourceBadge(row: OzonExportRow, column: string): string {
  if (!row.fields[column]?.trim()) return ''
  if (aiFilledCols.value[row.listing_id]?.includes(column)) return 'AI'
  const source = row.field_sources?.[column]
  if (source === 'rule') return '规则'
  if (source === 'override') return '手动'
  if (source === 'template') return '模板'
  return ''
}

function isTemplateFieldKey(key: string): boolean {
  return Object.hasOwn(preview.value?.template.extra_fields || {}, key)
    || Object.hasOwn(attributeByColumn.value, key)
}

function pricingPayload(): OzonExportPricingRequest {
  if (pricingMode.value !== 'recalculate') return { mode: 'yandex' }
  return {
    mode: 'recalculate',
    target_margin_percent: pricingForm.value.target_margin_percent.trim(),
    ozon_shop: pricingForm.value.ozon_shop.trim(),
    commission_percent: pricingForm.value.useBands ? '' : pricingForm.value.commission_percent.trim(),
    commission_bands_percent: pricingForm.value.useBands ? pricingForm.value.bands.map(v => v.trim()) : undefined,
    vat_mode: pricingForm.value.vat_mode,
    domestic_freight_cny: pricingForm.value.domestic_freight_cny.trim(),
    packaging_cost_cny: pricingForm.value.packaging_cost_cny.trim(),
    other_cost_cny: pricingForm.value.other_cost_cny.trim(),
    payment_fee_percent: pricingForm.value.payment_fee_percent.trim(),
    other_fee_percent: pricingForm.value.other_fee_percent.trim(),
    return_rate_percent: pricingForm.value.return_rate_percent.trim(),
    rub_cny_rate: pricingForm.value.rub_cny_rate.trim(),
  }
}

function request(nextOverrides: OzonExportRequest['overrides'] = overrides.value): OzonExportRequest {
  return {
    account_id: props.accountId,
    listing_ids: [...props.listingIds],
    template_name: templateName.value,
    template_base64: templateBase64.value,
    overrides: nextOverrides,
    pricing: pricingPayload(),
  }
}

function defaultPricingForm() {
  return {
    target_margin_percent: '0',
    commission_percent: '',
    ozon_shop: '',
    useBands: false,
    bands: ['', '', ''],
    vat_mode: 'auto' as NonNullable<OzonExportPricingRequest['vat_mode']>,
    domestic_freight_cny: '',
    packaging_cost_cny: '',
    other_cost_cny: '',
    payment_fee_percent: '',
    other_fee_percent: '',
    return_rate_percent: '',
    rub_cny_rate: '',
  }
}

function reset() {
  previewQuery.value = ''
  epoch++
  step.value = 0
  busy.value = false
  error.value = ''
  downloadNotice.value = ''
  templateName.value = templateBase64.value = ''
  preview.value = null
  file.value = null
  overrides.value = {}
  editing.value = null
  showTitles.value = false
  showOptionalAttributes.value = true
  aiFilling.value = false
  aiNotice.value = ''
  aiFilledCols.value = {}
  pricingMode.value = 'recalculate'
  previewPricingKey.value = ''
  showAdvancedPricing.value = false
  pricingForm.value = defaultPricingForm()
}

watch(() => [props.open, props.accountId, props.listingIds.join('|')], reset, { immediate: true })

function readFile(input: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result).split(',')[1] || '')
    reader.onerror = () => reject(new Error('读取模板失败，请重新选择文件'))
    reader.readAsDataURL(input)
  })
}

// 记录实际发出的定价参数。失败或迟到的响应不能让旧价格重新可下载。
async function loadPreview(ticket: number, nextOverrides = overrides.value) {
  const payload = request(nextOverrides)
  const result = await previewOzonExport(payload)
  if (ticket !== epoch) return false
  previewPricingKey.value = JSON.stringify(payload.pricing)
  overrides.value = nextOverrides
  preview.value = result
  file.value = null
  return true
}

async function refreshPreview(nextOverrides: OzonExportRequest['overrides'] = overrides.value): Promise<boolean> {
  if (!templateBase64.value || busy.value) return false
  const ticket = ++epoch
  busy.value = true
  error.value = ''
  try {
    return await loadPreview(ticket, nextOverrides)
  } catch (e) {
    if (ticket === epoch) error.value = e instanceof Error ? e.message : '检查导出资料失败'
    return false
  } finally {
    if (ticket === epoch) busy.value = false
  }
}

async function chooseTemplate(event: Event) {
  const input = event.target as HTMLInputElement
  const selected = input.files?.[0]
  input.value = ''
  if (!selected || busy.value) return
  error.value = ''
  preview.value = null
  templateName.value = templateBase64.value = ''
  overrides.value = {}
  aiNotice.value = ''
  aiFilledCols.value = {}
  if (!/\.xlsx$/i.test(selected.name) || selected.size > 3 * 1024 * 1024) {
    error.value = '请选择不超过 3 MB 的官方 XLSX 类目模板'
    return
  }
  const ticket = ++epoch
  busy.value = true
  try {
    const encoded = await readFile(selected)
    if (ticket !== epoch) return
    templateName.value = selected.name
    templateBase64.value = encoded
    const { ozon_shop, target_margin_percent } = pricingForm.value
    pricingForm.value = { ...defaultPricingForm(), ozon_shop, target_margin_percent }
    await loadPreview(ticket, {})
  } catch (e) {
    if (ticket === epoch) error.value = e instanceof Error ? e.message : '读取模板失败'
  } finally {
    if (ticket === epoch) busy.value = false
  }
}

async function setPricingMode(mode: OzonExportPricingMode) {
  if (busy.value || pricingMode.value === mode) return
  pricingMode.value = mode
  if (templateBase64.value) await refreshPreview()
}

async function applyMarginPreset(value: string) {
  if (busy.value) return
  pricingForm.value.target_margin_percent = value
  if (pricingMode.value !== 'recalculate') pricingMode.value = 'recalculate'
  if (templateBase64.value) await refreshPreview()
}

function hasManualPriceOverride(row: OzonExportRow): boolean {
  const entry = overrides.value[row.listing_id]
  return Boolean(entry && Object.hasOwn(entry, 'price'))
}

function edit(row: OzonExportRow) {
  editing.value = row
  const entries: Array<[string, string]> = editFields.value.map(([key]) => [
    key,
    key === 'cost_cny' ? (row.pricing?.cost_cny || '') : (row.fields[key] || ''),
  ])
  for (const attr of optionalAttributes.value) {
    entries.push([attr.column, row.fields[attr.column] || ''])
  }
  editValues.value = Object.fromEntries(entries)
}

async function runAiFill() {
  if (!templateBase64.value || busy.value || aiFilling.value) return
  const ticket = ++epoch
  busy.value = true
  aiFilling.value = true
  error.value = ''
  aiNotice.value = ''
  try {
    const result = await aiFillOzonExport({
      account_id: props.accountId,
      listing_ids: [...props.listingIds],
      template_name: templateName.value,
      template_base64: templateBase64.value,
      overrides: overrides.value,
    })
    if (ticket !== epoch) return
    const nextOverrides: OzonExportRequest['overrides'] = { ...overrides.value }
    const nextAiCols: Record<string, string[]> = { ...aiFilledCols.value }
    let skippedCount = 0
    for (const row of result.rows) {
      skippedCount += row.skipped_invalid.length
      if (!Object.keys(row.template_fields).length) continue
      const prev = nextOverrides[row.listing_id] || {}
      const prevTemplate = typeof prev.template_fields === 'object' ? { ...prev.template_fields } : {}
      nextOverrides[row.listing_id] = {
        ...prev,
        template_fields: { ...prevTemplate, ...row.template_fields },
      }
      const existingCols = new Set(nextAiCols[row.listing_id] || [])
      for (const col of Object.keys(row.template_fields)) existingCols.add(col)
      nextAiCols[row.listing_id] = [...existingCols]
    }
    aiFilledCols.value = nextAiCols
    if (!await loadPreview(ticket, nextOverrides)) return
    const parts = [`已通过 ${result.model_name} 按 ${result.groups_processed} 组补全 ${result.total_filled} 项属性`]
    if (skippedCount) parts.push(`已过滤 ${skippedCount} 项不合规选项`)
    if (result.warnings.length) parts.push(result.warnings.join('；'))
    aiNotice.value = parts.join('；')
  } catch (e) {
    if (ticket === epoch) error.value = e instanceof Error ? e.message : 'AI 补全模板属性失败'
  } finally {
    if (ticket === epoch) {
      busy.value = false
      aiFilling.value = false
    }
  }
}

async function commissionChanged() {
  previewPricingKey.value = ''
  await refreshPreview()
}

async function restoreAutoPrice(row?: OzonExportRow) {
  if (busy.value) return
  const next = { ...overrides.value }
  for (const { listing_id } of row ? [row] : manualRows.value) {
    const fields = { ...next[listing_id] }
    delete fields.price
    if (Object.keys(fields).length) next[listing_id] = fields
    else delete next[listing_id]
  }
  const ok = await refreshPreview(next)
  if (ok && row && editing.value?.listing_id === row.listing_id) {
    const updated = preview.value?.rows.find(item => item.listing_id === row.listing_id)
    if (updated) edit(updated)
  }
}

async function saveEdit(applyAttributesToAll = false) {
  if (!editing.value || busy.value) return
  const row = editing.value
  const previous = overrides.value[row.listing_id] || {}
  const fields = { ...previous }
  const previousTemplate = previous.template_fields
  const templateFields = typeof previousTemplate === 'object' ? { ...previousTemplate } : {}
  const changedTemplateFields: Record<string, string> = {}

  for (const [key, value] of Object.entries(editValues.value)) {
    if (key === 'cost_cny') {
      const currentCost = row.pricing?.cost_cny || ''
      if (value === currentCost) continue
      if (value.trim()) fields.cost_cny = value
      else delete fields.cost_cny
      continue
    }
    if (key === 'price' && isRecalculate.value && !value.trim()) {
      delete fields.price
      continue
    }
    if (value === (row.fields[key] || '')) continue
    if (isTemplateFieldKey(key)) {
      templateFields[key] = value
      changedTemplateFields[key] = value
    } else {
      fields[key] = value
    }
  }
  if (Object.keys(templateFields).length) fields.template_fields = templateFields
  else delete fields.template_fields

  const next = { ...overrides.value }
  if (Object.keys(fields).length) next[row.listing_id] = fields
  else delete next[row.listing_id]

  const nextAiCols: Record<string, string[]> = { ...aiFilledCols.value }
  if (nextAiCols[row.listing_id]?.length && Object.keys(changedTemplateFields).length) {
    nextAiCols[row.listing_id] = nextAiCols[row.listing_id].filter(col => !Object.hasOwn(changedTemplateFields, col))
  }

  if (applyAttributesToAll && preview.value && Object.keys(changedTemplateFields).length) {
    for (const target of preview.value.rows) {
      if (target.listing_id === row.listing_id) continue
      const targetPrev = next[target.listing_id] || {}
      const targetTpl = typeof targetPrev.template_fields === 'object' ? { ...targetPrev.template_fields } : {}
      next[target.listing_id] = {
        ...targetPrev,
        template_fields: { ...targetTpl, ...changedTemplateFields },
      }
      if (nextAiCols[target.listing_id]?.length) {
        nextAiCols[target.listing_id] = nextAiCols[target.listing_id].filter(col => !Object.hasOwn(changedTemplateFields, col))
      }
    }
  }
  aiFilledCols.value = nextAiCols

  const ok = await refreshPreview(next)
  if (ok) editing.value = null
}

async function generate() {
  if (!preview.value || preview.value.summary.missing || busy.value || pricingDirty.value) return
  const ticket = ++epoch
  busy.value = true
  error.value = ''
  try {
    const result = await generateOzonExport({ ...request(), preview_fingerprint: preview.value.preview_fingerprint })
    if (ticket === epoch) {
      file.value = result
      step.value = 2
    }
  } catch (e) {
    if (ticket !== epoch) return
    error.value = e instanceof Error ? e.message : '生成文件失败'
    // 生成时发现快照、运费表或成本变化，重新检查并呈现变化后的资料，交给用户再次确认。
    if ((e as { code?: string }).code === 'ONLINE_CONFLICT') {
      try {
        await loadPreview(ticket)
      } catch {
        if (ticket === epoch) preview.value = null
      }
    }
  } finally {
    if (ticket === epoch) busy.value = false
  }
}

function download() {
  if (!file.value) return
  const bytes = Uint8Array.from(atob(file.value.file_base64), character => character.charCodeAt(0))
  const url = URL.createObjectURL(new Blob([bytes], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }))
  downloadUrls.add(url)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = file.value.filename
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  downloadNotice.value = '已开始下载，请在浏览器下载列表中查看文件。'
  setTimeout(() => {
    URL.revokeObjectURL(url)
    downloadUrls.delete(url)
  }, 1000)
}

function signedMoney(value: string): string {
  const num = Number(value)
  if (!Number.isFinite(num)) return value
  return `${num > 0 ? '+' : ''}¥${value}`
}

onBeforeUnmount(() => {
  epoch++
  for (const url of downloadUrls) URL.revokeObjectURL(url)
})
</script>

<template>
  <section v-if="open" class="space-y-4" aria-label="Ozon 模板导出" data-testid="ozon-export-workspace">
    <header class="page-header-sticky flex flex-wrap items-center justify-between gap-3 border-b border-accent-200/90 !pb-3 dark:border-dark-700">
      <div class="flex min-w-0 flex-wrap items-center gap-3">
        <button
          type="button"
          data-testid="ozon-export-back"
          class="btn btn-outline !min-h-10 shrink-0 !rounded-xl !px-3 !py-1.5 text-sm"
          :disabled="busy"
          @click="emit('close')"
        >
          <PhArrowLeft :size="15" aria-hidden="true" />返回在线商品
        </button>
        <span class="h-5 w-px shrink-0 bg-accent-200 dark:bg-dark-700" aria-hidden="true" />
        <h2 class="text-base font-bold text-accent-950 dark:text-white">{{ ['选择 Ozon 类目模板', '检查导出商品', '下载导出文件'][step] }}</h2>
        <span class="status-badge">已选择 {{ listingIds.length }} 个 SKU</span>
      </div>
    </header>

    <div class="rounded-2xl border border-accent-200/90 bg-white p-5 shadow-sm dark:border-dark-700 dark:bg-dark-800/70">
      <ol class="mb-6 flex gap-3 text-sm" aria-label="导出步骤">
        <li
          v-for="(label, index) in ['选择模板', '检查商品', '下载文件']"
          :key="label"
          class="flex-1 rounded-lg border p-3"
          :class="index === step ? 'border-primary-500 bg-primary-50 text-primary-800 dark:bg-primary-900/30 dark:text-primary-200' : 'border-slate-200 text-slate-500 dark:border-dark-700'"
          :aria-current="index === step ? 'step' : undefined"
        >
          {{ index + 1 }} · {{ label }}
        </li>
      </ol>
      <p v-if="error" role="alert" class="mb-4 rounded-lg bg-rose-50 p-3 text-rose-700 dark:bg-rose-950/30 dark:text-rose-200">{{ error }}</p>

      <div v-if="step === 0" class="space-y-5">
        <div class="rounded-xl border border-dashed border-slate-300 p-8 text-center dark:border-dark-600">
          <p class="font-semibold">上传从 Ozon 下载的空白类目模板</p>
          <p class="muted mt-2">请选择与商品类目一致的 CNY 模板</p>
          <label class="btn btn-outline mt-5 inline-flex cursor-pointer">
            {{ busy ? '读取模板中…' : '选择 XLSX 文件' }}
            <input class="sr-only" type="file" accept=".xlsx" :disabled="busy" aria-label="选择 Ozon 模板" @change="chooseTemplate" />
          </label>
          <p v-if="templateName" class="mt-4 break-all text-sm">{{ templateName }}</p>
        </div>
        <div v-if="preview" class="rounded-lg bg-primary-50 p-4 text-primary-800 dark:bg-primary-900/30 dark:text-primary-200" role="status">
          <b>{{ preview.template.category }}</b>
          <p class="mt-2">币种：{{ preview.template.currency }} · {{ preview.template.required_fields.length }} 个必填字段 · {{ preview.summary.total }} 个 SKU</p>
        </div>
        <p class="muted">保留官方模板的表头和类目选项。“加速评价收集”将关闭。默认按 Ozon 成本和 GLS 运费重算保本价，下一步可调利润或明确选择沿用原价。</p>
      </div>

      <div v-else-if="step === 1 && preview" class="space-y-4">
        <div class="grid grid-cols-3 gap-3">
          <article
            v-for="([label, count], index) in [['必填资料齐全', preview.summary.ready], ['需要修正', preview.summary.missing], ['条码待补充', preview.summary.barcode_missing]]"
            :key="label"
            class="rounded-lg border border-slate-200 p-4 dark:border-dark-700"
          >
            <p class="muted">{{ label }}</p>
            <b class="mt-2 block text-2xl tabular-nums" :class="index === 0 ? 'text-primary-700' : 'text-amber-700'">{{ count }}</b>
          </article>
        </div>

        <div class="rounded-lg border border-slate-200 bg-slate-50/70 p-4 dark:border-dark-700 dark:bg-dark-900/50" data-testid="ozon-export-pricing-panel">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div class="flex flex-wrap items-center gap-2">
              <span class="inline-flex items-center gap-1.5 text-sm font-semibold text-accent-900 dark:text-white">
                <PhCalculator :size="16" aria-hidden="true" />导出定价模式
              </span>
              <div class="inline-flex rounded-md border border-slate-200 bg-white p-0.5 text-xs dark:border-dark-700 dark:bg-dark-800" role="group" aria-label="选择导出定价模式">
                <button
                  type="button"
                  data-testid="ozon-pricing-mode-yandex"
                  class="rounded px-3 py-1.5 font-medium transition"
                  :class="!isRecalculate ? 'bg-primary-600 text-white' : 'text-slate-600 hover:text-slate-900 dark:text-slate-300'"
                  :aria-pressed="!isRecalculate"
                  :disabled="busy"
                  @click="setPricingMode('yandex')"
                >
                  沿用 Yandex 基础价
                </button>
                <button
                  type="button"
                  data-testid="ozon-pricing-mode-recalculate"
                  class="rounded px-3 py-1.5 font-medium transition"
                  :class="isRecalculate ? 'bg-primary-600 text-white' : 'text-slate-600 hover:text-slate-900 dark:text-slate-300'"
                  :aria-pressed="isRecalculate"
                  :disabled="busy"
                  @click="setPricingMode('recalculate')"
                >
                  按 Ozon 成本重算（调利润）
                </button>
              </div>
            </div>
            <p class="muted text-xs">类目：{{ preview.template.category }} · 币种：{{ preview.template.currency }}</p>
          </div>

          <p v-if="!isRecalculate" class="muted mt-2.5 text-xs">
            当前沿用 Yandex 账号基础价，手填售价优先。此模式不核算 Ozon 费用和盈亏。
          </p>

          <form v-else class="mt-4 space-y-3 border-t border-slate-200/80 pt-3.5 dark:border-dark-700" @submit.prevent="refreshPreview()">
            <div class="grid gap-3 md:grid-cols-12">
              <div class="md:col-span-5">
                <label class="block text-xs font-medium text-accent-700 dark:text-accent-200">
                  运营策略 · {{ strategy }}（目标销售利润率 %）
                  <input
                    v-model="pricingForm.target_margin_percent"
                    type="text"
                    inputmode="decimal"
                    aria-label="目标销售利润率 %"
                    data-testid="ozon-pricing-margin-input"
                    class="input mt-1.5 w-full tabular-nums"
                    placeholder="0"
                    :disabled="busy"
                  />
                </label>
                <div class="mt-1.5 flex flex-wrap gap-1.5">
                  <button
                    v-for="preset in marginPresets"
                    :key="preset.value"
                    :aria-pressed="pricingForm.target_margin_percent.trim() === preset.value"
                    type="button"
                    class="rounded border px-2 py-0.5 text-caption font-medium transition"
                    :class="pricingForm.target_margin_percent.trim() === preset.value
                      ? 'border-primary-500 bg-primary-50 text-primary-700 dark:bg-primary-900/40 dark:text-primary-200'
                      : 'border-slate-200 bg-white text-slate-600 hover:border-slate-300 dark:border-dark-700 dark:bg-dark-800 dark:text-slate-300'"
                    :disabled="busy"
                    @click="applyMarginPreset(preset.value)"
                  >
                    {{ preset.label }}
                  </button>
                </div>
                <p v-if="manualRows.length" class="mt-2 text-xs text-amber-700 dark:text-amber-300">
                  {{ manualRows.length }} 款保留手动售价，不跟随策略。
                  <button type="button" class="underline" :disabled="busy" @click="restoreAutoPrice()">全部恢复自动定价</button>
                </p>
              </div>

              <div class="md:col-span-4">
                <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span>本次手动佣金率 %（优先）</span>
                  <label class="inline-flex items-center gap-1.5">
                    <input v-model="pricingForm.useBands" type="checkbox" :disabled="busy" aria-label="按卢布分档" />
                    按卢布分档
                  </label>
                </div>
                <div v-if="pricingForm.useBands" class="mt-1.5 grid grid-cols-3 gap-2">
                  <label v-for="(band, index) in commissionBandLabels" :key="band" class="text-caption">
                    {{ band }}
                    <input
                      v-model="pricingForm.bands[index]" :aria-label="band + ' 佣金率 %'" inputmode="decimal"
                      class="input mt-1 w-full tabular-nums" placeholder="费率 %" :disabled="busy" required
                    />
                  </label>
                </div>
                <label v-else class="block text-xs font-medium text-accent-700 dark:text-accent-200">
                  <input
                    v-model="pricingForm.commission_percent"
                    type="text"
                    inputmode="decimal"
                    aria-label="Ozon 类目佣金率 %"
                    data-testid="ozon-pricing-commission-input"
                    class="input mt-1.5 w-full tabular-nums"
                    placeholder="留空匹配官方表，手填则统一使用"
                    :disabled="busy"
                  />
                </label>
                <p
                  v-if="!pricingDirty && pricingSummary?.commission_message"
                  class="mt-1.5 text-caption"
                  :class="pricingSummary.commission_status === 'manual_required'
                    ? 'font-medium text-amber-700 dark:text-amber-300'
                    : 'text-slate-500 dark:text-slate-400'"
                >
                  {{ pricingSummary.commission_message }}
                </p>
              </div>

              <div class="flex flex-col justify-start gap-2 md:col-span-3 md:pt-5">
                <button
                  type="submit"
                  data-testid="ozon-pricing-recalc-button"
                  class="btn btn-primary w-full justify-center text-xs"
                  :disabled="busy"
                >
                  {{ busy ? '重算中…' : '重新计算价格' }}
                </button>
                <button
                  type="button"
                  class="inline-flex items-center justify-center gap-1 text-xs text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200"
                  @click="showAdvancedPricing = !showAdvancedPricing"
                >
                  <span>{{ showAdvancedPricing ? '收起费用参数' : '更多费用参数（成本/退货/汇率）' }}</span>
                  <PhCaretUp v-if="showAdvancedPricing" :size="12" aria-hidden="true" />
                  <PhCaretDown v-else :size="12" aria-hidden="true" />
                </button>
              </div>
            </div>

            <div class="flex flex-wrap items-end gap-3">
              <label class="block w-32 text-xs">
                收单手续费 %
                <input
                  v-model="pricingForm.payment_fee_percent"
                  type="text"
                  inputmode="decimal"
                  aria-label="收单手续费 %"
                  class="input mt-1 w-full text-xs tabular-nums"
                  :placeholder="`默认 ${pricingSummary?.default_payment_fee_percent || '0'}`"
                  :disabled="busy"
                />
              </label>
              <label class="block text-xs">
                俄罗斯进口增值税
                <select v-model="pricingForm.vat_mode" aria-label="俄罗斯进口增值税" class="input mt-1 w-full text-xs" :disabled="busy">
                  <option value="auto">按今天下单并进口估算</option>
                  <option value="ru_22">价内计税 22%（22/122）</option>
                  <option value="excluded">不计进口增值税</option>
                </select>
              </label>
              <p class="muted max-w-lg pb-1 text-xs">
                2027 年 1 月 1 日起，整票 ≤ 200 欧元看下单及进口日期，超过 200 欧元看清关日期。跨年请按预计情景选择。
              </p>
            </div>
            <div v-if="showAdvancedPricing" class="grid gap-3 rounded-md border border-slate-200/80 bg-white p-3 sm:grid-cols-3 lg:grid-cols-6 dark:border-dark-700 dark:bg-dark-800/80">
              <label class="block text-xs text-slate-600 dark:text-slate-300">
                其他费率 %
                <input
                  v-model="pricingForm.other_fee_percent"
                  type="text"
                  inputmode="decimal"
                  aria-label="其他费率 %"
                  class="input mt-1 w-full text-xs tabular-nums"
                  :placeholder="`默认 ${pricingSummary?.default_other_fee_percent || '0'}`"
                  :disabled="busy"
                />
              </label>
              <label class="block text-xs text-slate-600 dark:text-slate-300">
                预计退货率 %
                <input
                  v-model="pricingForm.return_rate_percent"
                  type="text"
                  inputmode="decimal"
                  aria-label="预计退货率 %"
                  class="input mt-1 w-full text-xs tabular-nums"
                  :placeholder="`默认 ${pricingSummary?.default_return_rate_percent || '0'}`"
                  :disabled="busy"
                />
              </label>
              <label class="block text-xs text-slate-600 dark:text-slate-300">
                国内运费 CNY
                <input
                  v-model="pricingForm.domestic_freight_cny"
                  type="text"
                  inputmode="decimal"
                  aria-label="国内运费 CNY"
                  class="input mt-1 w-full text-xs tabular-nums"
                  placeholder="沿用草稿"
                  :disabled="busy"
                />
              </label>
              <label class="block text-xs text-slate-600 dark:text-slate-300">
                包材费 CNY
                <input
                  v-model="pricingForm.packaging_cost_cny"
                  type="text"
                  inputmode="decimal"
                  aria-label="包材费 CNY"
                  class="input mt-1 w-full text-xs tabular-nums"
                  placeholder="沿用草稿"
                  :disabled="busy"
                />
              </label>
              <label class="block text-xs text-slate-600 dark:text-slate-300">
                其他固定成本 CNY
                <input
                  v-model="pricingForm.other_cost_cny"
                  type="text"
                  inputmode="decimal"
                  aria-label="其他固定成本 CNY"
                  class="input mt-1 w-full text-xs tabular-nums"
                  placeholder="沿用草稿"
                  :disabled="busy"
                />
              </label>
              <label class="block text-xs text-slate-600 dark:text-slate-300">
                RUB/CNY 汇率
                <input
                  v-model="pricingForm.rub_cny_rate"
                  type="text"
                  inputmode="decimal"
                  aria-label="RUB/CNY 汇率"
                  class="input mt-1 w-full text-xs tabular-nums"
                  :placeholder="pricingSummary?.rub_cny_rate ? `当前 ${pricingSummary.rub_cny_rate}` : '自动读取'"
                  :disabled="busy"
                />
              </label>
            </div>

            <div v-if="pricingSummary && !pricingDirty" class="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-600 dark:text-slate-300">
              <span>进口增值税：<b>{{ pricingSummary.import_vat_percent === '22' ? '价内 22/122' : '未计入' }}</b></span>
              <span>GLS 运费表：<b>{{ pricingSummary.ogl_tariff_version || '未加载' }}</b></span>
              <span v-if="pricingSummary.rub_cny_rate">汇率：<b>1 CNY = {{ pricingSummary.rub_cny_rate }} RUB</b></span>
              <span>本地成本：<b>{{ pricingSummary.matched_local_cost }}</b>/{{ preview.summary.total }} 已关联</span>
              <span v-if="pricingSummary.missing_local_cost" class="font-medium text-amber-700 dark:text-amber-300">
                {{ pricingSummary.missing_local_cost }} 个待补采购成本
              </span>
              <span v-if="pricingSummary.loss_count" class="font-medium text-rose-700 dark:text-rose-300">
                {{ pricingSummary.loss_count }} 个预计亏损（冲单）
              </span>
            </div>
          </form>
          <OzonCommissionPanel
            v-if="isRecalculate"
            v-model:shop="pricingForm.ozon_shop"
            :preview="preview"
            :busy="busy"
            :manual="pricingForm.useBands || !!pricingForm.commission_percent.trim()"
            @pending="busy = $event"
            @changed="commissionChanged"
          />
          <p v-if="pricingDirty" role="status" class="mt-3 text-xs font-medium text-amber-700 dark:text-amber-300">
            定价参数已变更，当前结果已过期。请重新计算后再生成文件。
          </p>
        </div>

        <div
          v-if="templateAttributes.length || hasAiFillableAttributes"
          class="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white px-4 py-3 dark:border-dark-700 dark:bg-dark-800/70"
          data-testid="ozon-export-attributes-bar"
        >
          <div class="min-w-0 flex-1 space-y-1">
            <p class="text-sm font-medium text-accent-900 dark:text-white">
              模板特征属性（共 {{ templateAttributes.length }} 项）
            </p>
            <p class="muted text-xs">
              已按规则自动映射简介、颜色、配套、数量、原产国、材质与成品尺寸；类目专属字典属性可一键由 AI 按模板选项补全，也可点击行内“编辑”手动修改。
            </p>
            <p v-if="aiNotice" role="status" class="text-xs font-medium text-primary-700 dark:text-primary-300">
              {{ aiNotice }}
            </p>
          </div>
          <button
            v-if="hasAiFillableAttributes"
            type="button"
            data-testid="ozon-ai-fill-button"
            class="btn btn-outline shrink-0 text-xs"
            :disabled="busy"
            @click="runAiFill"
          >
            <PhSparkle :size="15" aria-hidden="true" />{{ aiFilling ? 'AI 补全中…' : 'AI 补全剩余属性' }}
          </button>
        </div>

        <div class="control-row flex flex-wrap items-center gap-3">
          <input v-model="previewQuery" type="search" aria-label="查找导出预览" placeholder="查找 SKU、规格或标题" class="input" @keydown.enter.prevent />
          <span role="status">预览显示 {{ previewRows.length }} 条 · 导出范围 {{ preview.rows.length }} 个 SKU</span>
        </div>
        <div class="max-h-[60dvh] overflow-auto rounded-lg border border-slate-200 dark:border-dark-700">
          <table class="w-full min-w-[880px] text-left text-sm">
            <thead class="sticky top-0 z-10 bg-slate-50 dark:bg-dark-800">
              <tr v-if="!isRecalculate">
                <th class="p-3">SKU / 规格</th>
                <th class="p-3">价格 CNY</th>
                <th class="p-3">毛重 g</th>
                <th class="p-3">包装 长×宽×高 mm</th>
                <th class="p-3">图片</th>
                <th class="p-3">操作</th>
              </tr>
              <tr v-else>
                <th class="p-3">SKU / 规格</th>
                <th class="p-3">Ozon 导出价</th>
                <th class="p-3">成本与 Ozon 费用</th>
                <th class="p-3">预计利润</th>
                <th class="p-3">包装 / 图片</th>
                <th class="p-3">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in previewRows"
                :key="row.listing_id"
                class="border-t border-slate-200 align-top dark:border-dark-700"
                data-testid="ozon-export-row"
              >
                <td class="p-3">
                  <div class="flex items-center gap-3">
                    <img v-if="row.fields.main_image" :src="row.fields.main_image" alt="" loading="lazy" referrerpolicy="no-referrer" class="size-10 rounded-lg object-cover" />
                    <div>
                      <b>{{ row.fields.variant || row.seller_sku }}<span v-if="row.fields.size_cm"> · {{ row.fields.size_cm }} cm</span></b>
                      <p class="muted mt-1 break-all text-xs">
                        {{ row.seller_sku }}
                        <span v-if="templateAttributes.length" class="ml-1.5 inline-block rounded bg-slate-100 px-1.5 py-0.5 text-caption text-slate-600 dark:bg-dark-700 dark:text-slate-300">
                          属性 {{ filledAttributeCount(row) }}/{{ templateAttributes.length }}
                        </span>
                      </p>
                    </div>
                  </div>
                  <p v-for="message in row.errors" :key="message" class="mt-2 text-rose-700 dark:text-rose-300">{{ message }}</p>
                  <p v-for="message in row.warnings" :key="message" class="mt-1 text-xs text-amber-700 dark:text-amber-300">{{ message }}</p>
                </td>

                <template v-if="!isRecalculate">
                  <td class="p-3 tabular-nums">{{ row.fields.price || '待补充' }}</td>
                  <td class="p-3 tabular-nums">{{ row.fields.weight_g || '待补充' }}</td>
                  <td class="p-3 tabular-nums">{{ row.fields.length_mm || '?' }}×{{ row.fields.width_mm || '?' }}×{{ row.fields.height_mm || '?' }}</td>
                  <td class="p-3">{{ row.fields.main_image ? '已取得主图地址' : '缺少主图' }}</td>
                </template>

                <template v-else>
                  <td class="p-3 tabular-nums">
                    <div class="font-semibold text-accent-950 dark:text-white">
                      {{ row.fields.price ? `¥${row.fields.price}` : '待重算' }}
                      <span v-if="row.pricing?.status === 'manual'" class="ml-1 rounded bg-slate-100 px-1.5 py-0.5 text-caption font-normal text-slate-600 dark:bg-dark-700 dark:text-slate-300">手动</span>
                    </div>
                    <p v-if="row.pricing?.break_even_cny" class="mt-1 text-xs">最低保本价 ¥{{ row.pricing.break_even_cny }}</p>
                    <p v-if="row.pricing?.source_price_cny" class="muted mt-1 text-xs">
                      原 Yandex ¥{{ row.pricing.source_price_cny }}
                    </p>
                  </td>
                  <td class="p-3 text-xs tabular-nums">
                    <div>
                      采购：
                      <b v-if="row.pricing?.cost_cny">¥{{ row.pricing.cost_cny }}</b>
                      <span v-else class="font-medium text-rose-600 dark:text-rose-300">缺失</span>
                      <span v-if="row.pricing?.cost_source === 'sku'" class="muted">（货号匹配，请核对）</span>
                      <span v-if="row.pricing?.cost_source === 'override'" class="muted">（手动）</span>
                    </div>
                    <div v-if="row.pricing?.shipping_cny" class="muted mt-1">
                      GLS ¥{{ row.pricing.shipping_cny }}<span v-if="row.pricing.ogl_group">（{{ row.pricing.ogl_group }}）</span> · 服务费 ¥{{ row.pricing.electronic_fee_cny }}
                    </div>
                    <div v-if="row.pricing?.commission_cny" class="muted mt-0.5">
                      佣金 {{ row.pricing.commission_percent }}%（¥{{ row.pricing.commission_cny }}）
                      <span v-if="row.pricing.commission_band_rub">{{ row.pricing.commission_band_rub }} ₽</span>
                      <div v-if="row.pricing.commission_source === 'shop'" class="font-medium">
                        店铺修正 · 基础费率 {{ row.pricing.official_commission_percent }}%
                      </div>
                      <div v-else>{{ row.pricing.commission_source === 'manual' ? '本次手动' : 'rFBS 基础费率' }}</div>
                      <details v-if="row.pricing.commission_detail" class="max-w-64 whitespace-normal break-words">
                        <summary class="cursor-pointer">佣金依据</summary>{{ row.pricing.commission_detail }}
                      </details>
                      <div>收单 ¥{{ row.pricing.payment_fee_cny }} · 进口税 ¥{{ row.pricing.import_vat_cny }}</div>
                    </div>
                  </td>
                  <td class="p-3 text-xs tabular-nums">
                    <template v-if="row.pricing?.profit_cny">
                      <b :class="row.pricing.is_loss ? 'text-rose-600 dark:text-rose-300' : 'text-emerald-700 dark:text-emerald-300'">
                        {{ signedMoney(row.pricing.profit_cny) }}
                      </b>
                      <p class="mt-0.5" :class="row.pricing.is_loss ? 'text-rose-600 dark:text-rose-300' : 'muted'">
                        利润率 {{ row.pricing.margin_percent }}%
                      </p>
                    </template>
                    <span v-else class="muted">—</span>
                  </td>
                  <td class="p-3 text-xs tabular-nums">
                    <div>{{ row.fields.weight_g || '?' }}g · {{ row.fields.length_mm || '?' }}×{{ row.fields.width_mm || '?' }}×{{ row.fields.height_mm || '?' }}mm</div>
                    <div v-if="row.pricing?.billable_weight_g" class="muted mt-1">GLS 计费重 {{ row.pricing.billable_weight_g }} g</div>
                    <p class="muted mt-1">{{ row.fields.main_image ? '已取得主图地址' : '缺少主图' }}</p>
                  </td>
                </template>

                <td class="p-3">
                  <button class="text-primary-700 dark:text-primary-300" type="button" :disabled="busy" @click="edit(row)">编辑</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="changedTitles.length" class="flex items-center justify-between rounded-lg bg-amber-50 p-4 text-amber-800 dark:bg-amber-950/30 dark:text-amber-200">
          <span>{{ changedTitles.length }} 个 SKU 的标题有调整</span>
          <button type="button" class="btn btn-outline" @click="showTitles = true">查看修正</button>
        </div>
        <p class="muted">请核对商品与模板类目。下载后，在 Ozon 上传文件并查看校验结果。</p>
      </div>

      <div v-else-if="step === 2 && file" class="space-y-5">
        <div class="rounded-lg bg-primary-50 p-5 text-primary-800 dark:bg-primary-900/30 dark:text-primary-200" role="status">
          <b>已生成 {{ listingIds.length }} 个 SKU 的导出文件</b>
          <p class="mt-2 break-all">{{ file.filename }}</p>
        </div>
        <button class="btn btn-primary" type="button" @click="download">下载 XLSX 文件</button>
        <p v-if="downloadNotice" role="status" class="muted">{{ downloadNotice }}</p>
        <ol class="list-inside list-decimal space-y-3">
          <li>登录 Ozon 卖家后台，进入添加商品的模板上传页面。</li>
          <li>上传下载的 XLSX 文件，查看校验结果；按提示补齐条码或其他资料。</li>
          <li>文件被接受后，继续查看商品审核状态，并在 Ozon 设置库存。</li>
        </ol>
        <p class="muted">加速评价收集：关闭。文件生成完成不代表商品已在 Ozon 上架。</p>
      </div>

      <footer class="mt-6 flex items-center justify-between gap-4 border-t border-slate-200 pt-4 pr-20 dark:border-dark-700">
        <button v-if="step === 1" type="button" class="btn btn-outline" :disabled="busy" @click="step = 0; error = ''">上一步</button>
        <span v-else class="muted text-sm">加速评价收集：关闭</span>
        <button v-if="step === 0" type="button" class="btn btn-primary" :disabled="busy || !preview" @click="step = 1; error = ''">下一步：检查商品</button>
        <button v-else-if="step === 1" type="button" class="btn btn-primary" :disabled="busy || !preview || !!preview.summary.missing || pricingDirty" @click="generate">{{ busy ? '生成中…' : `生成 ${listingIds.length} 个 SKU 文件` }}</button>
        <button v-else type="button" class="btn btn-outline" @click="emit('close')">完成</button>
      </footer>
    </div>
  </section>

  <WorkspaceDialog :open="!!editing" title="编辑导出资料" variant="drawer" width="560px" :modal="false" :close-disabled="busy" @close="editing = null">
    <p class="muted mb-4">仅修改本次导出的资料，Yandex 在线商品和本地商品主档保持原样。</p>
    <p v-if="error" role="alert" class="mb-4 text-rose-700 dark:text-rose-300">{{ error }}</p>

    <div
      v-if="editing && isRecalculate && editing.pricing"
      class="mb-4 rounded-lg border border-slate-200 bg-slate-50/80 p-3 text-xs dark:border-dark-700 dark:bg-dark-900/60"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="font-semibold text-accent-900 dark:text-white">Ozon 成本与利润拆解</span>
        <button
          v-if="hasManualPriceOverride(editing)"
          type="button"
          class="text-primary-700 underline dark:text-primary-300"
          :disabled="busy"
          @click="restoreAutoPrice(editing)"
        >
          恢复自动重算价
        </button>
      </div>
      <div class="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 tabular-nums text-slate-600 dark:text-slate-300">
        <span>采购成本：{{ editing.pricing.cost_cny ? `¥${editing.pricing.cost_cny}` : '待补充' }}</span>
        <span>原 Yandex 价：{{ editing.pricing.source_price_cny ? `¥${editing.pricing.source_price_cny}` : '—' }}</span>
        <span>国内/包材/其他：¥{{ editing.pricing.domestic_freight_cny }} / ¥{{ editing.pricing.packaging_cost_cny }} / ¥{{ editing.pricing.other_cost_cny }}</span>
        <span>最低保本价：{{ editing.pricing.break_even_cny ? '¥' + editing.pricing.break_even_cny : '—' }}</span>
        <span>进口增值税：{{ editing.pricing.import_vat_cny ? '¥' + editing.pricing.import_vat_cny : '—' }}</span>
        <span v-if="editing.pricing.billable_weight_g">
          计费重 {{ editing.pricing.billable_weight_g }} g · {{ editing.pricing.volume_weight_g === '0' ? '不计抛' : '体积重 ' + editing.pricing.volume_weight_g + ' g' }}
        </span>
        <span>GLS 运费：{{ editing.pricing.shipping_cny ? `¥${editing.pricing.shipping_cny}（${editing.pricing.ogl_group}）` : '—' }}</span>
        <span>电子服务费：{{ editing.pricing.electronic_fee_cny ? `¥${editing.pricing.electronic_fee_cny}` : '—' }}</span>
        <span>Ozon 佣金：{{ editing.pricing.commission_cny ? `${editing.pricing.commission_percent}%（¥${editing.pricing.commission_cny}）` : '—' }}</span>
        <span>支付/其他/退货：{{ editing.pricing.payment_fee_cny ? `¥${editing.pricing.payment_fee_cny} / ¥${editing.pricing.other_fee_cny} / ¥${editing.pricing.return_loss_cny}` : '—' }}</span>
        <span>
          预计利润：
          <b
            v-if="editing.pricing.profit_cny"
            :class="editing.pricing.is_loss ? 'text-rose-600 dark:text-rose-300' : 'text-emerald-700 dark:text-emerald-300'"
          >
            {{ signedMoney(editing.pricing.profit_cny) }}（{{ editing.pricing.margin_percent }}%）
          </b>
          <span v-else>—</span>
        </span>
      </div>
    </div>

    <div class="grid gap-4 sm:grid-cols-2">
      <label v-for="[key, label] in editFields" :key="key" class="block" :class="key === 'title' ? 'sm:col-span-2' : ''">
        {{ label }}
        <select
          v-if="key === 'type' && preview?.template.type_options.length"
          v-model="editValues[key]"
          class="input mt-2 w-full"
          :aria-label="label"
          :disabled="busy"
        >
          <option value="">请选择商品类型</option>
          <option v-for="option in preview.template.type_options" :key="option" :value="option">{{ option }}</option>
        </select>
        <input
          v-else
          v-model="editValues[key]"
          class="input mt-2 w-full"
          :aria-label="label"
          :disabled="busy"
          :placeholder="key === 'cost_cny' ? '仅用于本次重算' : (key === 'price' && isRecalculate ? '留空自动重算' : undefined)"
          :inputmode="['price', 'cost_cny', 'weight_g', 'width_mm', 'height_mm', 'length_mm'].includes(key) ? 'decimal' : undefined"
        />
      </label>
    </div>

    <div v-if="editing && optionalAttributes.length" class="mt-5 border-t border-slate-200 pt-4 dark:border-dark-700">
      <button
        type="button"
        class="flex w-full items-center justify-between text-left text-sm font-semibold text-accent-900 dark:text-white"
        @click="showOptionalAttributes = !showOptionalAttributes"
      >
        <span>模板特征属性（{{ filledAttributeCount(editing) }}/{{ templateAttributes.length }} 已填）</span>
        <PhCaretUp v-if="showOptionalAttributes" :size="14" aria-hidden="true" />
        <PhCaretDown v-else :size="14" aria-hidden="true" />
      </button>
      <div v-if="showOptionalAttributes" class="mt-3 grid gap-3 sm:grid-cols-2">
        <label
          v-for="attr in optionalAttributes"
          :key="attr.column"
          class="block text-xs"
          :class="attr.value_type === 'multiline' ? 'sm:col-span-2' : ''"
        >
          <span class="flex items-center gap-1.5 font-medium text-accent-700 dark:text-accent-200">
            <span>{{ attr.name }}</span>
            <span
              v-if="attributeSourceBadge(editing, attr.column)"
              class="rounded bg-primary-50 px-1.5 py-0.5 text-caption font-normal text-primary-700 dark:bg-primary-900/40 dark:text-primary-200"
            >
              {{ attributeSourceBadge(editing, attr.column) }}
            </span>
          </span>
          <textarea
            v-if="attr.value_type === 'multiline'"
            v-model="editValues[attr.column]"
            rows="3"
            class="input mt-1.5 w-full text-xs"
            :aria-label="attr.name"
            :disabled="busy"
          />
          <select
            v-else-if="attr.options.length && !attr.is_collection && attr.options_total <= attr.options.length"
            v-model="editValues[attr.column]"
            class="input mt-1.5 w-full text-xs"
            :aria-label="attr.name"
            :disabled="busy"
          >
            <option value="">留空</option>
            <option v-for="opt in attr.options" :key="opt" :value="opt">{{ opt }}</option>
          </select>
          <template v-else>
            <input
              v-model="editValues[attr.column]"
              class="input mt-1.5 w-full text-xs"
              :aria-label="attr.name"
              :disabled="busy"
              :list="attr.options.length ? `ozon-attr-opts-${attr.column}` : undefined"
              :placeholder="attr.is_collection ? '多项请用英文分号 ; 分隔' : undefined"
              :inputmode="['Integer', 'Decimal'].includes(attr.value_type) && !attr.is_collection ? 'decimal' : undefined"
            />
            <datalist v-if="attr.options.length" :id="`ozon-attr-opts-${attr.column}`">
              <option v-for="opt in attr.options" :key="opt" :value="opt" />
            </datalist>
          </template>
        </label>
      </div>
    </div>

    <template #footer>
      <div class="flex flex-wrap justify-end gap-3 pr-20">
        <button type="button" class="btn btn-outline" :disabled="busy" @click="editing = null">取消</button>
        <button
          v-if="preview && preview.rows.length > 1 && optionalAttributes.length"
          type="button"
          class="btn btn-outline"
          :disabled="busy"
          @click="saveEdit(true)"
        >
          {{ busy ? '检查中…' : '保存并同步属性到全部 SKU' }}
        </button>
        <button type="button" class="btn btn-primary" :disabled="busy" @click="saveEdit(false)">{{ busy ? '检查中…' : '保存并检查' }}</button>
      </div>
    </template>
  </WorkspaceDialog>

  <WorkspaceDialog :open="showTitles" title="查看标题修正" width="44rem" :modal="false" @close="showTitles = false">
    <div class="space-y-5">
      <article v-for="row in changedTitles" :key="row.listing_id" class="border-b border-slate-200 pb-4 dark:border-dark-700">
        <b>{{ row.seller_sku }}</b>
        <p class="muted mt-2">原名称：{{ row.title_before }}</p>
        <p class="mt-2 text-primary-700">导出名称：{{ row.fields.title }}</p>
      </article>
    </div>
  </WorkspaceDialog>
</template>
