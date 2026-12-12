<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { PhGlobe, PhX } from '@phosphor-icons/vue'
import ToolbarPopover from '@/components/layout/ToolbarPopover.vue'
import type { MarketplaceOption, MarketplaceTargetSite, UnknownRecord } from '@/types/workflow'
import { draftLanguageOptions, draftTargetKey, draftTargetLabel, draftTargetsForLanguage, isMercadoLibrePlatform } from '@/utils/draftTargetOptions'
import { mercadoLibreSelectableBindings } from '@/utils/mercadolibreGlobalSelling'

const props = defineProps<{
  modelValue: MarketplaceTargetSite[]
  platformOptions: MarketplaceOption[]
  storeConfig: UnknownRecord
  loading: boolean
}>()
const emit = defineEmits<{ 'update:modelValue': [targets: MarketplaceTargetSite[]] }>()

const open = defineModel<boolean>('open', { default: false })
const pending = ref<MarketplaceTargetSite[]>([])
watch(open, value => {
  if (value) pending.value = [...props.modelValue]
})
const shortSummary = computed(() => props.modelValue.map(target => {
  const label = draftTargetLabel(props.platformOptions, target)
  return label.replace(/^美客多\s*·\s*/, '').replace(/（[^）]*）$/, '').trim()
}).join(' · '))
const summary = computed(() => props.modelValue.map(target => draftTargetLabel(props.platformOptions, target)).join('、'))
const languageNames = new Intl.DisplayNames(['zh-CN'], { type: 'language' })
const bindings = computed(() => mercadoLibreSelectableBindings(props.storeConfig))
const groups = computed(() => draftLanguageOptions(props.platformOptions).map(({ value }) => ({
  language: value,
  label: languageNames.of(value) || value,
  targets: draftTargetsForLanguage(props.platformOptions, value).filter((target) => (
    !isMercadoLibrePlatform(target.platform)
    || bindings.value.some((binding) => binding.siteId.toUpperCase() === target.site.toUpperCase())
  )),
})))
const availableTargets = computed(() => groups.value.flatMap((group) => group.targets))
const selectedKeys = computed(() => new Set(pending.value.map(keyOf)))
const selectedLanguageCount = computed(() => groups.value.filter((group) => selectedCount(group.targets) > 0).length)

function keyOf(target: MarketplaceTargetSite) {
  return draftTargetKey(target.platform, target.site)
}

function selectedCount(targets: MarketplaceTargetSite[]) {
  return targets.filter((target) => selectedKeys.value.has(keyOf(target))).length
}

function toggleTargets(targets: MarketplaceTargetSite[], checked: boolean) {
  if (props.loading) return
  const keys = new Set(selectedKeys.value)
  targets.forEach((target) => checked ? keys.add(keyOf(target)) : keys.delete(keyOf(target)))
  pending.value = availableTargets.value.filter((target) => keys.has(keyOf(target)))
}

function marketMeta(target: MarketplaceTargetSite) {
  if (!isMercadoLibrePlatform(target.platform)) return ''
  const logistics = [...new Set(bindings.value
    .filter((binding) => binding.siteId.toUpperCase() === target.site.toUpperCase())
    .map((binding) => binding.logisticType))]
  return logistics.length ? `物流 ${logistics.join('、')}` : ''
}

watch(availableTargets, (targets) => {
  const availableKeys = new Set(targets.map(keyOf))
  pending.value = pending.value.filter(target => availableKeys.has(keyOf(target)))
  const retained = props.modelValue.filter((target) => availableKeys.has(keyOf(target)))
  if (retained.length !== props.modelValue.length) emit('update:modelValue', retained)
}, { immediate: true })
</script>

