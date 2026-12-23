<script setup lang="ts">
import { focusTab, tabState } from '@/utils/tabNavigation'
import type { DesktopImageAction, DesktopImageSetAction } from '@/utils/desktopHandoff'
import { vDesktop } from '@/utils/desktopHandoffDirective'
import { modelOperationReason } from '@/utils/desktop'
import { computed, ref, watch } from 'vue'
import {
  PhArrowClockwise,
  PhArrowCounterClockwise,
  PhArrowLeft,
  PhArrowRight,
  PhCaretDown,
  PhCheckCircle,
  PhDotsSixVertical,
  PhEye,
  PhFilmStrip,
  PhImageSquare,
  PhMagicWand,
  PhMagnifyingGlassPlus,
  PhPlus,
  PhSparkle,
  PhStar,
  PhTranslate,
  PhTrash,
  PhVideoCamera,
  PhWarningCircle,
} from '@phosphor-icons/vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import ToolbarPopover from '@/components/layout/ToolbarPopover.vue'
import ProductVideoPanel from './ProductVideoPanel.vue'
import DraftRegionVideos from './DraftRegionVideos.vue'
import DraftSkuVideoDialog from './DraftSkuVideoDialog.vue'
import SourceVideoCard from './SourceVideoCard.vue'
import { draftVideoState, maxVideos, pendingSourceVideos } from '@/utils/draftVideos'
import type { VideoPoolResult } from '@/api/productVideos'
import DraftSkuImagePreview from './DraftSkuImagePreview.vue'
import DraftImageSetDialog, { type ImageSetDialogScope } from './DraftImageSetDialog.vue'
import { filterUnresolvedMissingSkuGroups, handleImageFallback, imageFallbackUrl, imageOriginalUrl, imagePreviewUrl, imageSourceLabel, imageThumbUrl, imageUrl, skuImageAssignments } from '@/utils/draftImages'
import type { DraftDetail, DraftProductContext, ImageAsset } from '@/types/workflow'
import type { DraftImageWorkbenchController } from '@/composables/useDraftImageWorkbench'

const props = defineProps<{ draft: DraftDetail; productContext: DraftProductContext; loading: boolean; controller: DraftImageWorkbenchController }>()
const emit = defineEmits<{ poolChange: [result: VideoPoolResult] }>()
const videoPanel = ref<InstanceType<typeof ProductVideoPanel>>()
const videoSkuIds = ref<string[]>([])
const videos = computed(() => props.draft.platform === 'yandex' ? draftVideoState(props.draft, props.productContext) : undefined)
const unimportedSourceVideos = computed(() =>
  videos.value ? pendingSourceVideos(props.productContext.sourceVideos, props.productContext.videoPool) : [],
)
const videoActionBusy = computed(() => busy.value || Boolean(videoPanel.value?.uploadControlBusy) || Boolean(videoPanel.value?.canResume))
const videoSummary = computed(() => {
  if (!videos.value) return ''
  const { following, individual, selected } = videos.value
  const off = selected.length - following - individual
  return [following && `${following} 个跟随共用`, individual && `${individual} 个用专属视频`, off && `${off} 个不带视频`].filter(Boolean).join(' · ')
})
function editImageVideos(id: string) {
  videoSkuIds.value = videos.value?.byImage.get(id)?.map(sku => sku.row.sku_id) ?? []
}
function imageVideoLabel(id: string) {
  const skus = videos.value?.byImage.get(id) ?? []
  return skus.length === 1 ? skus[0]!.mode : `设置 ${skus.length} 个 SKU 的视频`
}
function dropVideo(event: DragEvent) {
  const file = event.dataTransfer?.files[0]
  if (file && videos.value) videoPanel.value?.openAdd(file)
}
const selected = ref<string[]>([])
const preview = ref<ImageAsset | null>(null)
const previewOpen = ref(false)
const imageSetOpen = ref(false)
const imageSetInitialScope = ref<ImageSetDialogScope | undefined>(undefined)
const imageSetDialog = ref<InstanceType<typeof DraftImageSetDialog>>()
const skuFilter = ref<'all' | 'bound' | 'missing'>('all')
const imageReason = computed(() => modelOperationReason('image.translate'))
const dialog = ref<'edit' | 'translate' | 'remove' | 'add' | 'reset' | null>(null)
const isModelAction = computed(() => dialog.value === 'edit' || dialog.value === 'translate')
const targets = ref<string[]>([])
const prompt = ref('')
const additions = ref<string[]>([])
const input = ref<HTMLInputElement | null>(null)
const dragging = ref('')
const busy = computed(() => props.loading || props.controller.busy.value)
const batch = computed(() => props.controller.batch.value)
const skuInspection = computed(() => props.controller.skuInspection?.value || null)
const notice = computed(() => props.controller.notice.value)
const byId = computed(() => new Map(props.productContext.imagePool.map(image => [image.id, image])))
const assignments = computed(() =>
  skuImageAssignments(props.productContext.skuItems, props.draft)
    .filter(sku => sku.selected && props.draft.skuItems.some(row => row.sku_id === sku.skuId)),
)
const commonIds = computed(() => [...props.draft.images].sort((a, b) => a.order - b.order).map(ref => ref.assetId))
const PROCESSED_IMAGE_ORIGINS = new Set(['ai_translated', 'ai_generated', 'local_upload', 'chatgpt_import'])
const imagePrepMode = computed(() => {
  const prep = props.draft.raw?.image_preparation
  return prep && typeof prep === 'object' ? String((prep as Record<string, unknown>).mode || '').trim().toLowerCase() : ''
})
const hasProcessedCommonImage = computed(() => commonIds.value.some(id => PROCESSED_IMAGE_ORIGINS.has(String(byId.value.get(id)?.origin || ''))))
const imagesReady = computed(() => commonIds.value.length > 0 && (imagePrepMode.value === 'generated' || imagePrepMode.value === 'kept' || hasProcessedCommonImage.value))
const hasDerivedCommonImage = computed(() => commonIds.value.some(id => Boolean(byId.value.get(id)?.derivedFromId)))
const hasSkuImageOverride = computed(() => props.draft.skuItems.some(row => row.selected && row.overrides.image_asset_id != null))
const hasManualImageModification = computed(() => Boolean(String(props.draft.raw?.images_manually_modified_at || '').trim()))
const canResetOriginal = computed(() =>
  imagesReady.value
  || hasDerivedCommonImage.value
  || hasSkuImageOverride.value
  || hasManualImageModification.value
  || Boolean(batch.value)
  || (!commonIds.value.length && props.productContext.imagePool.some(
    image => !PROCESSED_IMAGE_ORIGINS.has(String(image.origin || '')) && !image.derivedFromId && image.status !== 'empty',
  )),
)
const skuIds = computed(() => [...new Set(assignments.value.map(sku => sku.imageAssetId).filter(Boolean))])
const missingClearGroups = computed(() =>
  filterUnresolvedMissingSkuGroups(
    skuInspection.value?.missing_with_facts,
    props.draft,
    assignments.value,
    byId.value,
    props.productContext.skuItems,
  ),
)
const missingAmbiguousGroups = computed(() =>
  filterUnresolvedMissingSkuGroups(
    skuInspection.value?.missing_needs_visual_fact,
    props.draft,
    assignments.value,
    byId.value,
    props.productContext.skuItems,
  ),
)
const localMissingSelectedSkus = computed(() => assignments.value.filter(sku => sku.selected && (!sku.imageAssetId || !byId.value.has(sku.imageAssetId))))
const missingGroupCount = computed(() => {
  const inspected = missingClearGroups.value.length + missingAmbiguousGroups.value.length
  return inspected > 0 ? inspected : localMissingSelectedSkus.value.length
})
const missingSkuTotalCount = computed(() => {
  const inspected = [...missingClearGroups.value, ...missingAmbiguousGroups.value].reduce((sum, group) => sum + group.sku_ids.length, 0)
  return inspected > 0 ? inspected : localMissingSelectedSkus.value.length
})
const hasMissingSkus = computed(() => missingGroupCount.value > 0)
const hasSkuTargets = computed(() => assignments.value.some(sku => sku.selected && byId.value.has(sku.imageAssetId)) || hasMissingSkus.value)
const currentIds = computed(() => [...new Set([...commonIds.value, ...skuIds.value])])
const skuCountByImage = computed(() => {
  const counts = new Map<string, number>()
  for (const sku of assignments.value) {
    if (!sku.imageAssetId) continue
    counts.set(sku.imageAssetId, (counts.get(sku.imageAssetId) || 0) + 1)
  }
  return counts
})
const skuNamesByImage = computed(() => {
  const names = new Map<string, string[]>()
  for (const sku of assignments.value) {
    if (!sku.imageAssetId) continue
    const values = names.get(sku.imageAssetId) || []
    values.push(sku.name)
    names.set(sku.imageAssetId, values)
  }
  return new Map([...names].map(([id, values]) => [id, values.join('、')]))
})
const canProcess = computed(() => selected.value.length > 0 && selected.value.every(id => byId.value.has(id)))
const imageActions = [
  { key: 'translate', label: '翻译图片', icon: PhTranslate },
  { key: 'edit', label: 'AI 修改', icon: PhMagicWand },
] as const
const canOpenImageSet = computed(() => !!(currentIds.value.length || hasSkuTargets.value || batch.value?.image_set))
const selectedCommon = computed(() => selected.value.filter(id => commonIds.value.includes(id)))
const available = computed(() => props.productContext.imagePool.filter(image => !commonIds.value.includes(image.id)))
const regions = computed(() => [
  { id: 'common' as const, title: videos.value ? '共用素材' : '共用主图', ids: commonIds.value },
  { id: 'sku' as const, title: videos.value ? 'SKU 素材' : 'SKU 图片', ids: skuIds.value },
])
const visibleBoundSkuIds = computed(() => (skuFilter.value === 'missing' ? [] : skuIds.value))
const showMissingCards = computed(() => hasMissingSkus.value && skuFilter.value !== 'bound')
const failedIds = computed(() => batch.value?.image_set ? [] : batch.value?.items.filter(item => item.status === 'failed' && !item.outcome_unknown && currentIds.value.includes(item.source_id)).map(item => item.source_id) || [])
const previewCommonIndex = computed(() => (preview.value ? commonIds.value.indexOf(preview.value.id) : -1))

