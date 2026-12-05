<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import AlibabaPurchaseAddressPicker from './AlibabaPurchaseAddressPicker.vue'
import AlibabaPaymentAgreement from './AlibabaPaymentAgreement.vue'
import AlibabaPurchasePayment from './AlibabaPurchasePayment.vue'
import { selfPurchaseOptions, previewSelfPurchase, previewBatchPurchase, createSelfPurchase, reconcileSelfPurchase, selfPurchaseCashier, paySelfPurchase } from '@/api/alibabaSelfPurchase'
import type { SelfPurchaseOptions, SelfPurchaseRecord, PurchaseAddressSelection } from '@/api/alibabaSelfPurchase'

const props = defineProps<{ orderId: string; lineKey: string; title: string }>()
const emit = defineEmits<{ close: []; updated: [] }>()
const options = ref<SelfPurchaseOptions | null>(null)
const candidateId = ref(''), quantity = ref(1)
const bundleSets = ref(1)
const bundleSelected = ref<string[]>([])
const bundleQuantities = reactive<Record<string, number>>({})
const record = ref<SelfPurchaseRecord | null>(null)
const addressSelection = ref<PurchaseAddressSelection | null>(null)
const payChannel = ref(''), cashierUrl = ref(''), error = ref('')
const busy = ref(false), confirmed = ref(false), submissionUncertain = ref(false)
const labels: Record<string, string> = { preview: '待确认', expired: '预览已失效', submitting: '提交中／待核验', unknown: '创建结果待核验', created: '已创建', failed: '创建失败', closed: '已结束' }
const paymentLabels: Record<string, string> = { alipay: '支付宝（免密直接扣款）', shegou: '先采后付（免密支付）' }
const paymentReady = ref(false)
const isBundle = computed(() => Boolean(options.value?.is_bundle && options.value?.components?.length))
const bundleComponents = computed(() => options.value?.components || [])
const purchasableComponents = computed(() => bundleComponents.value.filter(comp => comp.can_purchase && comp.candidate))
const bundleValid = computed(() =>
  bundleSelected.value.length > 0 &&
  bundleSelected.value.every(key => {
    const comp = purchasableComponents.value.find(item => item.component_key === key)
    const qty = bundleQuantities[key] || 0
    return Boolean(comp && Number.isInteger(qty) && qty >= 1)
  }),
)
const pending = computed(() => options.value?.records.some(r => (['submitting', 'unknown'].includes(r.state) || (r.state === 'created' && !r.purchase_record_id))))
const canSubmit = computed(() => record.value?.state === 'preview' && !!options.value?.can_purchase && !submissionUncertain.value && confirmed.value && !!payChannel.value && paymentReady.value && !busy.value)
const money = (fen: number) => `¥${(fen / 100).toFixed(2)}`

watch([candidateId, quantity, addressSelection, bundleSelected, bundleQuantities], () => {
  if (record.value?.state === 'preview' && !!options.value?.can_purchase && !submissionUncertain.value) record.value = null
  confirmed.value = false
}, { deep: true })
watch(payChannel, () => { confirmed.value = false; paymentReady.value = false })

function applyBundleSets(nextSets: number) {
  const sets = Math.floor(Number(nextSets || 0))
  bundleSets.value = nextSets
  if (!Number.isFinite(sets) || sets < 1) return
  for (const comp of purchasableComponents.value) {
    bundleQuantities[comp.component_key] = Math.max(1, sets * Math.max(1, comp.unit_quantity))
  }
}

