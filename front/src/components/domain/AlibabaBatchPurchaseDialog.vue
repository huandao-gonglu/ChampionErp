<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { PhArrowLeft } from '@phosphor-icons/vue'
import AlibabaPaymentAgreement from './AlibabaPaymentAgreement.vue'
import AlibabaPurchaseAddressPicker from './AlibabaPurchaseAddressPicker.vue'
import AlibabaPurchasePayment from './AlibabaPurchasePayment.vue'
import { batchPurchaseOptions, previewBatchPurchase, createSelfPurchase, reconcileSelfPurchase, selfPurchaseCashier, paySelfPurchase } from '@/api/alibabaSelfPurchase'
import type { BatchPurchaseOptions, PurchaseAddressSelection, SelfPurchaseRecord } from '@/api/alibabaSelfPurchase'

const props = defineProps<{ orderId: string }>()
const emit = defineEmits<{ close: []; updated: [] }>()
const data = ref<BatchPurchaseOptions | null>(null)
const MAX_BATCH_ITEMS = 100
const reqKey = (lineKey: string, componentKey?: string) => (componentKey ? `${lineKey}#${componentKey}` : lineKey)
const selected = ref<string[]>([])
const quantities = reactive<Record<string, number>>({})
const bundleSets = reactive<Record<string, number>>({})
const addressSelection = ref<PurchaseAddressSelection | null>(null)
const channels = reactive<Record<string, string>>({})
const cashier = reactive<Record<string, string>>({})
const uncertain = reactive(new Set<string>())
const records = ref<SelfPurchaseRecord[]>([])
const busy = ref(false), error = ref(''), confirmed = ref(false)
const paymentReady = reactive<Record<string, boolean>>({})
const money = (value: number) => `¥${(value / 100).toFixed(2)}`
const labels: Record<string, string> = { preview: '待提交', submitting: '提交中／待核验', unknown: '结果待核验', created: '已创建', failed: '创建失败', closed: '已结束' }
const paymentLabels: Record<string, string> = { alipay: '支付宝', shegou: '先采后付' }
const warehouseRequired = computed(() => (data.value ? data.value.warehouse_required !== false : true))
const warehouse = computed(() => {
  const current = data.value
  if (current?.receiving_address) {
    return {
      warehouse_name: current.warehouse_name || '',
      receiving_address: current.receiving_address,
      receiving_revision: current.receiving_revision || 0,
    }
  }
  return current?.lines.find(line => line.options.receiving_address)?.options || null
})
const hasAddress = computed(() => (warehouseRequired.value ? Boolean(warehouse.value?.receiving_revision) : Boolean(addressSelection.value)))
const pendingLines = computed(() => new Set(records.value.filter(record => uncertain.has(record.id) || ['submitting', 'unknown'].includes(record.state) || (record.state === 'created' && !record.purchase_record_id)).flatMap(record => record.preview.items?.map(item => reqKey(item.line_key, item.component_key)) || [])))
const eligible = computed(() => data.value?.lines.filter(line => line.options.can_purchase && !pendingLines.value.has(reqKey(line.line_key, line.component_key)) && !line.options.records.some(record => ['submitting', 'unknown'].includes(record.state) || (record.state === 'created' && !record.purchase_record_id))) || [])
const bundleLineGroups = computed(() => {
  const groups = new Map<string, { lineKey: string; title: string; sku: string; lineQuantity: number; keys: string[] }>()
  for (const line of data.value?.lines || []) {
    if (!line.is_bundle || !line.component_key) continue
    const key = reqKey(line.line_key, line.component_key)
    const existing = groups.get(line.line_key)
    if (existing) existing.keys.push(key)
    else groups.set(line.line_key, { lineKey: line.line_key, title: line.bundle_title || line.title, sku: line.sku, lineQuantity: line.line_quantity || 1, keys: [key] })
  }
  return [...groups.values()].filter(group => group.keys.length > 0)
})
const drafts = computed(() => records.value.filter(record => record.state === 'preview' && !uncertain.has(record.id)))
const total = computed(() => drafts.value.reduce((sum, record) => sum + record.preview.total_fen, 0))
const validSelection = computed(() => selected.value.length > 0 && selected.value.length <= MAX_BATCH_ITEMS && selected.value.every(key => {
  const line = eligible.value.find(row => reqKey(row.line_key, row.component_key) === key)
  const quantity = quantities[key] || 0
  return line && Number.isInteger(quantity) && quantity > 0
}))
const usedChannels = computed(() => [...new Set(drafts.value.map(record => channels[record.id]).filter((channel): channel is string => !!channel))].sort())
const alipayTotal = computed(() => drafts.value.filter(record => channels[record.id] === 'alipay').reduce((sum, record) => sum + record.preview.total_fen, 0))
const canSubmit = computed(() => !busy.value && confirmed.value && drafts.value.length > 0 && usedChannels.value.every(channel => paymentReady[channel]) && drafts.value.every(record => record.preview.pay_channels.includes(channels[record.id] || '')))
watch(usedChannels, channels => { for (const channel of Object.keys(paymentReady)) if (!channels.includes(channel)) delete paymentReady[channel] })

