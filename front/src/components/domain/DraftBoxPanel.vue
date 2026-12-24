<script setup lang="ts">
import ToolbarPopover from '@/components/layout/ToolbarPopover.vue'
import SelectionBar from '@/components/layout/SelectionBar.vue'
import { draftListTitle } from '@/utils/draftDisplayTitle'
import { handleImageFallback } from '@/utils/draftImages'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { PhArrowsClockwise, PhInfo, PhCheck, PhCheckCircle, PhCopy, PhDownloadSimple, PhMagnifyingGlass, PhUploadSimple, PhX } from '@phosphor-icons/vue'
import { useCatalogPage } from '@/composables/useCatalogPage'
import WorkspacePage from '@/components/layout/WorkspacePage.vue'
import ListPagination from '@/components/layout/ListPagination.vue'
import PageHeader from '@/components/layout/PageHeader.vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import WorkspaceTable from '@/components/shared/WorkspaceTable.vue'
import { useAiChatStore } from '@/stores/aiChat'
import { MAX_CHAT_DRAFT_IDS } from '@/types/aiWork'
import { useSkuOcrStore } from '@/stores/skuOcr'
import { useAiPageContext } from '@/composables/useAiPageContext'
import DraftLanguageSelect from '@/components/domain/DraftLanguageSelect.vue'
import DraftMarketSelect from '@/components/domain/DraftMarketSelect.vue'
import DraftStatusCell from '@/components/domain/DraftStatusCell.vue'
import { formatDateTime } from '@/utils/format'
import type { DeleteDraftOptions, DraftIndexItem, DraftPrepStage, DraftProgressTab, DraftPublishState, MarketplaceOption, MarketplaceTargetSite, UnknownRecord } from '@/types/workflow'

const props = defineProps<{
  platformOptions: MarketplaceOption[]
  storeConfig: UnknownRecord
  openingDraftId?: string
  hidden?: boolean
  loading: boolean
  error?: string
  notice?: string
}>()

