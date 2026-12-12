<script setup lang="ts">
import { draftListTitle } from '@/utils/draftDisplayTitle'
import { handleImageFallback } from '@/utils/draftImages'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { PhCheck, PhCheckCircle, PhCopy, PhDownloadSimple, PhMagnifyingGlass, PhUploadSimple, PhX } from '@phosphor-icons/vue'
import PageHeader from '@/components/layout/PageHeader.vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import WorkspaceTable from '@/components/shared/WorkspaceTable.vue'
import { useAiChatStore } from '@/stores/aiChat'
import { useAiPageContext } from '@/composables/useAiPageContext'
import DraftLanguageSelect from '@/components/domain/DraftLanguageSelect.vue'
import DraftMarketSelect from '@/components/domain/DraftMarketSelect.vue'
import DraftStatusCell from '@/components/domain/DraftStatusCell.vue'
import { formatDateTime } from '@/utils/format'
import type { DeleteDraftOptions, DraftIndexItem, DraftPrepStage, DraftProgressTab, DraftPublishState, Marketplace, MarketplaceOption, MarketplaceTargetSite, UnknownRecord } from '@/types/workflow'

const props = defineProps<{
  drafts: DraftIndexItem[]
  platformOptions: MarketplaceOption[]
  storeConfig: UnknownRecord
  openingDraftId?: string
  refreshing?: boolean
  loading: boolean
  error?: string
  notice?: string
}>()

const emit = defineEmits<{
  refresh: []
  edit: [item: DraftIndexItem, tab?: DraftProgressTab]
  duplicateDraft: [item: DraftIndexItem]
  duplicateDrafts: [items: DraftIndexItem[]]
  deleteDraft: [item: DraftIndexItem, options?: DeleteDraftOptions]
  deleteDrafts: [items: DraftIndexItem[], options?: DeleteDraftOptions]
  exportDrafts: [draftIds: string[]]
  importDrafts: [file: File]
  clearNotice: []
  updateLanguage: [item: DraftIndexItem, language: string]
  updateTargets: [item: DraftIndexItem, targets: MarketplaceTargetSite[]]
}>()

const PUBLISHED_STATUSES = new Set(['published', 'real_publish_success', 'success', 'imported'])
const PUBLISHING_STATUSES = new Set(['pending', 'queued', 'running', 'retrying', 'publishing', 'pending_confirmation'])
const FAILED_STATUSES = new Set(['failed', 'publish_failed', 'real_publish_failed', 'interrupted', 'outcome_unknown', 'needs_attention', 'partial'])

type PrepFilterKey = 'all' | 'category_forbidden' | 'ready_to_publish' | 'preparing' | 'needs_confirmation' | 'not_ready' | 'pending'

const chatStore = useAiChatStore()
const platformFilter = ref<'all' | Marketplace>('all')
const draftScope = ref<'unpublished' | 'publishing' | 'publish_failed' | 'published' | 'all'>('unpublished')
const prepFilter = ref<PrepFilterKey>('all')
const search = ref('')
const selectedDraftIds = ref<string[]>([])
const localError = ref('')
const importFileInput = ref<HTMLInputElement | null>(null)
const copiedDraftId = ref('')
let copiedDraftTimer: number | null = null
const displayError = computed(() => localError.value || props.error || '')

function draftPublishStateOf(item: DraftIndexItem): DraftPublishState {
  if (item.publishState === 'unpublished' || item.publishState === 'publishing' || item.publishState === 'publish_failed' || item.publishState === 'published') {
    return item.publishState
  }
  const status = String(item.status || '').trim().toLowerCase()
  const publishStatus = String(item.publishStatus || '').trim().toLowerCase()
  if (PUBLISHING_STATUSES.has(status) || PUBLISHING_STATUSES.has(publishStatus)) return 'publishing'
  if (FAILED_STATUSES.has(status) || FAILED_STATUSES.has(publishStatus)) return 'publish_failed'
  if (PUBLISHED_STATUSES.has(status) || PUBLISHED_STATUSES.has(publishStatus)) return 'published'
  return 'unpublished'
}

function draftPrepStageOf(item: DraftIndexItem): DraftPrepStage {
  if (item.progress?.forbidden && draftPublishStateOf(item) !== 'publishing' && draftPublishStateOf(item) !== 'published') {
    return 'category_forbidden'
  }
  if (item.progress?.prepStage) return item.progress.prepStage
  const status = String(item.status || '').trim().toLowerCase()
  if (status === 'category_forbidden') return 'category_forbidden'
  if (status === 'not_ready') return 'not_ready'
  if (status === 'ready_to_publish') return 'ready_to_publish'
  if (status === 'needs_confirmation') return 'needs_confirmation'
  if (status === 'preparing' || status === 'category_ready' || status === 'copy_ready' || status === 'images_ready' || status === 'priced') return 'preparing'
  return 'pending'
}

