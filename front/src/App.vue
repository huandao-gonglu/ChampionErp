<script setup lang="ts">
import OrderAlertBanner from '@/components/common/OrderAlertBanner.vue'
import { RouterView } from 'vue-router'
import ChatResumeDialog from '@/components/ai-work/ChatResumeDialog.vue'
import AiWorkFloatingButton from '@/components/common/AiWorkFloatingButton.vue'
import NavigationProgress from '@/components/common/NavigationProgress.vue'
import Toast from '@/components/common/Toast.vue'
import DesktopHandoffNotice from '@/components/common/DesktopHandoffNotice.vue'
import { useAppStore } from '@/stores/app'
import { useSkuOcrStore } from '@/stores/skuOcr'
import { useWorkflowCatalogStore } from '@/stores/workflow/catalog'
import { useAccountStore } from '@/stores/account'
import { onMounted, onUnmounted, watch } from 'vue'
import { refreshOperationAvailability, resetOperationAvailability } from '@/api/operationAvailability'
import { OPERATION_AVAILABILITY_CHANGED } from '@/utils/desktop'
const app = useAppStore()
const account = useAccountStore()
function refresh() {
  if (account.user) void refreshOperationAvailability()
}
const skuOcr = useSkuOcrStore()
const catalog = useWorkflowCatalogStore()
watch(() => account.user?.id, () => {
  skuOcr.reset()
  resetOperationAvailability()
  refresh()
}, { immediate: true })
watch(() => catalog.product, product => {
  if (product.skuItems.some(row => row.image_asset_id)) skuOcr.enqueue(product.productId)
}, { immediate: true })
watch(() => catalog.currentDraftProductContext, context => {
  if (context.skuItems.some(row => row.image_asset_id)) skuOcr.enqueue(context.productId)
}, { immediate: true })
let unsubscribe: (() => void) | undefined
function refreshAfterChange() {
  resetOperationAvailability()
  refresh()
}
onMounted(() => {
  window.addEventListener('focus', refresh)
  window.addEventListener(OPERATION_AVAILABILITY_CHANGED, refreshAfterChange)
  unsubscribe = window.championDesktop?.onConnectionChanged?.(refreshAfterChange)
})
onUnmounted(() => {
  window.removeEventListener('focus', refresh)
  window.removeEventListener(OPERATION_AVAILABILITY_CHANGED, refreshAfterChange)
  unsubscribe?.()
})
</script>

<template>
  <NavigationProgress />
  <RouterView v-slot="{ Component, route }">
    <KeepAlive>
      <component
        :is="Component"
        v-if="route.meta.keepAlive"
        :key="String(route.name)"
      />
    </KeepAlive>
    <component
      :is="Component"
      v-if="!route.meta.keepAlive"
      :key="String(route.name)"
    />
  </RouterView>
  <AiWorkFloatingButton v-if="account.user" :sidebar-width="app.sidebarCollapsed ? 64 : 208" />
  <ChatResumeDialog v-if="account.user" />
  <Toast />
  <DesktopHandoffNotice />
  <OrderAlertBanner v-if="account.user" />
</template>
