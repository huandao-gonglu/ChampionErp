<script setup lang="ts">
import { focusTab, tabState } from '@/utils/tabNavigation'
import { computed, onMounted, ref } from 'vue'
import PageSaveButton from '@/components/layout/PageSaveButton.vue'
import { fetchImagePresets, saveImagePresets, type ImageStylePreset } from '@/api/imagePresets'
import { usePageSaveAction, type PageSaveAction } from '@/composables/usePageSaveAction'

const PLATFORMS = [
  { key: 'mercadolibre', label: 'Mercado Libre / 美客多' },
  { key: 'yandex', label: 'Yandex Russia' },
  { key: 'ozon', label: 'Ozon Russia' },
] as const

const RATIO_OPTIONS = [
  { value: 'auto', label: '自适应' },
  { value: '1:1', label: '1:1 方图' },
  { value: '3:4', label: '3:4 竖图' },
  { value: '4:3', label: '4:3 横图' },
] as const

const STRATEGY_OPTIONS = [
  { value: 'preset_slots', label: '按模板固定槽位（推荐）' },
  { value: 'redraw_each', label: '按原图 1 对 1 换风' },
] as const

const TEMPLATE_TABS = [
  { key: 'sku_page_prompt', label: '有图 SKU' },
  { key: 'missing_sku_page_prompt', label: '缺图 SKU 合成' },
  { key: 'main_page_prompt', label: '共用主图 (1 对 1)' },
  { key: 'secondary_page_prompt', label: '共用副图 (1 对 1)' },
] as const

type TemplateKey = (typeof TEMPLATE_TABS)[number]['key']

const ROLE_OPTIONS = [
  { value: 'main', label: '主图 (main)' },
  { value: 'selling_point', label: '卖点图 (selling_point)' },
  { value: 'detail', label: '细节图 (detail)' },
  { value: 'material', label: '材质图 (material)' },
  { value: 'scene', label: '场景图 (scene)' },
  { value: 'size', label: '尺寸图 (size)' },
  { value: 'package', label: '包装清单 (package)' },
] as const

const loading = ref(true)
const saving = ref(false)
const error = ref('')
const notice = ref('')
const systemPrompt = ref('')
const showSystemPrompt = ref(false)
const slotsOpen = ref(true)
const templateTab = ref<TemplateKey>('sku_page_prompt')
const presets = ref<ImageStylePreset[]>([])
const builtinById = ref<Record<string, ImageStylePreset>>({})
const defaultByPlatform = ref<Record<string, string>>({})
const selectedId = ref('')
const savedSnapshot = ref('')

const selected = computed(() => presets.value.find(item => item.id === selectedId.value) || null)
const dirty = computed(() => JSON.stringify({ d: defaultByPlatform.value, p: presets.value }) !== savedSnapshot.value)
const activeTemplateLabel = computed(() => TEMPLATE_TABS.find(tab => tab.key === templateTab.value)?.label || '共用主图')

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value))
}

function presetSignature(preset: ImageStylePreset): string {
  return JSON.stringify({
    id: preset.id,
    name: preset.name.trim(),
    description: (preset.description || '').trim(),
    platforms: preset.platforms,
    aspect_ratio: preset.aspect_ratio,
    default_common_strategy: preset.default_common_strategy || 'preset_slots',
    allow_main_image_text: Boolean(preset.allow_main_image_text),
    style_prompt: preset.style_prompt.trim(),
    main_page_prompt: preset.main_page_prompt.trim(),
    secondary_page_prompt: preset.secondary_page_prompt.trim(),
    sku_page_prompt: preset.sku_page_prompt.trim(),
    missing_sku_page_prompt: preset.missing_sku_page_prompt.trim(),
    slots: preset.slots.map(slot => ({
      key: slot.key.trim(),
      title: slot.title.trim(),
      role: slot.role,
      prompt: slot.prompt.trim(),
    })),
  })
}

function isModifiedBuiltin(preset: ImageStylePreset | null): boolean {
  if (!preset || !preset.builtin) return false
  const origin = builtinById.value[preset.id]
  if (!origin) return false
  return presetSignature(preset) !== presetSignature(origin)
}

function ratioBadge(ratio: string | undefined): string {
  return !ratio || ratio === 'auto' ? '自适应' : ratio
}

