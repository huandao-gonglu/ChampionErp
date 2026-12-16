<script setup lang="ts">
import {
  PhBrowsers, PhCaretDoubleLeft, PhCaretDoubleRight, PhFileText, PhGearSix, PhGridFour, PhKey,
  PhListBullets, PhPackage, PhReceipt, PhShoppingCart, PhTray, PhUser,
} from '@phosphor-icons/vue'
import { computed, type Component } from 'vue'
import { APP_LOGO, APP_NAME, APP_VERSION } from '@/constants/branding'
import type { WorkflowNavBadge, WorkflowNavItem } from '@/constants/navigation'

const props = defineProps<{
  items: WorkflowNavItem[]
  activeKey: string
  collapsed?: boolean
  badges?: Partial<Record<string, WorkflowNavBadge>>
}>()

function badgeToneClass(tone?: WorkflowNavBadge['tone']) {
  if (tone === 'warning') return 'bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-300'
  if (tone === 'info') return 'bg-blue-100 text-blue-700 dark:bg-blue-500/20 dark:text-blue-300'
  if (tone === 'danger') return 'bg-rose-100 text-rose-700 dark:bg-rose-500/20 dark:text-rose-300'
  return 'bg-accent-100 text-accent-600 dark:bg-dark-800 dark:text-accent-300'
}

function badgeDotClass(tone?: WorkflowNavBadge['tone']) {
  if (tone === 'warning') return 'bg-amber-500 animate-pulse'
  if (tone === 'info') return 'bg-blue-500 animate-pulse'
  if (tone === 'danger') return 'bg-rose-500'
  return 'bg-accent-400'
}

const emit = defineEmits<{
  navigate: [key: string]
  toggleCollapse: []
}>()
const groups = computed(() => [
  { label: '工作区导航', items: props.items.filter(item => !item.group), settings: false },
  { label: '账号和设置', items: props.items.filter(item => item.group === 'settings'), settings: true },
])
const navigationIcons: Partial<Record<string, Component>> = {
  dashboard: PhGridFour,
  orders: PhReceipt,
  collect: PhListBullets,
  library: PhTray,
  drafts: PhFileText,
  publish: PhBrowsers,
  onlineProducts: PhPackage,
  directPurchase: PhShoppingCart,
  auth: PhKey,
  account: PhUser,
  systemSettings: PhGearSix,
}
</script>

<template>
  <aside class="workspace-sidebar" :class="{ 'workspace-sidebar--collapsed': props.collapsed }">
    <div class="flex h-20 shrink-0 items-center gap-3 border-b border-accent-200 px-4 dark:border-dark-700" :class="{ 'justify-center !px-0': props.collapsed }">
      <div class="flex size-9 shrink-0 items-center justify-center rounded-xl bg-white p-1.5 shadow-sm">
        <img :src="APP_LOGO" :alt="props.collapsed ? APP_NAME : ''" class="size-full" />
      </div>
      <div v-if="!props.collapsed" class="min-w-0">
        <p class="truncate text-base font-bold text-accent-950 dark:text-white">{{ APP_NAME }}</p>
        <span class="rounded-md text-xs font-medium tabular-nums text-accent-500">{{ APP_VERSION }}</span>
      </div>
    </div>

    <div class="min-h-0 flex-1 overflow-y-auto overscroll-contain px-2.5 py-2">
      <nav
        v-for="group in groups"
        :key="group.label"
        class="space-y-1"
        :class="{ 'mt-3 border-t border-accent-200 pt-3 dark:border-dark-700': group.settings }"
        :aria-label="group.label"
      >
        <button
          v-for="item in group.items"
          :key="item.key"
          type="button"
          class="sidebar-item relative"
          :aria-current="item.key === props.activeKey ? 'page' : undefined"
          :aria-label="item.title"
          :title="props.collapsed || group.settings ? item.title : undefined"
          :disabled="item.disabled"
          @click="emit('navigate', item.key)"
        >
          <component :is="navigationIcons[item.key] || PhListBullets" aria-hidden="true" :size="18" class="shrink-0" />
          <span v-if="!props.collapsed" class="min-w-0 flex-1 truncate">{{ item.title }}</span>
          <span
            v-if="!props.collapsed && props.badges?.[item.key]"
            data-testid="sidebar-nav-badge"
            class="shrink-0 rounded-sm px-1.5 py-0.5 text-caption font-semibold tabular-nums"
            :class="badgeToneClass(props.badges[item.key]?.tone)"
          >
            {{ props.badges[item.key]?.text }}
          </span>
          <span
            v-else-if="props.collapsed && props.badges?.[item.key]"
            class="absolute right-2.5 top-2 size-1.5 rounded-full"
            :class="badgeDotClass(props.badges[item.key]?.tone)"
            aria-hidden="true"
          />
        </button>
        <button
          v-if="group.settings"
          type="button"
          class="sidebar-item"
          :aria-label="props.collapsed ? '展开导航' : '收起导航'"
          :title="props.collapsed ? '展开导航' : '收起导航'"
          :aria-expanded="!props.collapsed"
          @click="emit('toggleCollapse')"
        >
          <component :is="props.collapsed ? PhCaretDoubleRight : PhCaretDoubleLeft" aria-hidden="true" :size="18" class="shrink-0" />
          <span v-if="!props.collapsed">收起</span>
        </button>
      </nav>
    </div>
    <!-- 为全局 AI 入口留出固定空间，导航较长时单独滚动。 -->
    <div class="h-16 shrink-0" aria-hidden="true" />
  </aside>
</template>

<style scoped>
.workspace-sidebar {
  inline-size: 13rem;
  block-size: 100dvh;
  @apply flex flex-col border-r border-accent-200 bg-white text-accent-700 dark:border-dark-700 dark:bg-dark-900 dark:text-accent-200;
}
.workspace-sidebar--collapsed {
  inline-size: 4rem;
}
.sidebar-item {
  @apply flex min-h-10 w-full items-center gap-3 rounded-lg border-l-[3px] border-transparent px-3 text-left text-sm font-medium hover:bg-accent-100 hover:text-accent-950 focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary-500 disabled:opacity-50 dark:hover:bg-white/5 dark:hover:text-white;
}
.sidebar-item[aria-current='page'] {
  @apply border-primary-600 bg-primary-50 font-semibold dark:border-primary-400 text-primary-700 dark:bg-primary-500/10 dark:text-primary-300;
}
.workspace-sidebar--collapsed .sidebar-item {
  @apply justify-center gap-0 px-0 pr-[3px];
}
</style>
