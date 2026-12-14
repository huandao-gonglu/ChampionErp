<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useSlots, useTemplateRef } from 'vue'
import { useResizeObserver } from '@vueuse/core'

export type WorkspaceTableDensity = 'compact' | 'comfortable'
export type WorkspaceTableOverflow = 'auto' | 'visible'

const props = withDefaults(
  defineProps<{
    /** 外框是否自带 1px 边框与全局圆角；内嵌在卡片中且需要齐平时可设为 false */
    bordered?: boolean
    /** 溢出策略：auto 支持横向滚动；visible 用于草稿箱等行内下拉溢出场景 */
    overflow?: WorkspaceTableOverflow
    /** 是否固定列宽（配合 #colgroup 使用） */
    fixed?: boolean
    /** 表格最小宽度，例如 '740px' / '1040px' */
    minWidth?: string
    /** 单元格密度：compact（草稿箱标准）或 comfortable（订单中心等稍舒展密度） */
    density?: WorkspaceTableDensity
    /** 是否启用粘性表头 */
    stickyHeader?: boolean
    position?: { top: number; left?: number; key?: string; offset?: number }
    /** 可选最大高度（启用纵向滚动），例如 '420px' */
    maxHeight?: string
    /** 加载中状态（写入 aria-busy） */
    loading?: boolean
    /** 当前是否无数据 */
    empty?: boolean
    /** 默认空态文案（未传 #empty 插槽时显示） */
    emptyText?: string
    /** 空态行合并列数；传入时在 tbody 内渲染单行空态，否则渲染在表格下方 */
    emptyColspan?: number
    /** 无障碍表格说明（sr-only） */
    caption?: string
    /** 附加到 table 元素的自定义 class */
    tableClass?: string
  }>(),
  {
    position: undefined,
    bordered: true,
    overflow: 'auto',
    fixed: true,
    minWidth: '',
    density: 'compact',
    stickyHeader: false,
    maxHeight: '',
    loading: false,
    empty: false,
    emptyText: '暂无数据',
    emptyColspan: undefined,
    caption: '',
    tableClass: '',
  },
)

const emit = defineEmits<{
  'scroll-position': [top: number]
  'update:position': [value: { top: number; left: number; key?: string; offset?: number }]
}>()
const slots = useSlots()

const hasCustomBodies = computed(() => Boolean(slots.bodies))
const hasCustomEmpty = computed(() => Boolean(slots.empty))
const showInlineEmptyRow = computed(
  () => props.empty && !hasCustomEmpty.value && !hasCustomBodies.value && typeof props.emptyColspan === 'number',
)
const showBlockEmpty = computed(() => props.empty && !showInlineEmptyRow.value)

// 只有实际需要滚动时才增加 Tab 停靠点，避免每个短表多停一次。
const viewport = useTemplateRef<HTMLDivElement>('viewport')
let scrollMeasureFrame: number | undefined

function measureScrollAnchor() {
  scrollMeasureFrame = undefined
  const el = viewport.value
  const position = props.position
  if (!el || !position) return
  const edge = el.getBoundingClientRect().top + (table.value?.tHead?.clientHeight || 0)
  const row = Array.from(el.querySelectorAll<HTMLElement>('[data-row-key]')).find(row => row.getBoundingClientRect().bottom > edge)
  const next = {
    top: el.scrollTop,
    left: el.scrollLeft,
    key: row?.dataset.rowKey,
    offset: row ? row.getBoundingClientRect().top - edge : 0,
  }
  Object.assign(position, next)
  emit('update:position', next)
}

function rememberScroll() {
  const el = viewport.value
  if (!el) return
  emit('scroll-position', el.scrollTop)
  const position = props.position
  if (!position) return
  position.top = el.scrollTop
  position.left = el.scrollLeft
  if (scrollMeasureFrame !== undefined) return
  scrollMeasureFrame = requestAnimationFrame(measureScrollAnchor)
}

onBeforeUnmount(() => {
  if (scrollMeasureFrame !== undefined) {
    cancelAnimationFrame(scrollMeasureFrame)
    scrollMeasureFrame = undefined
  }
})
function restoreScroll(top = props.position?.top || 0) {
  const el = viewport.value
  if (!el) return
  const pos = props.position
  el.scrollTop = top
  el.scrollLeft = pos?.left || 0
  if (!top || !pos?.key) return
  const row = Array.from(el.querySelectorAll<HTMLElement>('[data-row-key]')).find(row => row.dataset.rowKey === pos.key)
  if (row) el.scrollTop += row.getBoundingClientRect().top - el.getBoundingClientRect().top
    - (table.value?.tHead?.clientHeight || 0) - (pos.offset || 0)
}
defineExpose({ restoreScroll })
const table = useTemplateRef<HTMLTableElement>('table')
const overflowing = ref(false)
const scrollable = computed(() => (props.overflow === 'auto' || !!props.maxHeight) && overflowing.value)
useResizeObserver([viewport, table], () => {
  const el = viewport.value
  overflowing.value = !!el && (el.scrollWidth > el.clientWidth || el.scrollHeight > el.clientHeight)
})

const scrollStyle = computed(() => (props.maxHeight ? { maxHeight: props.maxHeight } : undefined))
const tableStyle = computed(() => (props.minWidth ? { minWidth: props.minWidth } : undefined))
</script>

<template>
  <div
    class="ws-table-shell"
    :class="[
      bordered ? 'ws-table-shell--bordered' : '',
      overflow === 'visible' && !maxHeight ? 'ws-table-shell--visible' : 'ws-table-shell--clipped',
    ]"
  >
    <div
      ref="viewport"
      class="ws-table-scroll"
      :class="[
        overflow === 'visible' && !maxHeight ? 'ws-table-scroll--visible' : 'ws-table-scroll--auto',
        maxHeight ? 'overflow-y-auto' : '',
      ]"
      :style="scrollStyle"
      :tabindex="scrollable ? 0 : undefined"
      :role="caption && scrollable ? 'region' : undefined"
      :aria-label="scrollable && caption || undefined"
      :aria-busy="loading || undefined"
      @scroll="rememberScroll"
    >
      <table
        ref="table"
        class="ws-table"
        :class="[
          fixed ? 'ws-table--fixed' : '',
          stickyHeader ? 'ws-table--sticky' : '',
          tableClass,
        ]"
        :data-density="density"
        :style="tableStyle"
      >
        <caption v-if="caption" class="sr-only">{{ caption }}</caption>
        <colgroup v-if="$slots.colgroup">
          <slot name="colgroup" />
        </colgroup>
        <thead v-if="$slots.head" class="ws-table__head">
          <slot name="head" />
        </thead>
        <template v-if="hasCustomBodies">
          <slot name="bodies" />
        </template>
        <tbody v-else class="ws-table__body">
          <slot />
          <tr v-if="showInlineEmptyRow" class="ws-table__empty-row">
            <td :colspan="emptyColspan" class="ws-table__empty">
              {{ emptyText }}
            </td>
          </tr>
        </tbody>
      </table>

      <div v-if="showBlockEmpty" class="ws-table__empty-block">
        <slot name="empty">
          <p class="ws-table__empty">{{ emptyText }}</p>
        </slot>
      </div>
    </div>

    <footer v-if="$slots.footer" class="ws-table__footer">
      <slot name="footer" />
    </footer>
  </div>
</template>
