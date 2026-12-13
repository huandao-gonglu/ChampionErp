<script setup lang="ts">
import WorkspacePage from '@/components/layout/WorkspacePage.vue'
import { focusTab, tabState } from '@/utils/tabNavigation'
import { PhArrowLeft, PhArrowsClockwise, PhWarningCircle, PhX } from '@phosphor-icons/vue'

export type DraftWorkspaceTab = 'text' | 'images' | 'category' | 'skus' | 'pricing' | 'precheck'

const props = defineProps<{
  activeTab: DraftWorkspaceTab
  draftTitle: string
  draftId: string
  videoEnabled?: boolean
  syncMessage?: string
  errorMessage?: string
  refreshing?: boolean
  reloadDisabled?: boolean
  editingDisabled?: boolean
}>()

const emit = defineEmits<{
  updateActiveTab: [tab: DraftWorkspaceTab]
  close: []
  reload: []
  dismissError: []
}>()

const tabs: Array<{ key: DraftWorkspaceTab; label: string; summary: string }> = [
  { key: 'text', label: '编辑文本', summary: '标题和商品描述' },
  { key: 'images', label: '编辑图片', summary: '共用素材和 SKU 专属素材' },
  { key: 'category', label: '类目/属性', summary: '类目与必填属性' },
  { key: 'skus', label: 'SKU', summary: '选品、规格和销售设置' },
  { key: 'pricing', label: '核价', summary: '成本、运费和利润' },
  { key: 'precheck', label: '发布预检', summary: '校验与发布准备' },
]
</script>

<template>
  <WorkspacePage mode="document">
    <!-- 吸顶工作台顶栏：与页面级 PageHeader 对齐同一右上角坐标，保存按钮固定在最右侧 -->
    <template #header>
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex min-w-0 flex-1 basis-64 items-center gap-3">
          <button
            type="button"
            class="btn btn-outline !min-h-10 shrink-0 !rounded-xl !px-3 !py-1.5 text-sm"
            @click="emit('close')"
          >
            <PhArrowLeft :size="15" aria-hidden="true" />返回草稿箱
          </button>
          <span class="h-5 w-px shrink-0 bg-accent-200 dark:bg-dark-700" aria-hidden="true" />
          <div class="min-w-0 flex-1">
            <h2 class="truncate text-base font-bold text-accent-950 dark:text-white" :title="props.draftTitle">
              {{ props.draftTitle || '草稿编辑' }}
            </h2>
            <p v-if="props.draftId" class="truncate font-mono text-caption text-accent-500 dark:text-accent-400">
              {{ props.draftId }}
            </p>
          </div>
        </div>
        <div class="ml-auto flex shrink-0 flex-wrap items-center justify-end gap-2">
          <slot name="secondary-actions" />
          <button
            v-if="!props.syncMessage"
            type="button"
            class="btn btn-outline !min-h-10 !rounded-xl !px-3 !py-1.5 text-sm"
            :disabled="props.refreshing || props.reloadDisabled || !props.draftId"
            @click="emit('reload')"
          >
            <PhArrowsClockwise :size="15" :class="{ 'animate-spin': props.refreshing }" aria-hidden="true" />{{ props.refreshing ? '正在加载…' : '重新加载最新数据' }}
          </button>
          <slot name="actions" />
        </div>
      </div>

      <div
        v-if="props.syncMessage"
        role="alert"
        class="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200"
      >
        <p class="min-w-0 flex-1">{{ props.syncMessage }}</p>
        <button
          type="button"
          class="btn btn-outline !min-h-8 shrink-0 !rounded-lg !px-3 !py-1 text-xs"
          :disabled="props.refreshing || props.reloadDisabled || !props.draftId"
          @click="emit('reload')"
        >
          {{ props.refreshing ? '正在加载…' : '重新加载最新数据' }}
        </button>
      </div>

      <nav class="list-tabs mt-2 !mb-0" role="tablist" aria-label="草稿编辑功能" @keydown="focusTab">
        <button
          v-for="tab in tabs"
          :key="tab.key"
          type="button"
          :title="tab.summary"
          role="tab"
          v-bind="tabState(props.activeTab === tab.key)"
          @click="emit('updateActiveTab', tab.key)"
        >
          {{ tab.key === 'images' && videoEnabled ? '图片与视频' : tab.label }}
        </button>
      </nav>
    </template>

    <div
      v-if="props.errorMessage"
      role="alert"
      class="flex items-start justify-between gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2 text-sm font-medium text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200"
    >
      <div class="flex min-w-0 items-start gap-2">
        <PhWarningCircle :size="17" weight="fill" class="mt-0.5 shrink-0 text-rose-500 dark:text-rose-400" aria-hidden="true" />
        <span class="min-w-0 break-words">{{ props.errorMessage }}</span>
      </div>
      <button
        type="button"
        aria-label="关闭错误提示"
        class="shrink-0 rounded-md p-0.5 opacity-70 transition hover:opacity-100"
        @click="emit('dismissError')"
      >
        <PhX :size="14" aria-hidden="true" />
      </button>
    </div>

    <div :key="props.activeTab" role="tabpanel" class="min-w-0 rounded-2xl border border-accent-200/90 bg-white p-4 shadow-sm dark:border-dark-700 dark:bg-dark-900 sm:p-5">
      <div :inert="props.editingDisabled && props.activeTab !== 'images' ? true : undefined">
        <slot :name="props.activeTab" />
      </div>
    </div>
  </WorkspacePage>
</template>
