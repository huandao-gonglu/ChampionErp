<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  queryOzonCommissions, updateOzonCommissions,
  type CommissionCommand, type OzonExportPreview,
} from '@/api/ozonExport'
import type { BackendOzonCommissionCandidate, BackendOzonCommissionView } from '@/types/workflow.generated'

const props = defineProps<{ preview: OzonExportPreview; busy: boolean; manual: boolean }>()
const shop = defineModel<string>('shop', { required: true })
const emit = defineEmits<{ pending: [boolean]; changed: [] }>()
const open = ref(false)
const loading = ref(false)
const error = ref('')
const notice = ref('')
const view = ref<BackendOzonCommissionView>()
const picks = ref<BackendOzonCommissionCandidate[]>()
const search = ref('')
const offset = ref(0)
const limit = 8
const selection = ref('')
const form = ref(emptyRule())
const scopes = computed(() => {
  const seen = new Set<string>()
  return props.preview.rows.flatMap(({ fields }) => {
    const name = fields.type
    const id = props.preview.template.type_ids?.[name]
    const brand = fields.brand || ''
    const key = JSON.stringify([id, brand])
    if (!id || seen.has(key)) return []
    seen.add(key)
    return [{ key, name, id, brand, title: fields.title || '' }]
  })
})
const current = computed(() => scopes.value.find(item => item.key === selection.value) ?? scopes.value[0])
const category = computed(() => props.preview.template.category_id)
const locked = computed(() => props.busy || loading.value)
let ticket = 0
let timer: ReturnType<typeof setTimeout> | undefined

function emptyRule() {
  return { band: '', percent: '', valid_from: '', valid_until: '', evidence: '' }
}

onBeforeUnmount(() => {
  ++ticket
  clearTimeout(timer)
})

watch([open, category, () => current.value?.key, shop], () => {
  ++ticket
  clearTimeout(timer)
  selection.value = current.value?.key || ''
  form.value = emptyRule()
  notice.value = error.value = ''
  view.value = undefined
  picks.value = undefined
  search.value = current.value?.name ?? ''
  loading.value = open.value
  if (open.value) timer = setTimeout(() => read(), 150)
})

async function read(start = 0) {
  clearTimeout(timer)
  const id = ++ticket
  loading.value = true
  error.value = ''
  picks.value = undefined
  try {
    const data = await queryOzonCommissions({
      category_id: category.value, type_id: current.value?.id || '', shop: shop.value.trim(),
      q: search.value.trim(), offset: start, limit,
    })
    if (id !== ticket) return
    view.value = data
    offset.value = start
    if (!data.bands.includes(form.value.band)) form.value.band = ''
  } catch (e) {
    if (id === ticket) {
      view.value = undefined
      error.value = e instanceof Error ? e.message : '读取佣金库失败'
    }
  } finally {
    if (id === ticket) loading.value = false
  }
}

type Operation = Omit<CommissionCommand, 'revision'>

async function run(operation: Operation) {
  if (!view.value || locked.value) return
  const id = ++ticket
  error.value = notice.value = ''
  emit('pending', true)
  let saved = false
  try {
    const result = await updateOzonCommissions({
      category_id: category.value, type_id: current.value?.id, revision: view.value.revision,
      ...operation,
    })
    if (ticket !== id) return
    if (operation.action === 'recommend') {
      picks.value = result.items ?? []
      notice.value = picks.value.length ? 'AI 推荐仅供选择，确认后才会应用。' : '没有合适的推荐，请尝试搜索。'
    } else {
      saved = true
      notice.value = '已保存佣金资料'
      form.value = emptyRule()
    }
  } catch (e) {
    if (ticket === id) error.value = e instanceof Error ? e.message : '更新佣金资料失败'
  } finally {
    if (ticket === id) emit('pending', false)
  }
  if (saved) {
    emit('changed')
    await read()
  }
}

function importFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || locked.value) return
  if (!/\.xlsx$/i.test(file.name) || file.size > 8 * 1024 * 1024) {
    error.value = '请选择不超过 8 MB 的中国/香港佣金表 XLSX'
    return
  }
  const id = ticket
  const reader = new FileReader()
  reader.onload = () => {
    if (ticket === id) void run({ action: 'import', xlsx_base64: String(reader.result).split(',')[1] })
  }
  reader.onerror = () => { error.value = '读取佣金表失败' }
  reader.readAsDataURL(file)
}
</script>

