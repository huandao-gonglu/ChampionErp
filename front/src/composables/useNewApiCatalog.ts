import { computed, ref } from 'vue'
import { testAiModel } from '@/api/workflow/settings'

interface CatalogItem {
  id: string
  label: string
  prefix: string
}

interface Model {
  name?: unknown
  id?: unknown
  model?: unknown
  system_managed?: unknown
}

function catalogItems(raw: unknown): CatalogItem[] {
  const items = new Map<string, CatalogItem>()
  for (const row of Array.isArray(raw) ? raw : []) {
    const id = String(row?.id || '').trim()
    if (!id || items.has(id)) continue
    const channel = Array.isArray(row.channel_names)
      ? row.channel_names.filter((name: unknown) => typeof name === 'string' && name.trim()).join(' / ')
      : ''
    const ratio = row.group_ratio
    const valid = (typeof ratio === 'number' || (typeof ratio === 'string' && ratio.trim()))
      && Number.isFinite(Number(ratio)) && Number(ratio) >= 0
    const prefix = channel ? channel + '（' + (valid ? Number(ratio) + '×' : '倍率未知') + '）' : ''
    items.set(id, { id, prefix, label: prefix + id })
  }
  return [...items.values()]
}

// 目录随当前设置页或对话偏好实例存活，显示前缀不写回模型名和请求 ID。
export function useNewApiCatalog() {
  const items = ref<CatalogItem[]>([])
  const loading = ref(false)
  const error = ref('')
  const byId = computed(() => new Map(items.value.map(item => [item.id, item])))
  let pending: Promise<CatalogItem[]> | undefined
  let lastRead = 0

  function load(id: string, refresh = false) {
    if (pending) return pending
    if (!refresh && Date.now() - lastRead < 60_000) return Promise.resolve(items.value)
    loading.value = true
    error.value = ''
    pending = testAiModel({
      id, system_managed: true, probe_capabilities: false, test_trigger: 'manual_model_list',
    }).then(result => {
      if (!result.ok) throw new Error(result.error || result.message || '读取 New API 目录失败')
      items.value = catalogItems(result.raw.available_models)
      lastRead = Date.now()
      return items.value
    }).catch(cause => {
      lastRead = 0
      items.value = []
      error.value = cause instanceof Error ? cause.message : '暂时无法获取模型目录'
      return items.value
    }).finally(() => {
      loading.value = false
      pending = undefined
    })
    return pending
  }

  function prefix(model: Model): string {
    if (!model.system_managed) return ''
    return byId.value.get(String(model.model))?.prefix || ''
  }
  function label(model: Model) {
    return prefix(model) + String(model.name || model.id || '未命名模型')
  }
  return { load, items, error, loading, label, prefix }
}