function name(id: string) {
  const ref = props.draft.images.find(image => image.assetId === id)
  return ref?.label || assignments.value.find(sku => sku.imageAssetId === id)?.name || '共用图片'
}
function status(id: string) {
  if (batch.value?.image_set) return ''
  const item = batch.value?.items.find(item => item.source_id === id)
  if (item?.outcome_unknown) return '结果待确认'
  if (item?.status === 'failed') return item.error || '处理失败'
  if (item?.status === 'queued') return '等待处理'
  if (item?.status === 'running') return '处理中'
  if (batch.value?.items.some(item => item.status === 'success' && item.result_urls.includes(imageUrl(byId.value.get(id)!)))) return '已更新'
  return ''
}
function statusTone(id: string): 'danger' | 'warning' | 'success' | 'info' {
  const item = batch.value?.items.find(item => item.source_id === id)
  if (item?.outcome_unknown) return 'warning'
  if (item?.status === 'failed') return 'danger'
  if (item?.status === 'queued' || item?.status === 'running') return 'info'
  return 'success'
}
function metaTag(image: ImageAsset) {
  if (image.targetLanguage) return `${imageSourceLabel(image)} · ${image.targetLanguage}`
  return imageSourceLabel(image)
}
function resolutionLabel(image: ImageAsset) {
  return image.width && image.height ? `${image.width}×${image.height}` : ''
}
function orderBadge(index: number) {
  return index === 0 ? '01 主图' : String(index + 1).padStart(2, '0')
}
function toggle(id: string, checked: boolean) {
  selected.value = checked ? [...new Set([...selected.value, id])] : selected.value.filter(value => value !== id)
}
function selectRegion(ids: string[]) {
  const valid = ids.filter(id => byId.value.has(id) || commonIds.value.includes(id))
  selected.value = valid.every(id => selected.value.includes(id)) ? selected.value.filter(id => !ids.includes(id)) : [...new Set([...selected.value, ...valid])]
}
function open(action: 'edit' | 'translate' | 'remove' | 'add' | 'reset') {
  if (busy.value) return
  targets.value = action === 'reset' ? [] : [...(action === 'remove' ? selectedCommon.value : selected.value)]
  additions.value = []; prompt.value = ''; dialog.value = action
}
function openImageSet(scope?: ImageSetDialogScope) {
  imageSetInitialScope.value = scope
  imageSetOpen.value = true
}
function pendingImageAction(): DesktopImageAction | undefined {
  if (dialog.value === 'edit' || dialog.value === 'translate') {
    return { action: dialog.value, imageIds: [...targets.value], prompt: prompt.value }
  }
}
function restoreImageAction(state: DesktopImageAction) {
  selected.value = [...state.imageIds]
  targets.value = [...state.imageIds]
  prompt.value = state.prompt
  dialog.value = state.action
}
function restoreImageSetAction(action: DesktopImageSetAction) {
  imageSetInitialScope.value = undefined
  imageSetDialog.value?.restoreAction(action)
  imageSetOpen.value = true
}
defineExpose({ pendingImageAction, restoreImageAction, restoreImageSetAction })

