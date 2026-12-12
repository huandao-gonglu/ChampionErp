<script setup lang="ts">
const props = withDefaults(defineProps<{
  title: string
  description?: string
  sticky?: boolean
  fillActions?: boolean
}>(), {
  description: '',
  sticky: false,
})
</script>

<template>
  <header
    class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-accent-950 dark:text-white"
    :class="props.sticky ? 'page-header-sticky' : ''"
  >
    <div class="min-w-0">
      <div class="flex flex-wrap items-center gap-3">
        <slot name="leading" />
        <h1 class="break-words text-xl font-semibold sm:text-[1.4375rem]">{{ props.title }}</h1>
        <slot name="context" />
      </div>
      <p v-if="props.description" class="muted mt-1">{{ props.description }}</p>
      <slot />
    </div>
    <div v-if="$slots.actions" class="control-row ml-auto flex min-w-0 flex-wrap items-center justify-end gap-2" :class="{ 'flex-[1_1_40rem]': fillActions }">
      <slot name="actions" />
    </div>
  </header>
</template>
