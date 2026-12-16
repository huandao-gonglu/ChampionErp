<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  input: unknown
  review?: Record<string, unknown>
}>()

type EdgeSpec = { low: number; suggested: number; high: number }
type Estimate = { sku_id: string; sku_name?: string; basis: string; dimensions: Record<string, EdgeSpec> }
type ReviewItem = { sku_id: string; sku_name?: string; previous_dimensions?: Record<string, string>; package_warnings?: string[] }
type ReviewGroup = {
  label: string
  sku_count: number
  sample_names?: string[]
  dimensions: Record<string, EdgeSpec>
  basis: string
  overwrite_reasons?: Record<string, string>
  items?: ReviewItem[]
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

const fieldMeta: Record<string, { label: string; unit: string }> = {
  length_cm: { label: '长', unit: 'cm' },
  width_cm: { label: '宽', unit: 'cm' },
  height_cm: { label: '高', unit: 'cm' },
  weight_kg: { label: '毛重', unit: 'kg' },
}

function fieldLabel(key: string): string {
  return fieldMeta[key]?.label ?? key
}

function fieldUnit(key: string): string {
  const unit = fieldMeta[key]?.unit
  return unit ? ` ${unit}` : ''
}

function overwriteCount(group: ReviewGroup): number {
  return (group.items ?? []).filter(item => item.previous_dimensions && Object.keys(item.previous_dimensions).length > 0).length
}

function warningCount(group: ReviewGroup): number {
  return (group.items ?? []).filter(item => item.package_warnings?.length).length
}

function formatPrevious(previous?: Record<string, string>): string {
  if (!previous) return ''
  return Object.entries(previous)
    .filter(([, val]) => String(val ?? '').trim() !== '')
    .map(([key, val]) => `${fieldLabel(key)} ${val}${fieldUnit(key)}`)
    .join(' · ')
}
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
        <div class="flex flex-wrap items-center gap-1.5">
          <span v-if="warningCount(group)" class="text-caption font-medium text-amber-800 dark:text-amber-200">
            {{ warningCount(group) }} 个规格需复核
          </span>
          <span
            v-if="overwriteCount(group) > 0"
            class="rounded bg-amber-500/15 px-1.5 py-0.5 text-caption font-medium tabular-nums text-amber-800 dark:text-amber-200"
            data-testid="package-estimate-overwrite-badge"
          >
            覆盖 {{ overwriteCount(group) }} 个已有值
          </span>
          <span class="rounded bg-primary-500/10 px-1.5 py-0.5 text-caption font-medium tabular-nums text-primary-700 dark:text-primary-300">
            {{ group.sku_count }} 个规格
          </span>
        </div>
      </div>
      <div class="flex flex-wrap gap-x-3 gap-y-1 text-xs tabular-nums">
        <span v-for="(edge, key) in group.dimensions" :key="key">
          <strong class="text-slate-900 dark:text-white">包装{{ fieldLabel(key) }} {{ edge.suggested }}{{ fieldUnit(key) }}</strong>
          <span class="text-slate-500 dark:text-accent-300">（{{ edge.low }}–{{ edge.high }}{{ fieldUnit(key) }}）</span>
        </span>
      </div>
      <p
        v-if="overwriteCount(group) === 1 && group.items?.length === 1 && formatPrevious(group.items[0]?.previous_dimensions)"
        class="text-caption tabular-nums text-amber-800 dark:text-amber-200"
        data-testid="package-estimate-previous-summary"
      >
        原值：{{ formatPrevious(group.items[0]?.previous_dimensions) }}
      </p>
      <p class="break-words text-xs leading-5 text-slate-600 dark:text-accent-200">{{ group.basis }}</p>
      <p v-for="(reason, key) in group.overwrite_reasons" :key="key" class="break-words text-caption">
        <strong>{{ fieldLabel(key) }}的更正依据</strong> {{ reason }}
      </p>
      <p v-if="group.sample_names?.length" class="break-words text-caption text-slate-500 dark:text-accent-400">
        示例：{{ group.sample_names.join('、') }}<span v-if="group.sku_count > group.sample_names.length"> 等</span>
      </p>
      <details v-if="group.items?.length" class="text-caption">
        <summary class="cursor-pointer select-none text-slate-500 hover:text-slate-700 dark:text-accent-400 dark:hover:text-accent-200">
          展开全部 {{ group.items.length }} 个规格明细
        </summary>
        <ul class="mt-1.5 max-h-40 space-y-0.5 overflow-auto rounded-md bg-white px-2.5 py-1.5 font-mono text-caption text-slate-600 dark:bg-dark-900 dark:text-accent-300">
          <li v-for="item in group.items" :key="item.sku_id" class="break-all">
            {{ item.sku_name ? `${item.sku_name} · ` : '' }}{{ item.sku_id }}<span v-if="formatPrevious(item.previous_dimensions)" class="ml-1.5 text-amber-700 dark:text-amber-300">（原值：{{ formatPrevious(item.previous_dimensions) }}）</span>
            <p v-for="warning in item.package_warnings" :key="warning" class="font-sans text-amber-800 dark:text-amber-200">{{ warning }}</p>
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
        <strong class="text-slate-900 dark:text-white">包装{{ fieldLabel(key) }} {{ edge.suggested }}{{ fieldUnit(key) }}</strong>
        <span class="text-slate-500 dark:text-accent-300">（{{ edge.low }}–{{ edge.high }}{{ fieldUnit(key) }}）</span>
      </p>
      <p class="break-words text-xs leading-5 text-slate-600 dark:text-accent-200">{{ row.basis }}</p>
    </li>
  </ul>
</template>
