<script setup lang="ts">
import { vDesktop } from '@/utils/desktopHandoffDirective'
import { modelOperationReason } from '@/utils/desktop'
import { computed } from 'vue'
import { PhFloppyDisk, PhWarningCircle } from '@phosphor-icons/vue'
import DraftLanguageSelect from '@/components/domain/DraftLanguageSelect.vue'
import DraftMarketSelect from '@/components/domain/DraftMarketSelect.vue'
import { mercadoLibreListingModel } from '@/utils/mercadolibreGlobalSelling'
import type {
  DraftDetail,
  DraftProductContext,
  DraftSku,
  MarketplaceOption,
  MarketplaceTargetSite,
  ProductSku,
  UnknownRecord,
} from '@/types/workflow'

const props = withDefaults(defineProps<{
  draft: DraftDetail
  productContext: DraftProductContext
  platformOptions: MarketplaceOption[]
  storeConfig?: UnknownRecord
  loading: boolean
  embedded?: boolean
}>(), {
  storeConfig: () => ({}),
  embedded: false,
})

const emit = defineEmits<{
  save: []
  generateCopy: []
  close: []
  updateLanguage: [draft: DraftDetail, language: string]
  updateTargets: [draft: DraftDetail, targets: MarketplaceTargetSite[]]
}>()

const canGenerateCopy = computed(() => Boolean(props.draft.productId || props.productContext.productId))
const canSaveDraft = computed(() => Boolean(props.draft.draftId))
const saveBlockedReason = computed(() => (
  canSaveDraft.value ? '' : '当前草稿暂无 ID。'
))
const listingModel = computed(() => mercadoLibreListingModel(props.storeConfig))
const showMercadoLibreGlobalTitle = computed(() => (
  props.draft.platform === 'mercadolibre'
  && listingModel.value === 'traditional_global_items'
))
const localizedTitleLabel = computed(() => {
  if (props.draft.platform !== 'mercadolibre') return '平台标题'
  return listingModel.value === 'user_products'
    ? '产品族名称（family_name）'
    : '本地化平台标题'
})
const titleLimit = computed(() => (
  props.platformOptions.find((option) => option.key === props.draft.platform)?.titleLimit
))
const copyWarnings = computed(() => (
  Array.isArray(props.draft.copyWarnings)
    ? props.draft.copyWarnings.map(item => String(item || '').trim()).filter(Boolean)
    : []
))
const supportsPerSkuTitle = computed(() => (
  ['yandex', 'ozon'].includes(props.draft.platform)
  || props.draft.targetSites.some(target => ['yandex', 'ozon'].includes(target.platform))
))
const productSkuById = computed(() => new Map(props.productContext.skuItems.map(sku => [sku.id, sku])))
const selectedSkuTitleRows = computed(() => {
  const rows: Array<{ row: DraftSku; sku: ProductSku; isBundle: boolean; totalUnits: number; bundleSummary: string }> = []
  for (const row of props.draft.skuItems || []) {
    if (!row.selected) continue
    const sku = productSkuById.value.get(row.sku_id)
    if (!sku || sku.active === false) continue
    const components = sku.bundle_components || []
    const isBundle = components.length > 0
    const totalUnits = components.reduce((sum, item) => sum + (item.quantity || 0), 0)
    const bundleSummary = components
      .map((item) => {
        const child = productSkuById.value.get(item.sku_id)
        const label = child?.name || item.sku_id
        return item.quantity > 1 ? `${label}×${item.quantity}` : label
      })
      .join(' + ')
    rows.push({ row, sku, isBundle, totalUnits, bundleSummary })
  }
  return rows
})
const showPerSkuTitles = computed(() => (
  supportsPerSkuTitle.value
  && (selectedSkuTitleRows.value.length >= 2 || selectedSkuTitleRows.value.some(item => Boolean(String(item.row.title || '').trim())))
))

function clearCopyWarnings() {
  props.draft.copyWarnings = []
}

