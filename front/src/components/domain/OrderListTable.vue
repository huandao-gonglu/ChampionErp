<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { orderPlatformNames, ORDER_PAGE_SIZE } from '@/types/orders'
import type { OrdersPage } from '@/types/orders'
import OrderThumbnail from './OrderThumbnail.vue'
import OrderProgressHint from './OrderProgressHint.vue'
import WorkspaceTable from '@/components/shared/WorkspaceTable.vue'
import { orderProgressHint } from './orderProgressHint'
import {
  amountLabel,
  deadline,
  money,
  platformStatusLabel,
  platformStatusNote,
  orderProcessingProgress,
  stateTone,
} from './orderPresentation'
const props = defineProps<{ position?: { top: number }; page: OrdersPage; offset: number; now: number; error: string }>()
defineEmits<{ page: [offset: number] }>()
const route = useRoute()
const table = ref<InstanceType<typeof WorkspaceTable>>()
function restore() { if (!route.query.order) table.value?.restoreScroll() }
onMounted(restore)
watch([() => props.page, () => route.query.order], restore, { flush: 'post' })
const currentPage = computed(() => Math.floor(props.offset / ORDER_PAGE_SIZE) + 1)
const rows = computed(() => props.page.items.map(order => {
  const progress = orderProcessingProgress(order)
  return { order, progress, hint: orderProgressHint(order, progress) }
}))
const pageCount = computed(() => Math.max(1, Math.ceil(props.page.total / ORDER_PAGE_SIZE)))
</script>
<template>
  <WorkspaceTable
    ref="table" :position="position" sticky-header
    min-width="1040px"
    :empty="!page.items.length"
    table-class="order-table"
  >
    <template #colgroup>
      <col />
      <col style="width: 112px" />
      <col style="width: 100px" />
      <col style="width: 148px" />
      <col style="width: 204px" />
      <col style="width: 140px" />
      <col style="width: 84px" />
    </template>
    <template #head>
      <tr>
        <th>订单 / 商品</th>
        <th>平台 / 履约</th>
        <th class="order-numeric">金额</th>
        <th>平台状态</th>
        <th>ERP 处理进度</th>
        <th>发货日期 / 截止</th>
        <th class="text-right">操作</th>
      </tr>
    </template>

    <tr
      v-for="{ order, progress, hint } in rows"
      :key="order.id" :data-row-key="order.id"
      :class="{ 'order-row-active': route.query.order === order.id }"
      :data-active="route.query.order === order.id || undefined"
    >
      <td>
        <div class="order-product-cell">
          <OrderThumbnail :src="order.items[0]?.image_url" :title="order.items[0]?.title || order.title || '商品'" />
          <div class="order-product-copy">
            <div class="order-item-meta">
              <span>{{ order.order_id }}</span><span class="order-muted" :title="order.items.map((item) => item.sku).join(' / ')">{{
                order.items.length > 1
                  ? `${order.items.length} 个 SKU`
                  : order.items[0]?.sku || 'SKU 未提供'
              }}
                ·
                {{ order.items.reduce((n, item) => n + item.quantity, 0) }}
                件</span>
            </div>
            <p class="order-title" :title="order.title">
              {{ order.title || '暂无商品标题' }}
            </p>
          </div>
        </div>
      </td>
      <td>
        <p class="order-cell-primary">{{ orderPlatformNames[order.platform] }}</p>
        <p class="order-muted" :title="order.shop_name || order.account_id">{{ order.shop_name || order.account_id }}</p>
        <p class="order-muted">{{ order.delivery?.fulfillment_model || order.fulfillment || '未提供' }}</p>
      </td>
      <td class="order-numeric" :title="amountLabel(order, order.platform)">
        <p class="order-money">{{ money(order.amount) }}</p>
        <p class="order-muted">{{ order.currency }}</p>
      </td>
      <td>
        <span
          class="order-badge"
          :data-tone="stateTone(order.state)"
          :title="`${order.status} ${order.shipping_status}`"
        >{{ platformStatusLabel(order) }}</span>
        <p class="order-muted" :title="platformStatusNote(order)">来自平台同步</p>
      </td>
      <td>
        <OrderProgressHint v-slot="{ describedBy }" :content="hint">
          <RouterLink
            class="order-badge order-progress-link"
            :aria-describedby="describedBy"
            :data-tone="progress.tone"
            :aria-label="`订单 ${order.order_id}：${progress.label}，进入${progress.target === 'fulfillment' ? '跨境履约' : '商品与采购'}`"
            :to="{ path: '/', query: { ...route.query, tab: 'orders', order: order.id, orderTab: progress.target } }"
          >
            {{ progress.label }}
          </RouterLink>
        </OrderProgressHint>
        <p class="order-muted" :title="progress.source">{{ progress.source }}</p>
      </td>
      <td>
        <template v-if="order.state === 'pending_shipment'">
          <p
            class="order-cell-primary"
            :class="{
              'order-urgent': deadline(order.shipment_deadline, now).urgent,
            }"
          >
            {{ deadline(order.shipment_deadline, now).text }}
          </p>
          <p class="order-muted">
            {{ deadline(order.shipment_deadline, now).note }}
          </p>
        </template><span v-else class="order-muted">—</span>
      </td>
      <td class="text-right">
        <div class="ws-table-actions">
          <RouterLink
            class="ws-row-btn ws-row-btn--primary no-underline"
            :aria-label="`查看订单 ${order.order_id}`"
            :to="{
              path: '/',
              query: { ...route.query, tab: 'orders', order: order.id, orderTab: undefined },
            }"
          >
            详情
          </RouterLink>
        </div>
      </td>
    </tr>

    <template #empty>
      <p class="order-empty order-muted">
        {{ error ? '订单读取失败，请刷新重试。' : '没有符合条件的订单，可调整筛选或同步订单。' }}
      </p>
    </template>

    <template #footer>
      <span class="order-muted">显示 {{ page.total ? offset + 1 : 0 }}–{{ offset + page.items.length }} 条，共
        {{ page.total }} 个订单</span>
      <div class="flex items-center gap-1.5">
        <span class="order-muted px-1 tabular-nums">{{ currentPage }} / {{ pageCount }}</span><button
          type="button"
          class="ws-row-btn"
          :disabled="offset === 0"
          @click="$emit('page', Math.max(0, offset - ORDER_PAGE_SIZE))"
        >
          上一页
        </button><button
          type="button"
          class="ws-row-btn"
          :disabled="offset + ORDER_PAGE_SIZE >= page.total"
          @click="$emit('page', offset + ORDER_PAGE_SIZE)"
        >
          下一页
        </button>
      </div>
    </template>
  </WorkspaceTable>
