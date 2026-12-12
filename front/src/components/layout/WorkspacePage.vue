<script setup lang="ts">
withDefaults(defineProps<{ mode?: 'list' | 'document' }>(), { mode: 'list' })
</script>

<template>
  <section class="workspace-page" :class="`workspace-page--${mode}`">
    <header v-if="$slots.header && mode === 'document'" class="page-header-sticky border-b border-accent-200/90 !pb-0 dark:border-dark-700"><slot name="header" /></header>
    <div v-else-if="$slots.header" class="workspace-page__header"><slot name="header" /></div>
    <div v-if="$slots.tabs"><slot name="tabs" /></div>
    <div v-if="$slots.toolbar"><slot name="toolbar" /></div>
    <div v-if="$slots.selection"><slot name="selection" /></div>
    <div v-if="$slots.feedback"><slot name="feedback" /></div>
    <div class="workspace-page__body"><slot /></div>
    <div v-if="$slots.footer" class="workspace-page__footer"><slot name="footer" /></div>
    <slot name="overlays" />
  </section>
</template>
