<script setup lang="ts">
import { useListSearch } from '@/composables/useListSearch'
import { computed, nextTick, toRef, onMounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import {
  PhArrowClockwise,
  PhArrowRight,
  PhArrowSquareOut,
  PhCaretDown,
  PhCaretUp,
  PhCheck,
  PhCheckCircle,
  PhClockCounterClockwise,
  PhCopy,
  PhImage,
  PhLink,
  PhMagnifyingGlass,
  PhMapPin,
  PhMinus,
  PhPlus,
  PhShoppingCart,
  PhWarningCircle,
  PhX,
} from '@phosphor-icons/vue'
import PageHeader from '@/components/layout/PageHeader.vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import WorkspaceTable from '@/components/shared/WorkspaceTable.vue'
import type { DirectPurchaseAddressFields, DirectPurchaseRecord } from '@/api/alibabaDirectPurchase'
import { useAlibabaDirectPurchaseStore } from '@/stores/alibabaDirectPurchase'

const emit = defineEmits<{ openAuth: [] }>()

const directStore = useAlibabaDirectPurchaseStore()
const {
  state,
  stateLoading,
  stateError,
  urlInput,
  resolving,
  resolvedProduct,
  selectedSkuIds,
  addressMode,
  savedAddresses,
  selectedAddressId,
  addressNotice,
  addressLoading,
  addressError,
  rawAddressText,
  addressParsing,
  addressWarnings,
  manualAddressConfirmed,
  activeRecord,
  payChannel,
  createConfirmed,
  submissionUncertain,
  actionBusy,
  actionError,
  actionNotice,
  recordBusyId,
  agreementLoading,
  agreement,
  payConfirmed,
  canOperate,
  selectedItems,
  selectedTotalQuantity,
  selectedSummaryItems,
  selectedEstimatedTotal,
  unpaidRecordCount,
  selectedSavedAddress,
  manualAddressComplete,
  addressSelection,
  canPreview,
  canCreate,
  activeOrderPaid,
  showProtocolPay,
} = storeToRefs(directStore)

const { skuQuantities, manualFields, cashierUrls } = directStore

const urlInputRef = ref<HTMLInputElement | null>(null)
const skuTable = ref<InstanceType<typeof WorkspaceTable>>()
const skuSearch = toRef(directStore.skuFilters, 'search')
const onlyPurchasable = toRef(directStore.skuFilters, 'onlyPurchasable')
const removedSkus = ref(0)
const addressExpanded = ref(false)
const recordsDrawerOpen = ref(false)
const { history } = directStore
function loadRecords(payment: string, page = 1) {
  history.payment = payment
  history.page = page
  void directStore.loadState()
}
const historySearch = useListSearch(toRef(history, 'search'), q => {
  history.q = q
  loadRecords(history.payment)
})
function resetHistory() {
  history.payment = 'all'
  if (history.search) history.search = ''
  else loadRecords('all')
}
const copiedOrderNumber = ref('')

const addressEntries: Array<[keyof DirectPurchaseAddressFields, string, number]> = [
  ['fullName', '收货人', 100],
  ['mobile', '手机号', 40],
  ['phone', '固定电话（选填）', 40],
  ['provinceText', '省', 100],
  ['cityText', '市', 100],
  ['areaText', '区 / 县', 100],
  ['townText', '街道 / 乡镇（选填）', 100],
  ['address', '详细地址', 1000],
  ['postCode', '邮编（选填）', 20],
]

const stateLabels: Record<string, string> = {
  preview: '待确认下单',
  submitting: '提交中 / 待核验',
  unknown: '待核验原单',
  created: '已创建',
  failed: '创建失败',
  closed: '已结束',
}

const channelLabels: Record<string, string> = {
  alipay: '支付宝',
  shegou: '先采后付',
}

const paidStatusCodes = new Set([
  'waitsellersend',
  'waitbuyerreceive',
  'waitbuyerreceives',
  'confirm_goods',
  'success',
])

const money = (fen: number) => `¥${(fen / 100).toFixed(2)}`
const moneyYuan = (yuan: number) => `¥${yuan.toFixed(2)}`

function isRecordPaid(row: DirectPurchaseRecord): boolean {
  return (
    paidStatusCodes.has(row.order_status_code) ||
    row.payment?.state === 'succeeded' ||
    row.payment?.state === 'settled'
  )
}

function formatTime(iso: string): string {
  if (!iso) return ''
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return iso
  return dt.toLocaleString('zh-CN', { hour12: false })
}

function skuSubtotal(price: string, skuId: string): string {
  if (!directStore.isSkuChecked(skuId)) return '—'
  const unit = Number(price)
  const qty = Number(String(skuQuantities[skuId] ?? '').trim())
  if (price.trim() === '' || !Number.isFinite(unit) || unit <= 0 || !Number.isInteger(qty) || qty < 1) {
    return '待预览'
  }
  return moneyYuan(unit * qty)
}

const filteredSkus = computed(() => {
  const list = resolvedProduct.value?.skus || []
  const keyword = skuSearch.value.trim().toLowerCase()
  return list.filter((sku) => {
    if (onlyPurchasable.value && !sku.purchasable) return false
    if (!keyword) return true
    return sku.specification.toLowerCase().includes(keyword) || sku.sku_id.toLowerCase().includes(keyword)
  })
})

const showAddressEditor = computed(
  () => addressExpanded.value || !addressSelection.value || Boolean(addressError.value),
)

const activeAddressSummary = computed(() => {
  if (addressMode.value === 'saved') {
    const saved = selectedSavedAddress.value
    if (!saved || saved.blocked_reason) return null
    const lines = saved.text
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean)
    return {
      modeLabel: '1688 地址簿',
      headline: lines.slice(0, 2).join(' · ') || '1688 保存地址',
      detail: lines.slice(2).join(' ') || saved.text.replace(/\n/g, ' '),
    }
  }
  if (!manualAddressComplete.value || !manualAddressConfirmed.value) return null
  const contact = manualFields.mobile.trim() || manualFields.phone.trim()
  const region = [
    manualFields.provinceText.trim(),
    manualFields.cityText.trim(),
    manualFields.areaText.trim(),
    manualFields.townText.trim(),
    manualFields.address.trim(),
  ]
    .filter(Boolean)
    .join(' ')
  return {
    modeLabel: '手动地址',
    headline: `${manualFields.fullName.trim()} · ${contact}`,
    detail: region,
  }
})

const filteredRecords = computed(() => state.value?.records || [])