function presetRatioById(id: string | undefined): string {
  return ratioBadge(presets.value.find(item => item.id === id)?.aspect_ratio)
}

function hydrateView(view: Awaited<ReturnType<typeof fetchImagePresets>>) {
  presets.value = clone(view.presets)
  defaultByPlatform.value = { ...view.default_preset_by_platform }
  systemPrompt.value = view.builtin_system_prompt || ''
  const nextBuiltins: Record<string, ImageStylePreset> = {}
  const sourceBuiltins = view.builtin_presets?.length ? view.builtin_presets : view.presets.filter(item => item.builtin)
  for (const item of sourceBuiltins) {
    nextBuiltins[item.id] = clone(item)
  }
  builtinById.value = nextBuiltins
  if (!selectedId.value || !presets.value.some(item => item.id === selectedId.value)) {
    selectedId.value = presets.value[0]?.id || ''
  }
  savedSnapshot.value = JSON.stringify({ d: defaultByPlatform.value, p: presets.value })
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const view = await fetchImagePresets()
    hydrateView(view)
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '读取套图风格预设失败'
  } finally {
    loading.value = false
  }
}

async function save() {
  if (saving.value || loading.value) return
  saving.value = true
  error.value = notice.value = ''
  try {
    // 仅持久化自定义预设以及被修改过的内置预设覆盖，恢复默认后可自动清理覆盖记录。
    const overridesAndCustom = presets.value
      .filter(item => !item.builtin || isModifiedBuiltin(item))
      .map(item => clone(item))
    const view = await saveImagePresets({
      default_preset_by_platform: { ...defaultByPlatform.value },
      custom_presets: overridesAndCustom,
    })
    hydrateView(view)
    notice.value = '套图风格预设已保存'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '保存套图风格预设失败'
  } finally {
    saving.value = false
  }
}

function addPreset() {
  const base = selected.value || presets.value[0]
  const id = `custom_${Date.now().toString(36)}`
  const next: ImageStylePreset = base
    ? { ...clone(base), id, name: `${base.name}（自定义）`, builtin: false }
    : {
        id,
        name: '自定义电商风格',
        description: '自定义统一视觉风格预设',
        builtin: false,
        platforms: ['mercadolibre', 'yandex', 'ozon'],
        aspect_ratio: 'auto',
        default_common_strategy: 'preset_slots',
        allow_main_image_text: false,
        style_prompt: '干净明亮的商业影棚质感，色调统一、商品真实清晰。',
        main_page_prompt: '干净纯白背景标准商品正面主图，无文字和多余道具。',
        secondary_page_prompt: '统一风格的电商副图重绘，去除中文杂乱文字，使用目标语言简短标注。',
        sku_page_prompt: '沿用统一主图风格生成当前绑定 SKU 独立主图，外观以原图为准。',
        missing_sku_page_prompt: '基于基准参考图与指定 SKU 规格事实精准生成独立规格主图。',
        slots: [
          { key: 'main', title: '商品主图', role: 'main', prompt: '干净纯白背景标准主图。' },
          { key: 'selling_point', title: '核心卖点', role: 'selling_point', prompt: '展示商品核心真实卖点。' },
        ],
      }
  presets.value.push(next)
  selectedId.value = next.id
  notice.value = ''
}

function resetSelectedBuiltin() {
  const current = selected.value
  if (!current || !current.builtin) return
  const origin = builtinById.value[current.id]
  if (!origin) return
  const index = presets.value.findIndex(item => item.id === current.id)
  if (index < 0) return
  presets.value[index] = clone(origin)
  notice.value = ''
}

function removeSelected() {
  const current = selected.value
  if (!current || current.builtin) return
  presets.value = presets.value.filter(item => item.id !== current.id)
  const fallback = presets.value[0]?.id || 'clean_white_ecom'
  for (const key of Object.keys(defaultByPlatform.value)) {
    if (defaultByPlatform.value[key] === current.id) defaultByPlatform.value[key] = fallback
  }
  selectedId.value = presets.value[0]?.id || ''
  notice.value = ''
}