<template>
  <ToolbarPopover v-model:open="open" :label="summary ? '目标市场 · ' + summary : '选择目标市场'" :disabled="loading">
    <template #trigger>
      <PhGlobe :size="17" aria-hidden="true" />
      <span class="max-w-44 truncate">{{ modelValue.length > 2 ? modelValue.length + ' 个目标市场' : shortSummary || '选择目标市场' }}</span>
    </template>
    <template #default="{ close }">
      <div class="flex items-center gap-2">
        <h2 class="mr-auto font-semibold">目标市场</h2>
        <button type="button" class="btn btn-ghost" :disabled="loading || !pending.length" @click="pending = []">清空选择</button>
        <button type="button" class="btn btn-ghost toolbar-icon" aria-label="关闭目标市场" @click="close"><PhX :size="16" /></button>
      </div>
      <p class="muted mb-2">每件商品按语言生成草稿，同语言的市场共用一份。</p>
      <div v-if="groups.length">
        <fieldset
          v-for="group in groups"
          :key="group.language"
          :data-language="group.language"
          class="min-w-0"
        >
          <legend class="sr-only">{{ group.label }}（{{ group.language }}）市场</legend>
          <label class="flex cursor-pointer items-center gap-2 px-2 py-1.5">
            <input
              class="size-3.5 shrink-0 cursor-pointer accent-primary-600"
              type="checkbox"
              :aria-label="`全选 ${group.language} 市场`"
              :checked="group.targets.length > 0 && selectedCount(group.targets) === group.targets.length"
              :indeterminate.prop="selectedCount(group.targets) > 0 && selectedCount(group.targets) < group.targets.length"
              :disabled="props.loading || !group.targets.length"
              @change="toggleTargets(group.targets, ($event.target as HTMLInputElement).checked)"
            />
            <span class="min-w-0 flex-1 truncate text-xs">
              <span class="font-bold text-accent-950 dark:text-white">{{ group.label }}</span>
              <span class="ml-1.5 font-mono text-caption text-accent-400">{{ group.language }}</span>
            </span>
            <span
              class="shrink-0 rounded-full px-1.5 py-0.5 text-caption font-semibold tabular-nums"
              :class="selectedCount(group.targets) ? 'bg-primary-100 text-primary-800 dark:bg-primary-500/20 dark:text-primary-200' : 'text-accent-400 dark:text-accent-500'"
            >
              {{ selectedCount(group.targets) }}/{{ group.targets.length }}
            </span>
          </label>
          <div class="grid">
            <label
              v-for="target in group.targets"
              :key="keyOf(target)"
              class="flex cursor-pointer items-center gap-2 rounded-lg py-2 pl-6 pr-2 text-left transition"
              :class="selectedKeys.has(keyOf(target))
                ? 'bg-primary-50 text-primary-900 dark:bg-primary-500/15 dark:text-primary-100'
                : 'text-accent-700 hover:bg-accent-50 dark:hover:bg-dark-700 dark:text-accent-200 dark:hover:border-dark-600'"
            >
              <input
                class="size-3.5 shrink-0 cursor-pointer accent-primary-600"
                type="checkbox"
                :aria-label="draftTargetLabel(props.platformOptions, target)"
                :checked="selectedKeys.has(keyOf(target))"
                :disabled="props.loading"
                @change="toggleTargets([target], ($event.target as HTMLInputElement).checked)"
              />
              <span class="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-2">
                <span class="block text-xs font-semibold leading-tight">{{ draftTargetLabel(props.platformOptions, target) }}</span>
                <span v-if="marketMeta(target)" class="mt-0.5 block text-caption leading-tight text-accent-500 dark:text-accent-400">{{ marketMeta(target) }}</span>
              </span>
            </label>
            <p v-if="!group.targets.length" class="muted px-1 py-1 text-xs">此语言暂无可选市场。</p>
          </div>
        </fieldset>
      </div>
      <p v-else class="muted">暂无目标市场，请先加载平台配置。</p>
      <div class="mt-2 flex flex-wrap items-center gap-2 border-t border-accent-200 pt-2 dark:border-dark-600">
        <span class="mr-auto text-xs" aria-live="polite">{{ selectedLanguageCount }} 种语言 · {{ pending.length }} 个市场</span>
        <button type="button" class="btn btn-ghost" @click="close">取消</button>
        <button type="button" class="btn btn-primary" :disabled="loading" @click="emit('update:modelValue', [...pending]); close()">应用</button>
      </div>
    </template>
  </ToolbarPopover>
</template>
