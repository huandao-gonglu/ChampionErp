<script setup lang="ts">
const props = withDefaults(defineProps<{
  title: string
  description?: string
  sticky?: boolean
}>(), {
  description: '',
  sticky: false,
})
</script>

<template>
  <header
    class="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 text-accent-950 dark:text-white"
    :class="props.sticky ? 'page-header-sticky' : ''"
  >
    <div class="min-w-0">
      <div class="flex flex-wrap items-center gap-3">
        <slot name="leading" />
        <h1 class="break-words text-xl font-semibold sm:text-2xl">{{ props.title }}</h1>
      </div>
      <p v-if="props.description" class="muted mt-1">{{ props.description }}</p>
      <slot />
    </div>
    <div v-if="$slots.actions" class="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-2">
      <slot name="actions" />
    </div>
  </header>
</template>