async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; cashierUrl.value = ''
  try { await action() }
  catch (exc) { error.value = exc instanceof Error ? exc.message : '采购操作失败，请重试查询' }
  finally { busy.value = false }
}
async function load() {
  const firstLoad = !options.value
  options.value = await selfPurchaseOptions(props.orderId, props.lineKey)
  if (firstLoad) {
    quantity.value = Math.max(1, options.value.remaining_quantity)
    bundleSets.value = Math.max(1, options.value.remaining_quantity || options.value.line_quantity || 1)
    if (options.value.is_bundle && options.value.components?.length) {
      const defaults: string[] = []
      for (const comp of options.value.components) {
        bundleQuantities[comp.component_key] = Math.max(1, comp.remaining_quantity || comp.unit_quantity)
        if (comp.can_purchase && comp.candidate && comp.remaining_quantity > 0) {
          defaults.push(comp.component_key)
        }
      }
      bundleSelected.value = defaults.length
        ? defaults
        : options.value.components.filter(c => c.can_purchase && c.candidate).map(c => c.component_key)
    }
  }
  if (!candidateId.value && options.value.candidates.length === 1) candidateId.value = options.value.candidates[0]!.id
  if (record.value) {
    record.value = options.value.records.find(r => r.id === record.value!.id) || record.value
  } else {
    record.value = options.value.records.find(r => ['submitting', 'unknown', 'created'].includes(r.state)) || null
  }
}
async function preview() {
  const address = options.value?.warehouse_required ? { receiving_revision: options.value.receiving_revision } : addressSelection.value
  if (!address) return
  await run(async () => {
    if (isBundle.value) {
      const items = bundleSelected.value.map(key => {
        const comp = purchasableComponents.value.find(item => item.component_key === key)!
        return {
          line_key: props.lineKey,
          component_key: comp.component_key,
          candidate_id: comp.candidate!.id,
          quantity: bundleQuantities[key]!,
        }
      })
      const groups = await previewBatchPurchase({ order_id: props.orderId, items, ...address })
      record.value = groups[0] || null
      if (groups.length > 1) {
        error.value = '当前子件属于多个供应商，已显示第 1 组预览；如需一次提交全部请使用「1688 批量采购」。'
      }
    } else {
      record.value = await previewSelfPurchase({ order_id: props.orderId, line_key: props.lineKey, candidate_id: candidateId.value, quantity: quantity.value, ...address })
    }
    payChannel.value = ''; confirmed.value = false; submissionUncertain.value = false
    await load()
  })
}
async function create() {
  if (!canSubmit.value || !record.value) return
  const id = record.value.id
  await run(async () => {
    // HTTP 回执丢失也只允许查询原记录，不生成新提交键。
    submissionUncertain.value = true
    record.value = await createSelfPurchase(id, payChannel.value)
    emit('updated')
    submissionUncertain.value = false
    await load()
  })
}
async function reconcile() {
  if (!record.value) return
  const id = record.value.id
  await run(async () => {
    await load()
    const updated = record.value && ['created', 'unknown', 'submitting', 'closed'].includes(record.value.state)
      ? await reconcileSelfPurchase(id) : record.value
    submissionUncertain.value = false
    await load()
    record.value = updated
    emit('updated')
  })
}
async function cashier() {
  if (record.value) await run(async () => { cashierUrl.value = await selfPurchaseCashier(record.value!.id) })
}
async function pay() {
  if (!record.value) return
  await run(async () => {
    submissionUncertain.value = true
    record.value = await paySelfPurchase(record.value!.id, record.value!.preview.total_fen)
    submissionUncertain.value = false
    emit('updated')
  })
}
onMounted(() => { void run(load) })
</script>