const allDraftRows = computed(() => {
  const term = search.value.trim().toLowerCase()
  return props.drafts.filter((item) => {
    if (platformFilter.value !== 'all' && !draftMatchesPlatform(item, platformFilter.value)) return false
    if (!term) return true
    return (draftListTitle(item) || '').toLowerCase().includes(term)
      || (item.title || '').toLowerCase().includes(term)
      || (item.draftId || '').toLowerCase().includes(term)
      || (item.productId || '').toLowerCase().includes(term)
      || (item.sourceProductId || '').toLowerCase().includes(term)
      || (item.sourceUrl || '').toLowerCase().includes(term)
  })
})

const scopeCounts = computed(() => {
  let unpublished = 0
  let publishing = 0
  let publishFailed = 0
  let published = 0
  for (const row of allDraftRows.value) {
    const state = draftPublishStateOf(row)
    if (state === 'published') published++
    else if (state === 'publishing') publishing++
    else if (state === 'publish_failed') publishFailed++
    else unpublished++
  }
  return {
    all: allDraftRows.value.length,
    unpublished,
    publishing,
    publish_failed: publishFailed,
    published,
  }
})

const unpublishedRows = computed(() => allDraftRows.value.filter((row) => draftPublishStateOf(row) === 'unpublished'))

const prepCounts = computed(() => {
  const counts: Record<PrepFilterKey, number> = {
    all: unpublishedRows.value.length,
    category_forbidden: 0,
    ready_to_publish: 0,
    preparing: 0,
    needs_confirmation: 0,
    not_ready: 0,
    pending: 0,
  }
  for (const row of unpublishedRows.value) {
    const stage = draftPrepStageOf(row)
    if (stage in counts) counts[stage as PrepFilterKey] += 1
  }
  return counts
})

const prepFilterOptions = computed<Array<{ key: PrepFilterKey; label: string; count: number; danger?: boolean }>>(() => [
  { key: 'all', label: '全部待发布', count: prepCounts.value.all },
  { key: 'category_forbidden', label: '禁售类目', count: prepCounts.value.category_forbidden, danger: true },
  { key: 'ready_to_publish', label: '可发布', count: prepCounts.value.ready_to_publish },
  { key: 'preparing', label: '准备中', count: prepCounts.value.preparing },
  { key: 'needs_confirmation', label: '待确认', count: prepCounts.value.needs_confirmation },
  { key: 'not_ready', label: '预检未通过', count: prepCounts.value.not_ready, danger: true },
  { key: 'pending', label: '待准备', count: prepCounts.value.pending },
])

const draftRows = computed(() => allDraftRows.value.filter((row) => {
  if (draftScope.value === 'all') return true
  if (draftPublishStateOf(row) !== draftScope.value) return false
  if (draftScope.value === 'unpublished' && prepFilter.value !== 'all') {
    return draftPrepStageOf(row) === prepFilter.value
  }
  return true
}))

const selectedDrafts = computed(() => props.drafts.filter((item) => selectedDraftIds.value.includes(draftIdOf(item))))
const selectedCount = computed(() => selectedDrafts.value.length)
const selectedForbiddenCount = computed(() => selectedDrafts.value.filter((item) => draftPrepStageOf(item) === 'category_forbidden').length)
const deletableSelectedDrafts = computed(() => selectedDrafts.value.filter((item) => draftPublishStateOf(item) !== 'publishing'))
const blockedPublishingSelectedCount = computed(() => selectedDrafts.value.length - deletableSelectedDrafts.value.length)
const pendingDeleteConfirmation = ref<{ mode: 'single'; item: DraftIndexItem } | { mode: 'batch'; items: DraftIndexItem[]; skippedPublishingCount: number } | null>(null)
const deleteWithProduct = ref(false)
const localDraftCountByProduct = computed(() => {
  const counts = new Map<string, number>()
  for (const row of props.drafts) {
    const pid = String(row.productId || '').trim()
    if (pid) counts.set(pid, (counts.get(pid) || 0) + 1)
  }
  return counts
})
const resolvedPendingDeleteItems = computed(() => {
  const pending = pendingDeleteConfirmation.value
  if (!pending) return []
  const byId = new Map(props.drafts.map((row) => [draftIdOf(row), row]))
  const list = pending.mode === 'single' ? [pending.item] : pending.items
  return list.map((item) => byId.get(draftIdOf(item)) || item)
})
const pendingDeleteHasPublished = computed(() => resolvedPendingDeleteItems.value.some(isPublishedDraft))
const pendingDeleteTitle = computed(() => {
  const pending = pendingDeleteConfirmation.value
  if (!pending) return '确认删除草稿'
  if (pendingDeleteHasPublished.value) return '确认删除已发布草稿'
  return pending.mode === 'single' ? '确认删除草稿' : '确认批量删除草稿'
})