const emit = defineEmits<{
  edit: [item: DraftIndexItem, tab?: DraftProgressTab]
  duplicateDraft: [item: DraftIndexItem]
  duplicateDrafts: [ids: string[]]
  deleteDrafts: [ids: string[], options: DeleteDraftOptions]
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
const { search, events, reset, refresh, pending, locked, table, session, page, per_page, total, notice, error, preview, preflight, previewBusy, confirmation, toggle, platform: platformFilter,
  scope: draftScope, prep: prepFilter, counts: scopeCounts, preparation: prepCounts, rows: draftRows, ids: selectedDraftIds, selected: selectedDrafts,
} = useCatalogPage<DraftIndexItem>('drafts', draftIdOf, () => !props.hidden && !props.loading)
const aiIds = computed(() => locked.value || selectedDraftIds.value.length > MAX_CHAT_DRAFT_IDS ? [] : [...selectedDraftIds.value])
const skuOcr = useSkuOcrStore()
// 已有草稿可以直接勾选交给 AI。只处理新进入勾选范围的商品，翻页和刷新不重复排队。
watch(() => new Set(selectedDrafts.value.map(row => row.sourceProductId || row.productId)), (ids, previous) => {
  for (const id of ids) {
    if (id && !previous.has(id)) skuOcr.enqueue(id)
  }
})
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

const prepFilterOptions = computed<Array<{ key: PrepFilterKey; label: string; count: number; danger?: boolean }>>(() => [
  { key: 'all', label: '全部待发布', count: prepCounts.value.all },
  { key: 'category_forbidden', label: '禁售类目', count: prepCounts.value.category_forbidden, danger: true },
  { key: 'ready_to_publish', label: '可发布', count: prepCounts.value.ready_to_publish },
  { key: 'preparing', label: '准备中', count: prepCounts.value.preparing },
  { key: 'needs_confirmation', label: '待确认', count: prepCounts.value.needs_confirmation },
  { key: 'not_ready', label: '预检未通过', count: prepCounts.value.not_ready, danger: true },
  { key: 'pending', label: '待准备', count: prepCounts.value.pending },
])

const selectedCount = computed(() => selectedDrafts.value.length)
const selectedForbiddenCount = computed(() => selectedDrafts.value.filter((item) => draftPrepStageOf(item) === 'category_forbidden').length)
const deletableSelectedDrafts = computed(() => selectedDrafts.value.filter((item) => draftPublishStateOf(item) !== 'publishing'))
const pendingDeleteConfirmation = ref<{ mode: 'single'; item: DraftIndexItem } | { mode: 'batch'; items: DraftIndexItem[]; skippedPublishingCount: number } | null>(null)
const deleteWithProduct = ref(false)
const resolvedPendingDeleteItems = computed(() => {
  const pending = pendingDeleteConfirmation.value
  return !pending ? [] : pending.mode === 'single' ? [pending.item] : pending.items
})
const pendingDeleteHasPublished = computed(() => resolvedPendingDeleteItems.value.some(isPublishedDraft))
const pendingDeleteTitle = computed(() => {
  const pending = pendingDeleteConfirmation.value
  if (!pending) return '确认删除草稿'
  if (pendingDeleteHasPublished.value) return '确认删除已发布草稿'
  return pending.mode === 'single' ? '确认删除草稿' : '确认批量删除草稿'
})

const deleteProductEligibility = computed(() => ({
  canDelete: !!preview.value?.can_delete_product,
  hint: preview.value?.can_delete_product ? '每份草稿仅关联一个在库商品，勾选后将同时删除这些商品。' : '仅当所有待删草稿均与在库商品一对一时可用。',
}))
watch(deleteWithProduct, async value => {
  const pending = pendingDeleteConfirmation.value
  if (!pending) return
  const ids = resolvedPendingDeleteItems.value.map(draftIdOf)
  const result = await preflight(ids, value)
  if (result && pendingDeleteConfirmation.value === pending && result.ids.length !== ids.length) {
    closeDeleteConfirmation()
    localError.value = '删除范围已变化，请刷新后重新确认。'
    await refresh()
  }
}, { flush: 'sync' })
watch([locked, previewBusy], () => {
  if (locked.value) closeDeleteConfirmation()
})
useAiPageContext(() => ({
  page: 'drafts', selected_draft_ids: aiIds.value,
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

function toggleDraftSelection(item: DraftIndexItem, checked: boolean) {
  toggle([draftIdOf(item)], checked)
}

function draftRowKey(item: DraftIndexItem) {
  return draftIdOf(item) || `${item.sourceProductId || item.productId}:${item.platform}:${item.createdAt}`
}

function selectVisibleDrafts(checked: boolean) {
  toggle(visibleDraftIds.value, checked)
}

function closeDeleteConfirmation() {
  pendingDeleteConfirmation.value = null
  deleteWithProduct.value = false
}

async function requestDeleteDraft(item: DraftIndexItem) {
  if (isPublishingDraft(item) || !await preflight([draftIdOf(item)])) return
  pendingDeleteConfirmation.value = { mode: 'single', item }
}

async function deleteSelectedDrafts() {
  const result = await preflight(selectedDraftIds.value)
  if (!result) return
  pendingDeleteConfirmation.value = {
    mode: 'batch', items: selectedDrafts.value.filter(item => result.ids.includes(draftIdOf(item))),
    skippedPublishingCount: result.blocked,
  }
}

function confirmPendingDelete() {
  if (!confirmation.value || !preview.value || locked.value || props.loading) return
  emit('deleteDrafts', [...preview.value.ids], { deleteProduct: deleteWithProduct.value, confirmation: confirmation.value })
  closeDeleteConfirmation()
}

function duplicateSelectedDrafts() {
  localError.value = ''
  if (props.loading || locked.value || !selectedDrafts.value.length) return
  emit('duplicateDrafts', [...selectedDraftIds.value])
}

function triggerExportSelected() {
  localError.value = ''
  if (props.loading || locked.value || !selectedCount.value) return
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

</script>

<template>
  <WorkspacePage>
    <template #header>
      <PageHeader title="草稿箱">
        <template v-if="selectedCount" #context>
          <SelectionBar unit="份" :items="selectedDrafts.map(row => ({ id: draftIdOf(row), label: row.title || row.productTitle }))" :disabled="locked" @remove="toggle($event, false)" />
          <span v-if="selectedForbiddenCount" class="ml-1 text-xs font-semibold text-rose-600 dark:text-rose-300">（含 {{ selectedForbiddenCount }} 个禁售类目）</span>
        </template>
        <template #actions>
          <ToolbarPopover label="草稿状态说明" icon-only>
            <template #trigger><PhInfo :size="18" /></template>
            <div class="flex flex-wrap items-center gap-2 text-xs">
              <span class="inline-flex items-center gap-1"><span class="size-2 rounded-full bg-emerald-500" />已完成</span>
              <span class="inline-flex items-center gap-1"><span class="size-2 rounded-full bg-rose-500" />禁售/报错</span>
              <span class="inline-flex items-center gap-1"><span class="size-2 rounded-full bg-amber-500" />待确认</span>
              <span class="inline-flex items-center gap-1"><span class="size-2 rounded-full bg-sky-500" />仅原图/部分</span>
              <span class="inline-flex items-center gap-1"><span class="size-2 rounded-full bg-accent-300 dark:bg-dark-600" />未做</span>
            </div>
            <p class="muted mt-3 text-sm">AI 准备包含共用主图和 SKU 套图生成；图片有手动修改时会先确认保留或重做，原图保留。</p>
          </ToolbarPopover>
          <button type="button" class="btn btn-outline toolbar-icon" title="刷新草稿箱" aria-label="刷新草稿箱" :disabled="props.loading || pending" @click="refresh()">
            <PhArrowsClockwise :size="16" :class="{ 'animate-spin': pending }" />
          </button>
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
          <template v-if="selectedCount">
            <button
              type="button"
              class="btn btn-outline px-3 py-1.5 text-xs"
              data-testid="drafts-export-button"
              :disabled="props.loading || locked || !selectedCount"
              :title="selectedCount ? '将勾选草稿及关联图片打包导出为 ZIP' : '请先勾选要导出的草稿'"
              @click="triggerExportSelected"
            >
              <PhDownloadSimple :size="14" aria-hidden="true" />导出选中
            </button>
            <button
              type="button"
              class="btn btn-outline px-3 py-1.5 text-xs"
              data-testid="drafts-batch-duplicate"
              :disabled="props.loading || locked || !selectedCount"
              :title="selectedCount ? '为勾选的草稿分别创建独立副本' : '请先勾选要复制的草稿'"
              @click="duplicateSelectedDrafts"
            >
              <PhCopy :size="14" aria-hidden="true" />批量复制
            </button>
            <button class="btn btn-primary px-3 py-1.5 text-xs" data-testid="drafts-ai-prepare" :disabled="props.loading || locked || !aiIds.length" @click="chatStore.prepareDrafts([...aiIds])">AI 准备所选草稿（{{ selectedCount }}）</button>
            <button
              class="btn btn-outline px-3 py-1.5 text-xs text-rose-600 hover:border-rose-300 hover:bg-rose-50 dark:text-rose-200 dark:hover:border-rose-500/50 dark:hover:bg-rose-500/10"
              data-testid="drafts-batch-delete"
              :disabled="props.loading || locked || !deletableSelectedDrafts.length"
              :title="selectedCount && !deletableSelectedDrafts.length ? '所选草稿均在发布中，暂不支持删除' : '批量删除选中草稿'"
              @click="deleteSelectedDrafts"
            >
              批量删除
            </button>
          </template>
        </template>
      </PageHeader>
    </template>
    <template #toolbar>
      <div class="list-tools">
        <nav class="list-tabs" aria-label="按发布状态筛选草稿">
          <button type="button" data-testid="draft-tab-unpublished" :aria-pressed="draftScope === 'unpublished'" @click="draftScope = 'unpublished'">
            待发布 <span class="tab-badge tabular-nums">{{ scopeCounts.unpublished }}</span>
          </button>
          <button type="button" data-testid="draft-tab-publishing" :aria-pressed="draftScope === 'publishing'" @click="draftScope = 'publishing'">
            发布中 <span class="tab-badge tabular-nums">{{ scopeCounts.publishing }}</span>
          </button>
          <button type="button" data-testid="draft-tab-failed" :aria-pressed="draftScope === 'publish_failed'" @click="draftScope = 'publish_failed'">
            发布失败 <span class="tab-badge tabular-nums">{{ scopeCounts.publish_failed }}</span>
          </button>
          <button type="button" data-testid="draft-tab-published" :aria-pressed="draftScope === 'published'" @click="draftScope = 'published'">
            已发布 <span class="tab-badge tabular-nums">{{ scopeCounts.published }}</span>
          </button>
          <button type="button" data-testid="draft-tab-all" :aria-pressed="draftScope === 'all'" @click="draftScope = 'all'">
            全部草稿 <span class="tab-badge tabular-nums">{{ scopeCounts.all }}</span>
          </button>
        </nav>
        <div class="control-row flex flex-wrap items-end gap-2">
          <div class="relative w-56 sm:w-64">
            <PhMagnifyingGlass :size="15" aria-hidden="true" class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-accent-400" />
            <input
              v-model="search"
              type="search"
              aria-label="搜索草稿标题、ID 或来源链接"
              placeholder="搜索标题、草稿/商品 ID…"
              class="input !py-0 !pl-8 !pr-7 text-xs"
              v-on="events"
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
          <select v-model="platformFilter" aria-label="按平台筛选草稿" class="input !w-auto !py-0 !pl-3 !pr-8 text-xs">
            <option value="">全部平台</option>
            <option v-for="platform in props.platformOptions" :key="platform.key" :value="platform.key">{{ platform.label }}</option>
          </select>
          <select
            v-if="draftScope === 'unpublished'" v-model="prepFilter" class="input !w-auto text-xs"
            aria-label="按准备阶段筛选待发布草稿" data-testid="draft-prep-filters"
          >
            <option v-for="opt in prepFilterOptions" :key="opt.key" :value="opt.key" :class="{ 'text-rose-600': opt.danger && opt.count }">
              {{ opt.key === 'all' ? '准备阶段' : opt.label }}（{{ opt.count }}）
            </option>
          </select>
          <button type="button" class="btn btn-ghost" @click="reset">重置</button>
        </div>
      </div>
      <p v-if="error" role="alert">{{ error }} <button class="underline" @click="refresh()">重试</button></p>
      <p v-if="notice" role="status" class="muted">{{ notice }}</p>
      <p v-if="previewBusy" role="status" class="muted">正在核对删除范围…</p>
      <span v-if="selectedCount > MAX_CHAT_DRAFT_IDS" role="alert">AI 准备最多支持 {{ MAX_CHAT_DRAFT_IDS }} 份草稿，请缩小范围。</span>
      <div
        v-if="displayError"
        role="alert"
        class="mt-2 flex items-start justify-between gap-2 rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm font-medium text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200"
      >
        <span class="min-w-0 break-words">{{ displayError }}</span>
        <button v-if="localError" type="button" aria-label="关闭错误提示" class="shrink-0 rounded-md p-0.5 opacity-70 hover:opacity-100" @click="localError = ''">
          <PhX :size="14" aria-hidden="true" />
        </button>
      </div>
      <div
        v-if="props.notice && !displayError"
        role="status"
        class="mt-2 flex items-center justify-between gap-2 rounded-lg border border-primary-200/80 bg-primary-50/80 px-3.5 py-2.5 text-xs font-medium text-primary-800 dark:border-primary-500/25 dark:bg-primary-500/10 dark:text-primary-200"
      >
        <div class="flex min-w-0 items-center gap-2">
          <PhCheckCircle :size="15" weight="fill" class="shrink-0 text-primary-600 dark:text-primary-400" aria-hidden="true" />
          <span>{{ props.notice }}</span>
        </div>
        <button type="button" aria-label="关闭通知" class="shrink-0 rounded-md p-0.5 opacity-70 hover:opacity-100" @click="emit('clearNotice')">
          <PhX :size="13" aria-hidden="true" />
        </button>
      </div>
    </template>
    <WorkspaceTable
      ref="table" sticky-header :loading="pending" :position="session"
      min-width="1000px"
      :empty="!draftRows.length"
      :empty-colspan="7"
      :empty-text="pending ? '正在读取草稿列表…' : search || platformFilter || scopeCounts.all ? '没有匹配的草稿' : '暂无草稿。可先从采集箱勾选商品并推到草稿箱。'"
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
          <th><input class="size-4 rounded border-accent-300 text-primary-600" type="checkbox" aria-label="全选当前草稿" :checked="allChecked" :disabled="props.loading || locked || !visibleDraftIds.length" @change="selectVisibleDrafts(($event.target as HTMLInputElement).checked)" /></th>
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
        :data-row-key="draftIdOf(row)"
        :data-selected="selectedDraftIds.includes(draftIdOf(row)) || undefined"
      >
        <td><input class="size-4 rounded border-accent-300 text-primary-600" type="checkbox" aria-label="勾选草稿" :checked="selectedDraftIds.includes(draftIdOf(row))" :disabled="props.loading || locked || !draftIdOf(row)" @change="toggleDraftSelection(row, ($event.target as HTMLInputElement).checked)" /></td>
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
            :loading="props.loading || locked || !props.platformOptions.length"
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
            :loading="props.loading || locked || !props.platformOptions.length"
            @update-targets="emit('updateTargets', row, $event)"
          />
        </td>
        <td class="min-w-0">
          <DraftStatusCell
            :item="row"
            :publish-state="draftPublishStateOf(row)"
            :disabled="props.loading || locked || !draftIdOf(row)"
            @open-step="emit('edit', row, $event)"
          />
        </td>
        <td class="text-right">
          <div class="ws-table-actions">
            <button class="ws-row-btn ws-row-btn--primary" :disabled="props.loading || !draftIdOf(row)" @click="emit('edit', row)">{{ props.openingDraftId === row.draftId ? '打开中…' : '编辑' }}</button>
            <button data-testid="duplicate-draft-button" class="ws-row-btn" :disabled="props.loading || locked || !draftIdOf(row)" title="创建一份独立草稿副本" @click="emit('duplicateDraft', row)">复制草稿</button>
            <button
              class="ws-row-btn ws-row-btn--danger"
              data-testid="delete-draft-button"
              :disabled="props.loading || locked || isPublishingDraft(row)"
              :title="isPublishingDraft(row) ? '发布中的草稿暂不支持删除' : '删除草稿'"
              @click="requestDeleteDraft(row)"
            >
              删除
            </button>
          </div>
        </td>
      </tr>
    </WorkspaceTable>
    <template #footer><ListPagination v-model:page="page" v-model:size="per_page" :total="total" /></template>
    <template #overlays>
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
            class="btn min-h-10 bg-rose-600 !px-3.5 !py-1.5 text-sm text-white hover:bg-rose-700 dark:bg-rose-500 dark:hover:bg-rose-400"
            :disabled="props.loading || locked || previewBusy || !confirmation"
            @click="confirmPendingDelete"
          >
            确认删除
          </button>
        </template>
        <div class="space-y-3 text-sm text-accent-700 dark:text-accent-200">
          <p v-if="preview?.unavailable" role="status">已排除 {{ preview.unavailable }} 份不再匹配或已失效的草稿。</p>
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
              :disabled="props.loading || locked || !deleteProductEligibility.canDelete"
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
    </template>
  </WorkspacePage>
</template>
