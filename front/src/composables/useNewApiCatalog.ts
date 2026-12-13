import { ref } from 'vue'
import { testAiModel } from '@/api/workflow/settings'

interface CatalogItem {
  id: string
}

function catalogItems(raw: unknown): CatalogItem[] {
  const ids = new Set<string>()
  for (const row of Array.isArray(raw) ? raw : []) {
    const id = String(row?.id || '').trim()
    if (id) ids.add(id)
  }
  return Array.from(ids, id => ({ id }))
}

export function useNewApiCatalog() {
  const items = ref<CatalogItem[]>([])
  const loading = ref(false)
  const error = ref('')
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

  return { load, items, error, loading }
}