function submit() {
  if (busy.value) return
  const action = dialog.value
  const ids = [...targets.value]
  if (action === 'edit' && !prompt.value.trim()) return
  dialog.value = null; selected.value = []
  if (action === 'reset') void props.controller.resetOriginal?.()
  else if (action === 'remove') void props.controller.remove(ids)
  else if (action === 'add') void props.controller.add([...additions.value])
  else if (action) void props.controller.start(action, ids, prompt.value.trim())
}
function drop(id: string) {
  if (busy.value || !dragging.value || id === dragging.value) { dragging.value = ''; return }
  const ids = commonIds.value.filter(value => value !== dragging.value)
  ids.splice(commonIds.value.indexOf(id), 0, dragging.value)
  dragging.value = ''
  void props.controller.reorder(ids)
}
function move(id: string, step: number) {
  if (busy.value) return
  const ids = [...commonIds.value]
  const from = ids.indexOf(id), to = from + step
  if (to < 0 || to >= ids.length) return
  ids.splice(from, 1); ids.splice(to, 0, id)
  void props.controller.reorder(ids)
}
function setAsMain(id: string) {
  if (busy.value) return
  const ids = [...commonIds.value]
  const from = ids.indexOf(id)
  if (from <= 0) return
  ids.splice(from, 1)
  ids.unshift(id)
  void props.controller.reorder(ids)
}
function files(event: Event) {
  const node = event.target as HTMLInputElement
  const uploads = Array.from(node.files || [])
  node.value = ''; dialog.value = null
  void props.controller.upload(uploads)
}
watch(currentIds, ids => { selected.value = selected.value.filter(id => ids.includes(id)) })
watch(() => props.draft.draftId, () => { selected.value = []; dialog.value = null; preview.value = null; imageSetOpen.value = false; imageSetInitialScope.value = undefined; skuFilter.value = 'all'; videoSkuIds.value = []; previewOpen.value = false })
watch(hasMissingSkus, has => { if (!has && skuFilter.value !== 'all') skuFilter.value = 'all' })
watch(busy, value => { if (value) dragging.value = '' })
</script>