<template>
  <section class="mt-3 space-y-2 border-t border-slate-200 pt-3 text-xs dark:border-dark-700" aria-label="Ozon 佣金库">
    <div class="flex flex-wrap items-center gap-3">
      <label class="inline-flex items-center gap-2">
        目标 Ozon 店铺
        <input
          v-model="shop" class="input w-52 text-xs" aria-label="目标 Ozon 店铺" list="ozon-commission-shops"
          maxlength="120" placeholder="留空仅用基础费率" :disabled="busy || manual"
        />
        <datalist id="ozon-commission-shops">
          <option v-for="name in view?.shops ?? preview.pricing.commission_shops" :key="name" :value="name" />
        </datalist>
      </label>
      <button type="button" class="btn btn-secondary text-xs" :disabled="busy" :aria-expanded="open" @click="open = !open">
        {{ open ? '收起佣金库' : '佣金库与店铺修正' }}
      </button>
      <span v-if="manual" class="muted">本次手填佣金优先，清空后恢复自动匹配。</span>
      <span v-else-if="preview.pricing.commission_version" class="muted">
        {{ preview.pricing.commission_origin }} · {{ preview.pricing.commission_effective_from }} 生效 · {{ preview.pricing.commission_version.slice(0, 8) }}
      </span>
    </div>
    <div v-if="open" class="space-y-3">
      <p v-if="error" role="alert" class="text-rose-700 dark:text-rose-300">{{ error }}</p>
      <p v-if="notice" role="status">{{ notice }}</p>
      <div class="flex flex-wrap items-center gap-2">
        <button class="btn btn-secondary" :disabled="locked" @click="read()">重新读取</button>
        <button class="btn btn-secondary" :disabled="locked || !view" @click="run({ action: 'refresh' })">在线更新官方表</button>
        <label class="btn btn-secondary cursor-pointer">
          导入佣金表
          <input type="file" accept=".xlsx" class="sr-only" :disabled="locked || !view" @change="importFile" />
        </label>
        <span v-if="loading" class="muted">读取中…</span>
        <span v-else-if="view?.version" class="muted">
          中国/香港 rFBS · {{ view.origin }} · {{ view.effective_from }} 生效 · {{ view.imported_at.slice(0, 10) }} 入库
        </span>
        <span v-else class="muted">需要含 Full ChinaHK 明细的费率表</span>
      </div>
      <p v-if="!current" class="muted">请先在商品编辑中确认模板类型。</p>
      <template v-else-if="view?.version">
        <div class="flex flex-wrap items-center gap-2">
          <select v-model="selection" aria-label="商品类型与品牌" class="input max-w-80" :disabled="locked">
            <option v-for="item in scopes" :key="item.key" :value="item.key">{{ item.name }} · {{ item.brand || '空品牌' }}</option>
          </select>
          <span>类型 ID {{ current.id }} · {{ view.mapping || '自动匹配' }}</span>
          <button v-if="view.mapping" class="btn btn-secondary" :disabled="locked" @click="run({ action: 'unmap' })">解除映射</button>
        </div>
        <form class="flex flex-wrap items-center gap-2" @submit.prevent="read()">
          <input v-model="search" class="input w-60" aria-label="搜索佣金类型" maxlength="200" placeholder="中文、俄文或英文名称" :disabled="busy" />
          <button class="btn btn-secondary" :disabled="locked">搜索</button>
          <button
            type="button" class="btn btn-secondary" :disabled="locked"
            title="将类型、示例商品标题和候选名称发给配置的 AI"
            @click="run({ action: 'recommend', type_name: current.name, title: current.title.slice(0, 500) })"
          >
            AI 推荐类型
          </button>
          <span class="muted">费率依次为 {{ view.bands.join(' / ') }} ₽</span>
        </form>
        <div class="max-h-52 divide-y divide-slate-200 overflow-auto dark:divide-dark-700">
          <div v-for="item in picks ?? view.items" :key="item.id" class="flex items-center gap-3 py-2">
            <div class="min-w-0 flex-1 break-words">
              <b>{{ item.name_zh || item.name_en || item.name_ru }} · {{ item.category_zh || item.category_en || item.category_ru }}</b>
              <div class="muted">{{ item.name_ru }} · {{ item.category_ru }}</div>
              <div v-for="(rate, i) in item.rates" :key="i">{{ rate }}</div>
            </div>
            <button class="btn btn-secondary shrink-0" :disabled="locked" @click="run({ action: 'map', candidate_id: item.id })">
              确认并记住类型
            </button>
          </div>
        </div>
        <div v-if="!picks" class="flex items-center gap-3">
          <span>{{ view.total ? `共 ${view.total} 项` : '未找到候选，可缩短关键词后重试。' }}</span>
          <button v-if="offset" :disabled="locked" @click="read(offset - limit)">上一页</button>
          <button v-if="offset + limit < view.total" :disabled="locked" @click="read(offset + limit)">下一页</button>
        </div>
        <p class="muted">映射适用于此模板类目和类型的所有品牌。店铺修正仅用于选中的品牌、价格档和有效期，同档保存会替换原记录。</p>
        <form
          v-if="shop.trim() && !manual" class="flex flex-wrap items-end gap-2" @submit.prevent="run({
            action: 'correct', shop: shop.trim(), brand: current.brand, ...form,
          })"
        >
          <label>价格档 ₽
            <select v-model="form.band" class="input block" required :disabled="locked">
              <option value="" disabled>请选择</option>
              <option v-for="band in view.bands" :key="band">{{ band }}</option>
            </select>
          </label>
          <label>店铺费率 %<input v-model="form.percent" class="input block w-24" inputmode="decimal" required :disabled="locked" /></label>
          <label>起始日<input v-model="form.valid_from" class="input block" type="date" required :disabled="locked" /></label>
          <label>截止日<input v-model="form.valid_until" class="input block" type="date" required :disabled="locked" /></label>
          <label>核实依据<input v-model="form.evidence" class="input block" placeholder="后台记录或订单号" maxlength="300" required :disabled="locked" /></label>
          <button class="btn btn-secondary" :disabled="locked">保存店铺修正</button>
        </form>
        <p v-else class="muted">使用自动佣金并填入目标 Ozon 店铺名称后，可记录后台核实的费率。</p>
        <div v-for="rule in view.corrections" :key="JSON.stringify([rule.brand, rule.band])" class="flex items-center gap-2">
          <span>{{ rule.shop }} · {{ rule.brand || '空品牌' }} · {{ rule.band }} ₽ · {{ rule.percent }}% · {{ rule.valid_from }} 至 {{ rule.valid_until }} · {{ rule.evidence }}</span>
          <button class="btn btn-secondary" :disabled="locked" @click="run({ action: 'remove', shop: rule.shop, brand: rule.brand, band: rule.band })">移除修正</button>
        </div>
      </template>
    </div>
  </section>
</template>
