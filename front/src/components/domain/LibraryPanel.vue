<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, toRefs, useId, watch } from 'vue'
import {
  PhArrowsClockwise,
  PhArrowSquareOut,
  PhBrowsers,
  PhCheck,
  PhCheckCircle,
  PhCopy,
  PhDotsThree,
  PhDownloadSimple,
  PhImage,
  PhInfo,
  PhLightning,
  PhLink,
  PhMagnifyingGlass,
  PhPackage,
  PhPaperPlaneTilt,
  PhPencilSimple,
  PhPlay,
  PhShieldWarning,
  PhSlidersHorizontal,
  PhSpinnerGap,
  PhTrash,
  PhUploadSimple,
  PhWarningCircle,
  PhX,
} from '@phosphor-icons/vue'
import { fetchOneBoundQuota, type OneBoundQuotaView } from '@/api/alibabaAuthorization'
import { manageLinks, type CollectionLink, type LinkMode, type ManageLinksResult } from '@/api/workflow/collectionLinks'
import ListPagination from '@/components/layout/ListPagination.vue'
import PageHeader from '@/components/layout/PageHeader.vue'
import SelectionBar from '@/components/layout/SelectionBar.vue'
import WorkspacePage from '@/components/layout/WorkspacePage.vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import WorkspaceTable from '@/components/shared/WorkspaceTable.vue'
import { useCatalogPage } from '@/composables/useCatalogPage'
import { createDefaultCollectForm } from '@/constants/initialState'
import { useListSessionsStore } from '@/stores/listSessions'
import { useWorkflowCollectionStore } from '@/stores/workflow/collection'
import type {
  CollectBatchStatus,
  CollectForm,
  Marketplace,
  MarketplaceOption,
  MarketplaceTargetSite,
  ProductIndexItem,
  UnknownRecord,
} from '@/types/workflow'
import { businessStorageKey } from '@/utils/accountTransport'
import { collectionLinkKey, normalizeCollectUrl, supportsApiCollectMode } from '@/utils/collectQueue'
import { desktopOperationReason, hasLocalOperations } from '@/utils/desktop'
import { launchDesktop } from '@/utils/desktopHandoff'
import { handleImageFallback } from '@/utils/draftImages'
import { formatDateTime } from '@/utils/format'
import CollectLinkDetailDialog from './CollectLinkDetailDialog.vue'
import LibraryMarketSelector from './LibraryMarketSelector.vue'
import UncollectedLinksTable from './UncollectedLinksTable.vue'

type LibraryTab = 'all' | 'uncollected' | 'unclaimed' | 'claimed' | 'published'
type ProductStageTab = 'all' | 'unclaimed' | 'claimed' | 'published'

const DEFAULT_MODE_STORAGE_KEY = 'champion-erp.collect-default-mode.v1'

const props = defineProps<{
  platformOptions: MarketplaceOption[]
  storeConfig: UnknownRecord
  collectForm?: CollectForm
  initialTab?: 'uncollected'
  hidden?: boolean
  loading: boolean
  error?: string
  notice?: string
}>()

const emit = defineEmits<{
  edit: [item: ProductIndexItem]
  duplicateProducts: [productIds: string[]]
  deleteSelected: [ids: string[], confirmation: import('@/api/workflow/catalogPage').Confirmation]
  exportProducts: [productIds: string[]]
  importProducts: [file: File]
  clearNotice: []
  claim: [productIds: string[], targets: MarketplaceTargetSite[]]
  consumeInitialTab: []
}>()

const collectionStore = useWorkflowCollectionStore()
const listSessions = useListSessionsStore()
const fallbackCollectForm = ref<CollectForm>(createDefaultCollectForm())
const activeCollectForm = computed(() => props.collectForm ?? fallbackCollectForm.value)

const {
  search, events, reset: resetCatalogFilters, refresh, pending, locked, table, session, page, per_page, total,
  notice, error, preview, preflight, previewBusy, confirmation, toggle, platform: platformFilter,
  stage: stageFilter, collect: collectFilter, sort: sortBy, counts: tabCounts, sources: sourcePlatforms,
  rows: filteredItems, ids: selectedIds, selected: selectedProducts,
} = useCatalogPage<ProductIndexItem>('products', item => item.productId, () => !props.hidden && !props.loading)

const { targets: selectedTargets } = toRefs(
  listSessions.get('workflow:products:markets', () => ({ targets: [] as MarketplaceTargetSite[] })),
)
const uncollectedSession = listSessions.get('workflow:library:uncollected', () => ({
  activeTab: '' as '' | 'uncollected',
  search: '',
  status: '' as CollectBatchStatus | '',
  modeFilter: '' as LinkMode | '',
  sort: 'none' as 'none' | 'ascending' | 'descending',
  timeSort: 'newest' as 'newest' | 'oldest',
  checkedIds: new Set<string>(),
  position: { top: 0 },
}))
const {
  search: uncollectedSearch,
  status: uncollectedStatus,
  modeFilter: uncollectedModeFilter,
  sort: uncollectedSort,
  timeSort: uncollectedTimeSort,
  checkedIds: checkedLinkIds,
} = toRefs(uncollectedSession)

const isUncollectedTab = computed(() => uncollectedSession.activeTab === 'uncollected')
const activeTab = computed<LibraryTab>(() => (isUncollectedTab.value ? 'uncollected' : (stageFilter.value as ProductStageTab)))

function selectTab(tab: LibraryTab) {
  if (tab === 'uncollected') {
    uncollectedSession.activeTab = 'uncollected'
    return
  }
  uncollectedSession.activeTab = ''
  stageFilter.value = tab as ProductStageTab
}

watch(() => props.initialTab, value => {
  if (value === 'uncollected') {
    uncollectedSession.activeTab = 'uncollected'
    emit('consumeInitialTab')
  }
}, { immediate: true })

// 商品列表页签状态
const marketOpen = ref(false)
const copiedKey = ref('')
const deleteTarget = ref<ProductIndexItem | 'batch' | null>(null)
const actionMenuOpen = ref(false)
const actionMenuRef = ref<HTMLElement>()
const importFileInput = ref<HTMLInputElement>()
const localError = ref('')
const recentlyCollectedIds = ref<Set<string>>(new Set())
const recollectingSelected = ref(false)

// 采集控件 & 未采集链接状态
const quickUrl = ref('')
const quickAdding = ref(false)
const oneboundQuota = ref<OneBoundQuotaView | null>(null)
const collectNotice = ref('')
const collectActionError = ref('')
const manualLinksRefreshing = ref(false)
const savingLink = ref(false)
const updatingModeIds = ref<Set<string>>(new Set())
const modeUpdating = computed(() => updatingModeIds.value.size > 0)
const detailLinkId = ref('')
const linkDialog = ref<'' | 'batch' | 'edit' | 'remove' | 'removeBatch' | 'modeBatch'>('')
const linkDialogFormId = useId()
const editingLink = ref<CollectionLink | null>(null)
const batchTargets = ref<CollectionLink[]>([])
const linkUrlInput = ref('')
const linkModeInput = ref<LinkMode>('browser')
const linkDialogError = ref('')
const linkBatchProgress = ref<{ done: number; total: number } | null>(null)

const collator = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' })
const platformNames: Record<Marketplace, string> = {
  yandex: 'Yandex',
  ozon: 'Ozon',
  mercadolibre: '美客多',
}

const currentMode = computed<LinkMode>({
  get: () => (activeCollectForm.value.mode === 'api' ? 'api' : 'browser'),
  set: (value) => {
    activeCollectForm.value.mode = value
    try { localStorage.setItem(businessStorageKey(DEFAULT_MODE_STORAGE_KEY), value) } catch { /* 忽略本地存储不可用 */ }
  },
})

const oneboundQuotaWarning = computed(() => {
  const quota = oneboundQuota.value
  if (!quota || quota.active_provider !== 'onebound') return false
  if (quota.key?.disabled || quota.key?.expired) return true
  return Boolean(quota.buyer && quota.buyer.balance <= 0)
})

const oneboundHint = computed(() => {
  const quota = oneboundQuota.value
  if (quota?.active_provider === 'onebound') {
    if (quota.key?.disabled) {
      return {
        tone: 'danger' as const,
        title: '1688 API · 万邦 Key 已暂停',
        detail: quota.key.disabled_message || '万邦企业 Key 已暂停使用，请联系管理员处理。',
      }
    }
    if (quota.key?.expired) {
      return {
        tone: 'danger' as const,
        title: '1688 API · 万邦 Key 已到期',
        detail: `已于 ${quota.key.expires} 到期，请联系管理员续费或更换 Key。`,
      }
    }
    if (quota.buyer && quota.buyer.balance <= 0) {
      return {
        tone: 'danger' as const,
        title: '1688 API · 万邦余额 0 次',
        detail: '当前额度不足，可改用浏览器采集或经万邦下单获取额度。',
      }
    }
    if (quota.buyer) {
      return {
        tone: 'info' as const,
        title: '1688 API 采集',
        detail: `万邦当前余额：${quota.buyer.balance} 次`,
      }
    }
  }
  return {
    tone: 'neutral' as const,
    title: '1688 API 采集',
    detail: '通过已授权的 1688 采购通道直连读取，网页端即可直接执行。',
  }
})

// 未采集列表：仅展示未成功入箱的链接（自动隐藏已成功的影子行）
const uncollectedLinks = computed(() => collectionStore.links.filter(row => row.status !== 'success'))
const waitingVerificationLinks = computed(() => uncollectedLinks.value.filter(row => row.status === 'waiting_verification'))
const runningLinks = computed(() => uncollectedLinks.value.filter(row => row.status === 'running'))
const hasFailedUncollected = computed(() => uncollectedLinks.value.some(row => row.status === 'failed' || row.status === 'unconfirmed'))
const hasRunningUncollected = computed(() => collectionStore.running || runningLinks.value.length > 0)
const hasWaitingVerification = computed(() => Boolean(collectionStore.waitingId) || waitingVerificationLinks.value.length > 0)
const hasActiveCollectWork = computed(() => hasRunningUncollected.value || hasWaitingVerification.value)

const uncollectedBadgeTone = computed<'warning' | 'info' | 'danger' | 'neutral'>(() => {
  if (hasWaitingVerification.value) return 'warning'
  if (hasRunningUncollected.value) return 'info'
  if (hasFailedUncollected.value) return 'danger'
  return 'neutral'
})

function createdTimestamp(row: CollectionLink) {
  if (!row.createdAt) return 0
  const parsed = Date.parse(row.createdAt)
  return Number.isFinite(parsed) ? parsed : 0
}

const uncollectedRows = computed(() => {
  const term = uncollectedSearch.value.trim().toLowerCase()
  const rows = uncollectedLinks.value.filter(row => {
    if (uncollectedStatus.value && row.status !== uncollectedStatus.value) return false
    if (uncollectedModeFilter.value && row.mode !== uncollectedModeFilter.value) return false
    if (!term) return true
    return Boolean(
      row.title?.toLowerCase().includes(term)
      || row.url.toLowerCase().includes(term)
      || row.error?.toLowerCase().includes(term),
    )
  })
  if (uncollectedSort.value !== 'none') {
    const direction = uncollectedSort.value === 'ascending' ? 1 : -1
    return [...rows].sort((a, b) => direction * collator.compare(a.title || a.url, b.title || b.url))
  }
  if (!rows.some(row => Boolean(row.createdAt))) return rows
  const indexed = rows.map((row, index) => ({ row, index, ts: createdTimestamp(row) }))
  const direction = uncollectedTimeSort.value === 'newest' ? -1 : 1
  indexed.sort((a, b) => (a.ts === b.ts ? a.index - b.index : direction * (a.ts - b.ts)))
  return indexed.map(item => item.row)
})