function draftProductRelation(item: DraftIndexItem) {
  const productId = String(item.productId || '').trim()
  if (!productId) return { eligible: false, reason: 'missing' as const, draftCount: 0 }
  if (item.productInLibrary === false) return { eligible: false, reason: 'not_in_library' as const, draftCount: 0 }
  const localCount = localDraftCountByProduct.value.get(productId) ?? 1
  const draftCount = typeof item.productDraftCount === 'number' && Number.isFinite(item.productDraftCount)
    ? Math.max(item.productDraftCount, localCount)
    : localCount
  if (draftCount !== 1) return { eligible: false, reason: 'multi_draft' as const, draftCount }
  return { eligible: true, reason: 'one_to_one' as const, draftCount: 1 }
}

const deleteProductEligibility = computed(() => {
  const pending = pendingDeleteConfirmation.value
  const items = resolvedPendingDeleteItems.value
  if (!pending || !items.length) return { canDelete: false, productCount: 0, hint: '' }
  if (pending.mode === 'single') {
    const rel = draftProductRelation(items[0])
    if (rel.eligible) {
      return {
        canDelete: true,
        productCount: 1,
        hint: '当前草稿与采集商品为 1 对 1 关系，勾选后将同步删除该采集商品。',
      }
    }
    if (rel.reason === 'missing') {
      return { canDelete: false, productCount: 0, hint: '当前草稿未关联采集商品，不可勾选。' }
    }
    if (rel.reason === 'not_in_library') {
      return { canDelete: false, productCount: 0, hint: '关联的采集商品已不在采集箱中，不可勾选。' }
    }
    return {
      canDelete: false,
      productCount: 0,
      hint: `关联的采集商品共有 ${rel.draftCount} 份草稿，仅在 1 对 1 关系下可用。`,
    }
  }
  const relations = items.map(draftProductRelation)
  const blockedCount = relations.filter((rel) => !rel.eligible).length
  const productIds = new Set(items.map((item) => String(item.productId || '').trim()).filter(Boolean))
  if (blockedCount === 0 && productIds.size === items.length) {
    return {
      canDelete: true,
      productCount: productIds.size,
      hint: `所选 ${items.length} 份草稿均与各自采集商品为 1 对 1 关系，勾选后将同步删除这 ${productIds.size} 个采集商品。`,
    }
  }
  const invalidCount = Math.max(blockedCount, items.length - productIds.size)
  return {
    canDelete: false,
    productCount: 0,
    hint: `仅当所有待删草稿均与采集箱商品为 1 对 1 关系时可用（其中 ${invalidCount} 份非 1 对 1 或已移出采集箱）。`,
  }
})

watch(() => deleteProductEligibility.value.canDelete, (canDelete) => {
  if (!canDelete) deleteWithProduct.value = false
})
useAiPageContext(() => ({
  page: 'drafts', selected_draft_ids: selectedDrafts.value.map(draftIdOf).filter(Boolean),
}), 1)
const visibleDraftIds = computed(() => draftRows.value.map(draftIdOf).filter(Boolean))
const allChecked = computed(() => visibleDraftIds.value.length > 0 && visibleDraftIds.value.every((id) => selectedDraftIds.value.includes(id)))

function isPublishingDraft(item: DraftIndexItem) {
  return draftPublishStateOf(item) === 'publishing'
}

function isPublishedDraft(item: DraftIndexItem) {
  return draftPublishStateOf(item) === 'published'
}

function draftIdOf(item: DraftIndexItem) {
  return String(item.draftId || '').trim()
}

async function copyDraftId(draftId: string) {
  if (!draftId) return
  try {
    await navigator.clipboard?.writeText(draftId)
    copiedDraftId.value = draftId
    if (copiedDraftTimer !== null) window.clearTimeout(copiedDraftTimer)
    copiedDraftTimer = window.setTimeout(() => {
      if (copiedDraftId.value === draftId) copiedDraftId.value = ''
      copiedDraftTimer = null
    }, 1500)
  } catch {
    // 忽略剪贴板权限拒绝
  }
}

onBeforeUnmount(() => {
  if (copiedDraftTimer !== null) {
    window.clearTimeout(copiedDraftTimer)
    copiedDraftTimer = null
  }
})

function draftMatchesPlatform(item: DraftIndexItem, platform: Marketplace) {
  if (item.platform === platform || (item.platforms || []).includes(platform)) return true
  return (item.targetSites || []).some((target) => target.platform === platform)
}

function toggleDraftSelection(item: DraftIndexItem, checked: boolean) {
  const draftId = draftIdOf(item)
  if (!draftId) return
  const exists = selectedDraftIds.value.includes(draftId)
  if (checked && !exists) selectedDraftIds.value.push(draftId)
  if (!checked) selectedDraftIds.value = selectedDraftIds.value.filter((id) => id !== draftId)
}

function draftRowKey(item: DraftIndexItem) {
  return draftIdOf(item) || `${item.sourceProductId || item.productId}:${item.platform}:${item.createdAt}`
}