function discardPreviews() {
  records.value = records.value.filter(record => record.state !== 'preview' || uncertain.has(record.id))
  confirmed.value = false
}
function syncBundleSets(lineKey: string) {
  const sets = Math.floor(Number(bundleSets[lineKey] || 0))
  if (!Number.isFinite(sets) || sets < 1) return
  for (const line of eligible.value) {
    if (line.line_key !== lineKey || !line.is_bundle) continue
    const key = reqKey(line.line_key, line.component_key)
    quantities[key] = Math.max(1, sets * Math.max(1, line.unit_quantity || 1))
    if (!selected.value.includes(key)) selected.value = [...selected.value, key]
  }
}
watch([selected, quantities, addressSelection], discardPreviews, { deep: true })
watch(channels, () => { confirmed.value = false }, { deep: true })
async function load() {
  const fresh = await batchPurchaseOptions(props.orderId)
  const ids = new Set(fresh.records.map(record => record.id))
  records.value = [...records.value.filter(record => !ids.has(record.id) && (record.state === 'preview' || uncertain.has(record.id))), ...fresh.records]
  fresh.records.forEach(record => uncertain.delete(record.id))
  data.value = fresh
  fresh.lines.forEach(line => {
    const key = reqKey(line.line_key, line.component_key)
    quantities[key] ??= Math.max(1, line.options.remaining_quantity)
    if (line.is_bundle) bundleSets[line.line_key] ??= Math.max(1, line.line_quantity || 1)
  })
}
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''
  try { await action() }
  catch (exc) { error.value = exc instanceof Error ? exc.message : '采购操作失败，请刷新后核对' }
  finally { busy.value = false }
}
async function preview() {
  const address = warehouseRequired.value
    ? (warehouse.value?.receiving_revision ? { receiving_revision: warehouse.value.receiving_revision } : null)
    : addressSelection.value
  if (!address) return
  await run(async () => {
    const items = selected.value.map(key => {
      const line = eligible.value.find(row => reqKey(row.line_key, row.component_key) === key)!
      return {
        line_key: line.line_key,
        ...(line.component_key ? { component_key: line.component_key } : {}),
        candidate_id: line.options.candidates[0]!.id,
        quantity: quantities[key]!,
      }
    })
    const groups = await previewBatchPurchase({ order_id: props.orderId, ...address, items })
    discardPreviews()
    records.value = [...groups, ...records.value]
    groups.forEach(record => { channels[record.id] = record.preview.pay_channels[0] || '' })
  })
}
function replace(record: SelfPurchaseRecord) {
  records.value = records.value.map(old => old.id === record.id ? record : old)
}
async function submit() {
  if (!canSubmit.value) return
  await run(async () => {
    const pending = [...drafts.value]
    confirmed.value = false
    for (const record of pending) {
      uncertain.add(record.id)
      try {
        const updated = await createSelfPurchase(record.id, channels[record.id]!)
        replace(updated)
        uncertain.delete(record.id)
        emit('updated')
        if (updated.state === 'created' && !['succeeded','settled'].includes(updated.payment?.state || '')) {
          error.value = '本组支付尚未确认，已暂停后续分组，请核对支付结果。'
          break
        }
      } catch (exc) {
        error.value = `${exc instanceof Error ? exc.message : '未收到提交回执'}；已暂停后续分组，请查询原请求。`
        break
      }
    }
    await load()
  })
}
async function reconcile(record: SelfPurchaseRecord) {
  await run(async () => {
    replace(await reconcileSelfPurchase(record.id))
    uncertain.delete(record.id)
    emit('updated')
    await load()
  })
}
async function pay(record: SelfPurchaseRecord) {
  await run(async () => {
    uncertain.add(record.id)
    replace(await paySelfPurchase(record.id, record.preview.total_fen))
    uncertain.delete(record.id)
    emit('updated')
  })
}
onMounted(() => run(load))
</script>