const hasUncollectedFilters = computed(() => Boolean(uncollectedSearch.value.trim() || uncollectedStatus.value || uncollectedModeFilter.value))
const checkedVisibleLinks = computed(() => uncollectedRows.value.filter(row => checkedLinkIds.value.has(row.id)))
const removableCheckedLinks = computed(() => checkedVisibleLinks.value.filter(row => row.status !== 'running'))
const batchCandidateLinks = computed(() => (checkedLinkIds.value.size ? checkedVisibleLinks.value : uncollectedRows.value))
const uncollectedPendingRows = computed(() => batchCandidateLinks.value.filter(row => row.status === 'pending' || row.status === 'waiting_verification'))
const uncollectedFailedRows = computed(() => batchCandidateLinks.value.filter(row => row.status === 'failed' || row.status === 'unconfirmed'))
const detailLink = computed(() => uncollectedLinks.value.find(row => row.id === detailLinkId.value) || null)
const activeRunningRow = computed(() => {
  const progressId = collectionStore.runProgress?.currentId
  if (progressId) {
    const found = collectionStore.links.find(row => row.id === progressId)
    if (found) return found
  }
  return runningLinks.value[0]
})

const collectBusy = computed(() => savingLink.value || quickAdding.value || collectionStore.running || recollectingSelected.value || props.loading)
const inputLineCount = computed(() => linkUrlInput.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean).length)
const editUrlSupportsApi = computed(() => {
  const raw = linkUrlInput.value.trim()
  if (!raw) return true
  try {
    new URL(raw)
  } catch {
    return true
  }
  return supportsApiCollectMode(raw)
})
const modeBatchStats = computed(() => {
  const targets = batchTargets.value
  const eligible = linkModeInput.value === 'api'
    ? targets.filter(row => supportsApiCollectMode(row.url))
    : targets
  const willChange = eligible.filter(row => row.mode !== linkModeInput.value).length
  const already = eligible.length - willChange
  const unsupported = targets.length - eligible.length
  return { total: targets.length, eligible: eligible.length, willChange, already, unsupported }
})

const linkDialogTitles: Record<Exclude<typeof linkDialog.value, ''>, string> = {
  batch: '批量添加采集链接',
  edit: '编辑链接',
  remove: '移除链接',
  removeBatch: '批量移除链接',
  modeBatch: '批量修改采集方式',
}

// 商品列表衍生状态
function itemLibraryStage(item: ProductIndexItem): 'unclaimed' | 'claimed' | 'published' {
  if (item.libraryStage === 'unclaimed' || item.libraryStage === 'claimed' || item.libraryStage === 'published') {
    return item.libraryStage
  }
  if ((item.publishedCount || 0) > 0 || (item.publishedPlatforms?.length || 0) > 0) return 'published'
  if ((item.draftCount || 0) > 0 || (item.platforms?.length || 0) > 0) return 'claimed'
  return 'unclaimed'
}

function isPlatformPublished(item: ProductIndexItem, platform: Marketplace) {
  return (item.publishedPlatforms || []).includes(platform)
}

function itemDisplayPlatforms(item: ProductIndexItem): Marketplace[] {
  return Array.from(new Set([...(item.platforms || []), ...(item.publishedPlatforms || [])]))
}

const hasActiveFilters = computed(() => Boolean(search.value.trim() || stageFilter.value !== 'all' || platformFilter.value))
const selectedVisibleIds = computed(() => filteredItems.value.filter(item => selectedIds.value.includes(item.productId)).map(item => item.productId))
const allChecked = computed(() => filteredItems.value.length > 0 && selectedVisibleIds.value.length === filteredItems.value.length)
const selectedCount = computed(() => selectedIds.value.length)
const recollectableSelectedProducts = computed(() =>
  selectedProducts.value.filter(item => Boolean(String(item.sourceUrl || '').trim())),
)
const recollectDisabledHint = computed(() => {
  if (!recollectableSelectedProducts.value.length) return '所选商品均缺少来源链接，无法重新采集'
  const skipped = selectedCount.value - recollectableSelectedProducts.value.length
  return skipped > 0
    ? `按顶部当前采集方式重新采集已勾选的 ${recollectableSelectedProducts.value.length} 个商品（跳过 ${skipped} 个无来源链接商品）`
    : '按顶部当前采集方式重新采集已勾选商品并更新资料'
})
const claimDisabledHint = computed(() => (!selectedTargets.value.length ? '请先在上方勾选目标市场' : ''))
const displayError = computed(() => {
  if (localError.value) return localError.value
  if (collectActionError.value) return collectActionError.value
  if (collectionStore.runError) return collectionStore.runError
  if (isUncollectedTab.value && collectionStore.syncError) return collectionStore.syncError
  return props.error || ''
})
const displayNotice = computed(() => collectNotice.value || props.notice || '')
const hasFeedback = computed(() => Boolean(
  hasWaitingVerification.value
  || hasRunningUncollected.value
  || (!isUncollectedTab.value && (error.value || notice.value))
  || previewBusy.value
  || displayError.value
  || displayNotice.value,
))

function clearVisibleError() {
  if (localError.value) localError.value = ''
  if (collectActionError.value) collectActionError.value = ''
  if (collectionStore.runError) collectionStore.runError = ''
}

function clearVisibleNotice() {
  if (collectNotice.value) collectNotice.value = ''
  if (props.notice) emit('clearNotice')
}

function resetProductFilters() {
  collectFilter.value = 'all'
  resetCatalogFilters()
}

function clearUncollectedFilters() {
  uncollectedSearch.value = ''
  uncollectedStatus.value = ''
  uncollectedModeFilter.value = ''
  uncollectedSort.value = 'none'
  uncollectedTimeSort.value = 'newest'
}

function reconcileLinkChecks() {
  if (!collectionStore.ready || collectionStore.syncError || !checkedLinkIds.value.size) return
  const visible = new Set(uncollectedRows.value.map(row => row.id))
  for (const id of checkedLinkIds.value) {
    if (!visible.has(id)) checkedLinkIds.value.delete(id)
  }
}

watch([uncollectedRows, () => collectionStore.ready, () => collectionStore.syncError], reconcileLinkChecks)
watch([uncollectedSearch, uncollectedStatus, uncollectedModeFilter, uncollectedSort, uncollectedTimeSort], () => {
  uncollectedSession.position = { top: 0 }
})
watch([linkDialog, editUrlSupportsApi], ([currentDialog, canApi]) => {
  if (currentDialog === 'edit' && !canApi && linkModeInput.value === 'api') {
    linkModeInput.value = 'browser'
  }
})
watch(detailLink, current => {
  if (!current && detailLinkId.value) detailLinkId.value = ''
})

// 监听链接由未完成变为 success：自动高亮新入箱商品并刷新商品列表
let linksBaselineReady = false
const previousLinkStatuses = new Map<string, CollectBatchStatus>()
const linkStatusSnapshot = computed(() => collectionStore.links.map(row => ({
  id: row.id,
  status: row.status,
  productId: row.productId || '',
})))

watch([linkStatusSnapshot, () => collectionStore.ready], ([rows, isReady]) => {
  if (!isReady) return
  if (!linksBaselineReady) {
    linksBaselineReady = true
    previousLinkStatuses.clear()
    for (const row of rows) previousLinkStatuses.set(row.id, row.status)
    return
  }
  const newlySucceeded: Array<{ id: string; productId: string }> = []
  for (const row of rows) {
    const prev = previousLinkStatuses.get(row.id)
    if (row.status === 'success' && prev !== 'success') {
      newlySucceeded.push(row)
    }
  }
  previousLinkStatuses.clear()
  for (const row of rows) previousLinkStatuses.set(row.id, row.status)
  if (newlySucceeded.length) {
    for (const row of newlySucceeded) {
      if (row.productId) recentlyCollectedIds.value.add(row.productId)
    }
    void refresh()
    void loadOneBoundQuota()
  }
}, { immediate: true })

// 后台轮询与额度刷新
let pollTimer: ReturnType<typeof setTimeout> | undefined
let linksRefreshing = false

function scheduleNextPoll() {
  clearTimeout(pollTimer)
  const delayMs = hasActiveCollectWork.value ? 5000 : 30000
  pollTimer = setTimeout(() => {
    if (!document.hidden && !props.hidden) void refreshLinksState()
    else scheduleNextPoll()
  }, delayMs)
}

async function loadOneBoundQuota() {
  try {
    oneboundQuota.value = await fetchOneBoundQuota()
  } catch {
    // 万邦额度提示接口不可用时不阻塞采集箱主流程
  }
}

async function refreshLinksState(manual = false) {
  if (linksRefreshing) return
  linksRefreshing = true
  if (manual) manualLinksRefreshing.value = true
  try {
    await collectionStore.refreshLinks()
    reconcileLinkChecks()
    void loadOneBoundQuota()
  } catch {
    // syncError 仅在未采集页签内呈现，避免干扰商品列表视图
  } finally {
    linksRefreshing = false
    manualLinksRefreshing.value = false
    scheduleNextPoll()
  }
}

function refreshVisibleLinks() {
  if (!document.hidden && !props.hidden) void refreshLinksState()
}

function refreshProductsAndLinks() {
  void refresh()
  void refreshLinksState()
}

watch(hasActiveCollectWork, () => { scheduleNextPoll() })

function safeHost(url: string) {
  try { return new URL(url).hostname } catch { return url }
}

function checkOneBoundQuotaForCount(apiCount: number): string {
  if (apiCount <= 0 || oneboundQuota.value?.active_provider !== 'onebound') return ''
  const keyStatus = oneboundQuota.value.key
  if (keyStatus?.disabled) {
    return keyStatus.disabled_message || '万邦企业 Key 已暂停使用，请联系管理员处理。'
  }
  if (keyStatus?.expired) {
    return `万邦企业 Key 已于 ${keyStatus.expires} 到期，请联系管理员续费或更换 Key。`
  }
  const buyer = oneboundQuota.value.buyer
  if (buyer && buyer.balance < apiCount) {
    return `万邦采集额度不足：当前余额 ${buyer.balance} 次，本次预计需要 ${apiCount} 次。请减少 API 采集条数、改用浏览器采集，或经万邦下单付款后获得额度。`
  }
  return ''
}

function openBatchDialog(prefill = '') {
  editingLink.value = null
  batchTargets.value = []
  linkModeInput.value = currentMode.value
  linkUrlInput.value = prefill
  linkDialogError.value = ''
  linkBatchProgress.value = null
  linkDialog.value = 'batch'
}