function selectVisibleDrafts(checked: boolean) {
  if (!checked) {
    selectedDraftIds.value = selectedDraftIds.value.filter((id) => !visibleDraftIds.value.includes(id))
    return
  }
  selectedDraftIds.value = Array.from(new Set([...selectedDraftIds.value, ...visibleDraftIds.value]))
}

function closeDeleteConfirmation() {
  pendingDeleteConfirmation.value = null
  deleteWithProduct.value = false
}

function requestDeleteDraft(item: DraftIndexItem) {
  if (props.loading || isPublishingDraft(item)) return
  deleteWithProduct.value = false
  pendingDeleteConfirmation.value = { mode: 'single', item }
}

function deleteSelectedDrafts() {
  if (props.loading || !deletableSelectedDrafts.value.length) return
  deleteWithProduct.value = false
  pendingDeleteConfirmation.value = {
    mode: 'batch',
    items: deletableSelectedDrafts.value,
    skippedPublishingCount: blockedPublishingSelectedCount.value,
  }
}

function confirmPendingDelete() {
  const pending = pendingDeleteConfirmation.value
  const shouldDeleteProduct = deleteWithProduct.value && deleteProductEligibility.value.canDelete
  closeDeleteConfirmation()
  if (!pending) return
  if (pending.mode === 'single') {
    if (shouldDeleteProduct) emit('deleteDraft', pending.item, { deleteProduct: true })
    else emit('deleteDraft', pending.item)
  } else {
    if (shouldDeleteProduct) emit('deleteDrafts', pending.items, { deleteProduct: true })
    else emit('deleteDrafts', pending.items)
  }
}

function duplicateSelectedDrafts() {
  localError.value = ''
  if (props.loading || !selectedDrafts.value.length) return
  emit('duplicateDrafts', [...selectedDrafts.value])
}

function triggerExportSelected() {
  localError.value = ''
  if (props.loading || !selectedCount.value) return
  emit('exportDrafts', [...selectedDraftIds.value])
}

function triggerImportPicker() {
  localError.value = ''
  emit('clearNotice')
  if (props.loading) return
  if (importFileInput.value) {
    importFileInput.value.value = ''
    importFileInput.value.click()
  }
}

function handleImportFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  localError.value = ''
  const nameLower = String(file.name || '').toLowerCase()
  const typeLower = String(file.type || '').toLowerCase()
  const isZip = nameLower.endsWith('.zip')
    || typeLower === 'application/zip'
    || typeLower === 'application/x-zip-compressed'
  if (!isZip) {
    localError.value = '请选择从草稿箱导出的 ZIP 压缩包文件（.zip）。'
    return
  }
  if (!file.size) {
    localError.value = '所选 ZIP 文件为空，请重新选择。'
    return
  }
  emit('importDrafts', file)
}

watch(() => props.drafts.map(draftIdOf), (draftIds) => {
  const existingIds = new Set(draftIds)
  selectedDraftIds.value = selectedDraftIds.value.filter((id) => existingIds.has(id))
})
</script>