<template>
  <WorkspaceDialog :open="true" title="1688 采购" width="680px" :close-disabled="busy" @close="emit('close')">
    <div class="space-y-4">
      <p class="font-semibold">{{ title }}</p>
      <p v-if="error" role="alert" class="rounded-lg bg-rose-50 p-3 text-sm text-rose-700 dark:bg-rose-950 dark:text-rose-200">{{ error }}</p>
      <p v-if="busy" role="status">正在处理…</p>
      <template v-if="options">
        <div v-if="options.blocked_reason" role="alert" class="rounded-lg bg-amber-50 p-3 text-sm text-amber-800 dark:bg-amber-950 dark:text-amber-200">
          <p class="font-semibold">不能自动采购</p>
          <p class="mt-1">{{ options.blocked_reason }}</p>
        </div>
        <fieldset v-if="isBundle" class="space-y-3" :disabled="busy || pending || submissionUncertain || !options.can_purchase" data-testid="self-purchase-bundle">
          <div class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-primary-200 bg-primary-50/60 px-3 py-2 text-xs dark:border-primary-500/30 dark:bg-primary-500/10">
            <span class="font-semibold text-primary-900 dark:text-primary-200">组合 SKU 合并下单（同店子件自动合为一笔 1688 订单）</span>
            <label class="inline-flex items-center gap-1.5">
              <span>采购套数</span>
              <input
                :value="bundleSets"
                type="number"
                min="1"
                step="1"
                class="input h-7 w-16 !px-2 !py-0 text-xs"
                aria-label="采购套数"
                @input="applyBundleSets(Number(($event.target as HTMLInputElement).value))"
              />
            </label>
          </div>
          <div class="space-y-2">
            <div
              v-for="comp in bundleComponents"
              :key="comp.component_key"
              class="flex items-start gap-3 rounded-lg border border-accent-200 p-2.5 text-sm dark:border-dark-600"
            >
              <input
                v-model="bundleSelected"
                :value="comp.component_key"
                type="checkbox"
                class="mt-1 size-4 accent-primary-600"
                :disabled="!comp.can_purchase || !comp.candidate"
                :aria-label="`选择子件 ${comp.specification}`"
              />
              <div class="min-w-0 flex-1">
                <p class="font-medium">{{ comp.specification }}</p>
                <p class="text-xs text-accent-500 dark:text-accent-400">
                  每套×{{ comp.unit_quantity }} · 已采 {{ comp.purchased_quantity }} / {{ comp.required_quantity }}（还需 {{ comp.remaining_quantity }} 件）
                </p>
                <p v-if="comp.blocked_reason" class="mt-0.5 text-xs text-amber-700 dark:text-amber-300">{{ comp.blocked_reason }}</p>
              </div>
              <label class="text-xs">数量
                <input
                  v-model.number="bundleQuantities[comp.component_key]"
                  type="number"
                  min="1"
                  step="1"
                  class="input mt-0.5 w-20 text-sm"
                  :disabled="!comp.can_purchase || !comp.candidate"
                  :aria-label="`${comp.specification} 采购数量`"
                />
              </label>
            </div>
          </div>
          <section v-if="options.warehouse_required && options.receiving_address" aria-label="采购收货仓" class="space-y-2 text-sm">
            <p>收货仓：{{ options.warehouse_name }}</p>
            <p>{{ options.receiving_address.fullName }} · {{ options.receiving_address.mobile || options.receiving_address.phone }}</p>
            <p>{{ [options.receiving_address.provinceText, options.receiving_address.cityText, options.receiving_address.areaText, options.receiving_address.townText, options.receiving_address.address].filter(Boolean).join(' ') }}</p>
          </section>
          <AlibabaPurchaseAddressPicker v-if="options.can_purchase && !options.warehouse_required" :order-id="orderId" :line-key="lineKey" :disabled="busy || !!pending || submissionUncertain" @change="addressSelection = $event" />
          <button class="btn btn-outline" :disabled="(options.warehouse_required ? !options.receiving_revision : !addressSelection) || !bundleValid" @click="preview">合并预览 1688 订单</button>
        </fieldset>
        <fieldset v-else-if="options.candidates.length" class="space-y-3" :disabled="busy || pending || submissionUncertain || !options.can_purchase">
          <label class="block text-sm">采购规格
            <select v-model="candidateId" class="input mt-1" aria-label="采购规格">
              <option value="" disabled>请选择</option>
              <option v-for="c in options.candidates" :key="c.id" :value="c.id">{{ c.specification }} · SKU {{ c.sku_id }}</option>
            </select>
          </label>
          <label class="block text-sm">采购数量（还需 {{ options.remaining_quantity }} 件）
            <input v-model.number="quantity" type="number" min="1" step="1" class="input mt-1" aria-label="采购数量" />
          </label>
          <section v-if="options.warehouse_required && options.receiving_address" aria-label="采购收货仓" class="text-sm space-y-2">
            <p>收货仓：{{ options.warehouse_name }}</p>
            <p>{{ options.receiving_address.fullName }} · {{ options.receiving_address.mobile || options.receiving_address.phone }}</p>
            <p>{{ [options.receiving_address.provinceText, options.receiving_address.cityText, options.receiving_address.areaText, options.receiving_address.townText, options.receiving_address.address].filter(Boolean).join(' ') }}</p>
          </section>
          <AlibabaPurchaseAddressPicker v-if="options.can_purchase && !options.warehouse_required" :order-id="orderId" :line-key="lineKey" :disabled="busy || !!pending || submissionUncertain" @change="addressSelection = $event" />
          <button class="btn btn-outline" :disabled="(options.warehouse_required ? !options.receiving_revision : !addressSelection) || !candidateId || !Number.isInteger(quantity) || quantity < 1" @click="preview">预览订单</button>
        </fieldset>
        <section v-if="record" class="space-y-3 rounded-xl border border-accent-200 p-4 dark:border-dark-600" aria-label="采购结果">
          <h3 class="font-semibold">{{ record.state === 'preview' ? '订单预览' : '采购结果' }}</h3>
          <div class="flex justify-between gap-3"><b>{{ labels[record.state] || record.state }}</b><span>{{ record.preview.quantity }} 件</span></div>
          <ul v-if="record.preview.items?.length" class="space-y-1 text-sm">
            <li v-for="item in record.preview.items" :key="`${item.line_key}#${item.component_key || ''}`">
              {{ item.candidate.specification }} × {{ item.quantity }}
            </li>
          </ul>
          <p v-else class="text-sm">{{ record.preview.candidate.specification }}</p>
          <p class="text-sm">收货人：{{ record.preview.recipient }} · {{ record.preview.phone }}</p>
          <p class="text-sm">{{ record.preview.address }}</p>
          <dl class="grid grid-cols-2 gap-2 text-sm">
            <dt>商品金额</dt><dd class="text-right">{{ money(record.preview.goods_fen) }}</dd>
            <dt>运费</dt><dd class="text-right">{{ money(record.preview.shipping_fen) }}</dd>
            <dt class="font-semibold">预览合计</dt><dd class="text-right font-semibold">{{ money(record.preview.total_fen) }}</dd>
          </dl>

          <p v-if="record.message && !record.payment" role="status" class="text-sm">{{ record.message }}</p>
          <p v-if="submissionUncertain && record.state === 'preview'" role="status" class="text-sm">提交回执未确认，请查询原请求，勿重复下单。</p>
          <p v-for="number in record.order_numbers" :key="number" class="break-all text-sm">1688 订单号：<strong>{{ number }}</strong></p>
          <p v-if="record.purchase_record_id" class="text-sm text-green-700">已关联当前销售订单，可在订单详情查询采购状态和物流。</p>
          <p v-if="record.order_status" class="text-sm">订单状态：{{ record.order_status }}</p>
          <p v-if="record.pay_channel" class="text-sm">支付渠道：{{ paymentLabels[record.pay_channel] || record.pay_channel }}</p>
          <AlibabaPurchasePayment :record="record" :disabled="busy || submissionUncertain" @pay="pay" />
          <div class="flex flex-wrap gap-3">
            <button v-if="['created','unknown','submitting','closed'].includes(record.state) || submissionUncertain" class="btn btn-outline" :disabled="busy" @click="reconcile">查询原订单</button>
            <button v-if="record.state === 'created' && !['submitting','unknown','succeeded','settled'].includes(record.payment?.state || '')" class="btn btn-outline" :disabled="busy || submissionUncertain" @click="cashier">获取 1688 收银台链接</button>
            <a v-if="cashierUrl" :href="cashierUrl" class="btn btn-primary" target="_blank" rel="noopener noreferrer">打开 1688 收银台</a>
            <a v-if="['created', 'unknown', 'submitting', 'closed'].includes(record.state)" href="https://trade.1688.com/order/buyer_order_list.htm" class="btn btn-outline" target="_blank" rel="noopener noreferrer">在 1688 查看或取消</a>
          </div>
          <p v-if="record.state !== 'preview' || submissionUncertain" class="break-all text-xs text-accent-500">采购请求号：{{ record.id }}</p>
        </section>
        <section v-if="record && record.state === 'preview' && !submissionUncertain" aria-label="支付方式" class="space-y-3 rounded-xl border border-accent-200 p-4 dark:border-dark-600">
          <h3 class="font-semibold">支付方式</h3>
          <label class="block text-sm">支付渠道
            <select v-model="payChannel" class="input mt-1" aria-label="预选支付渠道" :disabled="busy">
              <option value="" disabled>请选择</option>
              <option v-for="channel in record.preview.pay_channels" :key="channel" :value="channel">{{ paymentLabels[channel] || channel }}</option>
            </select>
          </label>
          <AlibabaPaymentAgreement v-if="payChannel" :channel="payChannel" :disabled="busy" @ready="paymentReady = $event" />
          <p class="text-sm text-accent-600 dark:text-accent-300">订单创建后按所选渠道发起免密支付：支付宝直接扣款；先采后付使用额度，账期以 1688 为准。</p>
          <label class="flex gap-2 text-sm"><input v-model="confirmed" type="checkbox" :disabled="busy" class="mt-1" aria-label="确认真实采购" />已核对规格、数量、地址和金额，确认创建真实采购订单{{ payChannel === 'shegou' ? '并使用先采后付支付' : payChannel === 'alipay' ? '并通过支付宝免密直接扣款' : '' }}。</label>
          <button class="btn btn-primary" :disabled="!canSubmit" @click="create">{{ payChannel === 'shegou' ? '确认创建并先采后付' : payChannel === 'alipay' ? '确认创建并支付宝付款' : '确认创建订单' }}</button>
        </section>
      </template>
      <button v-if="!busy" class="text-sm text-primary-700 dark:text-primary-300" @click="run(load)">刷新采购状态</button>
    </div>
  </WorkspaceDialog>
</template>