</template>
<style scoped>
.order-progress-link { cursor: pointer; }
.order-progress-link:hover { text-decoration: underline; text-underline-offset: 3px; }
:deep(.order-table) p {
  margin: 0;
  line-height: 1.42;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.order-item-meta {
  display: flex;
  align-items: baseline;
  gap: 8px;
  line-height: 1.5;
  font-size: 0.6875rem;
}
.order-product-cell { display: flex; align-items: center; gap: 8px; }
.order-product-copy { min-width: 0; flex: 1; }
.order-item-meta span {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.order-title {
  font-weight: 500;
}
.order-numeric {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.order-money {
  font-weight: 600;
}
:deep(.order-table) .order-badge {
  min-width: 0;
  display: inline-flex;
  align-items: center;
  min-height: 20px;
  padding: 1px 7px;
  font-size: 0.6875rem;
  line-height: 1.45;
  vertical-align: top;
}
:deep(.order-table) td > p.order-muted { margin-top: 2px; font-size: 0.6875rem; line-height: 1.45; }
:deep(.order-table) p.order-cell-primary,
:deep(.order-table) p.order-money { font-size: 0.75rem; line-height: 1.5; }
:deep(.order-table) p.order-title { margin-top: 2px; font-size: 0.75rem; line-height: 1.42; }
.order-item-meta > span:first-child { flex-shrink: 0; font-size: 0.75rem; font-weight: 600; }
.order-urgent {
  color: var(--order-warning);
}
.order-empty {
  padding: 48px 16px;
  text-align: center;
}
</style>