<template>
  <section class="space-y-6">
    <PageHeader title="草稿箱" description="分别维护各平台的内容、SKU 选品和售价；规格资料可沿用商品或在草稿中单独调整。">
      <template #actions>
        <div class="flex flex-wrap items-center gap-2">
          <div class="relative w-56 sm:w-64">
            <PhMagnifyingGlass :size="15" aria-hidden="true" class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-accent-400" />
            <input
              v-model="search"
              type="search"
              aria-label="搜索草稿标题、ID 或来源链接"
              placeholder="搜索标题、草稿/商品 ID…"
              class="input h-9 !py-0 !pl-8 !pr-7 text-xs"
            />
            <button
              v-if="search"
              type="button"
              aria-label="清空草稿搜索"
              class="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-md p-0.5 text-accent-400 hover:bg-accent-100 hover:text-accent-700 dark:hover:bg-dark-800 dark:hover:text-accent-200"
              @click="search = ''"
            >
              <PhX :size="12" aria-hidden="true" />
            </button>
          </div>
          <select v-model="platformFilter" aria-label="按平台筛选草稿" class="input h-9 !w-auto !py-0 !pl-3 !pr-8 text-xs">
            <option value="all">全部平台</option>
            <option v-for="platform in props.platformOptions" :key="platform.key" :value="platform.key">{{ platform.label }}</option>
          </select>
          <button class="btn btn-outline !min-h-9 !px-3 !py-1.5 text-sm" :disabled="props.loading || props.refreshing" @click="emit('refresh')">{{ props.refreshing ? '刷新中…' : '刷新' }}</button>
        </div>
      </template>
    </PageHeader>

    <div class="rounded-2xl border border-accent-200 bg-white p-5 shadow-card dark:border-dark-700 dark:bg-dark-900/80">
      <div class="mb-3 flex flex-wrap items-center justify-between gap-2.5 border-b border-accent-200/80 pb-2.5 dark:border-dark-700">
        <nav class="flex items-center gap-1 overflow-x-auto" aria-label="按发布状态筛选草稿">
          <button type="button" data-testid="draft-tab-unpublished" class="draft-filter-tab" :aria-pressed="draftScope === 'unpublished'" @click="draftScope = 'unpublished'">
            待发布 <span class="draft-tab-badge tabular-nums">{{ scopeCounts.unpublished }}</span>
          </button>
          <button type="button" data-testid="draft-tab-publishing" class="draft-filter-tab" :aria-pressed="draftScope === 'publishing'" @click="draftScope = 'publishing'">
            发布中 <span class="draft-tab-badge tabular-nums">{{ scopeCounts.publishing }}</span>
          </button>
          <button type="button" data-testid="draft-tab-failed" class="draft-filter-tab" :aria-pressed="draftScope === 'publish_failed'" @click="draftScope = 'publish_failed'">
            发布失败 <span class="draft-tab-badge tabular-nums">{{ scopeCounts.publish_failed }}</span>
          </button>
          <button type="button" data-testid="draft-tab-published" class="draft-filter-tab" :aria-pressed="draftScope === 'published'" @click="draftScope = 'published'">
            已发布 <span class="draft-tab-badge tabular-nums">{{ scopeCounts.published }}</span>
          </button>
          <button type="button" data-testid="draft-tab-all" class="draft-filter-tab" :aria-pressed="draftScope === 'all'" @click="draftScope = 'all'">
            全部草稿 <span class="draft-tab-badge tabular-nums">{{ scopeCounts.all }}</span>
          </button>
        </nav>
        <div class="hidden items-center gap-2.5 text-caption text-accent-500 dark:text-accent-400 xl:flex">
          <span class="inline-flex items-center gap-1"><span class="size-2 rounded-full bg-emerald-500" />已完成</span>
          <span class="inline-flex items-center gap-1"><span class="size-2 rounded-full bg-rose-500" />禁售/报错</span>
          <span class="inline-flex items-center gap-1"><span class="size-2 rounded-full bg-amber-500" />待确认</span>
          <span class="inline-flex items-center gap-1"><span class="size-2 rounded-full bg-sky-500" />仅原图/部分</span>
          <span class="inline-flex items-center gap-1"><span class="size-2 rounded-full bg-accent-300 dark:bg-dark-600" />未做</span>
        </div>
      </div>

      <div
        v-if="draftScope === 'unpublished'"
        class="mb-3 flex flex-wrap items-center gap-1.5"
        role="group"
        aria-label="按准备阶段筛选待发布草稿"
        data-testid="draft-prep-filters"
      >
        <button
          v-for="opt in prepFilterOptions"
          :key="opt.key"
          type="button"
          :data-testid="`draft-prep-filter-${opt.key}`"
          class="draft-prep-chip"
          :class="{
            'draft-prep-chip--danger': opt.danger,
            'draft-prep-chip--danger-nonzero': opt.danger && opt.count > 0 && prepFilter !== opt.key,
          }"
          :aria-pressed="prepFilter === opt.key"
          @click="prepFilter = opt.key"
        >
          <span>{{ opt.label }}</span>
          <span class="tabular-nums opacity-80">{{ opt.count }}</span>
        </button>
      </div>

      <div class="rounded-lg border border-accent-200 bg-accent-50 p-3 dark:border-dark-700 dark:bg-dark-950/70">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div class="text-sm text-accent-500 dark:text-accent-400">
            当前显示：<span class="font-semibold text-accent-800 dark:text-accent-100">{{ draftRows.length }}</span> 条
            <span class="mx-2 text-accent-300 dark:text-dark-600">/</span>
            待发布：<span class="font-semibold text-accent-800 dark:text-accent-100">{{ scopeCounts.unpublished }}</span>
            <span class="mx-2 text-accent-300 dark:text-dark-600">/</span>
            发布中：<span class="font-semibold text-accent-800 dark:text-accent-100">{{ scopeCounts.publishing }}</span>
            <span class="mx-2 text-accent-300 dark:text-dark-600">/</span>
            发布失败：<span class="font-semibold text-rose-600 dark:text-rose-300">{{ scopeCounts.publish_failed }}</span>
            <span class="mx-2 text-accent-300 dark:text-dark-600">/</span>
            已发布：<span class="font-semibold text-emerald-600 dark:text-emerald-300">{{ scopeCounts.published }}</span>
            <span class="mx-2 text-accent-300 dark:text-dark-600">/</span>
            已勾选：<span class="font-semibold text-accent-800 dark:text-accent-100">{{ selectedCount }}</span> 个
            <span v-if="selectedForbiddenCount" class="ml-1 text-xs font-semibold text-rose-600 dark:text-rose-300">（含 {{ selectedForbiddenCount }} 个禁售类目）</span>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <input
              ref="importFileInput"
              data-testid="drafts-import-input"
              type="file"
              accept=".zip,application/zip,application/x-zip-compressed"
              class="sr-only"
              @change="handleImportFile"
            />
            <button
              type="button"
              class="btn btn-outline px-3 py-1.5 text-xs"
              data-testid="drafts-import-button"
              :disabled="props.loading"
              title="从草稿箱导出的 ZIP 压缩包导入草稿（不加入采集箱）"
              @click="triggerImportPicker"
            >
              <PhUploadSimple :size="14" aria-hidden="true" />导入草稿
            </button>
            <button
              type="button"
              class="btn btn-outline px-3 py-1.5 text-xs"
              data-testid="drafts-export-button"
              :disabled="props.loading || !selectedCount"
              :title="selectedCount ? '将勾选草稿及关联图片打包导出为 ZIP' : '请先勾选要导出的草稿'"
              @click="triggerExportSelected"
            >
              <PhDownloadSimple :size="14" aria-hidden="true" />导出选中<span v-if="selectedCount">（{{ selectedCount }}）</span>
            </button>
            <button
              type="button"
              class="btn btn-outline px-3 py-1.5 text-xs"
              data-testid="drafts-batch-duplicate"
              :disabled="props.loading || !selectedCount"
              :title="selectedCount ? '为勾选的草稿分别创建独立副本' : '请先勾选要复制的草稿'"
              @click="duplicateSelectedDrafts"
            >
              <PhCopy :size="14" aria-hidden="true" />批量复制选中<span v-if="selectedCount">（{{ selectedCount }}）</span>
            </button>
            <button class="btn btn-primary px-3 py-1.5 text-xs" data-testid="drafts-ai-prepare" :disabled="props.loading || !selectedCount" @click="chatStore.prepareDrafts(selectedDraftIds)">AI 准备所选草稿（{{ selectedCount }}）</button>
            <button
              class="btn btn-outline px-3 py-1.5 text-xs text-rose-600 hover:border-rose-300 hover:bg-rose-50 dark:text-rose-200 dark:hover:border-rose-500/50 dark:hover:bg-rose-500/10"
              data-testid="drafts-batch-delete"
              :disabled="props.loading || !deletableSelectedDrafts.length"
              :title="selectedCount && !deletableSelectedDrafts.length ? '所选草稿均在发布中，暂不支持删除' : '批量删除选中草稿'"
              @click="deleteSelectedDrafts"
            >
              批量删除选中
            </button>
          </div>
        </div>
      </div>
      <p class="muted mt-3 text-sm">AI 准备包含共用主图和 SKU 套图生成；图片有手动修改时会先确认保留或重做，原图保留。</p>
      <div
        v-if="displayError"
        role="alert"
        class="mt-4 flex items-start justify-between gap-2 rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm font-medium text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200"
      >
        <span class="min-w-0 break-words">{{ displayError }}</span>
        <button v-if="localError" type="button" aria-label="关闭错误提示" class="shrink-0 rounded-md p-0.5 opacity-70 hover:opacity-100" @click="localError = ''">
          <PhX :size="14" aria-hidden="true" />
        </button>
      </div>
      <div
        v-if="props.notice && !displayError"
        role="status"
        class="mt-4 flex items-center justify-between gap-2 rounded-lg border border-primary-200/80 bg-primary-50/80 px-3.5 py-2.5 text-xs font-medium text-primary-800 dark:border-primary-500/25 dark:bg-primary-500/10 dark:text-primary-200"
      >
        <div class="flex min-w-0 items-center gap-2">
          <PhCheckCircle :size="15" weight="fill" class="shrink-0 text-primary-600 dark:text-primary-400" aria-hidden="true" />
          <span>{{ props.notice }}</span>
        </div>
        <button type="button" aria-label="关闭通知" class="shrink-0 rounded-md p-0.5 opacity-70 hover:opacity-100" @click="emit('clearNotice')">
          <PhX :size="13" aria-hidden="true" />
        </button>
      </div>

      <WorkspaceTable
        class="mt-5"
        overflow="visible"
        :empty="!draftRows.length"
        :empty-colspan="7"
        :empty-text="props.refreshing ? '正在读取草稿列表…' : '暂无草稿。可先从采集箱勾选商品并推到草稿箱。'"
      >
        <template #colgroup>
          <col class="w-10" />
          <col />
          <col class="w-[144px]" />
          <col class="w-[84px]" />
          <col class="w-[144px]" />
          <col class="w-[196px]" />
          <col class="w-[176px]" />
        </template>
        <template #head>
          <tr>
            <th><input class="size-4 rounded border-accent-300 text-primary-600" type="checkbox" aria-label="全选当前草稿" :checked="allChecked" :disabled="props.loading || !visibleDraftIds.length" @change="selectVisibleDrafts(($event.target as HTMLInputElement).checked)" /></th>
            <th>商品</th>
            <th>创建时间</th>
            <th>语言</th>
            <th>市场</th>
            <th>状态与进度</th>
            <th class="text-right">操作</th>
          </tr>
        </template>
        <tr
          v-for="row in draftRows"
          :key="draftRowKey(row)"
          class="whitespace-nowrap"
          :data-selected="selectedDraftIds.includes(draftIdOf(row)) || undefined"
        >
          <td><input class="size-4 rounded border-accent-300 text-primary-600" type="checkbox" aria-label="勾选草稿" :checked="selectedDraftIds.includes(draftIdOf(row))" :disabled="props.loading || !draftIdOf(row)" @change="toggleDraftSelection(row, ($event.target as HTMLInputElement).checked)" /></td>
          <td class="min-w-0">
            <div class="flex items-center gap-2">
              <img v-if="row.mainImage" loading="lazy" decoding="async" referrerpolicy="no-referrer" :src="row.mainImage" class="ws-table-thumb" @error="handleImageFallback($event, row.mainImageFallback)" />
              <div v-else class="ws-table-thumb--empty">无图</div>
              <div class="min-w-0 flex-1">
                <div class="truncate font-semibold text-accent-950 dark:text-white" :title="draftListTitle(row) || undefined">{{ draftListTitle(row) || '-' }}</div>
                <div v-if="draftIdOf(row)" class="mt-0.5 flex items-center gap-1 text-caption text-accent-500 dark:text-accent-400">
                  <span data-testid="draft-id" class="truncate font-mono" :title="draftIdOf(row)">{{ draftIdOf(row) }}</span>
                  <button
                    type="button"
                    data-testid="copy-draft-id-button"
                    class="inline-flex shrink-0 items-center rounded p-0.5 text-accent-400 transition hover:bg-accent-200/60 hover:text-accent-800 dark:hover:bg-white/10 dark:hover:text-white"
                    :title="copiedDraftId === draftIdOf(row) ? '已复制草稿 ID' : '复制草稿 ID'"
                    :aria-label="`复制草稿 ID ${draftIdOf(row)}`"
                    @click="copyDraftId(draftIdOf(row))"
                  >
                    <PhCheck v-if="copiedDraftId === draftIdOf(row)" :size="11" class="text-primary-600 dark:text-primary-400" aria-hidden="true" />
                    <PhCopy v-else :size="11" aria-hidden="true" />
                  </button>
                </div>
              </div>
            </div>
          </td>
          <td data-testid="draft-created-at" class="tabular-nums text-accent-600 dark:text-accent-300" :title="formatDateTime(row.createdAt)">{{ formatDateTime(row.createdAt) }}</td>
          <td>
            <DraftLanguageSelect
              compact
              :language="row.language"
              :platform-options="props.platformOptions"
              :loading="props.loading || !props.platformOptions.length"
              @update-language="emit('updateLanguage', row, $event)"
            />
          </td>
          <td>
            <DraftMarketSelect
              compact
              :language="row.language"
              :target-sites="row.targetSites"
              :platform-options="props.platformOptions"
              :store-config="props.storeConfig"
              :loading="props.loading || !props.platformOptions.length"
              @update-targets="emit('updateTargets', row, $event)"
            />
          </td>
          <td class="min-w-0">
            <DraftStatusCell
              :item="row"
              :publish-state="draftPublishStateOf(row)"
              :disabled="props.loading || !draftIdOf(row)"
              @open-step="emit('edit', row, $event)"
            />
          </td>
          <td class="text-right">
            <div class="ws-table-actions">
              <button class="ws-row-btn ws-row-btn--primary" :disabled="props.loading || !draftIdOf(row)" @click="emit('edit', row)">{{ props.openingDraftId === row.draftId ? '打开中…' : '编辑' }}</button>
              <button data-testid="duplicate-draft-button" class="ws-row-btn" :disabled="props.loading || !draftIdOf(row)" title="创建一份独立草稿副本" @click="emit('duplicateDraft', row)">复制草稿</button>
              <button
                class="ws-row-btn ws-row-btn--danger"
                data-testid="delete-draft-button"
                :disabled="props.loading || isPublishingDraft(row)"
                :title="isPublishingDraft(row) ? '发布中的草稿暂不支持删除' : '删除草稿'"
                @click="requestDeleteDraft(row)"
              >
                删除
              </button>
            </div>
          </td>
        </tr>
      </WorkspaceTable>
    </div>

    <WorkspaceDialog
      v-if="pendingDeleteConfirmation"
      :open="true"
      :title="pendingDeleteTitle"
      width="30rem"
      :close-disabled="props.loading"
      @close="closeDeleteConfirmation"
    >
      <template #close>取消</template>
      <template #header-actions>
        <button
          type="button"
          data-testid="confirm-delete-draft"
          class="btn !min-h-9 bg-rose-600 !px-3.5 !py-1.5 text-sm text-white hover:bg-rose-700 dark:bg-rose-500 dark:hover:bg-rose-400"
          :disabled="props.loading"
          @click="confirmPendingDelete"
        >
          确认删除
        </button>
      </template>
      <div class="space-y-3 text-sm text-accent-700 dark:text-accent-200">
        <p v-if="pendingDeleteConfirmation.mode === 'single'">
          确认删除{{ pendingDeleteHasPublished ? '已发布' : '' }}草稿「<strong>{{ draftListTitle(pendingDeleteConfirmation.item) || pendingDeleteConfirmation.item.draftId }}</strong>」吗？
        </p>
        <p v-else>
          确认删除已选中的 <strong>{{ pendingDeleteConfirmation.items.length }}</strong> 份草稿<span v-if="pendingDeleteHasPublished">（其中包含已发布草稿）</span>吗？
          <span v-if="pendingDeleteConfirmation.skippedPublishingCount">（已自动跳过 {{ pendingDeleteConfirmation.skippedPublishingCount }} 份发布中的草稿）</span>
        </p>
        <p
          v-if="pendingDeleteHasPublished"
          class="rounded-lg border border-amber-200/80 bg-amber-50/70 p-2.5 text-xs text-amber-900 dark:border-amber-500/25 dark:bg-amber-500/10 dark:text-amber-200"
        >
          删除草稿不会下架或修改平台已发布的线上商品，仅清理本地草稿记录；{{ deleteWithProduct && deleteProductEligibility.canDelete ? '勾选「一并删除采集」后，关联采集商品也将从采集箱删除。' : '采集箱仍会保留历史已发布平台标记。' }}
        </p>
        <label
          class="flex items-start gap-2.5 rounded-lg border p-3 text-xs transition"
          :class="!deleteProductEligibility.canDelete
            ? 'cursor-not-allowed border-accent-200/70 bg-accent-50/60 text-accent-400 dark:border-dark-700 dark:bg-dark-900/40 dark:text-accent-500'
            : deleteWithProduct
              ? 'cursor-pointer border-rose-300 bg-rose-50/70 text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-200'
              : 'cursor-pointer border-accent-200/80 bg-accent-50/70 text-accent-700 hover:border-accent-300 dark:border-dark-700 dark:bg-dark-800/60 dark:text-accent-200 dark:hover:border-dark-600'"
        >
          <input
            v-model="deleteWithProduct"
            type="checkbox"
            data-testid="delete-draft-with-product-checkbox"
            class="mt-0.5 size-4 shrink-0 accent-rose-600 disabled:cursor-not-allowed"
            :disabled="props.loading || !deleteProductEligibility.canDelete"
          />
          <span class="min-w-0 space-y-0.5">
            <span class="block text-sm font-medium" :class="deleteProductEligibility.canDelete ? 'text-accent-900 dark:text-white' : 'text-accent-400 dark:text-accent-500'">
              一并删除采集
            </span>
            <span class="block leading-relaxed">
              {{ deleteProductEligibility.hint }}
            </span>
          </span>
        </label>
      </div>
    </WorkspaceDialog>
  </section>
