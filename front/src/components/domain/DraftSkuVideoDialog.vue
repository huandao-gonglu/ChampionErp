<script setup lang="ts">
import { computed, ref } from 'vue'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import VideoOrderButtons from './VideoOrderButtons.vue'
import { maxVideos, orderedVideos, videoDuration, videoModeLabel, type DraftVideoState } from '@/utils/draftVideos'
import type { BackendVideoAsset } from '@/types/workflow'

const props = defineProps<{ videos: DraftVideoState; skuIds: string[]; disabled: boolean }>()
const emit = defineEmits<{ close: []; preview: [item: BackendVideoAsset] }>()
type Mode = 'shared' | 'own' | 'off'
const modes = [{ key: 'shared', label: '跟随共用' }, { key: 'own', label: '单独选择' }, { key: 'off', label: '不带视频' }] as const
const selectedId = ref(props.skuIds[0] ?? '')
const choices = computed(() => {
  const ids = new Set(props.skuIds)
  return props.videos.skus.filter(sku => ids.has(sku.row.sku_id))
})
const current = computed(() => choices.value.find(sku => sku.row.sku_id === selectedId.value))
// 切换 SKU 时保留弹窗内暂选，取消时整批丢弃。
const edits = ref(new Map<string, { mode: Mode; ids: string[] }>())
const edit = computed(() => {
  const ids = current.value?.row.overrides.video_asset_ids
  return edits.value.get(selectedId.value) ?? { mode: ids === undefined ? 'shared' : ids.length ? 'own' : 'off', ids: ids ?? [] }
})
const shown = computed(() => {
  const { shared, pool } = props.videos
  if (edit.value.mode === 'off') return []
  if (edit.value.mode === 'shared') return orderedVideos(pool, shared).filter(item => shared.includes(item.id))
  return orderedVideos(pool, edit.value.ids)
})
const incomplete = computed(() => choices.value.find(sku => {
  const change = edits.value.get(sku.row.sku_id)
  return change?.mode === 'own' && !change.ids.length
}))

function update(mode: Mode, ids = edit.value.ids) {
  edits.value.set(selectedId.value, { mode, ids })
}
function toggle(id: string, checked: boolean) {
  const ids = edit.value.ids
  if (checked && ids.length >= maxVideos) return
  update('own', checked ? [...ids, id] : ids.filter(key => key !== id))
}
function apply() {
  if (props.disabled || incomplete.value) return
  for (const { row } of choices.value) {
    const change = edits.value.get(row.sku_id)
    if (!change) continue
    if (change.mode === 'shared') delete row.overrides.video_asset_ids
    else row.overrides.video_asset_ids = change.mode === 'off' ? [] : [...change.ids]
  }
  emit('close')
}
</script>

<template>
  <WorkspaceDialog open title="设置 SKU 视频" width="540px" @close="emit('close')">
    <div v-if="current" class="grid gap-3 text-sm">
      <select v-if="choices.length > 1" v-model="selectedId" class="input" aria-label="设置视频的 SKU">
        <option v-for="{ row, name, mode } in choices" :key="row.sku_id" :value="row.sku_id">
          {{ name }} · {{ edits.has(row.sku_id) ? '已修改' : mode }}{{ row.selected ? '' : ' · 未选发布' }}
        </option>
      </select>
      <p v-else class="break-all font-semibold">{{ current.name }}</p>
      <p v-if="!current.row.selected" class="text-xs text-warning-700 dark:text-warning-300">此 SKU 未选发布，设置视频不会将它加入发布。</p>
      <div class="flex flex-wrap gap-2" role="group" aria-label="视频使用方式">
        <button
          v-for="mode in modes" :key="mode.key" type="button" class="btn btn-sm flex-1 whitespace-nowrap"
          :class="mode.key === edit.mode ? 'btn-primary' : 'btn-outline'" :aria-pressed="mode.key === edit.mode"
          @click="update(mode.key)"
        >
          {{ mode.label }}
        </button>
      </div>
      <p v-if="edit.mode === 'off'" class="muted text-xs">本次发布不提交视频，不会删除平台已有视频。</p>
      <p v-else-if="edit.mode === 'shared'" class="muted text-xs">
        {{ videos.shared.length ? videoModeLabel(undefined, videos.shared) + ' 个视频，顺序与共用素材同步。' : '尚未勾选共用视频，当前不带视频。' }}
      </p>
      <p v-else class="muted text-xs">只发布此处勾选的视频，替换共用选择。已选 {{ edit.ids.length }} / {{ maxVideos }}</p>
      <p v-if="edit.mode === 'own' && !shown.length" class="muted text-xs">请先从「添加素材」上传或导入视频。</p>
      <div v-for="item in shown" :key="item.id" class="flex min-w-0 items-center gap-2.5 border-t border-accent-200 pt-3 dark:border-dark-700">
        <label v-if="edit.mode === 'own'" class="grid size-7 shrink-0 cursor-pointer place-items-center">
          <input
            type="checkbox" class="size-4 accent-primary-600" :checked="edit.ids.includes(item.id)"
            :aria-label="`选用视频 ${item.filename}`" :disabled="!edit.ids.includes(item.id) && edit.ids.length >= maxVideos"
            @change="toggle(item.id, ($event.target as HTMLInputElement).checked)"
          >
        </label>
        <button type="button" class="flex min-w-0 flex-1 items-center gap-2 text-left" :aria-label="`预览视频 ${item.filename}`" @click="emit('preview', item)">
          <img :src="'/file?video=' + item.id + '&poster=1'" class="size-12 rounded-md bg-accent-100 object-contain dark:bg-dark-800" alt="" loading="lazy">
          <span class="min-w-0"><span class="block truncate" :title="item.filename">{{ item.filename }}</span><span class="muted text-xs">{{ videoDuration(item.duration) }}</span></span>
        </button>
        <VideoOrderButtons v-if="edit.mode === 'own'" :id="item.id" :ids="edit.ids" :name="item.filename" :disabled="disabled" @reorder="update('own', $event)" />
      </div>
    </div>
    <template #footer>
      <span v-if="incomplete" class="mr-auto text-xs text-warning-700 dark:text-warning-300">请为 {{ incomplete.name }} 勾选视频或选择「不带视频」</span>
      <button type="button" class="btn btn-outline btn-sm" @click="emit('close')">取消</button>
      <button type="button" class="btn btn-primary btn-sm" :disabled="disabled || !current || !!incomplete" @click="apply">确定</button>
    </template>
  </WorkspaceDialog>
</template>