const visiblePurchasable = computed(() => filteredSkus.value.filter(sku => sku.purchasable).map(sku => sku.sku_id))
watch([skuSearch, onlyPurchasable], () => {
  directStore.skuFilters.position = { top: 0 }
  skuTable.value?.restoreScroll(0)
  const visible = new Set(visiblePurchasable.value)
  const retained = selectedSkuIds.value.filter(id => visible.has(id))
  removedSkus.value = selectedSkuIds.value.length - retained.length
  if (removedSkus.value) selectedSkuIds.value = retained
})
watch(skuTable, table => table?.restoreScroll(), { flush: 'post' })

function selectSavedAddressCard(id: string, blocked: string) {
  if (blocked || actionBusy.value) return
  selectedAddressId.value = id
  addressExpanded.value = false
}

function handleInspectFromDrawer(row: DirectPurchaseRecord) {
  directStore.inspectRecord(row)
  recordsDrawerOpen.value = false
}

async function handleStartNextPurchase() {
  directStore.startNextPurchase()
  skuSearch.value = ''
  onlyPurchasable.value = false
  await nextTick()
  urlInputRef.value?.focus()
}

async function copyOrderNumber(num: string) {
  try {
    await navigator.clipboard?.writeText(num)
    copiedOrderNumber.value = num
    window.setTimeout(() => {
      if (copiedOrderNumber.value === num) copiedOrderNumber.value = ''
    }, 2000)
  } catch {
    // 忽略剪贴板不可用环境
  }
}

onMounted(() => {
  void directStore.ensureLoaded()
})
</script>