</template>

<style scoped>
.draft-filter-tab {
  @apply inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg px-2.5 py-1.5 text-xs font-medium text-accent-600 transition hover:bg-accent-100 hover:text-accent-950 dark:text-accent-300 dark:hover:bg-white/5 dark:hover:text-white;
}
.draft-filter-tab[aria-pressed='true'] {
  @apply bg-primary-50 font-semibold text-primary-700 dark:bg-primary-500/15 dark:text-primary-300;
}
.draft-tab-badge {
  @apply inline-flex min-w-4 items-center justify-center rounded-sm bg-accent-100 px-1.5 py-0.5 text-caption font-semibold leading-none text-accent-600 dark:bg-dark-700 dark:text-accent-300;
}
.draft-filter-tab[aria-pressed='true'] .draft-tab-badge {
  @apply bg-primary-100 text-primary-800 dark:bg-primary-500/25 dark:text-primary-200;
}
.draft-prep-chip {
  @apply inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md border border-accent-200 bg-white px-2.5 py-1 text-xs font-medium text-accent-600 transition hover:border-accent-300 hover:text-accent-900 dark:border-dark-700 dark:bg-dark-900 dark:text-accent-300 dark:hover:border-dark-600 dark:hover:text-white;
}
.draft-prep-chip[aria-pressed='true'] {
  @apply border-primary-300 bg-primary-50 font-semibold text-primary-700 dark:border-primary-500/40 dark:bg-primary-500/15 dark:text-primary-200;
}
.draft-prep-chip--danger[aria-pressed='true'] {
  @apply border-rose-300 bg-rose-50 font-semibold text-rose-700 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-200;
}
.draft-prep-chip--danger-nonzero {
  @apply border-rose-200 text-rose-600 dark:border-rose-500/30 dark:text-rose-300;
}
</style>