function openLinkDialog(kind: 'edit' | 'remove' | 'removeBatch' | 'modeBatch', row?: CollectionLink) {
  editingLink.value = row || null
  batchTargets.value = (kind === 'removeBatch' || kind === 'modeBatch') ? [...removableCheckedLinks.value] : []
  if (kind === 'modeBatch') {
    const switchable = batchTargets.value.filter(item => supportsApiCollectMode(item.url))
    const pool = switchable.length ? switchable : batchTargets.value
    if (pool.length && pool.every(item => item.mode === 'browser')) linkModeInput.value = 'api'
    else if (pool.length && pool.every(item => item.mode === 'api')) linkModeInput.value = 'browser'
    else linkModeInput.value = currentMode.value
  } else {
    linkModeInput.value = kind === 'edit' && row ? row.mode : currentMode.value
  }
  linkUrlInput.value = kind === 'edit' ? (row?.url || '') : ''
  linkDialogError.value = ''
  linkBatchProgress.value = null
  linkDialog.value = kind
}

function handleQuickPaste(event: ClipboardEvent) {
  const text = event.clipboardData?.getData('text')
  if (!text || !/\r?\n/.test(text)) return
  const urlMatches = text.match(/https?:\/\//gi) || []
  event.preventDefault()
  if (urlMatches.length >= 2) {
    openBatchDialog(text.trim())
    return
  }
  quickUrl.value = text.replace(/\r?\n+/g, ' ').replace(/\s{2,}/g, ' ').trim()
}

async function quickAdd() {
  const raw = quickUrl.value.trim()
  if (!raw || collectBusy.value) return
  if (/\r?\n/.test(raw) && (raw.match(/https?:\/\//gi) || []).length >= 2) {
    quickUrl.value = ''
    openBatchDialog(raw)
    return
  }
  quickAdding.value = true
  collectActionError.value = ''
  collectNotice.value = ''
  try {
    const result = await manageLinks({ action: 'add', items: [{ url: raw, mode: currentMode.value }] })
    quickUrl.value = ''
    const added = result.added ?? 0
    const duplicates = result.duplicates ?? 0
    if (added > 0) {
      uncollectedSession.activeTab = 'uncollected'
      collectNotice.value = duplicates > 0
        ? `已加入「未采集」${added} 条，跳过 ${duplicates} 条重复链接。`
        : `已加入「未采集」（${added} 条）。`
    } else if (duplicates > 0) {
      collectNotice.value = `跳过 ${duplicates} 条重复链接（该商品已在采集箱或未采集列表中）。`
    } else {
      collectNotice.value = '未识别到可添加的商品链接。'
    }
    await collectionStore.refreshLinks().catch(() => undefined)
  } catch (e) {
    collectActionError.value = (e as Error).message
  } finally {
    quickAdding.value = false
  }
}

function formatModeBatchNotice(result: ManageLinksResult, targetMode: LinkMode, targets: CollectionLink[]) {
  const modeName = targetMode === 'api' ? '1688 API 采集' : '浏览器采集'
  const updated = result.updated ?? targets.filter(row => row.mode !== targetMode && (targetMode !== 'api' || supportsApiCollectMode(row.url))).length
  const unchanged = result.unchanged ?? targets.filter(row => row.mode === targetMode).length
  const unsupported = result.unsupported ?? (targetMode === 'api' ? targets.filter(row => !supportsApiCollectMode(row.url)).length : 0)
  const conflicts = result.conflicts ?? 0
  if (updated === 0 && unchanged > 0 && !unsupported && !conflicts) {
    return `${unchanged} 条链接原本即为${modeName}。`
  }
  const parts = [updated > 0 ? `已将 ${updated} 条链接切换为${modeName}` : `未切换为${modeName}`]
  if (unchanged) parts.push(`${unchanged} 条原本即为此方式`)
  if (unsupported) parts.push(`跳过 ${unsupported} 条仅支持浏览器的非 1688 链接`)
  if (conflicts) parts.push(`跳过 ${conflicts} 条已变更或采集中的链接`)
  return `${parts.join('，')}。`
}

async function changeRowMode(row: CollectionLink, nextMode: LinkMode) {
  if (collectBusy.value || row.status === 'running' || row.mode === nextMode || updatingModeIds.value.has(row.id)) return
  if (nextMode === 'api' && !supportsApiCollectMode(row.url)) {
    collectActionError.value = 'API 采集仅支持 1688 商品链接。'
    return
  }
  const nextUpdating = new Set(updatingModeIds.value)
  nextUpdating.add(row.id)
  updatingModeIds.value = nextUpdating
  collectActionError.value = ''
  collectNotice.value = ''
  try {
    const result = await manageLinks({
      action: 'set_mode',
      mode: nextMode,
      items: [{ id: row.id, revision: row.revision }],
    })
    if (result.items?.length) collectionStore.applyUpdatedLinks(result.items)
    else await collectionStore.refreshLinks().catch(() => undefined)
    reconcileLinkChecks()
    const modeName = nextMode === 'api' ? '1688 API 采集' : '浏览器采集'
    collectNotice.value = `已将「${row.title || safeHost(row.url)}」切换为${modeName}。`
  } catch (e) {
    collectActionError.value = (e as Error).message
    if ((e as { status?: number }).status === 409) await refreshLinksState()
  } finally {
    const remaining = new Set(updatingModeIds.value)
    remaining.delete(row.id)
    updatingModeIds.value = remaining
  }
}

async function saveLinkDialog() {
  if (savingLink.value) return
  savingLink.value = true
  linkDialogError.value = ''
  try {
    const row = editingLink.value
    if (linkDialog.value === 'batch') {
      const result = await manageLinks({ action: 'add', items: [{ url: linkUrlInput.value.trim(), mode: linkModeInput.value }] })
      const added = result.added ?? 0
      const duplicates = result.duplicates ?? 0
      collectNotice.value = `已添加 ${added} 条，跳过 ${duplicates} 条重复链接。`
      linkDialog.value = ''
      if (added > 0) uncollectedSession.activeTab = 'uncollected'
      await collectionStore.refreshLinks().catch(() => undefined)
      return
    }
    if (row && linkDialog.value === 'edit') {
      const result = await manageLinks({
        action: 'edit',
        id: row.id,
        revision: row.revision,
        url: normalizeCollectUrl(linkUrlInput.value),
        mode: linkModeInput.value,
      })
      if (result.item) collectionStore.applyUpdatedLinks([result.item])
      collectNotice.value = '已保存链接设置。'
    } else if (row && linkDialog.value === 'remove') {
      await manageLinks({ action: 'remove', id: row.id, revision: row.revision })
      checkedLinkIds.value.delete(row.id)
      if (detailLinkId.value === row.id) detailLinkId.value = ''
      collectNotice.value = '已移除未采集链接。'
    } else if (linkDialog.value === 'removeBatch') {
      let removed = 0
      let skipped = 0
      const totalCount = batchTargets.value.length
      linkBatchProgress.value = { done: 0, total: totalCount }
      for (const target of batchTargets.value) {
        try {
          await manageLinks({ action: 'remove', id: target.id, revision: target.revision })
          checkedLinkIds.value.delete(target.id)
          if (detailLinkId.value === target.id) detailLinkId.value = ''
          removed++
        } catch {
          skipped++
        }
        linkBatchProgress.value = { done: removed + skipped, total: totalCount }
      }
      collectNotice.value = skipped
        ? `已移除 ${removed} 条链接，跳过 ${skipped} 条已变更的链接。`
        : `已批量移除 ${removed} 条链接。`
    } else if (linkDialog.value === 'modeBatch') {
      const result = await manageLinks({
        action: 'set_mode',
        mode: linkModeInput.value,
        items: batchTargets.value.map(({ id, revision }) => ({ id, revision })),
      })
      if (result.items?.length) collectionStore.applyUpdatedLinks(result.items)
      collectNotice.value = formatModeBatchNotice(result, linkModeInput.value, batchTargets.value)
    }
    linkDialog.value = ''
    await collectionStore.refreshLinks().catch(() => undefined)
  } catch (e) {
    linkDialogError.value = (e as Error).message
    if ((e as { status?: number }).status === 409) await refreshLinksState()
  } finally {
    linkBatchProgress.value = null
    savingLink.value = false
  }
}

function runUncollectedLinks(rows: CollectionLink[]) {
  if (collectBusy.value || modeUpdating.value || !rows.length) return
  collectActionError.value = ''
  collectNotice.value = ''
  const apiCount = rows.filter(row => row.mode === 'api').length
  const quotaError = checkOneBoundQuotaForCount(apiCount)
  if (quotaError) {
    collectActionError.value = quotaError
    return
  }
  const targets = rows.map(({ id, revision, status }) =>
    status === 'success' ? { id, revision, recollect: true } : { id, revision })
  if (rows.some(row => row.mode === 'browser')) {
    if (!hasLocalOperations()) {
      void launchDesktop({
        target: '/?tab=library&library_tab=uncollected',
        state: { workflow: { collectAction: { type: 'batch', targets } } },
      })
      return
    }
    const reason = desktopOperationReason()
    if (reason) {
      collectActionError.value = reason
      return
    }
  }
  const pendingRun = collectionStore.runLinks(targets)
  void Promise.resolve(pendingRun).finally(() => void loadOneBoundQuota())
}

function runSingleLinkFromDialog(row: CollectionLink) {
  detailLinkId.value = ''
  runUncollectedLinks([row])
}

async function recollectSelectedProducts() {
  const candidates = recollectableSelectedProducts.value
  if (!candidates.length || collectBusy.value || modeUpdating.value || locked.value) return
  collectActionError.value = ''
  collectNotice.value = ''

  const plannedByKey = new Map<string, {
    key: string
    sourceUrl: string
    targetMode: LinkMode
    productIds: string[]
  }>()
  for (const item of candidates) {
    const sourceUrl = String(item.sourceUrl || '').trim()
    if (!sourceUrl) continue
    const key = collectionLinkKey(sourceUrl)
    const targetMode: LinkMode = currentMode.value === 'api' && supportsApiCollectMode(sourceUrl) ? 'api' : 'browser'
    const existingEntry = plannedByKey.get(key)
    if (existingEntry) {
      existingEntry.productIds.push(item.productId)
    } else {
      plannedByKey.set(key, { key, sourceUrl, targetMode, productIds: [item.productId] })
    }
  }
  const planned = Array.from(plannedByKey.values())
  if (!planned.length) return

  const apiCount = planned.filter(entry => entry.targetMode === 'api').length
  const quotaError = checkOneBoundQuotaForCount(apiCount)
  if (quotaError) {
    collectActionError.value = quotaError
    return
  }
  const hasBrowser = planned.some(entry => entry.targetMode === 'browser')
  if (hasBrowser && hasLocalOperations()) {
    const reason = desktopOperationReason()
    if (reason) {
      collectActionError.value = reason
      return
    }
  }

  recollectingSelected.value = true
  try {
    if (!collectionStore.ready) {
      await collectionStore.refreshLinks()
    }
    const locateLink = (links: CollectionLink[], entry: { key: string; productIds: string[] }) =>
      links.find(row => row.productId && entry.productIds.includes(row.productId))
      || links.find(row => collectionLinkKey(row.url) === entry.key)

    const missingToAdd = planned
      .filter(entry => !locateLink(collectionStore.links, entry))
      .map(entry => ({ url: entry.sourceUrl, mode: entry.targetMode }))
    if (missingToAdd.length) {
      await manageLinks({ action: 'add', items: missingToAdd })
      await collectionStore.refreshLinks()
    }

    const modeUpdates: Record<LinkMode, Array<{ id: string; revision: number }>> = { browser: [], api: [] }
    const resolvedEntries: Array<{ link: CollectionLink; targetMode: LinkMode; productIds: string[] }> = []
    let skippedRunning = 0
    for (const entry of planned) {
      const link = locateLink(collectionStore.links, entry)
      if (!link) continue
      if (link.status === 'running') {
        skippedRunning++
        continue
      }
      if (link.mode !== entry.targetMode) {
        modeUpdates[entry.targetMode].push({ id: link.id, revision: link.revision })
      }
      resolvedEntries.push({ link, targetMode: entry.targetMode, productIds: entry.productIds })
    }

    if (!resolvedEntries.length) {
      if (skippedRunning) {
        collectNotice.value = '所选商品正在采集中，请稍候。'
      } else {
        collectActionError.value = '未能定位所选商品的采集链接，请稍后重试。'
      }
      return
    }

    for (const nextMode of ['browser', 'api'] as const) {
      const itemsToUpdate = modeUpdates[nextMode]
      if (!itemsToUpdate.length) continue
      const updated = await manageLinks({ action: 'set_mode', mode: nextMode, items: itemsToUpdate })
      if (updated.items?.length) {
        collectionStore.applyUpdatedLinks(updated.items)
        const byId = new Map(updated.items.map(row => [row.id, row]))
        for (const resolved of resolvedEntries) {
          const next = byId.get(resolved.link.id)
          if (next) resolved.link = next
        }
      } else {
        const latest = await collectionStore.refreshLinks()
        const byId = new Map(latest.map(row => [row.id, row]))
        for (const resolved of resolvedEntries) {
          const next = byId.get(resolved.link.id)
          if (next) resolved.link = next
        }
      }
    }

    const targets = resolvedEntries.map(({ link }) => ({ id: link.id, revision: link.revision, recollect: true }))
    if (resolvedEntries.some(entry => entry.targetMode === 'browser') && !hasLocalOperations()) {
      void launchDesktop({
        target: '/?tab=library&library_tab=uncollected',
        state: { workflow: { collectAction: { type: 'batch', targets } } },
      })
      return
    }
    await collectionStore.runLinks(targets)
    void loadOneBoundQuota()
    if (!collectionStore.runError) {
      for (const entry of resolvedEntries) {
        for (const productId of entry.productIds) recentlyCollectedIds.value.add(productId)
      }
      void refresh()
      const skippedNoUrl = selectedCount.value - candidates.length
      const suffix = skippedNoUrl > 0 ? `（跳过 ${skippedNoUrl} 个无来源链接商品）` : ''
      collectNotice.value = resolvedEntries.length === 1
        ? `已完成重采「${candidates[0]?.title || candidates[0]?.productId}」，商品资料已更新${suffix}。`
        : `已完成重采 ${resolvedEntries.length} 个商品，商品资料已更新${suffix}。`
    }
  } catch (e) {
    collectActionError.value = (e as Error).message || '重新采集失败，请稍后重试。'
  } finally {
    recollectingSelected.value = false
  }
}

function checkLinkRow(id: string, checked: boolean) {
  if (checked) checkedLinkIds.value.add(id)
  else checkedLinkIds.value.delete(id)
}

function checkVisibleLinks(checked: boolean) {
  for (const row of uncollectedRows.value) checkLinkRow(row.id, checked)
}

function requestDuplicateSelected() {
  if (props.loading || locked.value || !selectedCount.value) return
  emit('duplicateProducts', [...selectedIds.value])
}

// 商品推送草稿 / 导入导出 / 删除
function requestClaim(productIds: string[]) {
  if (props.loading || locked.value || marketOpen.value || !productIds.length || !selectedTargets.value.length) return
  emit('claim', [...productIds], selectedTargets.value.map((target) => ({ ...target })))
}

function triggerImportPicker() {
  actionMenuOpen.value = false
  localError.value = ''
  emit('clearNotice')
  if (importFileInput.value) {
    importFileInput.value.value = ''
    importFileInput.value.click()
  }
}

function triggerExportSelected() {
  actionMenuOpen.value = false
  localError.value = ''
  if (props.loading || locked.value || !selectedCount.value) return
  emit('exportProducts', [...selectedIds.value])
}

function handleImportFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  localError.value = ''
  const name = String(file.name || '').toLowerCase()
  const type = String(file.type || '').toLowerCase()
  const isZip = name.endsWith('.zip')
    || type === 'application/zip'
    || type === 'application/x-zip-compressed'
    || type === 'application/octet-stream'
  if (!isZip) {
    localError.value = '不支持的导入文件格式，请选择从采集箱导出的商品 ZIP 压缩包。'
    return
  }
  emit('importProducts', file)
}

function handleDocumentPointerDown(event: PointerEvent) {
  if (!actionMenuOpen.value) return
  const target = event.target as Node | null
  if (target && actionMenuRef.value?.contains(target)) return
  actionMenuOpen.value = false
}

function handleDocumentKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && actionMenuOpen.value) {
    actionMenuOpen.value = false
  }
}