function addSlot() {
  const current = selected.value
  if (!current || current.slots.length >= 8) return
  const index = current.slots.length + 1
  current.slots.push({
    key: `slot_${index}_${Date.now().toString(36).slice(-3)}`,
    title: `副图 ${index}`,
    role: 'detail',
    prompt: '补充展示商品细节、材质或使用场景。',
  })
  slotsOpen.value = true
  notice.value = ''
}

function moveSlot(index: number, step: number) {
  const current = selected.value
  if (!current) return
  const target = index + step
  if (index <= 0 || target <= 0 || target >= current.slots.length) return
  const [moved] = current.slots.splice(index, 1)
  current.slots.splice(target, 0, moved)
  notice.value = ''
}

function removeSlot(index: number) {
  const current = selected.value
  if (!current || index === 0 || current.slots.length <= 2) return
  current.slots.splice(index, 1)
  notice.value = ''
}

const saveAction = computed<PageSaveAction>(() => ({
  label: saving.value ? '保存中…' : '保存预设',
  dirty: dirty.value,
  disabled: loading.value || saving.value || !dirty.value,
  busy: saving.value,
  title: saving.value ? '正在保存套图风格预设' : !dirty.value && !loading.value ? '当前没有未保存的修改' : undefined,
  feedback: error.value || notice.value || undefined,
  feedbackTone: error.value ? 'error' : notice.value ? 'success' : undefined,
  onClick: () => {
    void save()
  },
}))
const { hasHost } = usePageSaveAction(saveAction)

onMounted(load)
</script>