<template>
  <div class="space-y-3">
    <PageHeader title="1688 直购">
      <template #context>
        <span class="badge" title="通过万邦企业 Key 购买，记录独立于采集箱、草稿箱与 ERP 订单">独立直购</span>
      </template>
      <template #actions>
        <div class="flex flex-wrap items-center gap-2">
          <span
            v-if="state?.session_ready"
            class="inline-flex items-center gap-1.5 rounded-sm bg-primary-50 px-3 py-1 text-xs font-medium text-primary-800 dark:bg-primary-500/15 dark:text-primary-200"
          >
            <PhCheckCircle :size="14" weight="fill" aria-hidden="true" />
            万邦买家：{{ state.account_name || state.member_id }}
          </span>
          <button
            v-else
            type="button"
            class="btn btn-outline min-h-10 !px-3 !py-1.5 text-sm"
            @click="emit('openAuth')"
          >
            前往平台授权
          </button>
          <button
            type="button"
            class="btn btn-outline min-h-10 !px-3 !py-1.5 text-sm"
            @click="recordsDrawerOpen = true"
          >
            <PhClockCounterClockwise :size="15" aria-hidden="true" />
            <span>直购记录</span>
            <span
              class="rounded-sm px-1.5 py-0.5 text-caption font-semibold tabular-nums"
              :class="unpaidRecordCount > 0
                ? 'bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200'
                : 'bg-accent-100 text-accent-700 dark:bg-dark-800 dark:text-accent-300'"
            >
              {{ state?.record_count || 0 }}<template v-if="unpaidRecordCount > 0"> · {{ unpaidRecordCount }}待付</template>
            </span>
          </button>
          <button
            type="button"
            class="btn btn-outline min-h-10 !px-3 !py-1.5 text-sm"
            :disabled="stateLoading"
            @click="directStore.loadState(savedAddresses.length === 0)"
          >
            <PhArrowClockwise :size="15" aria-hidden="true" />
            {{ stateLoading ? '刷新中…' : '刷新' }}
          </button>
        </div>
      </template>
    </PageHeader>

    <div
      v-if="stateError"
      role="alert"
      class="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200"
    >
      <PhWarningCircle :size="18" weight="fill" class="mt-0.5 shrink-0" aria-hidden="true" />
      <span>{{ stateError }}</span>
    </div>

    <div
      v-if="state && state.blocked_reason"
      role="alert"
      class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
    >
      <div class="flex items-start gap-2">
        <PhWarningCircle :size="18" weight="fill" class="mt-0.5 shrink-0" aria-hidden="true" />
        <div>
          <p class="font-semibold">当前暂不能使用 1688 万邦直购</p>
          <p class="mt-0.5">{{ state.blocked_reason }}</p>
        </div>
      </div>
      <button type="button" class="btn btn-primary !min-h-9 !px-3.5 !py-1.5 text-sm" @click="emit('openAuth')">
        去配置 / 授权万邦 1688
      </button>
    </div>

    <div
      v-if="actionError"
      role="alert"
      class="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200"
    >
      <PhWarningCircle :size="18" weight="fill" class="mt-0.5 shrink-0" aria-hidden="true" />
      <span class="min-w-0 break-words">{{ actionError }}</span>
    </div>

    <div
      v-if="actionNotice"
      role="status"
      class="flex items-start gap-2 rounded-xl border border-primary-200 bg-primary-50 px-4 py-3 text-sm text-primary-800 dark:border-primary-500/30 dark:bg-primary-500/10 dark:text-primary-200"
    >
      <PhCheckCircle :size="18" weight="fill" class="mt-0.5 shrink-0" aria-hidden="true" />
      <span>{{ actionNotice }}</span>
    </div>

    <!-- 顶置全宽链接解析栏 -->
    <section
      aria-label="解析 1688 商品链接"
      class="control-row border-b border-accent-200 pb-2 dark:border-dark-700"
    >
      <div class="flex flex-col gap-2 sm:flex-row sm:items-center">
        <div class="relative flex flex-1 items-center">
          <PhLink
            :size="16"
            class="pointer-events-none absolute left-3 text-accent-400 dark:text-accent-500"
            aria-hidden="true"
          />
          <input
            ref="urlInputRef"
            v-model="urlInput"
            type="text"
            class="input w-full !pl-9 !pr-14"
            aria-label="1688 商品链接或分享文案"
            placeholder="粘贴 1688 商品链接、App 分享文案或 qr.1688.com 短链，回车即解析"
            :disabled="!canOperate || resolving || actionBusy"
            @keydown.enter.prevent="directStore.handleResolveProduct"
          />
          <button
            v-if="urlInput"
            type="button"
            aria-label="清空商品链接"
            class="absolute right-2 inline-flex items-center gap-0.5 rounded-lg px-2 py-1 text-xs text-accent-500 hover:bg-accent-100 hover:text-accent-900 dark:text-accent-400 dark:hover:bg-dark-800 dark:hover:text-white"
            :disabled="resolving || actionBusy"
            @click="urlInput = ''; urlInputRef?.focus()"
          >
            <PhX :size="13" aria-hidden="true" />
            清空
          </button>
        </div>
        <button
          type="button"
          class="btn btn-primary shrink-0 sm:!px-5"
          :disabled="!canOperate || !urlInput.trim() || resolving || actionBusy"
          @click="directStore.handleResolveProduct"
        >
          {{ resolving ? '解析中…' : '解析商品' }}
        </button>
      </div>
    </section>

    <!-- 主体双栏：左选购与折叠地址 + 右吸顶结算台 -->
    <div class="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1.62fr)_minmax(340px,1fr)] xl:items-start">
      <!-- 左栏 -->
      <div class="min-w-0 space-y-4">
        <!-- 1. 商品与 SKU 规格 -->
        <section class="rounded-2xl border border-accent-200 bg-white p-4 shadow-sm dark:border-dark-700 dark:bg-dark-900/70">
          <div
            v-if="!resolvedProduct"
            class="flex flex-col items-center justify-center rounded-xl border border-dashed border-accent-300 bg-accent-50/50 px-6 py-12 text-center dark:border-dark-700 dark:bg-dark-800/30"
          >
            <div class="grid size-11 place-items-center rounded-2xl bg-primary-50 text-primary-600 dark:bg-primary-500/15 dark:text-primary-400">
              <PhShoppingCart :size="22" aria-hidden="true" />
            </div>
            <p class="mt-3 text-sm font-semibold text-accent-900 dark:text-white">粘贴 1688 商品链接开始直购</p>
            <p class="mt-1 max-w-md text-xs text-accent-500 dark:text-accent-400">
              支持标准商品链接、1688 App 分享文案或短链。解析后可复选多个 SKU 并直接在右侧实时结算台预览运费与建单。
            </p>
          </div>

          <div v-else :key="resolvedProduct.resolve_token" class="space-y-3.5">
            <!-- 商品头部信息 -->
            <div class="flex items-start gap-3">
              <img
                v-if="directStore.displayImage(resolvedProduct.main_image)"
                :src="directStore.displayImage(resolvedProduct.main_image)"
                referrerpolicy="no-referrer"
                loading="lazy"
                alt=""
                class="size-14 shrink-0 rounded-xl border border-accent-200 object-cover dark:border-dark-700"
                @error="directStore.markImageBroken(resolvedProduct.main_image)"
              />
              <div
                v-else
                class="grid size-14 shrink-0 place-items-center rounded-xl border border-accent-200 bg-accent-100 text-accent-400 dark:border-dark-700 dark:bg-dark-800"
                aria-hidden="true"
              >
                <PhImage :size="20" />
              </div>
              <div class="min-w-0 flex-1">
                <a
                  :href="resolvedProduct.product_url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="inline-flex items-center gap-1 font-semibold text-accent-950 hover:underline dark:text-white"
                >
                  <span class="break-words">{{ resolvedProduct.title }}</span>
                  <PhArrowSquareOut :size="14" class="shrink-0" aria-hidden="true" />
                </a>
                <p class="mt-1 text-xs text-accent-500 dark:text-accent-400">
                  商品编号：{{ resolvedProduct.offer_id }}
                  <span v-if="resolvedProduct.supplier"> · 商家：{{ resolvedProduct.supplier }}</span>
                </p>
              </div>
            </div>

            <!-- 规格工具栏 -->
            <div class="flex flex-wrap items-center justify-between gap-2 border-t border-accent-100 pt-3 dark:border-dark-800">
              <div class="flex flex-wrap items-center gap-2">
                <div class="relative flex items-center">
                  <PhMagnifyingGlass
                    :size="14"
                    class="pointer-events-none absolute left-2.5 text-accent-400"
                    aria-hidden="true"
                  />
                  <input
                    v-model="skuSearch"
                    type="search"
                    :disabled="actionBusy || submissionUncertain"
                    aria-label="筛选规格"
                    placeholder="筛选规格或 SKU…"
                    class="input h-10 w-44 !pl-8 !pr-2.5 !py-0 text-xs"
                  />
                </div>
                <label class="inline-flex cursor-pointer select-none items-center gap-1.5 text-xs text-accent-600 dark:text-accent-300">
                  <input v-model="onlyPurchasable" :disabled="actionBusy || submissionUncertain" type="checkbox" aria-label="仅看可购规格" />
                  仅看可购
                </label>
              </div>

              <div class="flex flex-wrap items-center gap-2 text-xs text-accent-600 dark:text-accent-300">
                <span v-if="removedSkus" role="status">已取消 {{ removedSkus }} 项不符合条件的勾选</span>
                <span>
                  已选 <strong class="tabular-nums text-accent-950 dark:text-white">{{ selectedItems.length }}</strong> 项 ·
                  共 <strong class="tabular-nums text-accent-950 dark:text-white">{{ selectedTotalQuantity }}</strong> 件
                </span>
                <button
                  type="button"
                  class="btn btn-outline btn-xs"
                  :disabled="!visiblePurchasable.length || actionBusy || submissionUncertain"
                  @click="directStore.selectAllPurchasable(visiblePurchasable)"
                >
                  全选可购规格（{{ visiblePurchasable.length }}）
                </button>
                <button
                  type="button"
                  class="btn btn-outline btn-xs"
                  :disabled="!selectedSkuIds.length || actionBusy"
                  @click="directStore.clearSkuSelection"
                >
                  清空勾选
                </button>
              </div>
            </div>

            <p v-if="!resolvedProduct.skus.length" class="rounded-xl bg-amber-50 p-3 text-sm text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">
              该商品未返回可下单的 SKU 规格，暂不支持通过万邦 API 直购。
            </p>

            <p v-else-if="!filteredSkus.length" class="rounded-xl bg-accent-50 p-4 text-center text-xs text-accent-500 dark:bg-dark-800/60 dark:text-accent-400">
              没有匹配当前筛选条件的规格，可清空搜索词查看全部。
            </p>

            <WorkspaceTable
              v-else
              ref="skuTable"
              :position="directStore.skuFilters.position"
              :fixed="false"
              sticky-header
              max-height="420px"
            >
              <template #head>
                <tr>
                  <th class="w-10">选</th>
                  <th>规格 / SKU</th>
                  <th class="w-24 text-right">参考价</th>
                  <th class="w-16 text-right">库存</th>
                  <th class="w-32 text-center">购买数量</th>
                  <th class="w-24 text-right">参考小计</th>
                </tr>
              </template>
              <tr
                v-for="sku in filteredSkus"
                :key="sku.sku_id"
                :data-row-key="sku.sku_id"
                :data-selected="directStore.isSkuChecked(sku.sku_id) || undefined"
                :class="!sku.purchasable ? 'opacity-60' : ''"
              >
                <td>
                  <input
                    type="checkbox"
                    :checked="directStore.isSkuChecked(sku.sku_id)"
                    :disabled="!sku.purchasable || actionBusy"
                    :aria-label="`选择规格 ${sku.specification}`"
                    @change="directStore.toggleSku(sku.sku_id, ($event.target as HTMLInputElement).checked)"
                  />
                </td>
                <td>
                  <div class="flex items-center gap-2.5">
                    <img
                      v-if="directStore.displayImage(sku.image)"
                      :src="directStore.displayImage(sku.image)"
                      referrerpolicy="no-referrer"
                      loading="lazy"
                      alt=""
                      class="ws-table-thumb"
                      @error="directStore.markImageBroken(sku.image)"
                    />
                    <div
                      v-else
                      class="ws-table-thumb--empty"
                      aria-hidden="true"
                    >
                      <PhImage :size="15" />
                    </div>
                    <div class="min-w-0">
                      <p class="font-medium text-accent-950 dark:text-white">{{ sku.specification }}</p>
                      <p class="text-xs text-accent-500 dark:text-accent-400">SKU: {{ sku.sku_id }}</p>
                      <p v-if="sku.block_reason" class="text-xs text-amber-700 dark:text-amber-300">{{ sku.block_reason }}</p>
                    </div>
                  </div>
                </td>
                <td class="text-right tabular-nums text-accent-900 dark:text-accent-100">
                  {{ sku.price ? `¥${sku.price}` : '以预览为准' }}
                </td>
                <td class="text-right tabular-nums text-xs text-accent-600 dark:text-accent-300">
                  {{ sku.stock || '—' }}
                </td>
                <td>
                  <div class="mx-auto inline-flex items-center overflow-hidden rounded-lg border border-accent-300 bg-white dark:border-dark-600 dark:bg-dark-900">
                    <button
                      type="button"
                      class="grid size-7 place-items-center text-accent-600 hover:bg-accent-100 disabled:opacity-40 dark:text-accent-300 dark:hover:bg-dark-800"
                      :disabled="!sku.purchasable || actionBusy || !directStore.isSkuChecked(sku.sku_id)"
                      :aria-label="`减少 ${sku.specification} 数量`"
                      @click="directStore.stepSkuQuantity(sku.sku_id, -1, sku.purchasable)"
                    >
                      <PhMinus :size="12" aria-hidden="true" />
                    </button>
                    <input
                      type="number"
                      min="1"
                      max="10000"
                      step="1"
                      class="w-14 border-x border-accent-200 bg-transparent px-1 py-1 text-center text-sm tabular-nums text-accent-950 outline-none dark:border-dark-700 dark:text-white"
                      :value="skuQuantities[sku.sku_id] ?? 1"
                      :disabled="!sku.purchasable || actionBusy"
                      :aria-label="`${sku.specification} 购买数量`"
                      @input="directStore.updateSkuQuantity(sku.sku_id, ($event.target as HTMLInputElement).value, sku.purchasable)"
                    />
                    <button
                      type="button"
                      class="grid size-7 place-items-center text-accent-600 hover:bg-accent-100 disabled:opacity-40 dark:text-accent-300 dark:hover:bg-dark-800"
                      :disabled="!sku.purchasable || actionBusy"
                      :aria-label="`增加 ${sku.specification} 数量`"
                      @click="directStore.stepSkuQuantity(sku.sku_id, 1, sku.purchasable)"
                    >
                      <PhPlus :size="12" aria-hidden="true" />
                    </button>
                  </div>
                </td>
                <td
                  class="text-right text-xs font-semibold tabular-nums"
                  :class="directStore.isSkuChecked(sku.sku_id) ? 'text-primary-700 dark:text-primary-300' : 'text-accent-400 dark:text-accent-500'"
                >
                  {{ skuSubtotal(sku.price, sku.sku_id) }}
                </td>
              </tr>
            </WorkspaceTable>
          </div>
        </section>

        <!-- 2. 折叠式收货地址条 -->
        <section
          aria-label="收货地址"
          class="rounded-2xl border border-accent-200 bg-white shadow-sm dark:border-dark-700 dark:bg-dark-900/70"
        >
          <!-- 收起态单行摘要 -->
          <div
            v-if="!showAddressEditor && activeAddressSummary"
            class="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
          >
            <div class="flex min-w-0 flex-1 items-start gap-2.5">
              <span class="mt-0.5 inline-flex shrink-0 items-center gap-1 rounded-lg bg-primary-50 px-2 py-0.5 text-xs font-medium text-primary-800 dark:bg-primary-500/15 dark:text-primary-200">
                <PhMapPin :size="13" aria-hidden="true" />
                收货地址
              </span>
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="text-sm font-semibold text-accent-950 dark:text-white">{{ activeAddressSummary.headline }}</span>
                  <span class="rounded-sm bg-accent-100 px-2 py-0.5 text-caption text-accent-600 dark:bg-dark-800 dark:text-accent-300">
                    {{ activeAddressSummary.modeLabel }}
                  </span>
                </div>
                <p class="mt-0.5 truncate text-xs text-accent-600 dark:text-accent-300">{{ activeAddressSummary.detail }}</p>
              </div>
            </div>
            <div class="flex shrink-0 items-center gap-2">
              <button
                v-if="addressMode === 'saved'"
                type="button"
                class="btn btn-outline btn-sm !px-2.5"
                :disabled="!state?.authorized || addressLoading || actionBusy"
                @click="directStore.loadAddresses(true)"
              >
                {{ addressLoading ? '读取中…' : '刷新 1688 地址' }}
              </button>
              <button
                type="button"
                class="btn btn-outline btn-sm"
                :disabled="actionBusy"
                @click="addressExpanded = true"
              >
                切换 / 手动填写
                <PhCaretDown :size="13" aria-hidden="true" />
              </button>
            </div>
          </div>

          <!-- 展开态完整地址管理 -->
          <div v-else class="space-y-3 p-4">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2">
                <PhMapPin :size="18" class="text-primary-600 dark:text-primary-400" aria-hidden="true" />
                <h2 class="text-sm font-semibold text-accent-950 dark:text-white">收货地址</h2>
                <div class="flex items-center gap-1 rounded-xl bg-accent-100 p-1 text-xs dark:bg-dark-800">
                  <button
                    type="button"
                    class="rounded-lg px-2.5 py-1 font-medium transition"
                    :class="addressMode === 'saved'
                      ? 'bg-white text-primary-700 shadow-sm dark:bg-dark-700 dark:text-primary-300'
                      : 'text-accent-600 hover:text-accent-950 dark:text-accent-300'"
                    @click="addressMode = 'saved'"
                  >
                    选取 1688 地址
                  </button>
                  <button
                    type="button"
                    class="rounded-lg px-2.5 py-1 font-medium transition"
                    :class="addressMode === 'manual'
                      ? 'bg-white text-primary-700 shadow-sm dark:bg-dark-700 dark:text-primary-300'
                      : 'text-accent-600 hover:text-accent-950 dark:text-accent-300'"
                    @click="addressMode = 'manual'"
                  >
                    手动输入地址
                  </button>
                </div>
              </div>

              <div class="flex items-center gap-2">
                <button
                  v-if="addressMode === 'saved'"
                  type="button"
                  class="btn btn-outline btn-xs"
                  :disabled="!state?.authorized || addressLoading || actionBusy"
                  @click="directStore.loadAddresses(true)"
                >
                  {{ addressLoading ? '读取中…' : '刷新 1688 地址' }}
                </button>
                <button
                  v-if="activeAddressSummary"
                  type="button"
                  class="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs text-accent-500 hover:bg-accent-100 hover:text-accent-900 dark:text-accent-400 dark:hover:bg-dark-800 dark:hover:text-white"
                  @click="addressExpanded = false"
                >
                  收起
                  <PhCaretUp :size="13" aria-hidden="true" />
                </button>
              </div>
            </div>

            <p v-if="addressNotice" class="text-xs text-amber-700 dark:text-amber-300">{{ addressNotice }}</p>
            <p v-if="addressError" role="alert" class="text-xs text-rose-700 dark:text-rose-300">{{ addressError }}</p>

            <!-- 模式 A：选取 1688 地址卡片列表 -->
            <div v-if="addressMode === 'saved'" class="space-y-2.5">
              <div v-if="!savedAddresses.length" class="rounded-xl border border-dashed border-accent-300 p-4 text-center text-xs text-accent-500 dark:border-dark-600 dark:text-accent-400">
                暂无可用 1688 保存地址，可点上方「刷新 1688 地址」或切换「手动输入地址」。
              </div>
              <div v-else class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                <button
                  v-for="item in savedAddresses"
                  :key="item.id"
                  type="button"
                  :disabled="Boolean(item.blocked_reason) || !canOperate || actionBusy"
                  class="rounded-xl border p-3 text-left transition disabled:cursor-not-allowed disabled:opacity-55"
                  :class="selectedAddressId === item.id
                    ? 'border-primary-500 bg-primary-50/60 ring-1 ring-primary-500/30 dark:border-primary-500/70 dark:bg-primary-500/10'
                    : 'border-accent-200 bg-accent-50/40 hover:border-primary-300 dark:border-dark-700 dark:bg-dark-800/40 dark:hover:border-primary-500/40'"
                  @click="selectSavedAddressCard(item.id, item.blocked_reason)"
                >
                  <div class="flex items-center justify-between gap-2">
                    <span class="truncate text-xs font-semibold text-accent-950 dark:text-white">
                      {{ item.text.split('\n').slice(0, 2).join(' · ') }}
                    </span>
                    <span
                      v-if="item.is_default"
                      class="shrink-0 rounded-sm bg-primary-100 px-1.5 py-0.5 text-caption font-medium text-primary-800 dark:bg-primary-500/20 dark:text-primary-200"
                    >
                      默认
                    </span>
                  </div>
                  <p class="mt-1 whitespace-pre-wrap text-xs text-accent-600 dark:text-accent-300">
                    {{ item.text.split('\n').slice(2).join(' ') }}
                  </p>
                  <p v-if="item.blocked_reason" class="mt-1 text-caption text-amber-700 dark:text-amber-300">
                    {{ item.blocked_reason }}
                  </p>
                </button>
              </div>
            </div>

            <!-- 模式 B：手动输入地址 -->
            <div v-else class="space-y-3">
              <div class="space-y-2 rounded-xl border border-dashed border-accent-300 bg-accent-50/60 p-3 dark:border-dark-600 dark:bg-dark-800/40">
                <label class="block text-xs font-medium text-accent-600 dark:text-accent-300">
                  粘贴整段地址自动识别（可选，也可直接在下方逐项填写）
                  <textarea
                    v-model="rawAddressText"
                    aria-label="粘贴完整地址"
                    class="input mt-1 text-sm"
                    rows="2"
                    maxlength="4000"
                    placeholder="例如：张三 13800138000 广东省深圳市南山区科技路1号"
                    :disabled="addressParsing || actionBusy"
                  />
                </label>
                <button
                  type="button"
                  class="btn btn-outline btn-sm"
                  :disabled="!rawAddressText.trim() || addressParsing || actionBusy"
                  @click="directStore.handleParseAddress"
                >
                  {{ addressParsing ? '解析中…' : '智能解析填充' }}
                </button>
                <p v-for="warning in addressWarnings" :key="warning" role="status" class="text-xs text-amber-700 dark:text-amber-300">
                  {{ warning }}
                </p>
              </div>

              <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <label
                  v-for="[key, label, maxLen] in addressEntries"
                  :key="key"
                  class="block text-xs font-medium text-accent-700 dark:text-accent-300"
                  :class="key === 'address' ? 'sm:col-span-3' : ''"
                >
                  {{ label }}
                  <input
                    v-model="manualFields[key]"
                    class="input mt-1 text-sm"
                    :aria-label="label"
                    :maxlength="maxLen"
                    :disabled="actionBusy"
                  />
                </label>
              </div>

              <label class="flex items-center gap-2 text-sm text-accent-800 dark:text-accent-200">
                <input
                  v-model="manualAddressConfirmed"
                  type="checkbox"
                  :disabled="!manualAddressComplete || actionBusy"
                  aria-label="确认手动收货地址"
                />
                已核对收货人、联系电话与省市区详细地址（仅用于本次下单，不修改 1688 地址簿）
              </label>
            </div>
          </div>
        </section>
      </div>

      <!-- 右栏：常驻吸顶结算台 -->
      <aside class="xl:sticky xl:top-4">
        <section
          aria-label="直购预览与订单结果"
          class="space-y-3.5 rounded-2xl border bg-white p-4 shadow-sm dark:bg-dark-900/70"
          :class="activeRecord?.state === 'preview' && !submissionUncertain
            ? 'border-primary-400 ring-1 ring-primary-400/30 dark:border-primary-500/70'
            : 'border-accent-200 dark:border-dark-700'"
        >
          <!-- 态 1：待预览（实时结算汇总） -->
          <template v-if="!activeRecord">
            <div class="flex items-center justify-between gap-2">
              <h2 class="text-base font-semibold text-accent-950 dark:text-white">实时结算台</h2>
              <span class="rounded-sm bg-accent-100 px-2.5 py-0.5 text-xs font-medium tabular-nums text-accent-700 dark:bg-dark-800 dark:text-accent-300">
                {{ selectedItems.length }} 项 · {{ selectedTotalQuantity }} 件
              </span>
            </div>

            <div
              v-if="selectedSummaryItems.length"
              class="max-h-48 space-y-1.5 overflow-y-auto rounded-xl bg-accent-50/75 p-2.5 text-xs dark:bg-dark-800/60"
            >
              <div
                v-for="item in selectedSummaryItems"
                :key="item.sku_id"
                class="flex items-center justify-between gap-2"
              >
                <span class="truncate text-accent-800 dark:text-accent-200">{{ item.specification }}</span>
                <span class="shrink-0 tabular-nums text-accent-600 dark:text-accent-300">
                  ×{{ item.quantity }}
                  <strong v-if="item.subtotal !== null" class="ml-1 text-accent-950 dark:text-white">{{ moneyYuan(item.subtotal) }}</strong>
                </span>
              </div>
            </div>
            <div
              v-else
              class="rounded-xl border border-dashed border-accent-300 px-4 py-6 text-center text-xs text-accent-500 dark:border-dark-700 dark:text-accent-400"
            >
              {{ resolvedProduct ? '请在左侧勾选至少一个可购规格并设置数量' : '先在顶部解析 1688 商品链接，再勾选要买的规格' }}
            </div>

            <!-- 收货人摘要 -->
            <div class="rounded-xl border border-accent-200 bg-accent-50/50 px-3 py-2.5 text-xs dark:border-dark-700 dark:bg-dark-800/40">
              <template v-if="activeAddressSummary">
                <div class="flex items-center justify-between gap-2">
                  <span class="text-accent-500 dark:text-accent-400">收货人</span>
                  <span class="truncate font-medium text-accent-900 dark:text-white">{{ activeAddressSummary.headline }}</span>
                </div>
                <p class="mt-1 truncate text-caption text-accent-500 dark:text-accent-400">{{ activeAddressSummary.detail }}</p>
              </template>
              <div v-else class="flex items-center justify-between gap-2 text-amber-700 dark:text-amber-300">
                <span>请先选择或确认收货地址</span>
                <button
                  type="button"
                  class="font-medium underline"
                  @click="addressExpanded = true"
                >
                  去填写
                </button>
              </div>
            </div>

            <!-- 参考合计 -->
            <div class="flex items-baseline justify-between border-t border-accent-100 pt-3 dark:border-dark-800">
              <div class="text-xs text-accent-500 dark:text-accent-400">
                参考商品合计
                <span v-if="selectedEstimatedTotal.partial" class="block text-caption text-amber-700 dark:text-amber-300">含未标价规格，以预览为准</span>
              </div>
              <span class="text-lg font-bold tabular-nums text-accent-950 dark:text-white">
                {{ selectedEstimatedTotal.hasAny ? moneyYuan(selectedEstimatedTotal.amount) : '以预览为准' }}
              </span>
            </div>

            <button
              type="button"
              class="btn btn-primary w-full"
              :disabled="!canPreview"
              @click="directStore.handlePreview"
            >
              <PhShoppingCart :size="16" aria-hidden="true" />
              {{ actionBusy ? '处理中…' : '预览订单与运费' }}
            </button>
            <p class="text-center text-caption text-accent-500 dark:text-accent-400">
              先获取 1688 实时商品金额与运费，核对无误后再创建订单。
            </p>
          </template>

          <!-- 态 2 / 态 3：已有预览或订单结果 -->
          <template v-else>
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h2 class="text-base font-semibold text-accent-950 dark:text-white">
                {{ activeRecord.state === 'preview' ? '订单预览确认' : '直购订单结果' }}
              </h2>
              <span
                class="rounded-sm px-2.5 py-0.5 text-xs font-semibold"
                :class="activeOrderPaid
                  ? 'bg-primary-100 text-primary-800 dark:bg-primary-500/20 dark:text-primary-200'
                  : activeRecord.state === 'preview'
                    ? 'bg-primary-50 text-primary-700 dark:bg-primary-500/15 dark:text-primary-300'
                    : activeRecord.state === 'failed'
                      ? 'bg-rose-100 text-rose-800 dark:bg-rose-500/20 dark:text-rose-200'
                      : 'bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200'"
              >
                {{ activeRecord.order_status || stateLabels[activeRecord.state] || activeRecord.state }}
              </span>
            </div>

            <div class="space-y-1.5 text-sm">
              <p class="line-clamp-2 font-medium text-accent-950 dark:text-white">{{ activeRecord.preview.title }}</p>
              <ul class="max-h-36 space-y-1 overflow-y-auto rounded-xl bg-accent-50/70 p-2.5 text-xs dark:bg-dark-800/60">
                <li
                  v-for="item in activeRecord.preview.items"
                  :key="`${item.sku_id}:${item.spec_id}`"
                  class="flex items-center justify-between gap-2"
                >
                  <span class="truncate text-accent-800 dark:text-accent-200">{{ item.specification }}</span>
                  <span class="shrink-0 font-semibold tabular-nums text-accent-950 dark:text-white">× {{ item.quantity }}</span>
                </li>
              </ul>
              <p class="text-xs text-accent-600 dark:text-accent-300">
                收货人：{{ activeRecord.preview.recipient }} · {{ activeRecord.preview.phone }}
              </p>
              <p class="text-xs text-accent-600 dark:text-accent-300">
                收货地址：{{ activeRecord.preview.address }}
              </p>
            </div>

            <dl class="grid grid-cols-2 gap-1.5 rounded-xl border border-accent-200 p-3 text-sm dark:border-dark-700">
              <dt class="text-xs text-accent-600 dark:text-accent-300">商品合计（共 {{ activeRecord.preview.total_quantity }} 件）</dt>
              <dd class="text-right text-xs font-medium tabular-nums">{{ money(activeRecord.preview.goods_fen) }}</dd>
              <dt class="text-xs text-accent-600 dark:text-accent-300">实时运费</dt>
              <dd class="text-right text-xs font-medium tabular-nums">{{ money(activeRecord.preview.shipping_fen) }}</dd>
              <dt class="border-t border-accent-100 pt-1.5 font-semibold text-accent-950 dark:border-dark-800 dark:text-white">应付合计</dt>
              <dd class="border-t border-accent-100 pt-1.5 text-right text-lg font-bold tabular-nums text-primary-700 dark:border-dark-800 dark:text-primary-300">
                {{ money(activeRecord.preview.total_fen) }}
              </dd>
            </dl>

            <!-- 态 2：待提交确认 -->
            <div v-if="activeRecord.state === 'preview' && !submissionUncertain" class="space-y-3 border-t border-accent-200 pt-3 dark:border-dark-700">
              <label class="block text-xs font-medium text-accent-700 dark:text-accent-300">
                预选支付渠道
                <select v-model="payChannel" aria-label="预选支付渠道" class="input mt-1 text-sm" :disabled="actionBusy">
                  <option value="" disabled>请选择支付渠道</option>
                  <option v-for="ch in activeRecord.preview.pay_channels" :key="ch" :value="ch">
                    {{ channelLabels[ch] || ch }}
                  </option>
                </select>
              </label>
              <label class="flex items-start gap-2 text-xs leading-relaxed text-accent-800 dark:text-accent-200">
                <input v-model="createConfirmed" type="checkbox" class="mt-0.5" :disabled="actionBusy || !payChannel" aria-label="确认创建直购订单" />
                <span>已核对以上规格、数量、收货地址与应付总额，确认通过万邦创建 1688 订单（创建后不自动扣款）。</span>
              </label>
              <button
                type="button"
                class="btn btn-primary w-full"
                :disabled="!canCreate"
                @click="directStore.handleCreate"
              >
                {{ actionBusy ? '正在下单…' : '确认创建 1688 订单' }}
              </button>
              <button
                type="button"
                class="w-full py-1 text-xs text-accent-500 hover:text-accent-900 dark:text-accent-400 dark:hover:text-white"
                :disabled="actionBusy"
                @click="directStore.clearPreview"
              >
                返回修改规格或地址
              </button>
            </div>

            <!-- 态 3：已创建 / 待核验 / 失败 / 已结束 -->
            <div v-else class="space-y-3 border-t border-accent-200 pt-3 dark:border-dark-700">
              <p v-if="activeRecord.message" role="status" class="text-xs leading-relaxed text-accent-700 dark:text-accent-200">
                {{ activeRecord.message }}
              </p>
              <p v-if="submissionUncertain && activeRecord.state === 'preview'" role="status" class="text-xs text-amber-700 dark:text-amber-300">
                下单回执尚未确认，请点击「刷新状态」核对原单，勿重复下单。
              </p>
              <div v-if="activeRecord.order_numbers.length" class="space-y-1.5 rounded-xl bg-accent-50/70 p-2.5 text-xs dark:bg-dark-800/60">
                <div
                  v-for="num in activeRecord.order_numbers"
                  :key="num"
                  class="flex items-center justify-between gap-2"
                >
                  <span class="min-w-0 break-all">
                    1688 订单号：<strong class="font-mono text-accent-950 dark:text-white">{{ num }}</strong>
                  </span>
                  <button
                    type="button"
                    class="inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-0.5 text-caption text-accent-600 hover:bg-accent-200/70 dark:text-accent-300 dark:hover:bg-dark-700"
                    :aria-label="`复制订单号 ${num}`"
                    @click="copyOrderNumber(num)"
                  >
                    <PhCheck v-if="copiedOrderNumber === num" :size="12" aria-hidden="true" />
                    <PhCopy v-else :size="12" aria-hidden="true" />
                    {{ copiedOrderNumber === num ? '已复制' : '复制' }}
                  </button>
                </div>
                <p v-if="activeRecord.order_status">当前状态：{{ activeRecord.order_status }}</p>
                <p v-if="activeRecord.quota_credited" class="font-medium text-primary-700 dark:text-primary-300">
                  已按实付金额计入万邦调用额度
                </p>
              </div>

              <div class="space-y-2">
                <a
                  v-if="cashierUrls[activeRecord.id] && !activeOrderPaid"
                  :href="cashierUrls[activeRecord.id]"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="btn btn-primary w-full !min-h-10 text-sm"
                >
                  打开 1688 收银台 <PhArrowSquareOut :size="14" aria-hidden="true" />
                </a>
                <button
                  v-else-if="activeRecord.state === 'created' && !activeOrderPaid"
                  type="button"
                  class="btn btn-primary w-full !min-h-10 text-sm"
                  :disabled="actionBusy || recordBusyId === activeRecord.id"
                  @click="directStore.handleCashier(activeRecord)"
                >
                  获取 1688 收银台链接
                </button>

                <div class="grid grid-cols-2 gap-2">
                  <button
                    v-if="['created', 'unknown', 'submitting', 'closed'].includes(activeRecord.state) || submissionUncertain"
                    type="button"
                    class="btn btn-outline !min-h-9 text-xs"
                    :disabled="actionBusy || recordBusyId === activeRecord.id"
                    @click="directStore.handleReconcile(activeRecord)"
                  >
                    {{ recordBusyId === activeRecord.id ? '查询中…' : '刷新状态' }}
                  </button>
                  <button
                    type="button"
                    class="btn btn-outline !min-h-9 text-xs"
                    :class="!(['created', 'unknown', 'submitting', 'closed'].includes(activeRecord.state) || submissionUncertain) ? 'col-span-2' : ''"
                    :disabled="actionBusy"
                    @click="handleStartNextPurchase"
                  >
                    继续买下一件
                    <PhArrowRight :size="13" aria-hidden="true" />
                  </button>
                </div>

                <a
                  v-if="['created', 'unknown', 'submitting', 'closed'].includes(activeRecord.state)"
                  href="https://trade.1688.com/order/buyer_order_list.htm"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="inline-flex w-full items-center justify-center gap-1 py-1 text-xs text-accent-500 hover:text-primary-700 hover:underline dark:text-accent-400 dark:hover:text-primary-300"
                >
                  在 1688 查看订单 <PhArrowSquareOut :size="12" aria-hidden="true" />
                </a>
              </div>

              <!-- 可选：已签约免密支付 -->
              <div
                v-if="showProtocolPay"
                class="space-y-2 rounded-xl border border-accent-200 bg-accent-50/60 p-3 text-sm dark:border-dark-700 dark:bg-dark-800/40"
              >
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <span class="text-xs font-medium text-accent-900 dark:text-accent-100">
                    免密直接支付（可选 · {{ channelLabels[activeRecord.pay_channel] || activeRecord.pay_channel }}）
                  </span>
                  <button
                    type="button"
                    class="btn btn-outline btn-xs"
                    :disabled="agreementLoading || actionBusy"
                    @click="directStore.handleCheckAgreement(Boolean(agreement))"
                  >
                    {{ agreementLoading ? '检查中…' : agreement ? '刷新免密签约状态' : '检查免密签约状态' }}
                  </button>
                </div>
                <template v-if="agreement">
                  <p class="text-xs text-accent-700 dark:text-accent-300">{{ agreement.message }}</p>
                  <a
                    v-if="!agreement.ready && agreement.sign_url"
                    :href="agreement.sign_url"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="inline-flex items-center gap-1 text-xs font-medium text-primary-700 hover:underline dark:text-primary-300"
                  >
                    前往 1688 签约免密 <PhArrowSquareOut :size="12" aria-hidden="true" />
                  </a>
                  <template v-if="agreement.ready">
                    <label class="flex items-center gap-2 text-xs text-accent-800 dark:text-accent-200">
                      <input v-model="payConfirmed" type="checkbox" :disabled="actionBusy" aria-label="确认免密支付" />
                      确认通过 {{ channelLabels[activeRecord.pay_channel] || activeRecord.pay_channel }} 免密直接扣款 {{ money(activeRecord.preview.total_fen) }}
                    </label>
                    <button
                      type="button"
                      class="btn btn-primary btn-sm"
                      :disabled="!payConfirmed || actionBusy"
                      @click="directStore.handleProtocolPay"
                    >
                      确认免密支付
                    </button>
                  </template>
                </template>
              </div>
            </div>
          </template>
        </section>
      </aside>
    </div>

    <!-- 右侧抽屉：本人独立直购记录 -->
    <WorkspaceDialog
      :open="recordsDrawerOpen"
      title="直购记录"
      variant="drawer"
      width="480px"
      :modal="false"
      @close="recordsDrawerOpen = false"
    >
      <template #toolbar>
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-accent-200 bg-accent-50/70 px-5 py-2.5 dark:border-dark-700 dark:bg-dark-800/60">
          <div class="control-row flex w-full items-end gap-2">
            <input v-model="history.search" type="search" class="input min-w-0 flex-1" placeholder="订单号、商品名称、商品或 SKU 编号" aria-label="搜索直购记录" v-on="historySearch.events" />
            <button class="btn btn-outline" type="button" @click="resetHistory">重置</button>
          </div>
          <div class="inline-flex rounded-lg bg-white p-0.5 text-xs shadow-sm ring-1 ring-accent-200 dark:bg-dark-900 dark:ring-dark-700">
            <button
              type="button"
              class="rounded-md px-2.5 py-1 font-medium transition"
              :class="history.payment === 'all' ? 'bg-primary-600 text-white' : 'text-accent-600 dark:text-accent-300'"
              @click="loadRecords('all')"
            >
              全部（{{ state?.record_count || 0 }}）
            </button>
            <button
              type="button"
              class="rounded-md px-2.5 py-1 font-medium transition"
              :class="history.payment === 'unpaid' ? 'bg-primary-600 text-white' : 'text-accent-600 dark:text-accent-300'"
              @click="loadRecords('unpaid')"
            >
              待付款（{{ unpaidRecordCount }}）
            </button>
            <button
              type="button"
              class="rounded-md px-2.5 py-1 font-medium transition"
              :class="history.payment === 'paid' ? 'bg-primary-600 text-white' : 'text-accent-600 dark:text-accent-300'"
              @click="loadRecords('paid')"
            >
              已付款
            </button>
          </div>
          <div v-if="state && state.total > state.per_page" class="flex w-full items-center justify-between gap-2">
            <button type="button" class="ws-row-btn" :disabled="stateLoading || history.page <= 1" @click="loadRecords(history.payment, history.page - 1)">上一页</button>
            <span>第 {{ state.page }} 页 · 共 {{ state.total }} 条</span>
            <button type="button" class="ws-row-btn" :disabled="stateLoading || state.page * state.per_page >= state.total" @click="loadRecords(history.payment, history.page + 1)">下一页</button>
          </div>
          <p v-if="stateError" role="alert">
            {{ stateError }}
            <button type="button" class="ws-row-btn" @click="directStore.loadState()">重试读取</button>
          </p>
          <p v-if="stateLoading" role="status">正在读取直购记录…</p>
          <p class="text-caption text-accent-500 dark:text-accent-400">付款后点「刷新状态」同步额度</p>
        </div>
      </template>

      <p
        v-if="!filteredRecords.length && !stateLoading && !stateError"
        class="rounded-xl bg-accent-50/70 p-6 text-center text-sm text-accent-500 dark:bg-dark-800/50 dark:text-accent-400"
      >
        {{ history.q || history.payment !== 'all' ? '当前筛选下暂无直购记录' : '暂无直购记录' }}
      </p>

      <div v-else class="space-y-3">
        <article
          v-for="row in filteredRecords"
          :key="row.id"
          class="space-y-2 rounded-xl border border-accent-200 p-3 text-xs transition dark:border-dark-700"
          :class="activeRecord?.id === row.id ? 'border-primary-400 bg-primary-50/40 dark:border-primary-500/60 dark:bg-primary-500/10' : ''"
        >
          <div class="flex items-start justify-between gap-2">
            <div class="flex min-w-0 items-start gap-2">
              <img
                v-if="directStore.displayImage(row.preview.main_image)"
                :src="directStore.displayImage(row.preview.main_image)"
                referrerpolicy="no-referrer"
                loading="lazy"
                alt=""
                class="size-9 shrink-0 rounded-lg border border-accent-200 object-cover dark:border-dark-700"
                @error="directStore.markImageBroken(row.preview.main_image)"
              />
              <p class="line-clamp-2 font-semibold text-accent-950 dark:text-white">{{ row.preview.title }}</p>
            </div>
            <span class="shrink-0 rounded-sm bg-accent-100 px-2 py-0.5 text-caption font-medium text-accent-700 dark:bg-dark-800 dark:text-accent-200">
              {{ row.order_status || stateLabels[row.state] || row.state }}
            </span>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-2 text-accent-600 dark:text-accent-300">
            <span>{{ row.preview.items.length }} 个规格 · 共 {{ row.preview.total_quantity }} 件</span>
            <span class="font-semibold tabular-nums text-accent-950 dark:text-white">{{ money(row.preview.total_fen) }}</span>
          </div>

          <p v-if="row.order_numbers.length" class="break-all font-mono text-caption text-accent-600 dark:text-accent-300">
            单号：{{ row.order_numbers.join('、') }}
          </p>
          <div class="flex flex-wrap items-center gap-2 text-caption text-accent-500 dark:text-accent-400">
            <span>{{ formatTime(row.created_at) }}</span>
            <span
              v-if="row.quota_credited"
              class="rounded-sm bg-primary-100 px-1.5 py-0.5 font-medium text-primary-800 dark:bg-primary-500/20 dark:text-primary-200"
            >
              额度已入账
            </span>
          </div>

          <div class="flex flex-wrap items-center gap-1.5 pt-1">
            <button
              type="button"
              class="btn btn-outline btn-xs !px-2 text-caption"
              @click="handleInspectFromDrawer(row)"
            >
              查看详情
            </button>
            <button
              v-if="['created', 'unknown', 'submitting', 'closed'].includes(row.state)"
              type="button"
              class="btn btn-outline btn-xs !px-2 text-caption"
              :disabled="actionBusy || recordBusyId === row.id"
              @click="directStore.handleReconcile(row)"
            >
              {{ recordBusyId === row.id ? '查询中…' : '刷新状态' }}
            </button>
            <button
              v-if="row.state === 'created' && !isRecordPaid(row)"
              type="button"
              class="btn btn-outline btn-xs !px-2 text-caption"
              :disabled="actionBusy || recordBusyId === row.id"
              @click="directStore.handleCashier(row)"
            >
              收银台付款
            </button>
            <a
              v-if="cashierUrls[row.id]"
              :href="cashierUrls[row.id]"
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex items-center gap-0.5 font-medium text-primary-700 hover:underline dark:text-primary-300"
            >
              打开支付 <PhArrowSquareOut :size="11" aria-hidden="true" />
            </a>
          </div>
        </article>
      </div>
    </WorkspaceDialog>
  </div>
</template>
