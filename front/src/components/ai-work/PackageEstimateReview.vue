<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  input: unknown
  review?: Record<string, unknown>
}>()

type EdgeSpec = { low: number; suggested: number; high: number }
type Estimate = { sku_id: string; sku_name?: string; basis: string; dimensions: Record<string, EdgeSpec> }
type ReviewGroup = {
  label: string
  sku_count: number
  sample_names?: string[]
  dimensions: Record<string, EdgeSpec>
  basis: string
  items?: Array<{ sku_id: string; sku_name?: string }>
}

const groups = computed<ReviewGroup[]>(() => {
  const raw = (props.review as { groups?: ReviewGroup[] } | undefined)?.groups
  return Array.isArray(raw) ? raw : []
})

const rows = computed<Estimate[]>(() => {
  if (groups.value.length) return []
  const input = props.input as { estimates?: Estimate[] } | undefined
  return Array.isArray(input?.estimates) ? input.estimates : []
})

const labels: Record<string, string> = { length_cm: '长', width_cm: '宽', height_cm: '高' }
</script>

<template>
  <ul
    v-if="groups.length"
    class="divide-y divide-slate-200/80 border-t border-slate-200/80 pt-1 dark:divide-dark-700 dark:border-dark-700"
    aria-label="待确认的包装外尺寸分组"
    data-testid="package-estimate-groups"
  >
    <li v-for="(group, idx) in groups" :key="`${group.label}-${idx}`" class="space-y-1.5 py-2 first:pt-1 last:pb-0">
      <div class="flex flex-wrap items-baseline justify-between gap-2 text-xs">
        <strong class="text-slate-900 dark:text-white">{{ group.label }}</strong>
        <span class="rounded bg-primary-500/10 px-1.5 py-0.5 text-caption font-medium tabular-nums text-primary-700 dark:text-primary-300">
          {{ group.sku_count }} 个规格
        </span>
      </div>
      <div class="flex flex-wrap gap-x-3 gap-y-1 text-xs tabular-nums">
        <span v-for="(edge, key) in group.dimensions" :key="key">
          <strong class="text-slate-900 dark:text-white">包装{{ labels[key] ?? key }} {{ edge.suggested }} cm</strong>
          <span class="text-slate-500 dark:text-accent-300">（{{ edge.low }}–{{ edge.high }} cm）</span>
        </span>
      </div>
      <p class="break-words text-xs leading-5 text-slate-600 dark:text-accent-200">{{ group.basis }}</p>
      <p v-if="group.sample_names?.length" class="break-words text-caption text-slate-500 dark:text-accent-400">
        示例：{{ group.sample_names.join('、') }}<span v-if="group.sku_count > group.sample_names.length"> 等</span>
      </p>
      <details v-if="group.items?.length" class="text-caption">
        <summary class="cursor-pointer select-none text-slate-500 hover:text-slate-700 dark:text-accent-400 dark:hover:text-accent-200">
          展开全部 {{ group.items.length }} 个规格明细
        </summary>
        <ul class="mt-1.5 max-h-40 space-y-0.5 overflow-auto rounded-md bg-white px-2.5 py-1.5 font-mono text-caption text-slate-600 dark:bg-dark-900 dark:text-accent-300">
          <li v-for="item in group.items" :key="item.sku_id" class="break-all">
            {{ item.sku_name ? `${item.sku_name} · ` : '' }}{{ item.sku_id }}
          </li>
        </ul>
      </details>
    </li>
  </ul>

  <ul
    v-else-if="rows.length"
    class="divide-y divide-slate-200/80 border-t border-slate-200/80 pt-1 dark:divide-dark-700 dark:border-dark-700"
    aria-label="待确认的包装外尺寸"
  >
    <li v-for="row in rows" :key="row.sku_id" class="space-y-1 py-2 first:pt-1 last:pb-0">
      <p class="break-all text-xs text-slate-500 dark:text-accent-300">
        <strong v-if="row.sku_name" class="text-slate-800 dark:text-white">{{ row.sku_name }} · </strong>SKU {{ row.sku_id }}
      </p>
      <p v-for="(edge, key) in row.dimensions" :key="key" class="flex flex-wrap items-baseline gap-x-2 text-xs tabular-nums">
        <strong class="text-slate-900 dark:text-white">包装{{ labels[key] ?? key }} {{ edge.suggested }} cm</strong>
        <span class="text-slate-500 dark:text-accent-300">（{{ edge.low }}–{{ edge.high }} cm）</span>
      </p>
      <p class="break-words text-xs leading-5 text-slate-600 dark:text-accent-200">{{ row.basis }}</p>
    </li>
  </ul>
</template>