<template>
  <section class="order-ui space-y-5" aria-label="1688 批量采购" data-testid="batch-purchase-workspace">
    <header class="page-header-sticky flex flex-wrap items-center justify-between gap-3 border-b border-accent-200/90 !pb-3 dark:border-dark-700">
      <div class="flex items-center gap-3">
        <button
          type="button"
          class="btn btn-outline !min-h-10 shrink-0 !rounded-xl !px-3 !py-1.5 text-sm"
          :disabled="busy"
          @click="emit('close')"
        >
          <PhArrowLeft :size="15" aria-hidden="true" />返回订单详情
        </button>
        <span class="h-5 w-px shrink-0 bg-accent-200 dark:bg-dark-700" aria-hidden="true" />
        <h2 class="text-base font-bold text-accent-950 dark:text-white">1688 批量采购</h2>
      </div>
      <button type="button" class="btn btn-outline !min-h-10 !rounded-xl !px-3 !py-1.5 text-sm" :disabled="busy" @click="run(load)">
        刷新采购记录
      </button>
    </header>
    <div class="detail-card space-y-5">
      <p v-if="error" role="alert" class="text-sm text-red-600">{{ error }}</p>
      <p v-if="busy" role="status" class="text-sm">正在处理，请稍候…</p>
      <section v-if="warehouseRequired && warehouse?.receiving_address" class="rounded-lg bg-accent-50 p-3 text-sm dark:bg-dark-800" aria-label="统一收货仓">
        <b>{{ warehouse.warehouse_name }}</b>
        <p>{{ warehouse.receiving_address.fullName }} · {{ warehouse.receiving_address.mobile || warehouse.receiving_address.phone }}</p>
        <p>{{ [warehouse.receiving_address.provinceText, warehouse.receiving_address.cityText, warehouse.receiving_address.areaText, warehouse.receiving_address.townText, warehouse.receiving_address.address].filter(Boolean).join(' ') }}</p>
      </section>
      <section v-else-if="data && !warehouseRequired" class="rounded-lg border border-accent-200 bg-accent-50/60 p-3 text-sm dark:border-dark-700 dark:bg-dark-800/60" aria-label="1688 收货地址" data-testid="batch-address-picker">
        <AlibabaPurchaseAddressPicker :order-id="orderId" line-key="" :disabled="busy" @change="addressSelection = $event" />
      </section>
      <fieldset v-if="data" :disabled="busy" class="space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h4 class="font-semibold">选择采购商品</h4>
          <button class="btn btn-outline" :disabled="!eligible.length || eligible.length > MAX_BATCH_ITEMS" @click="selected = eligible.map(line => reqKey(line.line_key, line.component_key))">全选可采购商品</button>
        </div>
        <p v-if="data.lines.length > MAX_BATCH_ITEMS" class="text-sm">每次最多选择 {{ MAX_BATCH_ITEMS }} 项采购明细，请分批采购。</p>
        <div
          v-for="group in bundleLineGroups"
          :key="group.lineKey"
          class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-primary-200 bg-primary-50/50 px-3 py-2 text-xs dark:border-primary-500/30 dark:bg-primary-500/10"
        >
          <span class="font-medium text-primary-900 dark:text-primary-200">组合 SKU：{{ group.sku || group.title }}（订单 {{ group.lineQuantity }} 套 · {{ group.keys.length }} 个子件）</span>
          <span class="flex items-center gap-1.5">
            <label class="inline-flex items-center gap-1">
              套数
              <input v-model.number="bundleSets[group.lineKey]" type="number" min="1" step="1" class="input h-7 w-16 !px-2 !py-0 text-xs" :aria-label="`${group.sku} 按套数同步`" />
            </label>
            <button type="button" class="btn btn-outline !min-h-7 !px-2 !py-0.5 text-xs" @click="syncBundleSets(group.lineKey)">按套数同步</button>
          </span>
        </div>
        <div v-for="line in data.lines" :key="reqKey(line.line_key, line.component_key)" class="flex items-start gap-3 rounded-lg border border-accent-200 p-3 dark:border-dark-600">
          <input v-model="selected" :value="reqKey(line.line_key, line.component_key)" type="checkbox" :aria-label="line.component_key ? `采购 ${line.sku} ${line.options.candidates[0]?.specification || line.component_key}` : `采购 ${line.sku}`" :disabled="!eligible.includes(line)" class="mt-1" />
          <div class="min-w-0 flex-1 text-sm">
            <div class="flex flex-wrap items-center gap-1.5">
              <b>{{ line.title }}</b>
              <span v-if="line.is_bundle" class="rounded bg-primary-50 px-1.5 py-0.5 text-caption font-semibold text-primary-700 dark:bg-primary-500/15 dark:text-primary-300">组合子件 · 每套×{{ line.unit_quantity || 1 }}</span>
            </div>
            <p>{{ line.sku }} · {{ line.options.candidates[0]?.specification }}</p>
            <p>{{ line.supplier || '供应商以预览分组为准' }}</p>
            <p v-if="line.options.blocked_reason" class="text-amber-700">{{ line.options.blocked_reason }}</p>
            <p v-else-if="!eligible.includes(line)" class="text-amber-700">有待核验采购，请先查询原订单。</p>
          </div>
          <label class="text-sm">数量
            <input v-model.number="quantities[reqKey(line.line_key, line.component_key)]" type="number" min="1" step="1" class="input w-20" :aria-label="line.component_key ? `${line.sku} ${line.options.candidates[0]?.specification || line.component_key} 采购数量` : `${line.sku} 采购数量`" :disabled="!eligible.includes(line)" />
            <span class="block text-xs">还需 {{ line.options.remaining_quantity }} 件</span>
          </label>
        </div>
        <button class="btn btn-outline" :disabled="!validSelection || !hasAddress" @click="preview">按供应商预览</button>
      </fieldset>
      <section v-for="record in records" :key="record.id" class="space-y-3 rounded-lg border border-accent-200 p-4 dark:border-dark-600" :aria-label="`采购分组 ${record.preview.supplier}`">
        <div class="flex justify-between gap-3"><b>{{ record.preview.supplier }}</b><span>{{ uncertain.has(record.id) ? '回执待核验' : labels[record.state] || record.state }}</span></div>
        <ul class="space-y-1 text-sm"><li v-for="item in record.preview.items" :key="reqKey(item.line_key, item.component_key)">{{ item.title }} · {{ item.candidate.specification }} × {{ item.quantity }}</li></ul>
        <p class="text-sm">商品 {{ money(record.preview.goods_fen) }} + 运费 {{ money(record.preview.shipping_fen) }} = <b>{{ money(record.preview.total_fen) }}</b></p>
        <p class="text-xs">收货：{{ record.preview.recipient }} · {{ record.preview.address }}</p>
        <p v-if="record.message && !record.payment" role="status" class="text-sm">{{ record.message }}</p>
        <p v-for="number in record.order_numbers" :key="number" class="text-sm">采购单号：{{ number }}</p>
        <p v-if="record.purchase_record_id" class="text-sm text-green-700">已回填对应 SKU；发货后可刷新采购进度获取运单。</p>
        <AlibabaPurchasePayment :record="record" :disabled="busy || uncertain.has(record.id)" @pay="pay(record)" />
        <label v-if="record.state === 'preview' && !uncertain.has(record.id)" class="block text-sm">支付渠道
          <select v-model="channels[record.id]" :disabled="busy" class="input" :aria-label="`${record.preview.supplier} 支付渠道`"><option v-for="channel in record.preview.pay_channels" :key="channel" :value="channel">{{ paymentLabels[channel] || channel }}</option></select>
        </label>
        <div class="flex flex-wrap gap-2">
          <button v-if="['submitting','unknown','created','closed'].includes(record.state) || uncertain.has(record.id)" class="btn btn-outline" :disabled="busy" @click="reconcile(record)">查询原订单</button>
          <button v-if="record.state === 'created' && !['submitting','unknown','succeeded','settled'].includes(record.payment?.state || '')" class="btn btn-outline" :disabled="busy || uncertain.has(record.id)" @click="run(async () => { cashier[record.id] = await selfPurchaseCashier(record.id) })">获取收银台链接</button>
          <a v-if="cashier[record.id]" :href="cashier[record.id]" target="_blank" rel="noopener noreferrer" class="btn btn-outline">打开 1688 收银台</a>
        </div>
      </section>
      <section v-if="drafts.length" class="space-y-3" aria-label="批量提交确认">
        <p>本次 {{ drafts.length }} 个采购分组，预览合计 <b>{{ money(total) }}</b>。</p>
        <AlibabaPaymentAgreement v-for="channel in usedChannels" :key="channel" :channel="channel" :disabled="busy" @ready="paymentReady[channel] = $event" />
        <p v-if="alipayTotal" class="text-sm">支付宝免密将直接扣款 {{ money(alipayTotal) }}。</p>
        <p class="text-sm">分组依次创建采购订单并按所选渠道免密支付：支付宝直接扣款；先采后付使用额度。支付结果待确认时暂停后续分组。</p>
        <label class="flex gap-2 text-sm"><input v-model="confirmed" type="checkbox" :disabled="busy" aria-label="确认批量采购" />已核对商品、数量、收货仓及金额，确认创建采购订单并按各组所选渠道免密支付。</label>
        <button class="btn btn-primary" :disabled="!canSubmit" @click="submit">确认批量创建并支付</button>
      </section>
    </div>
  </section>
</template>
