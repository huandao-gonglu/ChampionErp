<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { onClickOutside, useEventListener } from '@vueuse/core'
import { PhCaretDown, PhCheck, PhPackage, PhSlidersHorizontal, PhSparkle, PhTrendUp } from '@phosphor-icons/vue'
import type { AiSkuStrategyMode } from '@/api/aiSkuStrategy'
import WorkspaceHint from '@/components/shared/WorkspaceHint.vue'
import { useAiSkuStrategyStore } from '@/stores/aiSkuStrategy'

const props = defineProps<{ conversationId?: string | null }>()

const store = useAiSkuStrategyStore()
const root = ref<HTMLElement | null>(null)
const open = ref(false)
const saveNotice = ref('')

const options: { mode: AiSkuStrategyMode; label: string; hint: string }[] = [
  { mode: 'as_is', label: '原样上架', hint: '清洗掉不可成交规格后保留原有销售单位，可提示套装机会但不主动创建组合 SKU 或取消正常单件。' },
  { mode: 'value_first', label: '性价比优先', hint: '按用途和规格比较原装与组合装，考虑起订量和运费，优先选择平均单件售价最低的可行方案。保留有独立需求的小包装，说明各档加价和节省幅度。' },
  { mode: 'profit_first', label: '利润优先', hint: '允许精简完全重复规格并设计组合 SKU，在合理购买范围内优先选择单件利润最高的可行方案，同分取件数少者。' },
  { mode: 'custom', label: '自定义', hint: '用自然语言描述适用商品、组合方式与目标；未涉及的部分沿用原样上架。' },
]

const current = computed(() => store.selectionFor(props.conversationId))
const label = computed(() => options.find(opt => opt.mode === current.value.mode)?.label || '原样上架')
const isDefault = computed(() => store.matchesDefault(props.conversationId))

const triggerColorClass = computed(() => (
  current.value.mode === 'value_first'
    ? 'text-emerald-700 dark:text-emerald-300'
    : current.value.mode === 'profit_first'
      ? 'text-amber-700 dark:text-amber-300'
      : current.value.mode === 'custom'
        ? 'text-violet-700 dark:text-violet-300'
        : 'text-slate-600 dark:text-accent-200'
))

onClickOutside(root, () => { open.value = false }, { ignore: ['.workspace-hint-panel'] })
onMounted(() => { void store.refresh({ silent: store.loaded }) })
useEventListener(window, 'focus', () => { void store.refresh({ silent: store.loaded }) })

function toggle(): void {
  saveNotice.value = ''
  open.value = !open.value
  if (open.value) void store.refresh({ silent: store.loaded })
}

function choose(mode: AiSkuStrategyMode): void {
  saveNotice.value = ''
  store.setSelection(props.conversationId, { mode })
  if (mode !== 'custom') open.value = false
}

function updateNote(event: Event): void {
  const value = (event.target as HTMLTextAreaElement).value
  store.setSelection(props.conversationId, { mode: 'custom', custom_note: value })
}

async function saveDefault(): Promise<void> {
  saveNotice.value = ''
  const ok = await store.saveAsDefault(props.conversationId)
  if (ok) saveNotice.value = '已设为个人默认策略'
}
</script>

<template>
  <div ref="root" class="relative" @keydown.esc.stop="open = false">
    <button
      type="button"
      class="flex h-9 items-center gap-1.5 rounded-xl px-2 text-xs font-bold hover:bg-slate-100 focus-visible:ring-2 focus-visible:ring-primary-400 dark:hover:bg-dark-700"
      :class="triggerColorClass"
      aria-label="经营策略设置"
      aria-haspopup="menu"
      :aria-expanded="open"
      data-testid="ai-sku-strategy-trigger"
      @click="toggle"
    >
      <PhSparkle v-if="current.mode === 'value_first'" :size="18" />
      <PhTrendUp v-else-if="current.mode === 'profit_first'" :size="18" />
      <PhSlidersHorizontal v-else-if="current.mode === 'custom'" :size="18" />
      <PhPackage v-else :size="18" />
      <span>{{ label }}</span>
      <PhCaretDown :size="12" />
    </button>
    <div
      v-if="open"
      role="menu"
      class="absolute bottom-full left-0 z-30 mb-2 w-60 max-w-[calc(100vw-4rem)] rounded-xl border border-slate-200 bg-white p-1.5 shadow-xl dark:border-dark-600 dark:bg-dark-800"
      data-testid="ai-sku-strategy-menu"
    >
      <div class="px-2.5 pb-1 pt-0.5 text-[11px] font-medium text-slate-400 dark:text-accent-400">
        仅本对话后续消息生效
      </div>
      <div
        v-for="option in options"
        :key="option.mode"
        class="flex items-center gap-1 rounded-lg px-2.5 py-2 hover:bg-slate-100 dark:hover:bg-dark-700"
      >
        <button
          type="button"
          role="menuitemradio"
          :aria-checked="current.mode === option.mode"
          class="flex min-w-0 flex-1 items-center justify-between gap-2 text-left"
          :data-testid="`ai-sku-strategy-${option.mode}`"
          @click="choose(option.mode)"
        >
          <span class="truncate text-sm font-bold text-slate-800 dark:text-white">{{ option.label }}</span>
          <PhCheck v-if="current.mode === option.mode" :size="16" class="shrink-0 text-primary-600" />
        </button>
        <WorkspaceHint :label="`${option.label}说明`" :content="option.hint" />
      </div>
      <div v-if="current.mode === 'custom'" class="px-2 pb-1.5 pt-1">
        <label class="sr-only" for="ai-sku-strategy-custom-note">自定义经营策略说明</label>
        <textarea
          id="ai-sku-strategy-custom-note"
          :value="current.custom_note"
          rows="3"
          maxlength="1000"
          class="input w-full resize-none text-xs"
          placeholder="例如：只做同款 2～4 件装，保留单件供试用"
          data-testid="ai-sku-strategy-custom-note"
          @input="updateNote"
        ></textarea>
      </div>
      <div class="mt-1 border-t border-slate-100 px-2 pt-1.5 dark:border-dark-700">
        <button
          type="button"
          class="w-full rounded-lg px-2 py-1.5 text-center text-xs font-semibold text-primary-700 hover:bg-primary-50 disabled:cursor-default disabled:text-slate-400 disabled:hover:bg-transparent dark:text-primary-300 dark:hover:bg-dark-700 dark:disabled:text-accent-500"
          :disabled="store.saving || isDefault"
          data-testid="ai-sku-strategy-save-default"
          @click="saveDefault"
        >
          {{ store.saving ? '保存中…' : isDefault ? '当前已是默认策略' : '设为我的默认策略' }}
        </button>
        <p v-if="saveNotice" role="status" class="mt-1 text-center text-[11px] text-emerald-600 dark:text-emerald-300">
          {{ saveNotice }}
        </p>
        <p v-if="store.error" role="alert" class="mt-1 text-center text-[11px] text-rose-600 dark:text-rose-300">
          {{ store.error }}
        </p>
      </div>
    </div>
  </div>
</template>