<template>
  <div class="space-y-5">
    <div v-if="!hasHost && !loading" class="flex justify-end">
      <PageSaveButton :action="saveAction" />
    </div>

    <p v-if="loading" role="status" class="muted text-sm">正在读取套图风格预设…</p>
    <p v-if="error" role="alert" class="text-sm text-danger-600 dark:text-danger-300">{{ error }}</p>
    <p v-if="notice" role="status" class="text-sm text-success-700 dark:text-success-300">{{ notice }}</p>

    <!-- 顶部：各平台默认风格矩阵 + 折叠全局底线规则 -->
    <section v-if="!loading" class="space-y-3 rounded-xl border border-accent-200 bg-accent-50 p-4 dark:border-dark-700 dark:bg-dark-950/60">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 class="text-sm font-semibold text-accent-950 dark:text-white">各平台默认套图风格</h3>
          <p class="muted mt-0.5 text-xs">生成套图或 AI 准备草稿图片时默认采用对应平台预设，单次出图时仍可用「补充或修改要求」临时覆写。</p>
        </div>
        <button
          v-if="systemPrompt"
          type="button"
          class="btn btn-outline btn-xs shrink-0"
          @click="showSystemPrompt = !showSystemPrompt"
        >
          {{ showSystemPrompt ? '收起全局出图底线规则' : '查看全局出图底线规则（只读）' }}
        </button>
      </div>

      <pre
        v-if="showSystemPrompt && systemPrompt"
        class="whitespace-pre-wrap rounded-lg border border-accent-200 bg-white p-3 text-xs leading-6 text-accent-700 dark:border-dark-700 dark:bg-dark-900 dark:text-accent-200"
      >{{ systemPrompt }}</pre>

      <div class="grid gap-3 sm:grid-cols-3">
        <label
          v-for="platform in PLATFORMS"
          :key="platform.key"
          class="block space-y-1.5 rounded-lg border border-accent-200 bg-white p-3 dark:border-dark-700 dark:bg-dark-900"
        >
          <span class="flex items-center justify-between gap-2 text-xs font-semibold text-accent-900 dark:text-white">
            <span>{{ platform.label }}</span>
            <span class="status-badge">{{ presetRatioById(defaultByPlatform[platform.key]) }}</span>
          </span>
          <select v-model="defaultByPlatform[platform.key]" class="input text-xs" :disabled="saving" @change="notice = ''">
            <option v-for="preset in presets" :key="preset.id" :value="preset.id">{{ preset.name }}</option>
          </select>
        </label>
      </div>
    </section>

    <!-- 主体：左侧预设列表 + 右侧分层编辑器 -->
    <div v-if="!loading" class="grid items-start gap-5 lg:grid-cols-[16rem_1fr]">
      <aside class="space-y-2.5">
        <div class="flex items-center justify-between gap-2">
          <h3 class="text-xs font-semibold text-accent-600 dark:text-accent-300">预设列表（{{ presets.length }}）</h3>
          <button type="button" class="btn btn-outline btn-xs" :disabled="saving || presets.length >= 30" @click="addPreset">+ 复制新建</button>
        </div>
        <div class="space-y-1.5">
          <button
            v-for="preset in presets"
            :key="preset.id"
            type="button"
            class="w-full rounded-lg border px-3 py-2.5 text-left transition"
            :class="selectedId === preset.id ? 'border-primary-500 bg-primary-50/70 text-primary-950 dark:border-primary-500/70 dark:bg-primary-500/15 dark:text-white' : 'border-accent-200 bg-white hover:border-primary-300 dark:border-dark-700 dark:bg-dark-900 dark:hover:border-primary-500/50'"
            @click="selectedId = preset.id"
          >
            <div class="flex items-center justify-between gap-2">
              <span class="truncate text-xs font-semibold">{{ preset.name }}</span>
              <span class="status-badge shrink-0" :data-tone="preset.builtin ? undefined : 'success'">{{ preset.builtin ? '内置' : '自定义' }}</span>
            </div>
            <p class="muted mt-1 flex items-center gap-1.5 text-xs">
              <span>{{ ratioBadge(preset.aspect_ratio) }}</span>
              <span>·</span>
              <span>{{ (preset.default_common_strategy || 'preset_slots') === 'preset_slots' ? `默认 ${preset.slots.length} 槽位` : '默认 1 对 1 换风' }}</span>
            </p>
          </button>
        </div>
      </aside>

      <section v-if="selected" class="space-y-4 rounded-2xl border border-accent-200 bg-white p-4 dark:border-dark-700 dark:bg-dark-900">
        <!-- 编辑器顶栏 -->
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-accent-200 pb-3 dark:border-dark-700">
          <div class="flex flex-wrap items-center gap-2">
            <h3 class="text-sm font-semibold text-accent-950 dark:text-white">{{ selected.name }}</h3>
            <span class="status-badge" :data-tone="selected.builtin ? undefined : 'success'">{{ selected.builtin ? '内置预设' : '自定义预设' }}</span>
            <span v-if="isModifiedBuiltin(selected)" class="status-badge" data-tone="warning">已修改</span>
          </div>
          <div class="flex items-center gap-2">
            <button
              v-if="selected.builtin"
              type="button"
              data-testid="reset-builtin-preset"
              class="btn btn-outline btn-xs"
              :disabled="saving || !isModifiedBuiltin(selected)"
              @click="resetSelectedBuiltin"
            >
              恢复内置默认
            </button>
            <button
              v-else
              type="button"
              class="btn btn-danger btn-xs"
              :disabled="saving"
              @click="removeSelected"
            >
              删除此预设
            </button>
          </div>
        </div>

        <!-- 分区 1：基础风格与画幅 -->
        <div class="space-y-3">
          <div class="grid gap-3 sm:grid-cols-2">
            <label class="block space-y-1 text-xs font-semibold text-accent-700 dark:text-accent-200">
              <span>预设名称</span>
              <input v-model="selected.name" type="text" class="input text-sm font-normal" maxlength="80" :disabled="saving" @input="notice = ''" />
            </label>
            <div class="space-y-1 text-xs font-semibold text-accent-700 dark:text-accent-200">
              <span>建议画幅比例</span>
              <div class="grid grid-cols-4 gap-1 rounded-md border border-accent-200 bg-accent-50 p-0.5 dark:border-dark-700 dark:bg-dark-800" role="radiogroup" aria-label="建议画幅比例">
                <button
                  v-for="opt in RATIO_OPTIONS"
                  :key="opt.value"
                  type="button"
                  role="radio"
                  :aria-checked="selected.aspect_ratio === opt.value"
                  :disabled="saving"
                  class="rounded py-1.5 text-xs transition"
                  :class="selected.aspect_ratio === opt.value ? 'bg-white font-semibold text-accent-950 shadow-sm dark:bg-dark-900 dark:text-white' : 'font-normal text-accent-500 hover:text-accent-900 dark:text-accent-300'"
                  @click="selected.aspect_ratio = opt.value; notice = ''"
                >
                  {{ opt.label }}
                </button>
              </div>
            </div>
          </div>

          <div class="space-y-1 text-xs font-semibold text-accent-700 dark:text-accent-200">
            <span>默认共用主图模式</span>
            <div class="grid grid-cols-2 gap-1 rounded-md border border-accent-200 bg-accent-50 p-0.5 dark:border-dark-700 dark:bg-dark-800" role="radiogroup" aria-label="默认共用主图模式">
              <button
                v-for="opt in STRATEGY_OPTIONS"
                :key="opt.value"
                type="button"
                role="radio"
                :aria-checked="(selected.default_common_strategy || 'preset_slots') === opt.value"
                :disabled="saving"
                class="rounded py-1.5 text-xs transition"
                :class="(selected.default_common_strategy || 'preset_slots') === opt.value ? 'bg-white font-semibold text-accent-950 shadow-sm dark:bg-dark-900 dark:text-white' : 'font-normal text-accent-500 hover:text-accent-900 dark:text-accent-300'"
                @click="selected.default_common_strategy = opt.value; notice = ''"
              >
                {{ opt.label }}
              </button>
            </div>
          </div>

          <label class="flex items-start gap-2.5 rounded-lg border border-accent-200 bg-accent-50/60 px-3 py-2.5 text-xs dark:border-dark-700 dark:bg-dark-800/60">
            <input
              v-model="selected.allow_main_image_text"
              type="checkbox"
              class="mt-0.5 size-4 shrink-0 accent-primary-600"
              :disabled="saving"
              data-testid="preset-allow-main-text"
              @change="notice = ''"
            />
            <span class="space-y-0.5">
              <span class="block font-semibold text-accent-800 dark:text-accent-100">允许主图增加文案</span>
              <span class="block font-normal leading-relaxed text-accent-500 dark:text-accent-400">
                关闭时主图与 SKU 主图保持纯实物无文字；开启后在完整展示所有子 SKU 实物的基础上，允许添加简洁目标语言组合/件数标注（MercadoLibre 建议关闭）。
              </span>
            </span>
          </label>

          <label class="block space-y-1 text-xs font-semibold text-accent-700 dark:text-accent-200">
            <span>简短说明 <span class="font-normal text-accent-500 dark:text-accent-400">（展示在套图弹窗的风格卡片上）</span></span>
            <input v-model="selected.description" type="text" class="input text-sm font-normal" maxlength="300" :disabled="saving" @input="notice = ''" />
          </label>

          <label class="block space-y-1 text-xs font-semibold text-accent-700 dark:text-accent-200">
            <span>统一视觉风格描述</span>
            <textarea v-model="selected.style_prompt" class="input text-sm font-normal" rows="3" maxlength="2000" :disabled="saving" @input="notice = ''" />
          </label>
        </div>

        <!-- 分区 2：固定套图槽位（主图 + 副图核心编排，所配即所得） -->
        <div class="space-y-2.5 border-t border-accent-200 pt-4 dark:border-dark-700">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <button type="button" class="flex flex-wrap items-center gap-1.5 text-left text-xs font-semibold text-accent-950 dark:text-white" @click="slotsOpen = !slotsOpen">
              <span>{{ slotsOpen ? '▾' : '▸' }} 主图与副图固定槽位（{{ selected.slots.length }} / 8）</span>
              <span class="font-normal text-accent-500 dark:text-accent-400">
                {{ (selected.default_common_strategy || 'preset_slots') === 'preset_slots' ? '套图默认严格按以下槽位与数量生成' : '在弹窗切为固定槽位模式时按以下槽位生成' }}
              </span>
            </button>
            <button type="button" class="btn btn-outline btn-xs" :disabled="saving || selected.slots.length >= 8" @click="addSlot">+ 添加槽位</button>
          </div>

          <div v-if="slotsOpen" class="space-y-2">
            <div
              v-for="(slot, idx) in selected.slots"
              :key="slot.key"
              class="space-y-2 rounded-lg border border-accent-200 bg-accent-50/40 p-3 dark:border-dark-700 dark:bg-dark-800/40"
            >
              <div class="flex flex-wrap items-center gap-2">
                <span class="w-5 text-center font-mono text-xs text-accent-500 dark:text-accent-400">{{ idx + 1 }}</span>
                <input v-model="slot.title" :aria-label="`第 ${idx + 1} 张图片的标题`" type="text" class="input min-w-36 flex-1 text-xs font-medium" maxlength="100" :disabled="saving" placeholder="槽位标题" @input="notice = ''" />
                <select v-model="slot.role" :aria-label="`第 ${idx + 1} 张图片的用途`" class="input w-44 text-xs" :disabled="saving || idx === 0" @change="notice = ''">
                  <option v-for="role in ROLE_OPTIONS" :key="role.value" :value="role.value" :disabled="idx > 0 && role.value === 'main'">{{ role.label }}</option>
                </select>
                <div class="flex items-center gap-1">
                  <button
                    type="button"
                    class="btn btn-outline btn-xs px-2"
                    :disabled="saving || idx <= 1"
                    :aria-label="`上移槽位 ${slot.title}`"
                    title="上移槽位顺序"
                    @click="moveSlot(idx, -1)"
                  >
                    ↑
                  </button>
                  <button
                    type="button"
                    class="btn btn-outline btn-xs px-2"
                    :disabled="saving || idx === 0 || idx === selected.slots.length - 1"
                    :aria-label="`下移槽位 ${slot.title}`"
                    title="下移槽位顺序"
                    @click="moveSlot(idx, 1)"
                  >
                    ↓
                  </button>
                  <button
                    v-if="idx > 0"
                    type="button"
                    class="btn btn-danger btn-xs px-2"
                    :disabled="saving || selected.slots.length <= 2"
                    :aria-label="`删除槽位 ${slot.title}`"
                    @click="removeSlot(idx)"
                  >
                    删除
                  </button>
                  <span v-else class="status-badge">固定首图</span>
                </div>
              </div>
              <textarea v-model="slot.prompt" :aria-label="`第 ${idx + 1} 张图片的构图与表达要求`" class="input text-xs" rows="2" maxlength="2000" :disabled="saving" placeholder="该槽位的构图与表达要求" @input="notice = ''" />
            </div>
          </div>
        </div>

        <!-- 分区 3：SKU 与 1 对 1 换风分场景模板 -->
        <div class="space-y-2.5 border-t border-accent-200 pt-4 dark:border-dark-700">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h4 class="text-xs font-semibold text-accent-950 dark:text-white">SKU 与 1 对 1 换风模板</h4>
            <div class="inline-flex flex-wrap gap-0.5 rounded-lg border border-accent-200 bg-accent-50 p-0.5 dark:border-dark-700 dark:bg-dark-800" role="tablist" aria-label="分场景生图模板" @keydown="focusTab">
              <button
                v-for="tab in TEMPLATE_TABS"
                :key="tab.key"
                type="button"
                role="tab"
                v-bind="tabState(templateTab === tab.key)"
                class="rounded-md px-2.5 py-1 text-xs transition"
                :class="templateTab === tab.key ? 'bg-white font-semibold text-accent-950 shadow-sm dark:bg-dark-900 dark:text-white' : 'text-accent-500 hover:text-accent-900 dark:text-accent-300'"
                @click="templateTab = tab.key"
              >
                {{ tab.label }}
              </button>
            </div>
          </div>

          <label class="block">
            <span class="sr-only">{{ activeTemplateLabel }}模板</span>
            <textarea
              v-model="selected[templateTab]"
              :aria-label="`${activeTemplateLabel}模板`"
              class="input text-sm"
              rows="3"
              maxlength="2000"
              :disabled="saving"
              @input="notice = ''"
            />
          </label>

          <div class="flex flex-wrap items-center gap-1.5 rounded-lg bg-accent-50 px-3 py-2 text-xs text-accent-500 dark:bg-dark-800 dark:text-accent-300">
            <span class="font-semibold text-accent-700 dark:text-accent-200">实际生效顺序：</span>
            <span class="status-badge">全局事实与平台底线</span>
            <span aria-hidden="true">→</span>
            <span class="status-badge">当前预设风格 + 槽位 / {{ activeTemplateLabel }}模板</span>
            <span aria-hidden="true">→</span>
            <span class="status-badge" data-tone="success">单次出图「补充/修改要求」</span>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>