async function copyText(key: string, value: string) {
  if (!value) return
  try {
    await navigator.clipboard?.writeText(value)
    copiedKey.value = key
    window.setTimeout(() => {
      if (copiedKey.value === key) copiedKey.value = ''
    }, 1500)
  } catch {
    // 忽略剪贴板权限拒绝
  }
}

async function requestDelete(target: ProductIndexItem | 'batch') {
  if (await preflight(target === 'batch' ? selectedIds.value : [target.productId])) deleteTarget.value = target
}

function confirmDeleteAction() {
  if (!deleteTarget.value || !confirmation.value || !preview.value || locked.value || props.loading) return
  emit('deleteSelected', [...preview.value.ids], confirmation.value)
  deleteTarget.value = null
}

onMounted(() => {
  try {
    const savedMode = localStorage.getItem(businessStorageKey(DEFAULT_MODE_STORAGE_KEY))
    if (savedMode === 'api' || savedMode === 'browser') activeCollectForm.value.mode = savedMode
  } catch { /* 忽略本地存储不可用 */ }
  document.addEventListener('pointerdown', handleDocumentPointerDown)
  document.addEventListener('keydown', handleDocumentKeydown)
  window.addEventListener('focus', refreshVisibleLinks)
  document.addEventListener('visibilitychange', refreshVisibleLinks)
  void refreshLinksState()
})

onBeforeUnmount(() => {
  clearTimeout(pollTimer)
  document.removeEventListener('pointerdown', handleDocumentPointerDown)
  document.removeEventListener('keydown', handleDocumentKeydown)
  window.removeEventListener('focus', refreshVisibleLinks)
  document.removeEventListener('visibilitychange', refreshVisibleLinks)
})
</script>

