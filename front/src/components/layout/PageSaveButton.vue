<script setup lang="ts">
import { PhCheckCircle, PhFloppyDisk, PhSpinnerGap, PhWarningCircle } from '@phosphor-icons/vue'
import type { PageSaveAction } from '@/composables/usePageSaveAction'

const props = withDefaults(defineProps<{
  action: PageSaveAction
  showFeedback?: boolean
}>(), {
  showFeedback: false,
})

function handleClick(event: MouseEvent) {
  if (props.action.disabled || props.action.busy) return
  if (props.action.form) {
    // 浏览器中由原生 form 属性触发表单校验与提交；未挂载到 document.body 的测试环境回退调用 requestSubmit。
    const button = event.currentTarget as HTMLButtonElement | null
    if (button && !button.form && props.action.submitForm) {
      props.action.submitForm()
    }
    return
  }
  props.action.onClick?.()
}
</script>

<template>
  <div class="inline-flex min-w-0 max-w-full flex-wrap items-center justify-end gap-2">
    <span
      v-if="props.showFeedback && props.action.feedback"
      :role="props.action.feedbackTone === 'error' ? 'alert' : 'status'"
      data-testid="page-save-feedback"
      class="inline-flex max-w-md items-center gap-1 text-xs font-medium"
      :class="props.action.feedbackTone === 'error'
        ? 'text-red-600 dark:text-red-400'
        : 'text-green-700 dark:text-green-400'"
    >
      <PhWarningCircle v-if="props.action.feedbackTone === 'error'" :size="14" class="shrink-0" aria-hidden="true" />
      <PhCheckCircle v-else :size="14" class="shrink-0" aria-hidden="true" />
      <span class="break-words" :title="props.action.feedback">{{ props.action.feedback }}</span>
    </span>
    <button
      :type="props.action.form ? 'submit' : 'button'"
      :form="props.action.form || undefined"
      :data-testid="props.action.testId || 'page-save-button'"
      :title="props.action.title || undefined"
      :disabled="props.action.disabled || props.action.busy"
      :aria-busy="props.action.busy || undefined"
      class="btn btn-primary page-save-btn"
      @click="handleClick"
    >
      <PhSpinnerGap v-if="props.action.busy" :size="15" class="animate-spin" aria-hidden="true" />
      <PhFloppyDisk v-else :size="15" aria-hidden="true" />{{ props.action.label }}
    </button>
  </div>
</template>
