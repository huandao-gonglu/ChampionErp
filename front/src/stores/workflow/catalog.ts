import { ref, shallowRef } from 'vue'
import { defineStore } from 'pinia'
import { createEmptyDraftDetail, createEmptyDraftProductContext, createEmptyProduct } from '@/constants/initialState'
import type { DraftDetail, DraftIndexItem, DraftProductContext, Product, ProductIndexItem } from '@/types/workflow'

export const useWorkflowCatalogStore = defineStore('workflow-catalog', () => {
  const product = ref<Product>(createEmptyProduct())
  const publishedSkuIds = ref<string[]>([])
  const productsIndex = ref<ProductIndexItem[]>([])
  const draftsIndex = ref<DraftIndexItem[]>([])
  const currentDraft = ref<DraftDetail>(createEmptyDraftDetail())
  const currentDraftServerSnapshot = shallowRef<DraftDetail | null>(null)
  const currentDraftProductContext = ref<DraftProductContext>(createEmptyDraftProductContext())
  const imagePrompt = ref('')

  return {
    product,
    publishedSkuIds,
    productsIndex,
    draftsIndex,
    currentDraft,
    currentDraftServerSnapshot,
    currentDraftProductContext,
    imagePrompt,
  }
})
