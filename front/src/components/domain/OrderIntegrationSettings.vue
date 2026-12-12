<script setup lang="ts">
import { computed, ref } from 'vue'
import { useOrderNotificationsStore } from '@/stores/orderNotifications'
import { orderPlatformNames } from '@/types/orders'
const store = useOrderNotificationsStore()
const publicUrl = ref('')
const loaded = ref(false)
const saving = ref(false)
const notice = ref('')
const copied = ref('')
const publicUrlDirty = computed(() => loaded.value && publicUrl.value.trim() !== (store.integrations.public_url || '').trim())
function date(value: string) {
  return value ? new Date(value).toLocaleString('zh-CN') : '尚未接收'
}
async function copy(value: string) {
  try {
    await navigator.clipboard.writeText(value)
    copied.value = '回调地址已复制'
  } catch {
    copied.value = '复制失败，请选中地址手动复制'
  }
}
async function load() {
  await store.loadIntegrations()
  publicUrl.value = store.integrations.public_url
  loaded.value = true
}
function onToggle(event: Event) {
  const details = event.target as HTMLDetailsElement
  if (details.open && !loaded.value) void load()
}
async function save() {
  if (store.busy || saving.value || !publicUrlDirty.value) return
  saving.value = true
  notice.value = ''
  try {
    await store.command('configure', { public_url: publicUrl.value.trim() })
    if (!store.error) {
      publicUrl.value = store.integrations.public_url
      notice.value = '接入地址已保存'
    }
  } finally {
    saving.value = false
  }
}
</script>
<template>
  <section
    class="rounded-lg border border-accent-200 bg-white p-5 dark:border-dark-700 dark:bg-dark-900"
    aria-label="订单通知接入设置"
  >
    <h2 class="card-title">订单通知接入</h2>
    <p v-if="store.error" role="alert">{{ store.error }}</p>
    <details class="mt-4 rounded-lg border border-accent-200 p-3 dark:border-dark-700" @toggle="onToggle">
      <summary class="cursor-pointer font-semibold">平台回调接入</summary>
      <p class="muted mt-3">
        填写转发到本机服务的公网 HTTPS
        地址，再将各平台回调地址配置到卖家后台。仅公开下面三个回调路径；代理需将 Host
        改为本机地址。回调地址含接入凭据，请勿公开分享。
      </p>
      <form
        class="control-row mt-3 flex flex-wrap items-end gap-2"
        @submit.prevent="save"
      >
        <label class="flex-1">公网地址<input
          v-model="publicUrl"
          class="input mt-1 w-full"
          placeholder="https://erp.example.com"
          type="url"
          @input="notice = ''"
        /></label><button
          class="btn btn-primary"
          :disabled="store.busy || saving || !publicUrlDirty"
          :aria-busy="saving || undefined"
          :title="saving ? '正在保存接入地址' : !publicUrlDirty && loaded ? '当前没有未保存的修改' : undefined"
        >
          {{ saving ? '保存中…' : '保存接入地址' }}
        </button>
      </form>
      <p v-if="notice" role="status" class="mt-2 text-xs font-medium text-green-700 dark:text-green-400">{{ notice }}</p>
      <article
        v-for="integration in store.integrations.platforms"
        :key="integration.platform"
        class="mt-4 text-sm"
      >
        <p class="font-semibold">
          {{ orderPlatformNames[integration.platform] }} ·
          {{ integration.configured ? '账号已配置' : '请先配置店铺授权' }}
        </p>
        <p v-if="integration.callback_url" class="my-2 break-all font-mono text-xs">
          {{ integration.callback_url }}
        </p>
        <button
          v-if="integration.callback_url"
          class="btn btn-outline"
          @click="copy(integration.callback_url)"
        >
          复制回调地址
        </button>
        <p class="muted mt-2">
          最近回调：{{ integration.last_received ? date(integration.last_received) : '尚未接收' }}
        </p>
      </article>
      <p role="status" class="muted mt-2">{{ copied }}</p>
    </details>
  </section>
</template>