<template>
  <WorkspacePage>
    <template #header>
      <PageHeader title="采集箱">
        <template #context>
          <!-- 单行 3 件采集控件：1. 输入框  2. 方式切换（含万邦余额 hover hint） 3. 批量 -->
          <div class="control-row flex flex-wrap items-center gap-2">
            <div class="relative w-56 sm:w-64 xl:w-72">
              <PhSpinnerGap
                v-if="quickAdding"
                :size="15"
                aria-hidden="true"
                class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 animate-spin text-primary-500"
              />
              <PhLink
                v-else
                :size="15"
                aria-hidden="true"
                class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-accent-400"
              />
              <input
                v-model="quickUrl"
                type="text"
                data-testid="library-quick-url-input"
                :disabled="collectBusy"
                aria-label="快速粘贴商品链接或 1688 分享文案"
                placeholder="粘贴链接或 1688 分享文案，回车加入"
                class="input !pl-8 !pr-7 text-xs"
                @paste="handleQuickPaste"
                @keydown.enter.prevent="quickAdd"
              />
              <button
                v-if="quickUrl"
                type="button"
                aria-label="清空快速输入"
                class="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-md p-0.5 text-accent-400 hover:bg-accent-100 hover:text-accent-700 dark:hover:bg-dark-800 dark:hover:text-accent-200"
                @click="quickUrl = ''"
              >
                <PhX :size="12" aria-hidden="true" />
              </button>
            </div>

            <div
              class="inline-flex h-10 shrink-0 items-center rounded-lg border border-accent-200/90 bg-accent-100/90 p-0.5 dark:border-dark-700 dark:bg-dark-900"
              role="group"
              aria-label="新链接默认采集方式"
            >
              <button
                type="button"
                data-testid="library-mode-browser"
                class="mode-segment"
                :aria-pressed="currentMode === 'browser'"
                title="浏览器采集：通过桌面端打开商品页抓取（不消耗万邦额度）"
                @click="currentMode = 'browser'"
              >
                <PhBrowsers :size="13" aria-hidden="true" />浏览器
              </button>
              <div class="hint-wrap relative">
                <button
                  type="button"
                  data-testid="library-mode-api"
                  class="mode-segment mode-segment--api"
                  :aria-pressed="currentMode === 'api'"
                  aria-describedby="library-api-quota-hint"
                  @click="currentMode = 'api'"
                >
                  <PhLightning :size="13" aria-hidden="true" />
                  <span>1688 API</span>
                  <span
                    v-if="oneboundQuotaWarning"
                    data-testid="api-quota-warning-dot"
                    class="size-1.5 rounded-full bg-rose-500"
                    aria-label="万邦余额不足或 Key 异常"
                  />
                </button>
                <div
                  id="library-api-quota-hint"
                  role="tooltip"
                  data-testid="api-quota-hint"
                  class="hint-pop absolute left-1/2 top-full z-40 mt-1.5 w-max max-w-[240px] -translate-x-1/2 rounded-lg border border-accent-200 bg-white px-2.5 py-2 text-xs shadow-lg dark:border-dark-600 dark:bg-dark-900"
                >
                  <div
                    class="font-semibold"
                    :class="oneboundHint.tone === 'danger' ? 'text-rose-600 dark:text-rose-400' : 'text-accent-950 dark:text-white'"
                  >
                    {{ oneboundHint.title }}
                  </div>
                  <div
                    class="mt-0.5 leading-relaxed tabular-nums"
                    :class="oneboundHint.tone === 'info' ? 'text-sky-600 dark:text-sky-400' : 'text-accent-500 dark:text-accent-400'"
                  >
                    {{ oneboundHint.detail }}
                  </div>
                </div>
              </div>
            </div>

            <button
              type="button"
              data-testid="library-batch-add-btn"
              class="btn btn-outline !px-3 !py-1.5 text-xs"
              :disabled="collectBusy"
              @click="openBatchDialog()"
            >
              批量
            </button>
          </div>
        </template>

        <template #actions>
          <!-- 右侧操作按当前 Tab 自适应 -->
          <div v-if="isUncollectedTab" class="flex flex-wrap items-center justify-end gap-2">
            <button
              type="button"
              class="btn btn-outline toolbar-icon"
              title="刷新未采集列表"
              aria-label="刷新未采集列表"
              :disabled="props.loading || manualLinksRefreshing"
              @click="refreshLinksState(true)"
            >
              <PhArrowsClockwise :size="15" :class="{ 'animate-spin': manualLinksRefreshing }" aria-hidden="true" />
              <span class="sr-only">{{ manualLinksRefreshing ? '刷新中…' : '刷新未采集列表' }}</span>
            </button>
            <button
              v-if="uncollectedFailedRows.length"
              type="button"
              data-testid="library-retry-failed"
              class="btn btn-outline !px-3 !py-1.5 text-xs tabular-nums border-rose-200 text-rose-700 hover:bg-rose-50 dark:border-rose-500/30 dark:text-rose-300 dark:hover:bg-rose-500/10"
              :disabled="collectBusy || modeUpdating || !collectionStore.ready || !!collectionStore.syncError"
              @click="runUncollectedLinks(uncollectedFailedRows)"
            >
              <PhArrowsClockwise :size="14" aria-hidden="true" />重试失败（{{ uncollectedFailedRows.length }}）
            </button>
            <button
              type="button"
              data-testid="library-start-collect"
              class="btn btn-primary min-h-10 !px-3.5 !py-1.5 text-sm tabular-nums"
              :disabled="collectBusy || modeUpdating || !collectionStore.ready || !!collectionStore.syncError || !uncollectedPendingRows.length"
              @click="runUncollectedLinks(uncollectedPendingRows)"
            >
              <PhSpinnerGap v-if="collectionStore.running" :size="15" class="animate-spin" aria-hidden="true" />
              <PhPlay v-else :size="14" weight="fill" aria-hidden="true" />
              开始采集<template v-if="uncollectedPendingRows.length">（{{ uncollectedPendingRows.length }}）</template>
            </button>
          </div>

          <div v-else class="flex flex-wrap items-center justify-end gap-2">
            <button
              type="button"
              class="btn btn-outline toolbar-icon"
              title="刷新采集箱"
              aria-label="刷新采集箱"
              :disabled="props.loading || pending"
              @click="refreshProductsAndLinks()"
            >
              <PhArrowsClockwise :size="15" :class="{ 'animate-spin': pending }" aria-hidden="true" />
              <span class="sr-only">{{ pending ? '刷新中…' : '刷新采集箱' }}</span>
            </button>
            <div ref="actionMenuRef" class="relative">
              <input
                ref="importFileInput"
                type="file"
                accept=".zip,application/zip,application/x-zip-compressed"
                class="sr-only"
                aria-label="选择导入的商品 ZIP 文件"
                @change="handleImportFile"
              />
              <button
                type="button"
                data-testid="library-actions-trigger"
                aria-haspopup="menu"
                :aria-expanded="actionMenuOpen"
                :disabled="props.loading || locked"
                class="btn btn-outline toolbar-icon"
                title="导入与导出"
                aria-label="导入与导出"
                @click="actionMenuOpen = !actionMenuOpen"
              >
                <PhDotsThree :size="22" aria-hidden="true" />
              </button>
              <div
                v-if="actionMenuOpen"
                role="menu"
                aria-label="采集箱商品导入导出操作"
                class="absolute right-0 z-20 mt-1.5 w-52 overflow-hidden rounded-xl border border-accent-200 bg-white p-1 shadow-lg dark:border-dark-600 dark:bg-dark-900"
              >
                <button
                  type="button"
                  role="menuitem"
                  data-testid="library-action-import"
                  :disabled="props.loading || locked"
                  class="flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left transition hover:bg-accent-100/80 disabled:cursor-not-allowed disabled:opacity-45 dark:hover:bg-white/5"
                  @click="triggerImportPicker"
                >
                  <PhUploadSimple :size="15" class="mt-0.5 shrink-0 text-primary-600 dark:text-primary-400" aria-hidden="true" />
                  <span class="min-w-0">
                    <span class="block text-xs font-semibold text-accent-900 dark:text-white">导入</span>
                    <span class="block text-caption text-accent-500 dark:text-accent-400">从 ZIP 压缩包导入商品数据</span>
                  </span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  data-testid="library-action-export"
                  :disabled="props.loading || locked || !selectedCount"
                  class="flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left transition hover:bg-accent-100/80 disabled:cursor-not-allowed disabled:opacity-45 dark:hover:bg-white/5"
                  @click="triggerExportSelected"
                >
                  <PhDownloadSimple :size="15" class="mt-0.5 shrink-0 text-primary-600 dark:text-primary-400" aria-hidden="true" />
                  <span class="min-w-0">
                    <span class="block text-xs font-semibold text-accent-900 dark:text-white">导出<span v-if="selectedCount" class="ml-1 tabular-nums text-primary-700 dark:text-primary-300">（{{ selectedCount }}）</span></span>
                    <span class="block text-caption text-accent-500 dark:text-accent-400">
                      {{ selectedCount ? `导出已勾选的 ${selectedCount} 个商品为 ZIP` : '请先勾选要导出的商品' }}
                    </span>
                  </span>
                </button>
              </div>
            </div>
            <LibraryMarketSelector
              v-model="selectedTargets"
              v-model:open="marketOpen"
              :platform-options="props.platformOptions"
              :store-config="props.storeConfig"
              :loading="props.loading"
            />
            <button
              type="button"
              data-testid="library-claim-selected"
              class="btn btn-primary min-h-10 !px-3.5 !py-1.5 text-sm tabular-nums"
              :disabled="props.loading || locked || marketOpen || !selectedCount || !selectedTargets.length"
              :title="claimDisabledHint || (!selectedCount ? '请先勾选要推送的商品' : '将已勾选商品推送到所选目标市场草稿')"
              @click="requestClaim(selectedIds)"
            >
              <PhPaperPlaneTilt :size="15" weight="fill" aria-hidden="true" />推到草稿<template v-if="selectedCount">（{{ selectedCount }}）</template>
            </button>
          </div>
        </template>
      </PageHeader>
    </template>

    <template #toolbar>
      <div class="list-tools">
        <nav class="list-tabs" aria-label="采集箱状态页签">
          <button
            type="button"
            data-testid="library-tab-all"
            :aria-pressed="activeTab === 'all'"
            @click="selectTab('all')"
          >
            全部商品 <span class="tab-badge tabular-nums">{{ tabCounts.all }}</span>
          </button>
          <button
            type="button"
            data-testid="library-tab-uncollected"
            :aria-pressed="activeTab === 'uncollected'"
            @click="selectTab('uncollected')"
          >
            <span
              v-if="uncollectedBadgeTone !== 'neutral'"
              data-testid="uncollected-tab-dot"
              class="size-1.5 shrink-0 rounded-full"
              :class="{
                'animate-pulse bg-amber-500 dark:bg-amber-400': uncollectedBadgeTone === 'warning',
                'animate-pulse bg-blue-500 dark:bg-blue-400': uncollectedBadgeTone === 'info',
                'bg-rose-500 dark:bg-rose-400': uncollectedBadgeTone === 'danger',
              }"
              aria-hidden="true"
            />
            未采集
            <span
              data-testid="uncollected-tab-badge"
              class="tab-badge tabular-nums"
              :class="{
                '!bg-amber-100 !text-amber-800 dark:!bg-amber-500/20 dark:!text-amber-300': uncollectedBadgeTone === 'warning',
                '!bg-blue-100 !text-blue-700 dark:!bg-blue-500/20 dark:!text-blue-300': uncollectedBadgeTone === 'info',
                '!bg-rose-100 !text-rose-700 dark:!bg-rose-500/20 dark:!text-rose-300': uncollectedBadgeTone === 'danger',
              }"
            >
              {{ uncollectedLinks.length }}
            </span>
          </button>
          <button
            type="button"
            data-testid="library-tab-unclaimed"
            :aria-pressed="activeTab === 'unclaimed'"
            @click="selectTab('unclaimed')"
          >
            未推草稿 <span class="tab-badge tabular-nums">{{ tabCounts.unclaimed }}</span>
          </button>
          <button
            type="button"
            data-testid="library-tab-claimed"
            :aria-pressed="activeTab === 'claimed'"
            @click="selectTab('claimed')"
          >
            已推草稿 <span class="tab-badge tabular-nums">{{ tabCounts.claimed }}</span>
          </button>
          <button
            type="button"
            data-testid="library-tab-published"
            :aria-pressed="activeTab === 'published'"
            @click="selectTab('published')"
          >
            已发布 <span class="tab-badge tabular-nums">{{ tabCounts.published }}</span>
          </button>
        </nav>

        <!-- 未采集页签筛选器 -->
        <div v-if="isUncollectedTab" class="control-row flex flex-wrap items-end gap-2">
          <div class="relative w-52 sm:w-60">
            <PhMagnifyingGlass :size="15" aria-hidden="true" class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-accent-400" />
            <input
              v-model="uncollectedSearch"
              type="search"
              aria-label="搜索待采集链接或标题"
              placeholder="搜索待采集链接或标题…"
              class="input !py-0 !pl-8 !pr-7 text-xs"
            />
            <button
              v-if="uncollectedSearch"
              type="button"
              aria-label="清空未采集搜索"
              class="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-md p-0.5 text-accent-400 hover:bg-accent-100 hover:text-accent-700 dark:hover:bg-dark-800 dark:hover:text-accent-200"
              @click="uncollectedSearch = ''"
            >
              <PhX :size="12" aria-hidden="true" />
            </button>
          </div>

          <select
            v-model="uncollectedStatus"
            aria-label="按未采集状态筛选"
            class="input !w-auto !py-0 !pl-2.5 !pr-7 text-xs"
          >
            <option value="">全部状态</option>
            <option value="pending">待采集</option>
            <option value="running">采集中</option>
            <option value="waiting_verification">待验证</option>
            <option value="failed">失败</option>
            <option value="unconfirmed">结果待确认</option>
          </select>

          <select
            v-model="uncollectedModeFilter"
            aria-label="按采集方式筛选"
            class="input !w-auto !py-0 !pl-2.5 !pr-7 text-xs"
          >
            <option value="">全部方式</option>
            <option value="browser">浏览器</option>
            <option value="api">1688 API</option>
          </select>

          <button type="button" class="btn btn-ghost" @click="clearUncollectedFilters">重置</button>
        </div>

        <!-- 已入箱商品页签筛选器（已移除冗余的「全部采集态」下拉） -->
        <div v-else class="control-row flex flex-wrap items-end gap-2">
          <div class="relative w-56 sm:w-64">
            <PhMagnifyingGlass :size="15" aria-hidden="true" class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-accent-400" />
            <input
              v-model="search"
              type="search"
              aria-label="搜索商品标题、ID 或来源链接"
              placeholder="搜索标题、商品 ID 或链接…"
              class="input !py-0 !pl-8 !pr-7 text-xs"
              v-on="events"
            />
            <button
              v-if="search"
              type="button"
              aria-label="清空搜索"
              class="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-md p-0.5 text-accent-400 hover:bg-accent-100 hover:text-accent-700 dark:hover:bg-dark-800 dark:hover:text-accent-200"
              @click="search = ''"
            >
              <PhX :size="12" aria-hidden="true" />
            </button>
          </div>

          <select
            v-if="sourcePlatforms.length > 1"
            v-model="platformFilter"
            aria-label="按来源平台筛选"
            class="input !w-auto !py-0 !pl-2.5 !pr-7 text-xs"
          >
            <option value="">全部来源</option>
            <option v-for="platform in sourcePlatforms" :key="platform" :value="platform">{{ platform }}</option>
          </select>

          <select
            v-model="sortBy"
            aria-label="商品排序方式"
            class="input !w-auto !py-0 !pl-2.5 !pr-7 text-xs"
          >
            <option value="updated">默认排序</option>
            <option value="title">按标题排序</option>
          </select>
          <button type="button" class="btn btn-ghost" @click="resetProductFilters">重置</button>
        </div>
      </div>
    </template>

    <template #selection>
      <!-- 勾选上下文条（按当前 Tab 展示，不占用页头空间） -->
      <div
        v-if="!isUncollectedTab && selectedCount"
        class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-primary-200/80 bg-primary-50/70 px-3 py-1.5 text-xs dark:border-primary-500/25 dark:bg-primary-500/10"
      >
        <SelectionBar
          unit="件"
          :items="selectedProducts.map(row => ({ id: row.productId, label: row.title }))"
          :disabled="locked"
          @remove="toggle($event, false)"
        />
        <div class="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            data-testid="library-batch-recollect"
            class="btn btn-outline btn-sm"
            :disabled="props.loading || locked || collectBusy || modeUpdating || !recollectableSelectedProducts.length"
            :title="recollectDisabledHint"
            @click="recollectSelectedProducts"
          >
            <PhSpinnerGap v-if="recollectingSelected" :size="13" class="animate-spin" aria-hidden="true" />
            <PhArrowsClockwise v-else :size="13" aria-hidden="true" />
            重采
          </button>
          <button
            type="button"
            data-testid="library-batch-duplicate"
            class="btn btn-outline btn-sm"
            :disabled="props.loading || locked"
            title="为已勾选商品分别创建独立副本"
            @click="requestDuplicateSelected"
          >
            <PhCopy :size="13" aria-hidden="true" />复制
          </button>
          <button
            type="button"
            class="btn btn-danger btn-sm"
            :disabled="props.loading || locked"
            @click="requestDelete('batch')"
          >
            <PhTrash :size="13" aria-hidden="true" />批量删除
          </button>
        </div>
      </div>

      <div
        v-else-if="isUncollectedTab && checkedLinkIds.size"
        class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-primary-200/80 bg-primary-50/70 px-3 py-1.5 text-xs dark:border-primary-500/25 dark:bg-primary-500/10"
      >
        <span class="font-semibold tabular-nums text-primary-800 dark:text-primary-200">
          已选 {{ checkedVisibleLinks.length }} 条未采集链接
          <span v-if="checkedLinkIds.size > checkedVisibleLinks.length" class="font-normal text-accent-500 dark:text-accent-400">
            （另 {{ checkedLinkIds.size - checkedVisibleLinks.length }} 条不在当前筛选中）
          </span>
        </span>
        <div class="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            class="btn btn-outline btn-xs"
            :disabled="collectBusy || modeUpdating || !collectionStore.ready || !!collectionStore.syncError || !removableCheckedLinks.length"
            @click="openLinkDialog('modeBatch')"
          >
            <PhSlidersHorizontal :size="13" aria-hidden="true" />批量改方式
          </button>
          <button
            type="button"
            class="btn btn-danger btn-xs"
            :disabled="collectBusy || modeUpdating || !collectionStore.ready || !!collectionStore.syncError || !removableCheckedLinks.length"
            @click="openLinkDialog('removeBatch')"
          >
            <PhTrash :size="13" aria-hidden="true" />批量移除
          </button>
          <button
            type="button"
            class="btn btn-ghost btn-xs"
            @click="checkedLinkIds.clear()"
          >
            清空勾选
          </button>
        </div>
      </div>
    </template>

    <template #feedback>
      <div v-if="hasFeedback" class="space-y-2">
        <!-- 单行实时状态条：仅在滑块待验证 或 采集中 时出现 -->
        <div
          v-if="hasWaitingVerification"
          role="status"
          data-testid="live-verification-banner"
          class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-300/80 bg-amber-50/90 px-3.5 py-2 text-xs text-amber-900 dark:border-amber-500/35 dark:bg-amber-500/10 dark:text-amber-200"
        >
          <div class="flex min-w-0 items-center gap-2">
            <PhShieldWarning :size="16" weight="fill" class="shrink-0 animate-pulse text-amber-600 dark:text-amber-400" aria-hidden="true" />
            <span>有 {{ waitingVerificationLinks.length || 1 }} 条链接触发了登录或滑块验证，请在原商品页完成验证，完成后会自动继续并入箱。</span>
          </div>
          <div class="flex shrink-0 items-center gap-2">
            <button
              v-if="!isUncollectedTab"
              type="button"
              class="font-semibold underline hover:opacity-80"
              @click="selectTab('uncollected')"
            >
              查看未采集
            </button>
            <button
              v-if="collectionStore.waitingId"
              type="button"
              class="ws-row-btn"
              @click="collectionStore.cancelWait()"
            >
              取消等待
            </button>
          </div>
        </div>

        <div
          v-else-if="hasRunningUncollected && !isUncollectedTab"
          role="status"
          data-testid="live-running-banner"
          class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-blue-200 bg-blue-50/90 px-3.5 py-1.5 text-xs text-blue-900 dark:border-blue-500/35 dark:bg-blue-500/10 dark:text-blue-200"
        >
          <div class="flex min-w-0 items-center gap-2">
            <PhSpinnerGap :size="15" class="shrink-0 animate-spin text-blue-600 dark:text-blue-400" aria-hidden="true" />
            <span class="truncate">
              <template v-if="collectionStore.runProgress">
                正在后台采集（第 {{ collectionStore.runProgress.current }} / {{ collectionStore.runProgress.total }} 条）
              </template>
              <template v-else>
                正在后台采集 {{ runningLinks.length || 1 }} 条商品
              </template>
              ，采集成功后会自动出现在「未推草稿」中。
            </span>
          </div>
          <div class="flex shrink-0 items-center gap-2">
            <button
              type="button"
              class="font-semibold underline hover:opacity-80"
              @click="selectTab('uncollected')"
            >
              查看进度
            </button>
            <button
              v-if="collectionStore.running"
              type="button"
              class="ws-row-btn"
              :disabled="collectionStore.stopRequested"
              @click="collectionStore.stopRun()"
            >
              {{ collectionStore.stopRequested ? '将在本条完成后停止…' : '停止后续采集' }}
            </button>
          </div>
        </div>

        <div
          v-else-if="collectionStore.running && isUncollectedTab"
          role="status"
          data-testid="uncollected-running-banner"
          class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-blue-200 bg-blue-50/90 px-3.5 py-1.5 text-xs text-blue-900 dark:border-blue-500/35 dark:bg-blue-500/10 dark:text-blue-200"
        >
          <div class="flex min-w-0 items-center gap-2">
            <PhSpinnerGap :size="15" class="shrink-0 animate-spin text-blue-600 dark:text-blue-400" aria-hidden="true" />
            <span class="truncate font-medium">
              <template v-if="collectionStore.runProgress">正在采集（第 {{ collectionStore.runProgress.current }} / {{ collectionStore.runProgress.total }} 条）</template>
              <template v-else>正在采集</template>
              {{ activeRunningRow ? `：${activeRunningRow.title || safeHost(activeRunningRow.url)}` : '…' }}
            </span>
          </div>
          <button
            type="button"
            class="ws-row-btn"
            :disabled="collectionStore.stopRequested"
            @click="collectionStore.stopRun()"
          >
            {{ collectionStore.stopRequested ? '将在本条完成后停止…' : '停止后续采集' }}
          </button>
        </div>

        <!-- 列表与操作错误/状态提示 -->
        <p v-if="!isUncollectedTab && error" role="alert" class="text-xs text-rose-700 dark:text-rose-300">
          {{ error }} <button type="button" class="underline" @click="refresh()">重试</button>
        </p>
        <p v-if="!isUncollectedTab && notice" role="status" class="muted">{{ notice }}</p>
        <p v-if="previewBusy" role="status" class="muted">正在核对删除范围…</p>

        <div
          v-if="displayError"
          role="alert"
          class="flex items-start justify-between gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs font-medium text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200"
        >
          <div class="flex min-w-0 items-start gap-2">
            <PhWarningCircle :size="16" weight="fill" class="mt-0.5 shrink-0 text-rose-500 dark:text-rose-400" aria-hidden="true" />
            <span class="min-w-0 break-words">{{ displayError }}</span>
          </div>
          <button
            v-if="localError || collectActionError || collectionStore.runError"
            type="button"
            aria-label="关闭错误提示"
            class="shrink-0 rounded-md p-0.5 opacity-70 hover:opacity-100"
            @click="clearVisibleError"
          >
            <PhX :size="14" aria-hidden="true" />
          </button>
        </div>

        <div
          v-if="displayNotice && !displayError"
          role="status"
          class="flex items-center justify-between gap-2 rounded-lg border border-primary-200/80 bg-primary-50/80 px-3.5 py-1.5 text-xs font-medium text-primary-800 dark:border-primary-500/25 dark:bg-primary-500/10 dark:text-primary-200"
        >
          <div class="flex min-w-0 items-center gap-2">
            <PhCheckCircle :size="15" weight="fill" class="shrink-0 text-primary-600 dark:text-primary-400" aria-hidden="true" />
            <span>{{ displayNotice }}</span>
          </div>
          <button type="button" aria-label="关闭通知" class="shrink-0 rounded-md p-0.5 opacity-70 hover:opacity-100" @click="clearVisibleNotice">
            <PhX :size="13" aria-hidden="true" />
          </button>
        </div>
      </div>
    </template>

    <!-- 主表格区：未采集 Tab 与 商品 Tab 分表渲染，共用 WorkspaceTable 视觉体系 -->
    <UncollectedLinksTable
      v-if="isUncollectedTab"
      v-model:sort="uncollectedSort"
      v-model:time-sort="uncollectedTimeSort"
      :position="uncollectedSession.position"
      :rows="uncollectedRows"
      :total="uncollectedLinks.length"
      :has-active-filters="hasUncollectedFilters"
      :checked-ids="checkedLinkIds"
      :updating-mode-ids="updatingModeIds"
      :busy="collectBusy || !collectionStore.ready || !!collectionStore.syncError"
      :ready="collectionStore.ready"
      @check="checkLinkRow"
      @check-all="checkVisibleLinks"
      @clear-filters="clearUncollectedFilters"
      @change-mode="changeRowMode"
      @run="runUncollectedLinks([$event])"
      @detail="detailLinkId = $event.id"
      @remove="openLinkDialog('remove', $event)"
    />

    <WorkspaceTable
      v-else
      ref="table"
      sticky-header
      :loading="pending"
      :position="session"
      min-width="640px"
      :empty="!filteredItems.length"
    >
      <template #colgroup>
        <col class="w-10" />
        <col />
        <col class="w-[196px]" />
        <col class="w-[152px]" />
        <col class="w-[120px]" />
      </template>
      <template #head>
        <tr>
          <th class="text-center">
            <input
              class="size-4 cursor-pointer align-middle accent-primary-600"
              type="checkbox"
              aria-label="全选当前商品"
              :checked="allChecked"
              :indeterminate="selectedVisibleIds.length > 0 && !allChecked"
              :disabled="props.loading || locked || !filteredItems.length"
              @change="toggle(filteredItems.map(item => item.productId), ($event.target as HTMLInputElement).checked)"
            />
          </th>
          <th>商品信息</th>
          <th>来源链接</th>
          <th>更新时间</th>
          <th class="text-right">操作</th>
        </tr>
      </template>

      <tr
        v-for="item in filteredItems"
        :key="item.productId"
        class="group"
        :data-row-key="item.productId"
        :data-selected="selectedIds.includes(item.productId) || undefined"
      >
        <td class="text-center">
          <input
            class="size-4 cursor-pointer align-middle accent-primary-600"
            type="checkbox"
            aria-label="勾选商品"
            :checked="selectedIds.includes(item.productId)"
            :disabled="props.loading || locked"
            @change="toggle([item.productId], ($event.target as HTMLInputElement).checked)"
          />
        </td>

        <!-- 商品信息：统一 36px 主图 + 可点击标题 + 刚采集标识 + ID 复制 + 已建草稿/发布平台 -->
        <td class="min-w-0">
          <div class="flex items-center gap-2.5">
            <a
              v-if="item.mainImage"
              :href="item.mainImageOriginal || item.mainImage"
              target="_blank"
              rel="noopener noreferrer"
              title="点击查看商品主图"
              :aria-label="`查看商品主图（${item.title || item.productId}）`"
              class="ws-table-thumb transition hover:opacity-90"
            >
              <img :src="item.mainImage" loading="lazy" decoding="async" referrerpolicy="no-referrer" :alt="item.title || '商品主图'" class="size-full object-cover" @error="handleImageFallback($event, item.mainImageFallback)" />
            </a>
            <div v-else class="ws-table-thumb--empty">
              <PhImage :size="15" aria-hidden="true" />
            </div>

            <div class="min-w-0 flex-1">
              <div class="flex min-w-0 items-center gap-1.5">
                <button
                  type="button"
                  class="block min-w-0 truncate text-left text-xs font-semibold text-accent-950 dark:text-white"
                  :title="item.title || item.productId"
                  :disabled="props.loading"
                  @click="emit('edit', item)"
                >
                  {{ item.title || '未命名商品' }}
                </button>
                <span
                  v-if="recentlyCollectedIds.has(item.productId)"
                  class="shrink-0 rounded-sm bg-emerald-100 px-1.5 py-0.5 text-caption font-semibold text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300"
                >
                  刚采集
                </span>
              </div>
              <div class="mt-1 flex flex-wrap items-center gap-1.5 text-caption text-accent-500 dark:text-accent-400">
                <span class="truncate font-mono">{{ item.productId }}</span>
                <button
                  v-if="item.productId"
                  type="button"
                  class="inline-flex items-center rounded p-0.5 text-accent-400 transition hover:bg-accent-200/60 hover:text-accent-800 dark:hover:bg-white/10 dark:hover:text-white"
                  :title="copiedKey === `id:${item.productId}` ? '已复制商品 ID' : '复制商品 ID'"
                  :aria-label="`复制商品 ID ${item.productId}`"
                  @click="copyText(`id:${item.productId}`, item.productId)"
                >
                  <PhCheck v-if="copiedKey === `id:${item.productId}`" :size="11" class="text-primary-600 dark:text-primary-400" aria-hidden="true" />
                  <PhCopy v-else :size="11" aria-hidden="true" />
                </button>
                <span
                  v-for="platform in itemDisplayPlatforms(item)"
                  :key="platform"
                  class="rounded-sm px-1.5 py-0.5 text-caption font-medium"
                  :class="isPlatformPublished(item, platform)
                    ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300'
                    : 'bg-accent-100 text-accent-600 dark:bg-dark-700 dark:text-accent-200'"
                  :title="isPlatformPublished(item, platform) ? `${platformNames[platform] || platform} 已发布` : `${platformNames[platform] || platform} 已建草稿`"
                >
                  {{ platformNames[platform] || platform }}<template v-if="isPlatformPublished(item, platform)"> · 已发布</template>
                </span>
                <span
                  v-if="itemLibraryStage(item) === 'unclaimed'"
                  class="rounded-sm bg-amber-50 px-1.5 py-0.5 text-caption font-medium text-amber-700 dark:bg-amber-500/15 dark:text-amber-300"
                >
                  未推草稿
                </span>
              </div>
            </div>
          </div>
        </td>

        <!-- 来源链接：平台标签 + 可点击短链 + 一键复制 -->
        <td class="min-w-0">
          <div class="flex items-center gap-1.5">
            <span class="inline-flex max-w-full truncate rounded-sm bg-accent-100 px-1.5 py-0.5 text-caption font-medium text-accent-700 dark:bg-dark-700 dark:text-accent-200">
              {{ item.sourcePlatform || (item.sourceUrl ? safeHost(item.sourceUrl) : '手工创建') }}
            </span>
          </div>
          <div v-if="item.sourceUrl" class="mt-1 flex items-center gap-1">
            <a
              :href="item.sourceUrl"
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex min-w-0 flex-1 items-center gap-1 truncate font-mono text-caption text-accent-500 transition hover:text-accent-900 hover:underline dark:text-accent-400 dark:hover:text-white"
              :title="item.sourceUrl"
            >
              <span class="truncate">{{ item.sourceUrl.replace(/^https?:\/\//i, '') }}</span>
              <PhArrowSquareOut :size="11" class="shrink-0 opacity-70" aria-hidden="true" />
            </a>
            <button
              type="button"
              class="shrink-0 rounded p-0.5 text-accent-400 transition hover:bg-accent-200/60 hover:text-accent-800 dark:hover:bg-white/10 dark:hover:text-white"
              :title="copiedKey === `url:${item.productId}` ? '已复制链接' : '复制来源链接'"
              :aria-label="`复制来源链接 ${item.title || item.productId}`"
              @click="copyText(`url:${item.productId}`, item.sourceUrl)"
            >
              <PhCheck v-if="copiedKey === `url:${item.productId}`" :size="11" class="text-primary-600 dark:text-primary-400" aria-hidden="true" />
              <PhCopy v-else :size="11" aria-hidden="true" />
            </button>
          </div>
          <span v-else class="mt-1 block text-caption text-accent-400 dark:text-accent-500">暂无来源链接</span>
        </td>

        <!-- 更新时间 -->
        <td class="whitespace-nowrap tabular-nums text-accent-600 dark:text-accent-300">
          {{ formatDateTime(item.updatedAt || item.createdAt) }}
        </td>

        <!-- 行操作：仅保留编辑与删除，其余操作统一置于顶部按勾选项生效 -->
        <td class="text-right">
          <div class="ws-table-actions">
            <button
              type="button"
              class="ws-row-btn"
              :disabled="props.loading"
              title="编辑商品"
              @click="emit('edit', item)"
            >
              <PhPencilSimple :size="12" aria-hidden="true" />编辑
            </button>
            <button
              type="button"
              class="ws-row-btn ws-row-btn--icon"
              :disabled="props.loading"
              title="删除商品"
              :aria-label="`删除 ${item.title || item.productId}`"
              @click="requestDelete(item)"
            >
              <PhTrash :size="13" aria-hidden="true" />
            </button>
          </div>
        </td>
      </tr>

      <!-- 空状态 -->
      <template #empty>
        <div class="flex flex-col items-center justify-center gap-2 px-6 py-12 text-center">
          <div class="grid size-11 place-items-center rounded-2xl bg-accent-100 text-accent-400 dark:bg-dark-800">
            <PhSpinnerGap v-if="pending && !hasActiveFilters" :size="22" class="animate-spin text-primary-500" aria-hidden="true" />
            <PhPackage v-else :size="22" aria-hidden="true" />
          </div>
          <p class="text-sm font-semibold text-accent-800 dark:text-accent-100">
            {{ pending && !hasActiveFilters ? '正在读取采集箱…' : hasActiveFilters ? '没有匹配的商品' : '采集箱暂无商品' }}
          </p>
          <p v-if="!pending || hasActiveFilters" class="max-w-xs text-xs leading-relaxed text-accent-500 dark:text-accent-400">
            {{ hasActiveFilters ? '尝试更换搜索关键词、来源平台或状态标签。' : '在顶部粘贴商品链接加入采集，或通过右上「导入与导出」导入商品 ZIP 压缩包。' }}
          </p>
          <button
            v-if="hasActiveFilters"
            type="button"
            class="btn btn-outline btn-sm mt-1"
            @click="resetProductFilters"
          >
            清空筛选条件
          </button>
        </div>
      </template>
    </WorkspaceTable>

    <template #footer>
      <div
        v-if="isUncollectedTab"
        class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-accent-200/80 bg-accent-50 px-3.5 py-2 text-xs text-accent-600 dark:border-dark-700 dark:bg-dark-900/70 dark:text-accent-300"
      >
        <div class="flex items-center gap-2">
          <span
            class="size-2 shrink-0 rounded-full"
            :class="collectionStore.syncError ? 'bg-rose-500' : collectionStore.ready ? 'bg-primary-500' : 'animate-pulse bg-amber-400'"
            aria-hidden="true"
          />
          <span role="status">
            <template v-if="collectionStore.syncError">未采集列表同步失败</template>
            <template v-else-if="!collectionStore.ready">正在同步未采集列表…</template>
            <template v-else>共 {{ uncollectedLinks.length }} 条未采集链接 · 采集成功后将自动移入「未推草稿」</template>
          </span>
        </div>
        <span v-if="hasUncollectedFilters" class="tabular-nums text-accent-500 dark:text-accent-400">
          当前筛选显示 {{ uncollectedRows.length }} 条
        </span>
      </div>
      <ListPagination v-else v-model:page="page" v-model:size="per_page" :total="total" />
    </template>

    <template #overlays>
      <!-- 商品删除确认弹窗 -->
      <WorkspaceDialog
        v-if="deleteTarget && preview && !locked"
        :open="true"
        :title="deleteTarget === 'batch' ? '批量删除商品' : '删除商品'"
        width="30rem"
        :close-disabled="props.loading"
        @close="deleteTarget = null"
      >
        <template #close>取消</template>
        <template #header-actions>
          <button
            type="button"
            class="btn min-h-10 bg-rose-600 !px-3.5 !py-1.5 text-sm text-white hover:bg-rose-700 dark:bg-rose-500 dark:hover:bg-rose-400"
            :disabled="props.loading || locked"
            @click="confirmDeleteAction"
          >
            确认删除
          </button>
        </template>
        <div class="space-y-3 text-sm">
          <div class="flex items-start gap-2.5 rounded-xl border border-rose-200/80 bg-rose-50/70 p-3 text-rose-900 dark:border-rose-500/25 dark:bg-rose-500/10 dark:text-rose-200">
            <PhTrash :size="17" class="mt-0.5 shrink-0 text-rose-600 dark:text-rose-400" aria-hidden="true" />
            <p v-if="preview.unavailable" role="status">已排除 {{ preview.unavailable }} 个不再匹配或已失效的商品。</p>
            <p v-if="deleteTarget === 'batch'">
              确认从采集箱移除已勾选的 <strong>{{ preview.ids.length }}</strong> 个商品吗？其中 {{ preview.detached }} 个保留主档，其余 {{ preview.ids.length - preview.detached }} 个彻底删除。
            </p>
            <p v-else>
              确认从采集箱移除商品「<strong>{{ deleteTarget.title || deleteTarget.productId || '该商品' }}</strong>」吗？关联的草稿与商品主档将安全保留；未建草稿的商品会被彻底删除。
            </p>
          </div>
        </div>
      </WorkspaceDialog>

      <!-- 单条未采集链接诊断轻弹窗（替代原 400px 常驻右侧栏） -->
      <CollectLinkDetailDialog
        :row="detailLink"
        :busy="collectBusy"
        :updating-mode="Boolean(detailLink && updatingModeIds.has(detailLink.id))"
        @close="detailLinkId = ''"
        @edit="openLinkDialog('edit', $event)"
        @remove="openLinkDialog('remove', $event)"
        @change-mode="changeRowMode"
        @run="runSingleLinkFromDialog"
      />

      <!-- 未采集链接操作弹窗：批量添加 / 编辑 / 移除 / 批量移除 / 批量改方式 -->
      <WorkspaceDialog
        v-if="linkDialog"
        :open="true"
        :title="linkDialogTitles[linkDialog]"
        width="34rem"
        :close-disabled="savingLink"
        @close="linkDialog = ''"
      >
        <template #close>取消</template>
        <template #header-actions>
          <button
            type="submit"
            :form="linkDialogFormId"
            class="btn min-h-10 !px-3.5 !py-1.5 text-sm"
            :class="linkDialog === 'remove' || linkDialog === 'removeBatch' ? 'bg-rose-600 text-white hover:bg-rose-700 dark:bg-rose-500 dark:hover:bg-rose-400' : 'btn-primary'"
            :disabled="savingLink || ((linkDialog === 'batch' || linkDialog === 'edit') && !linkUrlInput.trim()) || (linkDialog === 'removeBatch' && !batchTargets.length) || (linkDialog === 'modeBatch' && (!batchTargets.length || !modeBatchStats.eligible))"
          >
            {{
              savingLink
                ? (linkDialog === 'batch'
                  ? '正在加入…'
                  : linkDialog === 'remove' || linkDialog === 'removeBatch'
                    ? (linkBatchProgress ? `正在移除（${linkBatchProgress.done}/${linkBatchProgress.total}）…` : '正在移除…')
                    : '正在保存…')
                : linkDialog === 'remove' || linkDialog === 'removeBatch'
                  ? '确认移除'
                  : linkDialog === 'batch'
                    ? '加入未采集'
                    : '保存'
            }}
          </button>
        </template>

        <form :id="linkDialogFormId" class="space-y-4" @submit.prevent="saveLinkDialog">
          <template v-if="linkDialog === 'batch' || linkDialog === 'edit'">
            <div>
              <div class="flex items-center justify-between gap-2">
                <label :for="`${linkDialogFormId}-url`" class="text-sm font-medium text-accent-800 dark:text-accent-100">
                  {{ linkDialog === 'batch' ? '商品链接或 1688 分享文案' : '商品 URL' }}
                </label>
                <div v-if="linkDialog === 'batch' && linkUrlInput.trim()" class="flex items-center gap-2 text-xs">
                  <span class="rounded-sm bg-primary-50 px-2 py-0.5 font-medium text-primary-700 tabular-nums dark:bg-primary-500/15 dark:text-primary-300">
                    {{ inputLineCount }} 行
                  </span>
                  <button type="button" class="text-accent-500 hover:text-accent-800 dark:text-accent-400 dark:hover:text-accent-100" @click="linkUrlInput = ''">
                    清空
                  </button>
                </div>
              </div>
              <textarea
                v-if="linkDialog === 'batch'"
                :id="`${linkDialogFormId}-url`"
                v-model="linkUrlInput"
                required
                class="input mt-2 min-h-36 resize-y font-mono text-xs leading-relaxed"
                placeholder="每行一条，支持直接粘贴商品链接或完整的 1688 分享文案（自动去重）"
              />
              <input v-else :id="`${linkDialogFormId}-url`" v-model="linkUrlInput" type="url" required class="input mt-2 font-mono text-xs" />
            </div>

            <div class="space-y-2">
              <label class="block text-sm font-medium text-accent-800 dark:text-accent-100">
                采集方式
                <select v-model="linkModeInput" class="input mt-2 block max-w-56">
                  <option value="browser">浏览器采集</option>
                  <option value="api" :disabled="linkDialog === 'edit' && !editUrlSupportsApi">1688 API 采集</option>
                </select>
              </label>
              <p v-if="linkDialog === 'edit' && !editUrlSupportsApi" class="text-xs text-amber-700 dark:text-amber-300">
                当前链接不是 1688 商品地址，仅支持浏览器采集。
              </p>
              <div class="flex items-start gap-2 rounded-lg border border-accent-200/80 bg-accent-50/80 p-3 text-xs leading-relaxed text-accent-600 dark:border-dark-700 dark:bg-dark-800/60 dark:text-accent-300">
                <PhInfo :size="15" class="mt-0.5 shrink-0 text-primary-600 dark:text-primary-400" aria-hidden="true" />
                <span v-if="linkModeInput === 'browser'">
                  浏览器采集由桌面端打开商品页读取完整信息，支持 1688 及通用站点，遇到登录或人机验证时可在窗口内完成。
                </span>
                <span v-else>
                  1688 API 采集通过当前账号已授权的 1688 采购通道直连读取，速度更快，网页端即可直接执行。
                </span>
              </div>
            </div>

            <p v-if="linkDialog === 'edit'" class="text-xs text-accent-500 dark:text-accent-400">
              仅更换采集方式时会保留当前状态与诊断记录（待验证链接会重置为「待采集」）；更换为其他商品链接时会清除原诊断记录。
            </p>
          </template>

          <div v-else-if="linkDialog === 'modeBatch'" class="space-y-4 text-sm">
            <div class="flex items-start gap-2.5 rounded-lg border border-primary-200/80 bg-primary-50/70 p-3 text-primary-900 dark:border-primary-500/25 dark:bg-primary-500/10 dark:text-primary-200">
              <PhSlidersHorizontal :size="17" class="mt-0.5 shrink-0 text-primary-600 dark:text-primary-400" aria-hidden="true" />
              <p>
                将当前筛选中已勾选的 <strong>{{ batchTargets.length }}</strong> 条非运行链接切换为指定采集方式。待验证中的链接会重置为「待采集」。
              </p>
            </div>
            <label class="block text-sm font-medium text-accent-800 dark:text-accent-100">
              目标采集方式
              <select v-model="linkModeInput" class="input mt-2 block max-w-56">
                <option value="browser">浏览器采集</option>
                <option value="api">1688 API 采集</option>
              </select>
            </label>
            <p v-if="modeBatchStats.unsupported > 0" class="rounded-lg border border-amber-200/80 bg-amber-50/80 px-3 py-2 text-xs text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200">
              {{ modeBatchStats.eligible === 0
                ? `所选 ${modeBatchStats.unsupported} 条均为非 1688 链接，仅支持浏览器采集，无法切换为 1688 API 采集。`
                : `其中 ${modeBatchStats.unsupported} 条为非 1688 链接，仅支持浏览器采集，提交时将自动跳过。` }}
            </p>
            <p v-else-if="modeBatchStats.already > 0" class="text-xs text-accent-500 dark:text-accent-400">
              预计切换 {{ modeBatchStats.willChange }} 条，另有 {{ modeBatchStats.already }} 条原本即为此方式。
            </p>
          </div>

          <div v-else-if="linkDialog === 'remove'" class="space-y-3 text-sm">
            <div class="flex items-start gap-3 rounded-lg border border-rose-200/80 bg-rose-50/70 p-3.5 text-rose-900 dark:border-rose-500/25 dark:bg-rose-500/10 dark:text-rose-200">
              <PhTrash :size="18" class="mt-0.5 shrink-0 text-rose-600 dark:text-rose-400" aria-hidden="true" />
              <p>确认移除该未采集链接及其诊断日志吗？</p>
            </div>
            <div class="rounded-lg border border-accent-200 bg-accent-50/70 p-3 dark:border-dark-700 dark:bg-dark-800/60">
              <p v-if="editingLink?.title" class="font-semibold text-accent-900 dark:text-white">{{ editingLink.title }}</p>
              <p class="mt-1 break-all font-mono text-xs text-accent-500 dark:text-accent-400">{{ editingLink?.url }}</p>
            </div>
          </div>

          <div v-else-if="linkDialog === 'removeBatch'" class="space-y-3 text-sm">
            <div class="flex items-start gap-3 rounded-lg border border-rose-200/80 bg-rose-50/70 p-3.5 text-rose-900 dark:border-rose-500/25 dark:bg-rose-500/10 dark:text-rose-200">
              <PhTrash :size="18" class="mt-0.5 shrink-0 text-rose-600 dark:text-rose-400" aria-hidden="true" />
              <p>确认移除当前筛选下已勾选的 <strong>{{ batchTargets.length }}</strong> 条未采集链接及其诊断日志吗？</p>
            </div>
            <ul class="max-h-44 space-y-1.5 overflow-y-auto rounded-lg border border-accent-200 bg-accent-50/70 p-3 text-xs dark:border-dark-700 dark:bg-dark-800/60">
              <li v-for="item in batchTargets.slice(0, 8)" :key="item.id" class="truncate text-accent-700 dark:text-accent-200">
                {{ item.title || item.url }}
              </li>
              <li v-if="batchTargets.length > 8" class="text-accent-500 dark:text-accent-400">
                …以及其他 {{ batchTargets.length - 8 }} 条链接
              </li>
            </ul>
          </div>

          <p v-if="linkDialogError" role="alert" class="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700 dark:bg-rose-500/10 dark:text-rose-300">
            {{ linkDialogError }}
          </p>
        </form>
      </WorkspaceDialog>
    </template>
  </WorkspacePage>
</template>

<style scoped>
.mode-segment {
  @apply inline-flex h-8 items-center gap-1 whitespace-nowrap rounded-md px-2.5 text-xs font-medium text-accent-600 transition hover:text-accent-900 dark:text-accent-300 dark:hover:text-white;
}
.mode-segment[aria-pressed='true'] {
  @apply bg-white font-semibold text-primary-700 shadow-sm dark:bg-dark-800 dark:text-primary-300;
}
.mode-segment--api[aria-pressed='true'] {
  @apply bg-sky-50 font-semibold text-sky-700 shadow-sm ring-1 ring-inset ring-sky-200/80 dark:bg-sky-500/20 dark:text-sky-200 dark:ring-sky-400/30;
}
.hint-pop {
  opacity: 0;
  pointer-events: none;
  transform: translateY(-2px);
  transition: opacity 120ms ease, transform 120ms ease;
}
.hint-wrap:hover .hint-pop,
.hint-wrap:focus-within .hint-pop {
  opacity: 1;
  pointer-events: auto;
  transform: translateY(0);
}
</style>