function clearSkuTitle(row: DraftSku) {
  row.title = ''
}
</script>

<template>
  <section class="flex min-h-full flex-col gap-5">
    <div v-if="!props.embedded" class="rounded-lg border border-accent-200 bg-accent-50 p-4 dark:border-dark-700 dark:bg-dark-950/70">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <h2 class="text-xl font-black text-slate-950 dark:text-white">草稿编辑</h2>
        <div class="flex flex-wrap items-center gap-2">
          <span v-if="modelOperationReason('copy.generate')" role="status" class="muted">{{ modelOperationReason('copy.generate') }}</span>
          <button class="btn btn-outline" @click="emit('close')">关闭</button>
          <button v-desktop="'copy.generate'" class="btn btn-outline" :disabled="props.loading || !canGenerateCopy || !!modelOperationReason('copy.generate')" @click="emit('generateCopy')">生成/改写本地化文案</button>
          <button class="btn btn-primary page-save-btn" :disabled="props.loading || !canSaveDraft" :title="saveBlockedReason" @click="emit('save')"><PhFloppyDisk :size="15" aria-hidden="true" />保存草稿</button>
        </div>
      </div>
    </div>

    <section class="flex flex-1 flex-col gap-4">
      <div class="grid gap-4 lg:grid-cols-[minmax(0,16rem)_minmax(0,1fr)]">
        <label class="block">
          <span data-testid="draft-language-label" class="text-xs font-semibold text-slate-500 dark:text-accent-300">发布语言</span>
          <DraftLanguageSelect
            class="mt-1"
            :language="props.draft.language"
            :platform-options="props.platformOptions"
            :loading="props.loading"
            @update-language="emit('updateLanguage', props.draft, $event)"
          />
          <span class="mt-1 block text-xs text-accent-500 dark:text-accent-400">语言决定这里显示哪些销售市场；切换后请检查市场选择和当前文案。</span>
        </label>

        <div class="min-w-0">
          <span class="text-xs font-semibold text-slate-500 dark:text-accent-300">目标市场</span>
          <DraftMarketSelect
            class="mt-1"
            :language="props.draft.language"
            :target-sites="props.draft.targetSites"
            :platform-options="props.platformOptions"
            :store-config="props.storeConfig"
            :loading="props.loading"
            @update-targets="emit('updateTargets', props.draft, $event)"
          />
        </div>
      </div>

      <div
        v-if="copyWarnings.length"
        role="status"
        data-testid="draft-copy-warnings"
        class="rounded-lg border border-amber-300 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200"
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <p class="inline-flex items-center gap-1.5 font-semibold">
            <PhWarningCircle :size="15" aria-hidden="true" />
            <span>文案数据核对提醒（仅内部运营可见，不会发布到平台）</span>
          </p>
          <button
            type="button"
            class="text-xs font-medium text-amber-800 underline hover:text-amber-950 disabled:opacity-40 dark:text-amber-200 dark:hover:text-amber-100"
            :disabled="props.loading"
            @click="clearCopyWarnings"
          >
            清除提醒
          </button>
        </div>
        <ul class="mt-1.5 list-disc space-y-1 pl-5">
          <li v-for="(item, index) in copyWarnings" :key="index">{{ item }}</li>
        </ul>
      </div>

      <label v-if="showMercadoLibreGlobalTitle" class="block">
        <span class="text-xs font-semibold text-slate-500">CBT 根英文标题</span>
        <input
          v-model="props.draft.globalTitle"
          data-testid="draft-global-title-input"
          class="input mt-1"
          :maxlength="titleLimit"
          placeholder="English title used by the CBT global item"
        />
        <span class="mt-1 block text-xs text-accent-500">仅用于传统 Global Items 根 title；下面的平台标题用于所选销售市场的本地语言。</span>
      </label>

      <label class="block">
        <div class="flex items-center justify-between gap-2">
          <span data-testid="draft-title-label" class="text-xs font-semibold text-slate-500">{{ localizedTitleLabel }}</span>
          <span
            v-if="titleLimit"
            class="text-xs tabular-nums"
            :class="(props.draft.title || '').length > titleLimit ? 'text-rose-600 dark:text-rose-300' : 'text-accent-500 dark:text-accent-400'"
          >
            {{ (props.draft.title || '').length }} / {{ titleLimit }}
          </span>
        </div>
        <input v-model="props.draft.title" data-testid="draft-title-input" class="input mt-1" :maxlength="titleLimit" />
        <span v-if="showPerSkuTitles" class="mt-1 block text-xs text-accent-500 dark:text-accent-400">
          公共主干标题（同时作为合卡组名兜底）；下方各 SKU 独立标题留空时沿用此标题。
        </span>
      </label>

      <section
        v-if="showPerSkuTitles"
        data-testid="draft-sku-titles"
        class="rounded-lg border border-accent-200 bg-accent-50/50 p-3.5 dark:border-dark-700 dark:bg-dark-950/40"
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h3 class="text-xs font-semibold text-slate-700 dark:text-accent-200">
            各 SKU 独立标题（Yandex / Ozon · {{ selectedSkuTitleRows.length }} 个已选规格）
          </h3>
          <span class="text-xs text-accent-500 dark:text-accent-400">发布时各 SKU 使用独立标题，合卡仍统一使用公共组名</span>
        </div>
        <div class="mt-3 space-y-2.5">
          <div
            v-for="item in selectedSkuTitleRows"
            :key="item.row.sku_id"
            :data-sku-title-id="item.row.sku_id"
            class="rounded-md border border-accent-200/80 bg-white p-2.5 dark:border-dark-700 dark:bg-dark-900"
          >
            <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                <span v-if="item.isBundle" class="rounded bg-primary-100 px-1.5 py-0.5 text-caption font-semibold text-primary-700 dark:bg-primary-500/20 dark:text-primary-300">
                  组合 · {{ item.totalUnits }} 件
                </span>
                <span class="truncate font-medium text-slate-800 dark:text-accent-100">
                  {{ item.isBundle ? item.bundleSummary : (item.sku.name || item.row.sku || item.row.sku_id) }}
                </span>
                <span v-if="item.isBundle && item.sku.name && item.sku.name !== item.bundleSummary" class="truncate text-caption text-accent-500 dark:text-accent-400">
                  （内部备注：{{ item.sku.name }}）
                </span>
              </div>
              <div class="flex items-center gap-2">
                <span
                  v-if="titleLimit"
                  class="tabular-nums"
                  :class="String(item.row.title || '').length > titleLimit ? 'text-rose-600 dark:text-rose-300' : 'text-accent-500 dark:text-accent-400'"
                >
                  {{ String(item.row.title || '').length }} / {{ titleLimit }}
                </span>
                <button
                  v-if="String(item.row.title || '').trim()"
                  type="button"
                  class="text-xs text-primary-600 hover:underline disabled:opacity-40 dark:text-primary-400"
                  :disabled="props.loading"
                  @click="clearSkuTitle(item.row)"
                >
                  沿用公共标题
                </button>
              </div>
            </div>
            <input
              v-model="item.row.title"
              type="text"
              class="input mt-1.5 !py-1.5 text-sm"
              :maxlength="titleLimit"
              :disabled="props.loading"
              :aria-label="`${item.isBundle ? item.bundleSummary : (item.sku.name || item.row.sku_id)} 独立标题`"
              :placeholder="props.draft.title || '留空则沿用上方公共标题'"
            />
          </div>
        </div>
      </section>

      <label class="flex flex-1 flex-col">
        <span class="text-xs font-semibold text-slate-500">商品描述</span>
        <textarea v-model="props.draft.description" class="input mt-1 min-h-64 flex-auto resize-y" placeholder="描述商品特点、用途、规格与包装清单；自然使用相关搜索词，避免重复堆砌。" />
      </label>
    </section>
  </section>
</template>