<template>
  <section v-show="!imageSetOpen" class="space-y-5" :aria-label="videos ? '草稿图片与视频' : '草稿图片处理'" @dragover.prevent @drop.prevent="dropVideo">
    <!-- 顶部状态与次操作行 -->
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div class="min-w-0 flex-1 space-y-1">
        <div class="flex flex-wrap items-center gap-2">
          <h2 class="card-title">{{ videos ? '图片与视频' : '图片处理' }}</h2>
          <span v-if="draft.platform" class="status-badge">{{ draft.platform }} · {{ draft.language }}</span>
          <span
            v-if="imagesReady"
            data-testid="draft-images-ready-badge"
            class="status-badge"
            data-tone="success"
          >
            <span class="status-dot" aria-hidden="true" />
            图片已就绪
          </span>
          <span v-else-if="commonIds.length" class="status-badge" data-tone="warning">
            <span class="status-dot" aria-hidden="true" />
            待处理或确认原图
          </span>
        </div>
        <p class="muted truncate text-xs">{{ productContext.sourceTitle || productContext.title }}</p>
      </div>
      <div class="flex shrink-0 flex-wrap items-center gap-2">
        <button
          v-if="commonIds.length && !imagesReady && controller.confirmKeep"
          data-testid="confirm-keep-images"
          class="btn btn-outline btn-sm"
          type="button"
          :disabled="busy"
          @click="controller.confirmKeep()"
        >
          <PhCheckCircle :size="14" aria-hidden="true" />确认原图可用
        </button>
        <button
          v-if="canResetOriginal && controller.resetOriginal"
          data-testid="reset-original-images"
          class="btn btn-outline btn-sm shrink-0"
          type="button"
          :disabled="busy"
          @click="open('reset')"
        >
          <PhArrowCounterClockwise :size="14" aria-hidden="true" />恢复原图
        </button>
        <button class="btn btn-outline btn-sm shrink-0" type="button" @click="previewOpen = true">
          <PhEye :size="14" aria-hidden="true" />发布预览
        </button>
      </div>
    </header>

    <!-- 粘性双区工具栏：左侧主流程与勾选批处理，右侧撤销/重做 -->
    <div
      class="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-accent-200 bg-accent-50 px-3.5 py-2.5 shadow-sm dark:border-dark-700 dark:bg-dark-900"
      :aria-label="videos ? '图片与视频工具栏' : '图片处理工具栏'"
    >
      <div class="flex flex-wrap items-center gap-2">
        <ToolbarPopover v-if="videos" label="添加素材" :width="216" :disabled="busy">
          <template #trigger><PhPlus :size="14" />添加素材</template>
          <template #default="{ close }">
            <button type="button" class="btn btn-ghost btn-sm w-full !justify-start" @click="close(); open('add')">
              <PhImageSquare :size="16" />添加图片
            </button>
            <button type="button" class="btn btn-ghost btn-sm w-full !justify-start" @click="close(); videoPanel?.openAdd()">
              <PhVideoCamera :size="16" />上传或导入视频
            </button>
            <button
              type="button"
              class="btn btn-ghost btn-sm w-full !justify-start"
              :disabled="!productContext.imagePool.length"
              @click="close(); videoPanel?.openComposeImages(selected.length ? selected : commonIds)"
            >
              <PhFilmStrip :size="16" />图集合成视频
            </button>
            <p v-if="unimportedSourceVideos.length" class="muted px-2 pt-1 text-xs">有 {{ unimportedSourceVideos.length }} 个采集视频待导入</p>
          </template>
        </ToolbarPopover>
        <ToolbarPopover v-if="videos" label="批量处理图片" :width="216">
          <template #trigger>{{ selected.length ? `处理图片（${selected.length}）` : '批量处理图片' }}</template>
          <template #default="{ close }">
            <button
              v-for="action in imageActions" :key="action.key" class="btn btn-ghost btn-sm w-full !justify-start" type="button"
              :disabled="!!imageReason || busy || !canProcess" @click="close(); open(action.key)"
            >
              <component :is="action.icon" :size="15" />{{ action.label }}
            </button>
            <button class="btn btn-ghost btn-sm w-full !justify-start" type="button" :disabled="!canOpenImageSet" @click="close(); openImageSet()">
              <PhSparkle :size="15" />{{ batch?.image_set ? '查看套图' : '生成套图' }}
            </button>
            <p v-if="!selected.length" class="muted px-2 pt-1 text-xs">勾选图片后可翻译或修改。</p>
          </template>
        </ToolbarPopover>
        <template v-else>
          <button
            class="btn btn-primary btn-sm"
            type="button"
            :disabled="!canOpenImageSet"
            @click="openImageSet()"
          >
            <PhSparkle :size="14" weight="fill" aria-hidden="true" />{{ batch?.image_set ? '查看套图' : '生成套图' }}
          </button>

          <span class="hidden h-4 w-px bg-accent-200 sm:inline-block dark:bg-dark-700" aria-hidden="true" />

          <div
            class="inline-flex min-h-8 items-center gap-1.5 rounded-lg border px-2.5 text-xs transition"
            :class="selected.length
              ? 'border-primary-200 bg-primary-50 font-semibold text-primary-700 dark:border-primary-500/35 dark:bg-primary-500/15 dark:text-primary-200'
              : 'border-transparent bg-transparent px-1 font-medium text-accent-500 dark:text-accent-400'"
          >
            <span>{{ selected.length ? `已选 ${selected.length} 张` : '勾选图片开始处理' }}</span>
          </div>

          <button
            v-for="action in imageActions" :key="action.key" class="btn btn-outline btn-sm" type="button"
            :disabled="!!imageReason || busy || !canProcess" @click="open(action.key)"
          >
            <component :is="action.icon" :size="14" aria-hidden="true" />{{ action.label }}
          </button>
          <button class="btn btn-outline btn-sm" type="button" :disabled="busy" @click="open('add')">
            <PhPlus :size="14" aria-hidden="true" />添加图片
          </button>
        </template>
        <button v-if="!videos || selected.length" class="btn btn-outline btn-sm" type="button" :disabled="!selected.length" @click="selected = []">{{ videos ? '取消图片选择' : '取消选择' }}</button>
        <button
          v-if="selectedCommon.length"
          class="btn btn-danger btn-sm"
          type="button"
          :disabled="busy"
          @click="open('remove')"
        >
          <PhTrash :size="14" aria-hidden="true" />移出共用区（{{ selectedCommon.length }}）
        </button>
      </div>

      <div class="ml-auto flex flex-wrap items-center gap-1.5">
        <span v-if="videos" class="status-badge mr-1" :data-tone="videos.withVideo ? 'success' : undefined" aria-live="polite">
          <PhVideoCamera :size="14" />{{ videos.withVideo }} / {{ videos.selected.length }} 个 SKU 带视频
        </span>
        <button
          v-if="!videos || controller.undoLabel.value"
          class="btn btn-outline btn-sm"
          type="button"
          :disabled="busy || !controller.undoLabel.value"
          :title="controller.undoLabel.value ? `撤销：${controller.undoLabel.value}` : '本次打开尚无可撤销操作；关闭或刷新后清空历史'"
          @click="controller.undo()"
        >
          <PhArrowCounterClockwise :size="14" aria-hidden="true" />{{ videos ? '撤销图片操作' : '撤销' }}<span v-if="controller.undoLabel.value" class="sr-only">：{{ controller.undoLabel.value }}</span>
        </button>
        <button
          v-if="!videos || controller.redoLabel.value"
          class="btn btn-outline btn-sm"
          type="button"
          :disabled="busy || !controller.redoLabel.value"
          :title="controller.redoLabel.value ? `重做：${controller.redoLabel.value}` : '没有可重做的操作'"
          @click="controller.redo()"
        >
          <PhArrowClockwise :size="14" aria-hidden="true" />{{ videos ? '重做图片操作' : '重做' }}<span v-if="controller.redoLabel.value" class="sr-only">：{{ controller.redoLabel.value }}</span>
        </button>
      </div>
    </div>

    <!-- 紧凑缺图 SKU 诊断态势条 -->
    <div
      v-if="hasMissingSkus"
      data-testid="missing-sku-banner"
      class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-warning-200 bg-warning-50/75 px-3.5 py-2.5 dark:border-warning-500/30 dark:bg-warning-500/10"
    >
      <div class="flex min-w-0 flex-1 flex-wrap items-center gap-x-2.5 gap-y-1 text-xs">
        <span class="status-badge" data-tone="warning">
          <span class="status-dot" aria-hidden="true" />
          缺图诊断
        </span>
        <span class="font-semibold text-accent-950 dark:text-white">
          检测到 {{ missingSkuTotalCount }} 个已选 SKU 缺少独立原图<span v-if="missingClearGroups.length + missingAmbiguousGroups.length > 0">（去重合并为 {{ missingGroupCount }} 组）</span>
        </span>
        <span class="text-accent-500 dark:text-accent-300">
          <template v-if="missingClearGroups.length || missingAmbiguousGroups.length">
            <span v-if="missingClearGroups.length" class="font-medium text-success-700 dark:text-success-200">{{ missingClearGroups.length }} 组规格明确（可按预设自动合成）</span>
            <span v-if="missingClearGroups.length && missingAmbiguousGroups.length"> · </span>
            <span v-if="missingAmbiguousGroups.length" class="font-medium text-warning-700 dark:text-warning-200">{{ missingAmbiguousGroups.length }} 组外观模糊（需补充外观描述后合成）</span>
          </template>
          <template v-else>点击右侧可直接打开套图抽屉按规格一键补画缺图 SKU。</template>
        </span>
      </div>
      <button
        type="button"
        data-testid="quick-fill-missing-skus"
        class="btn btn-primary btn-xs shrink-0"
        @click="openImageSet('missing_only')"
      >
        仅补画缺图 SKU
      </button>
    </div>

    <!-- 批次进度 / 通知条 -->
    <div
      v-if="notice || batch"
      role="status"
      class="flex flex-wrap items-center gap-3 rounded-xl border border-accent-200 bg-accent-50 px-3.5 py-2.5 text-xs dark:border-dark-700 dark:bg-dark-800/70"
    >
      <span v-if="notice" class="font-medium text-accent-800 dark:text-accent-100">{{ notice }}</span>
      <span v-else-if="batch?.image_set" class="font-medium text-accent-800 dark:text-accent-100">
        {{ batch.terminal ? '套图生成结束' : '正在生成套图' }} · {{ batch.completed }} / {{ batch.total }} 张 · 成功 {{ batch.success }} 张，可查看套图并选择采用。
      </span>
      <span v-else-if="batch && !batch.terminal" class="font-medium text-accent-800 dark:text-accent-100">
        正在处理 {{ batch.total }} 张图片 · {{ batch.completed }} / {{ batch.total }} 完成
      </span>
      <span v-else-if="batch" class="font-medium text-accent-800 dark:text-accent-100">
        上次处理：成功 {{ batch.success }} 张<span v-if="batch.failed" class="text-danger-600 dark:text-danger-300"> · {{ batch.failed }} 张未完成，保留旧图</span>
      </span>
      <button
        v-if="batch?.image_set && !notice"
        type="button"
        class="ml-auto font-semibold text-primary-700 hover:underline dark:text-primary-300"
        @click="openImageSet()"
      >
        打开套图验收
      </button>
      <button
        v-if="failedIds.length"
        type="button"
        class="ml-auto font-semibold text-primary-700 underline dark:text-primary-300"
        @click="selected = [...failedIds]"
      >
        选中失败项
      </button>
    </div>

    <p
      v-if="imageReason"
      role="status"
      class="flex items-center gap-2 rounded-xl border border-warning-200 bg-warning-50/70 px-3.5 py-2 text-xs text-warning-800 dark:border-warning-500/30 dark:bg-warning-500/10 dark:text-warning-200"
    >
      <PhWarningCircle :size="15" class="shrink-0" aria-hidden="true" />
      <span>{{ imageReason }}</span>
    </p>

    <ProductVideoPanel
      v-if="videos" :key="draft.draftId" ref="videoPanel" :product-id="productContext.productId"
      :source-videos="productContext.sourceVideos" :images="productContext.imagePool"
      :product-title="productContext.title" :loading="busy" @pool-change="emit('poolChange', $event)"
    />
    <DraftSkuVideoDialog
      v-if="videos && videoSkuIds.length" :videos="videos" :sku-ids="videoSkuIds" :disabled="busy"
      @close="videoSkuIds = []" @preview="videoPanel?.play($event)"
    />

    <!-- 图片的批量勾选和视频发布选择保持独立。 -->
    <section
      v-for="region in regions"
      :key="region.id"
      :data-region="region.id"
      class="space-y-3.5 border-b border-accent-200 pb-6 last:border-0 last:pb-0 dark:border-dark-700"
    >
      <header class="flex flex-wrap items-center gap-2.5">
        <h3 class="text-sm font-bold text-accent-950 dark:text-white">{{ region.title }}</h3>
        <p class="text-xs text-accent-500 dark:text-accent-400">
          <template v-if="videos && region.id === 'common'">
            {{ region.ids.length }} 张图片 · 已选 {{ videos.shared.length }} / {{ maxVideos }} 个视频
            <span v-if="unimportedSourceVideos.length"> · {{ unimportedSourceVideos.length }} 个采集视频待导入</span>
            <span v-if="videos.shared.length && !videos.following" class="text-warning-700 dark:text-warning-300"> · 当前没有 SKU 跟随共用视频</span>
          </template>
          <template v-else-if="region.id === 'common'">{{ region.ids.length }} 张 · 每个 SKU 都携带 · 悬停可快捷调序或设为首图</template>
          <template v-else>
            {{ region.ids.length }} 张独立原图<span v-if="hasMissingSkus"> · {{ missingGroupCount }} 组缺图待补</span>
            <span v-if="videoSummary"> · {{ videoSummary }}</span>
          </template>
        </p>
        <button
          v-if="videos && region.id === 'sku' && videos.skus.length" type="button" class="btn btn-outline btn-sm"
          :disabled="busy" @click="videoSkuIds = videos.skus.map(sku => sku.row.sku_id)"
        >
          <PhVideoCamera :size="14" />设置 SKU 视频
        </button>

        <div
          v-if="region.id === 'sku' && hasMissingSkus"
          class="inline-flex rounded-lg border border-accent-200 bg-accent-50 p-0.5 text-xs dark:border-dark-700 dark:bg-dark-800"
          role="tablist"
          aria-label="SKU 图片筛选"
          @keydown="focusTab"
        >
          <button
            type="button"
            role="tab"
            v-bind="tabState(skuFilter === 'all')"
            class="rounded-md px-2.5 py-1 transition"
            :class="skuFilter === 'all' ? 'bg-white font-semibold text-accent-950 shadow-sm dark:bg-dark-900 dark:text-white' : 'text-accent-500 hover:text-accent-900 dark:text-accent-300'"
            @click="skuFilter = 'all'"
          >
            全部
          </button>
          <button
            type="button"
            role="tab"
            v-bind="tabState(skuFilter === 'bound')"
            class="rounded-md px-2.5 py-1 transition"
            :class="skuFilter === 'bound' ? 'bg-white font-semibold text-accent-950 shadow-sm dark:bg-dark-900 dark:text-white' : 'text-accent-500 hover:text-accent-900 dark:text-accent-300'"
            @click="skuFilter = 'bound'"
          >
            已有原图 ({{ region.ids.length }})
          </button>
          <button
            type="button"
            role="tab"
            v-bind="tabState(skuFilter === 'missing')"
            class="rounded-md px-2.5 py-1 transition"
            :class="skuFilter === 'missing' ? 'bg-white font-semibold text-warning-700 shadow-sm dark:bg-dark-900 dark:text-warning-200' : 'text-warning-700 dark:text-warning-300'"
            @click="skuFilter = 'missing'"
          >
            缺图待补 ({{ missingGroupCount }})
          </button>
        </div>

        <span v-if="region.id === 'common'" class="ml-auto hidden text-xs text-accent-400 sm:inline dark:text-accent-400">拖动手柄或方向键可调序</span>
        <button
          type="button"
          :class="region.id === 'common' ? 'ml-auto sm:ml-3' : 'ml-auto'"
          class="text-xs font-semibold text-primary-700 hover:underline disabled:opacity-45 dark:text-primary-300"
          :disabled="!region.ids.length"
          @click="selectRegion(region.ids)"
        >
          {{ region.ids.length && region.ids.every(id => selected.includes(id)) ? (videos ? '取消全选图片' : '取消本区选择') : (videos ? '全选图片' : '全选本区') }}
        </button>
      </header>

      <div class="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6">
        <article
          v-for="(id, idx) in (region.id === 'sku' ? visibleBoundSkuIds : region.ids)"
          :key="id"
          :data-image-id="id"
          class="group flex min-w-0 flex-col overflow-hidden rounded-2xl border bg-white transition dark:bg-dark-900"
          :class="selected.includes(id)
            ? 'border-primary-500 ring-2 ring-primary-200 dark:border-primary-500 dark:ring-primary-500/35'
            : 'border-accent-200 hover:border-accent-300 dark:border-dark-700 dark:hover:border-dark-600'"
          @dragover.prevent
          @drop.prevent="region.id === 'common' && drop(id)"
        >
          <div class="relative aspect-square bg-accent-50 dark:bg-dark-800">
            <button
              type="button"
              class="block h-full w-full overflow-hidden p-1.5 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary-500"
              :disabled="!byId.has(id)"
              :aria-label="`放大图片 ${name(id)}`"
              @click="preview = byId.get(id) || null"
            >
              <img
                v-if="byId.has(id)"
                :src="imagePreviewUrl(byId.get(id)!)"
                loading="lazy"
                decoding="async"
                referrerpolicy="no-referrer"
                :alt="name(id)"
                :draggable="false"
                class="h-full w-full object-contain transition-transform duration-200 group-hover:scale-[1.03]"
                @error="handleImageFallback($event, imageFallbackUrl(byId.get(id)!, 'preview'))"
              />
              <span v-else class="flex h-full items-center justify-center text-xs font-medium text-danger-600">图片缺失</span>
            </button>

            <!-- 左上角：勾选框 + 序号/SKU数量徽标 -->
            <div class="absolute left-2 top-2 flex items-center gap-1.5">
              <label class="grid size-6 cursor-pointer place-items-center rounded-lg border border-accent-200/90 bg-white/95 shadow-sm backdrop-blur-sm transition hover:border-primary-400 dark:border-dark-600 dark:bg-dark-900/90">
                <input
                  type="checkbox"
                  class="size-3.5 cursor-pointer accent-primary-600"
                  :aria-label="`选择处理图片 ${id}`"
                  :disabled="region.id === 'sku' && !byId.has(id)"
                  :checked="selected.includes(id)"
                  @change="toggle(id, ($event.target as HTMLInputElement).checked)"
                />
              </label>
              <span
                v-if="region.id === 'common'"
                data-testid="common-order-badge"
                class="rounded-sm px-1.5 py-0.5 text-caption font-semibold leading-tight shadow-sm"
                :class="idx === 0 ? 'bg-primary-600 text-white' : 'bg-accent-950/70 text-white'"
              >
                {{ orderBadge(idx) }}
              </span>
              <span
                v-else-if="skuCountByImage.get(id)"
                class="rounded-sm border border-accent-200/90 bg-white/95 px-1.5 py-0.5 text-caption font-semibold leading-tight text-accent-700 shadow-sm dark:border-dark-600 dark:bg-dark-900/90 dark:text-accent-200"
              >
                {{ skuCountByImage.get(id) }} 个 SKU
              </span>
            </div>

            <!-- 右上角：来源/语言微标 -->
            <span
              v-if="byId.has(id) && byId.get(id)?.targetLanguage"
              class="pointer-events-none absolute right-2 top-2 rounded-sm bg-accent-950/65 px-1.5 py-0.5 text-caption font-semibold uppercase tracking-wide text-white"
            >
              {{ byId.get(id)?.targetLanguage }}
            </span>

            <!-- 处理状态条（优先于悬停快操） -->
            <span
              v-if="byId.has(id) && status(id)"
              class="absolute inset-x-0 bottom-0 truncate px-2 py-1 text-caption font-medium text-white"
              :class="statusTone(id) === 'danger' ? 'bg-danger-600/90' : statusTone(id) === 'warning' ? 'bg-warning-600/90' : statusTone(id) === 'info' ? 'bg-info-600/90' : 'bg-primary-600/90'"
              :title="status(id)"
            >
              {{ status(id) }}
            </span>

            <!-- 共用主图悬停快捷操作条 -->
            <div
              v-else-if="region.id === 'common' && byId.has(id)"
              class="absolute inset-x-1.5 bottom-1.5 flex items-center justify-between gap-1 rounded-lg bg-accent-950/80 px-1.5 py-1 text-caption text-white opacity-0 backdrop-blur-sm transition-opacity group-focus-within:opacity-100 group-hover:opacity-100"
            >
              <button
                type="button"
                class="inline-flex items-center gap-0.5 rounded px-1 py-0.5 hover:bg-white/15"
                title="放大查看"
                @click="preview = byId.get(id) || null"
              >
                <PhMagnifyingGlassPlus :size="12" aria-hidden="true" />放大
              </button>
              <button
                v-if="idx > 0"
                type="button"
                data-testid="quick-set-main"
                class="inline-flex items-center gap-0.5 rounded px-1 py-0.5 font-medium text-primary-300 hover:bg-white/15 disabled:opacity-40"
                :disabled="busy"
                :aria-label="`设为首图 ${name(id)}`"
                @click="setAsMain(id)"
              >
                <PhStar :size="11" weight="fill" aria-hidden="true" />设主图
              </button>
              <span v-else class="px-1 text-caption font-semibold text-primary-300">当前首图</span>
              <div class="flex items-center gap-0.5">
                <button
                  type="button"
                  class="rounded p-0.5 hover:bg-white/15 disabled:opacity-35"
                  :disabled="busy || idx === 0"
                  :aria-label="`左移共用图片 ${name(id)}`"
                  title="前移一位"
                  @click="move(id, -1)"
                >
                  <PhArrowLeft :size="12" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  class="rounded p-0.5 hover:bg-white/15 disabled:opacity-35"
                  :disabled="busy || idx === region.ids.length - 1"
                  :aria-label="`右移共用图片 ${name(id)}`"
                  title="后移一位"
                  @click="move(id, 1)"
                >
                  <PhArrowRight :size="12" aria-hidden="true" />
                </button>
              </div>
            </div>

            <!-- SKU 卡片右下角分辨率微标 -->
            <span
              v-else-if="byId.has(id) && resolutionLabel(byId.get(id)!)"
              class="pointer-events-none absolute bottom-1.5 right-1.5 rounded-sm bg-accent-950/60 px-1.5 py-0.5 text-caption font-medium tabular-nums text-white"
            >
              {{ resolutionLabel(byId.get(id)!) }}
            </span>
          </div>

          <!-- 卡片底部精简信息区 -->
          <div class="flex flex-1 flex-col justify-between gap-1.5 p-2.5">
            <div class="flex items-center justify-between gap-1.5">
              <span class="truncate text-xs font-semibold text-accent-900 dark:text-accent-100" :title="name(id)">{{ name(id) }}</span>
              <button
                v-if="region.id === 'common'"
                type="button"
                class="shrink-0 cursor-grab rounded p-0.5 text-accent-400 transition hover:bg-accent-100 hover:text-accent-700 focus-visible:ring-2 focus-visible:ring-primary-500 disabled:cursor-default disabled:opacity-40 dark:hover:bg-dark-800 dark:hover:text-accent-200"
                :draggable="!busy"
                :disabled="busy"
                :aria-label="`排序共用图片 ${name(id)}`"
                title="拖动排序，也可用左右方向键调整"
                @dragstart="dragging = id; $event.dataTransfer?.setData('text/plain', id)"
                @dragend="dragging = ''"
                @keydown.left.prevent="move(id, -1)"
                @keydown.right.prevent="move(id, 1)"
              >
                <PhDotsSixVertical :size="14" weight="bold" aria-hidden="true" />
              </button>
            </div>

            <div v-if="byId.has(id)" class="flex items-center justify-between gap-1 text-caption text-accent-500 dark:text-accent-400">
              <span class="truncate">{{ metaTag(byId.get(id)!) }}</span>
              <span v-if="region.id === 'common' && resolutionLabel(byId.get(id)!)" class="shrink-0 tabular-nums">{{ resolutionLabel(byId.get(id)!) }}</span>
            </div>

            <p
              v-if="skuNamesByImage.has(id)"
              class="line-clamp-2 text-caption text-accent-600 dark:text-accent-300"
              :title="`关联 SKU：${skuNamesByImage.get(id)}`"
            >
              关联 SKU：{{ skuNamesByImage.get(id) }}
            </p>
            <div v-if="region.id === 'sku' && commonIds.includes(id)" class="pt-0.5">
              <span class="status-badge !text-caption" data-tone="info">同时用于共用区 · 同一张图片</span>
            </div>
            <button
              v-if="region.id === 'sku' && videos?.byImage.has(id)" type="button"
              class="flex min-h-6 items-center gap-1.5 text-xs font-medium text-primary-700 hover:underline dark:text-primary-300"
              :aria-label="`设置 ${skuNamesByImage.get(id)} 的视频`" :disabled="busy" @click="editImageVideos(id)"
            >
              <PhVideoCamera :size="14" />
              {{ imageVideoLabel(id) }}
              <PhCaretDown :size="12" class="ml-auto" />
            </button>
          </div>
        </article>

        <DraftRegionVideos
          v-if="videos && (region.id === 'common' || skuFilter === 'all')"
          :videos="videos" :region="region.id" :disabled="videoActionBusy"
          :reprocess-task="id => videoPanel?.reprocessTask(id)"
          :video-error="id => videoPanel?.videoError(id) || ''"
          @preview="videoPanel?.play($event)" @edit-audio="videoPanel?.openAudioEditor($event)"
          @clear-error="videoPanel?.clearVideoError($event)"
          @change-shared="draft.videoAssetIds = $event" @edit-skus="videoSkuIds = $event"
        />
        <template v-if="videos && region.id === 'common'">
          <SourceVideoCard
            v-for="(item, idx) in unimportedSourceVideos"
            :key="item.url"
            :item="item"
            :index="idx"
            :importing="Boolean(videoPanel?.sourceImportTask(item.url))"
            :progress="videoPanel?.sourceImportTask(item.url)?.progress"
            :progress-label="videoPanel?.sourceImportTask(item.url)?.label"
            :error="videoPanel?.sourceImportError(item.url)"
            :disabled="busy"
            @preview="videoPanel?.playSource(item)"
            @import="videoPanel?.importSource(item)"
            @import-options="videoPanel?.openSourceImporter(item)"
            @clear-error="videoPanel?.clearSourceImportError(item.url)"
          />
        </template>

        <!-- 缺图 SKU 卡片（与图片卡同构对齐） -->
        <template v-if="region.id === 'sku' && showMissingCards">
          <article
            v-for="group in missingClearGroups"
            :key="`clear-${group.group_key}`"
            data-testid="missing-sku-card-clear"
            class="flex min-w-0 flex-col overflow-hidden rounded-2xl border border-dashed border-success-300 bg-success-50/40 dark:border-success-500/40 dark:bg-success-500/10"
          >
            <div class="flex aspect-square flex-col items-center justify-center gap-2 border-b border-dashed border-success-200 bg-white/75 p-3 text-center dark:border-success-500/30 dark:bg-dark-900/60">
              <PhImageSquare :size="24" class="text-success-600 dark:text-success-300" aria-hidden="true" />
              <span class="status-badge" data-tone="success"><span class="status-dot" aria-hidden="true" />缺图 · 可自动合成</span>
              <p class="line-clamp-2 text-caption text-accent-500 dark:text-accent-300">{{ group.auto_description || '将按预设基于基准图合成' }}</p>
            </div>
            <div class="flex flex-1 flex-col justify-between gap-2 p-2.5">
              <p class="line-clamp-2 text-xs font-semibold text-accent-950 dark:text-white" :title="group.names.join('、')">{{ group.names.join('、') }}</p>
              <button type="button" class="btn btn-outline btn-xs w-full" @click="openImageSet('missing_only')">直接按预设补画</button>
            </div>
          </article>

          <article
            v-for="group in missingAmbiguousGroups"
            :key="`amb-${group.group_key}`"
            data-testid="missing-sku-card-ambiguous"
            class="flex min-w-0 flex-col overflow-hidden rounded-2xl border border-dashed border-warning-300 bg-warning-50/50 dark:border-warning-500/40 dark:bg-warning-500/10"
          >
            <div class="flex aspect-square flex-col items-center justify-center gap-2 border-b border-dashed border-warning-200 bg-white/75 p-3 text-center dark:border-warning-500/30 dark:bg-dark-900/60">
              <PhWarningCircle :size="24" class="text-warning-600 dark:text-warning-300" aria-hidden="true" />
              <span class="status-badge" data-tone="warning"><span class="status-dot" aria-hidden="true" />缺图 · 需补外观描述</span>
              <p class="line-clamp-2 text-caption text-accent-500 dark:text-accent-300">选定基准图并填写外观事实后可合成</p>
            </div>
            <div class="flex flex-1 flex-col justify-between gap-2 p-2.5">
              <p class="line-clamp-2 text-xs font-semibold text-accent-950 dark:text-white" :title="group.names.join('、')">{{ group.names.join('、') }}</p>
              <button type="button" class="btn btn-outline btn-xs w-full" @click="openImageSet('missing_only')">补充外观并补画</button>
            </div>
          </article>

          <template v-if="!missingClearGroups.length && !missingAmbiguousGroups.length">
            <article
              v-for="sku in localMissingSelectedSkus"
              :key="`local-missing-${sku.skuId}`"
              data-testid="missing-sku-card-local"
              class="flex min-w-0 flex-col overflow-hidden rounded-2xl border border-dashed border-warning-300 bg-warning-50/40 dark:border-warning-500/40 dark:bg-warning-500/10"
            >
              <div class="flex aspect-square flex-col items-center justify-center gap-2 border-b border-dashed border-accent-200 bg-white/75 p-3 text-center dark:border-dark-700 dark:bg-dark-900/60">
                <PhImageSquare :size="24" class="text-warning-600 dark:text-warning-300" aria-hidden="true" />
                <span class="status-badge" data-tone="warning"><span class="status-dot" aria-hidden="true" />缺少 SKU 原图</span>
              </div>
              <div class="flex flex-1 flex-col justify-between gap-2 p-2.5">
                <p class="line-clamp-2 text-xs font-semibold text-accent-950 dark:text-white">{{ sku.name }}</p>
                <button type="button" class="btn btn-outline btn-xs w-full" @click="openImageSet('missing_only')">前往补画</button>
              </div>
            </article>
          </template>
        </template>
      </div>

      <p
        v-if="region.id === 'common' ? !region.ids.length && !videos?.common.length && !unimportedSourceVideos.length : (!visibleBoundSkuIds.length && !showMissingCards && !(skuFilter === 'all' && videos?.exclusive.length))"
        class="muted py-6 text-xs"
      >
        {{ region.id === 'common' ? '暂无共用图片，可从上方添加。' : '暂无独立的 SKU 图片。' }}
      </p>
    </section>

    <footer class="flex flex-wrap items-center justify-between gap-4 border-t border-accent-200 pt-3 text-xs text-accent-500 dark:border-dark-700 dark:text-accent-400">
      <span>共 {{ currentIds.length }} 张图片（已去重）</span>
      <span v-if="videos">上传、导入和处理音频只保存视频素材。勾选后保存草稿，正式发布时才会将所选视频提交到 Yandex。</span>
      <span v-else>点击图片可放大查看；悬停共用图可一键设主图或左右调序</span>
    </footer>
    <input ref="input" type="file" accept="image/*" multiple class="hidden" @change="files" />
  </section>

  <!-- 放大预览弹窗（附带元数据与快捷设主图） -->
  <WorkspaceDialog :open="Boolean(preview)" title="图片预览" :modal="false" @close="preview = null">
    <div v-if="preview" class="space-y-4">
      <div class="flex items-center justify-center rounded-xl border border-accent-200 bg-accent-50 p-3 dark:border-dark-700 dark:bg-dark-800">
        <img :src="imageOriginalUrl(preview)" decoding="async" referrerpolicy="no-referrer" alt="图片完整预览" class="mx-auto max-h-[64dvh] max-w-full object-contain" @error="handleImageFallback($event, imageFallbackUrl(preview, 'preview'))" />
      </div>
      <div class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent-200 bg-accent-50/70 px-3.5 py-2.5 text-xs dark:border-dark-700 dark:bg-dark-800/70">
        <div class="flex flex-wrap items-center gap-2">
          <span class="font-semibold text-accent-950 dark:text-white">{{ name(preview.id) }}</span>
          <span class="status-badge">{{ metaTag(preview) }}</span>
          <span v-if="resolutionLabel(preview)" class="status-badge tabular-nums">{{ resolutionLabel(preview) }}</span>
          <span v-if="skuNamesByImage.has(preview.id)" class="text-accent-600 dark:text-accent-300">关联 SKU：{{ skuNamesByImage.get(preview.id) }}</span>
        </div>
        <button
          v-if="previewCommonIndex > 0"
          type="button"
          class="btn btn-outline btn-xs"
          :disabled="busy"
          @click="setAsMain(preview.id); preview = null"
        >
          <PhStar :size="12" weight="fill" aria-hidden="true" />设为共用主图
        </button>
      </div>
    </div>
  </WorkspaceDialog>

  <WorkspaceDialog :open="previewOpen" :title="videos ? '发布预览 · Yandex' : '发布图片预览'" :modal="false" @close="previewOpen = false">
    <DraftSkuImagePreview v-if="previewOpen" :draft="draft" :images="productContext.imagePool" :assignments="assignments" :videos="videos" @play="videoPanel?.play($event)" />
  </WorkspaceDialog>

  <DraftImageSetDialog
    ref="imageSetDialog"
    :open="imageSetOpen"
    :initial-scope="imageSetInitialScope"
    :draft="draft"
    :images="productContext.imagePool"
    :reference-ids="commonIds.length ? commonIds : currentIds"
    :controller="controller"
    :loading="loading"
    :skus="assignments"
    @close="imageSetOpen = false; imageSetInitialScope = undefined"
  />

  <WorkspaceDialog
    :open="Boolean(dialog)"
    :title="dialog === 'edit' ? 'AI 修改' : dialog === 'translate' ? '翻译图片' : dialog === 'remove' ? `移出 ${targets.length} 张共用主图？` : dialog === 'reset' ? '恢复为初始原图？' : '添加共用图片'"
    :modal="false"
    :close-disabled="busy"
    @close="dialog = null"
  >
    <form v-desktop="dialog === 'edit' ? 'image.translate' : false" class="space-y-5" @submit.prevent="submit">
      <template v-if="dialog === 'reset'">
        <p class="text-sm">将把当前草稿的共用主图、SKU 图片绑定和图片准备状态恢复为商品初始原图，并清除当前工作台的作图批次记录。</p>
        <p class="muted text-xs">已生成、翻译或上传的图片文件仍保留在商品素材池中，不影响其他平台草稿，后续仍可通过「添加图片」重新选用。</p>
      </template>
      <template v-else-if="dialog === 'add'">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <p class="muted text-xs">从本地上传新图片，或从商品素材池勾选添加到本草稿共用区。</p>
          <button class="btn btn-outline btn-sm" type="button" :disabled="busy" @click="input?.click()">上传新图片</button>
        </div>
        <div v-if="available.length" class="grid max-h-80 grid-cols-3 gap-3 overflow-y-auto sm:grid-cols-5">
          <label
            v-for="image in available"
            :key="image.id"
            class="relative cursor-pointer overflow-hidden rounded-xl border bg-accent-50 p-1 transition dark:bg-dark-800"
            :class="additions.includes(image.id) ? 'border-primary-500 ring-2 ring-primary-200 dark:ring-primary-500/35' : 'border-accent-200 hover:border-accent-300 dark:border-dark-700'"
          >
            <img :src="imageThumbUrl(image)" loading="lazy" decoding="async" referrerpolicy="no-referrer" alt="可添加图片" class="aspect-square w-full object-contain" @error="handleImageFallback($event, imageFallbackUrl(image, 'thumb'))" />
            <input
              v-model="additions"
              type="checkbox"
              :value="image.id"
              :aria-label="`添加共用图片 ${image.id}`"
              class="absolute left-2 top-2 size-4 accent-primary-600"
            />
          </label>
        </div>
        <p v-else class="muted py-6 text-center text-xs">商品素材池中的图片已全部在共用区内，可点击右上角上传新图片。</p>
      </template>
      <template v-else>
        <p v-if="dialog !== 'remove'" class="muted text-xs">已选 {{ targets.length }} 张 · 使用当前显示的图片</p>
        <div class="flex max-h-48 flex-wrap gap-2.5 overflow-y-auto">
          <img
            v-for="id in targets"
            :key="id"
            :src="byId.has(id) ? imageThumbUrl(byId.get(id)!) : ''"
            loading="lazy"
            decoding="async"
            referrerpolicy="no-referrer"
            :alt="name(id)"
            class="size-20 rounded-lg border border-accent-200 bg-accent-50 object-contain p-1 dark:border-dark-700 dark:bg-dark-800"
            @error="byId.has(id) && handleImageFallback($event, imageFallbackUrl(byId.get(id)!, 'thumb'))"
          />
        </div>
        <template v-if="dialog === 'remove'">
          <p class="text-sm">将从本草稿全部 SKU 的共用图中移出。</p>
          <p class="muted text-xs">图片文件和独立的 SKU 图片关联保留，可撤销。</p>
        </template>
        <template v-else>
          <p v-if="imageReason" role="status" class="muted text-xs">{{ imageReason }}</p>
          <label v-if="dialog === 'edit'" class="block text-sm font-medium">
            修改要求
            <textarea v-model="prompt" class="input mt-2" rows="5" placeholder="例如：修正标题文字，保留每张图各自的商品颜色和版式。" />
          </label>
          <p v-else class="text-sm">翻译为 {{ draft.language }}。</p>
          <p class="muted text-xs">处理成功后自动使用新图，可撤销。失败的图片继续使用当前图。</p>
        </template>
      </template>
      <div class="flex justify-end gap-2.5">
        <button type="button" class="btn btn-outline btn-sm" :disabled="busy" @click="dialog = null">取消</button>
        <button
          type="submit"
          :data-testid="dialog === 'reset' ? 'confirm-reset-original-images' : undefined"
          class="btn btn-primary btn-sm"
          :disabled="busy || (isModelAction && !!imageReason) || (dialog === 'edit' && !prompt.trim()) || (dialog === 'add' && !additions.length)"
        >
          {{ dialog === 'reset' ? '确认恢复原图' : dialog === 'remove' ? '移出共用区' : dialog === 'add' ? `添加 ${additions.length} 张` : `开始处理 ${targets.length} 张` }}
        </button>
      </div>
    </form>
  </WorkspaceDialog>
</template>
