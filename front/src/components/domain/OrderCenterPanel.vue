<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useOrderNotificationsStore } from '@/stores/orderNotifications'
import { orderStateNames } from '@/types/orders'
import ToolbarPopover from '@/components/layout/ToolbarPopover.vue'
import WorkspacePage from '@/components/layout/WorkspacePage.vue'
import OrderCenterFilters from './OrderCenterFilters.vue'
import OrderDetailPanel from './OrderDetailPanel.vue'
import OrderListTable from './OrderListTable.vue'
import OrderNotificationsDrawer from './OrderNotificationsDrawer.vue'
import type { OrderDetailTab } from './orderPresentation'
import './orderCenter.css'
const store = useOrderNotificationsStore()
const route = useRoute()
const router = useRouter()
const notificationsOpen = ref(false)
const now = ref(Date.now())
let clock: ReturnType<typeof setInterval> | undefined
const tabs = computed(() => [
  {
    key: '',
    label: '全部',
    count: Object.values(store.page.counts).reduce((a, b) => a + (b || 0), 0),
  },
  ...Object.entries(orderStateNames).map(([key, label]) => ({
    key,
    label: key === 'unknown' ? '待确认' : label,
    count: store.page.counts[key as keyof typeof orderStateNames] || 0,
  })),
])
const syncing = computed(() =>
  (store.page.sync_status || []).some(
    (event) =>
      ['queued', 'running'].includes(event.status) &&
      (!store.platform || event.platform === store.platform)
  )
)
const locationError = ref('')
function closeDetail() {
  const query = { ...route.query }
  delete query.order
  delete query.orderTab
  void router.replace({ query })
}
function changeDetailTab(tab: OrderDetailTab) {
  void router.replace({ query: { ...route.query, orderTab: tab } })
}
onMounted(() => {
  store.listActive = true
  void store.refresh()
  clock = setInterval(() => {
    now.value = Date.now()
  }, 60_000)
})
onBeforeUnmount(() => {
  store.listActive = false
  clearInterval(clock)
})
</script>
<template>
  <section class="order-ui order-center" aria-label="订单中心">
    <WorkspacePage v-show="!route.query.order">
      <template #header>
        <OrderCenterFilters>
          <template #actions>
            <div class="order-actions">
              <span v-if="store.lastCheckedAt" class="order-muted">最近刷新
                {{
                  new Date(store.lastCheckedAt).toLocaleTimeString('zh-CN', {
                    hour: '2-digit',
                    minute: '2-digit',
                    hour12: false,
                  })
                }}</span>
              <button class="order-button" @click="notificationsOpen = true">
                通知 {{ store.summary.unread || 0 }}
              </button>
              <button
                class="order-button order-primary"
                :disabled="store.busy || syncing"
                @click="store.command('sync', { platform: store.platform })"
              >
                {{ syncing ? '同步中…' : store.busy ? '提交中…' : '同步订单' }}
              </button>
              <ToolbarPopover v-slot="{ close }" label="更多" :width="196">
                <div class="order-more-menu">
                  <button type="button" @click="close(); store.refresh()">刷新列表</button>
                  <button type="button" :disabled="store.desktopEnabled" @click="close(); store.enableDesktop()">
                    {{ store.desktopEnabled ? '桌面提醒已开启' : '开启桌面提醒' }}
                  </button>
                  <button type="button" @click="close(); notificationsOpen = true">通知与同步记录</button>
                  <RouterLink :to="{ path: '/', query: { tab: 'auth' } }" @click="close()">平台授权与设置</RouterLink>
                </div>
              </ToolbarPopover>
            </div>
          </template>
          <template #tabs>
            <nav class="list-tabs" aria-label="平台订单状态">
              <button
                v-for="tab in tabs"
                :key="tab.key"
                :aria-current="store.state === tab.key ? 'page' : undefined"
                :class="{ active: store.state === tab.key }"
                @click="store.filter(store.platform, tab.key)"
              >
                {{ tab.label }} <span class="tab-badge">{{ tab.count }}</span>
              </button>
            </nav>
          </template>
        </OrderCenterFilters>
        <p v-if="locationError" role="alert" class="order-error">{{ locationError }}</p>
        <p v-if="store.commandError || store.error" role="alert" class="order-error">{{ store.commandError || store.error }}</p>
      </template>
      <OrderListTable
        :page="store.page"
        :position="store.position"
        :offset="store.offset"
        :now="now"
        :error="store.error"
        @page="store.filter(store.platform, store.state, $event)"
      />
    </WorkspacePage>
    <OrderDetailPanel
      v-if="route.query.order"
      :key="String(route.query.order)"
      :order-id="String(route.query.order)"
      :tab="route.query.orderTab === 'fulfillment' ? 'fulfillment' : 'procurement'"
      @tab-change="changeDetailTab"
      @unavailable="locationError = '订单已失效或无权访问。'; closeDetail()"
      @back="closeDetail"
      @updated="store.refresh"
    />
    <OrderNotificationsDrawer :open="notificationsOpen" @close="notificationsOpen = false" />
  </section>
</template>
<style scoped>
.order-center {
  background: var(--order-bg);
  display: flex; flex: 1; flex-direction: column; min-height: 0;
}
.order-actions .order-button { min-height: 40px; }
.order-more-menu > * {
  display: block;
  width: 100%;
  text-align: left;
  padding: 9px 12px;
}
.order-more-menu > *:hover {
  background: var(--order-soft);
}
</style>
