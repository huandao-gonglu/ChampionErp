<script setup lang="ts">
import { useListSessionsStore } from '@/stores/listSessions'
import { focusTab, tabState } from '@/utils/tabNavigation'
import { computed, inject, onMounted, ref, watch } from 'vue'
import { routeLocationKey } from 'vue-router'
import { useAppStore, type ThemePreference } from '@/stores/app'
import { useAccountStore } from '@/stores/account'
import PageHeader from '@/components/layout/PageHeader.vue'
import ToolbarPopover from '@/components/layout/ToolbarPopover.vue'
import PageSaveButton from '@/components/layout/PageSaveButton.vue'
import { providePageSaveAction, type PageSaveAction } from '@/composables/usePageSaveAction'
import AboutSettingsPanel from '@/components/settings/AboutSettingsPanel.vue'
import YandexWarehouseSettings from '@/components/settings/YandexWarehouseSettings.vue'
import WatermarkSettingsPanel from '@/components/settings/WatermarkSettingsPanel.vue'
import WechatSettingsPanel from '@/components/settings/WechatSettingsPanel.vue'
import ForbiddenCategoriesPanel from '@/components/settings/ForbiddenCategoriesPanel.vue'
import ManagedSettingsPanel from '@/components/settings/ManagedSettingsPanel.vue'
import AdminVideoBgmPanel from '@/components/settings/AdminVideoBgmPanel.vue'
import ImageHostingSettingsPanel from '@/components/auth/ImageHostingSettingsPanel.vue'
import TariffSettingsPanel from '@/components/settings/TariffSettingsPanel.vue'
import UserAgentsSettingsPanel from '@/components/settings/UserAgentsSettingsPanel.vue'
import ImagePresetsSettingsPanel from '@/components/settings/ImagePresetsSettingsPanel.vue'
import { fetchSystemSettings, saveSystemSettings } from '@/api/systemSettings'

const appStore = useAppStore()
const account = useAccountStore()
const colorMode = computed({
  get: () => appStore.preference,
  set: (value: ThemePreference) => appStore.setTheme(value),
})
const tabs = computed(() => [
  { key: 'general', label: '通用设置', summary: '颜色与订单自动同步' },
  { key: 'user_agents', label: 'AI 自定义指令', summary: '你的长期偏好与业务习惯，升级时保留' },
  { key: 'image_presets', label: '套图风格预设', summary: '自定义各平台默认套图风格、主副图与缺图 SKU 合成模板' },
  { key: 'wechat', label: '微信连接', summary: '扫码绑定微信与 ERP 对话' },
  { key: 'watermark', label: '图片水印', summary: '发布水印、文字与自定义图片' },
  { key: 'forbidden_categories', label: '禁售类目', summary: '导入 Yandex 禁售名单并在预检时拦截' },
  { key: 'tariffs', label: '国际物流运费表', summary: 'FBS 默认费率、个人导入与版本升级' },
  ...(account.isAdmin ? [{ key: 'managed', label: '企业共享配置', summary: '企业应用凭据、汇率 API、Canvas 地址、图片托管与系统视频背景音乐' }] as const : []),
  { key: 'yandex_warehouses', label: 'Yandex 发布仓库', summary: '同步远端仓库并指定运输模式' },
  { key: 'about', label: '关于', summary: '版本信息、开源许可证、软件许可与服务协议、隐私政策' },
] as const)
const section = ref<'general' | 'user_agents' | 'image_presets' | 'wechat' | 'watermark' | 'forbidden_categories' | 'tariffs' | 'managed' | 'yandex_warehouses' | 'about'>('general')
const route = inject(routeLocationKey, undefined)
const preference = useListSessionsStore().get('workflow:settings', () => ({ section: section.value }))
watch(() => route?.query.settings_section, value => {
  if (!value) value = preference.section
  if (value === 'managed') section.value = account.isAdmin ? 'managed' : 'general'
  else section.value = value === 'user_agents' || value === 'image_presets' || value === 'wechat' || value === 'about' || value === 'yandex_warehouses' || value === 'watermark' || value === 'forbidden_categories' || value === 'tariffs' ? value : 'general'
}, { immediate: true })
const activeTab = computed(() => tabs.value.find(tab => tab.key === section.value) || tabs.value[0])

function tabLabelClass(key: typeof section.value) {
  return key === 'managed' || key === 'forbidden_categories' || key === 'tariffs'
    ? 'admin-settings-tab-label'
    : undefined
}

const sectionSearch = ref('')
const matchingSections = computed(() => {
  const query = sectionSearch.value.trim().toLowerCase()
  return tabs.value.filter(tab => (tab.label + ' ' + tab.summary).toLowerCase().includes(query))
})

const hours = ref(5)
const savedHours = ref<number | null>(null)
const loading = ref(true)
const saving = ref(false)
const error = ref('')
const message = ref('')
const generalForm = ref<HTMLFormElement | null>(null)
const valid = computed(() => Number.isInteger(hours.value) && hours.value >= 5)
const { action: childSaveAction } = providePageSaveAction()
const pageSaveAction = computed<PageSaveAction | null>(() => {
  if (section.value === 'general') {
    const clean = savedHours.value !== null && hours.value === savedHours.value
    return {
      label: saving.value ? '保存中…' : '保存设置',
      dirty: savedHours.value !== null && !clean,
      disabled: loading.value || saving.value || savedHours.value === null || !valid.value || clean,
      busy: saving.value,
      title: saving.value ? '正在保存设置' : clean ? '当前没有未保存的修改' : undefined,
      feedback: error.value || message.value || undefined,
      feedbackTone: error.value ? 'error' : message.value ? 'success' : undefined,
      form: 'system-settings-form',
      submitForm: () => generalForm.value?.requestSubmit(),
    }
  }
  return childSaveAction.value
})
const dirty = computed(() => (savedHours.value !== null && hours.value !== savedHours.value) || !!childSaveAction.value?.dirty)
const busy = computed(() => saving.value || !!childSaveAction.value?.busy)
const losesSection = computed(() => !!childSaveAction.value?.dirty)
defineExpose({ dirty, busy, losesSection })
function switchSection(next: typeof section.value) {
  if (next === section.value || busy.value) return
  if (losesSection.value && !window.confirm('当前设置尚未保存，切换后将放弃修改。继续切换？')) return
  preference.section = next
  section.value = next
}
async function load() {
  loading.value = true
  error.value = ''
  try {
    const settings = await fetchSystemSettings()
    hours.value = savedHours.value = settings.orders_auto_sync_interval_hours
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '系统设置读取失败'
  } finally { loading.value = false }
}
async function save() {
  if (section.value !== 'general' || saving.value || savedHours.value === null || hours.value === savedHours.value || !valid.value) return
  saving.value = true
  error.value = message.value = ''
  try {
    const settings = await saveSystemSettings({ orders_auto_sync_interval_hours: hours.value })
    hours.value = savedHours.value = settings.orders_auto_sync_interval_hours
    message.value = '设置已保存'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '系统设置保存失败'
  } finally { saving.value = false }
}
onMounted(load)
</script>

<template>
  <section class="space-y-3">
    <PageHeader sticky title="系统设置" :aria-description="activeTab.summary">
      <template v-if="pageSaveAction" #actions>
        <PageSaveButton :action="pageSaveAction" show-feedback />
      </template>
    </PageHeader>
    <div class="min-w-0">
      <nav class="list-tabs !mb-0 max-xl:!hidden border-b border-accent-200 dark:border-dark-700" role="tablist" aria-label="系统设置分类" @keydown="focusTab">
        <button
          v-for="tab in tabs"
          :id="`system-settings-tab-${tab.key}`"
          :key="tab.key"
          type="button"
          :title="tab.summary"
          role="tab"
          v-bind="tabState(section === tab.key)"
          :aria-controls="`system-settings-panel-${tab.key}`"
          @click="switchSection(tab.key)"
        >
          <span class="font-semibold" :class="tabLabelClass(tab.key)">{{ tab.label }}</span>
        </button>
      </nav>
      <div class="xl:hidden">
        <ToolbarPopover :label="'选择分区 · ' + activeTab.label" :width="344" @update:open="sectionSearch = ''">
          <template #trigger><span :class="tabLabelClass(activeTab.key)">{{ activeTab.label }}</span></template>
          <template #default="{ close }">
            <input v-model="sectionSearch" class="input mb-2" type="search" aria-label="搜索设置分区" placeholder="搜索设置分区" />
            <button
              v-for="tab in matchingSections" :key="tab.key" type="button"
              class="block w-full rounded-md px-3 py-2 text-left hover:bg-accent-100 aria-current:bg-primary-50 dark:hover:bg-dark-700 dark:aria-current:bg-primary-900/30"
              :aria-current="section === tab.key ? 'true' : undefined"
              :disabled="busy"
              @click="switchSection(tab.key); close()"
            >
              <span class="font-semibold" :class="tabLabelClass(tab.key)">{{ tab.label }}</span>
              <span class="muted block">{{ tab.summary }}</span>
            </button>
            <p v-if="!matchingSections.length" class="muted p-2">没有匹配的设置分区</p>
          </template>
        </ToolbarPopover>
      </div>
      <section v-if="section === 'user_agents'" id="system-settings-panel-user_agents" class="mt-3" role="tabpanel" aria-labelledby="system-settings-tab-user_agents">
        <UserAgentsSettingsPanel />
      </section>
      <section v-if="section === 'image_presets'" id="system-settings-panel-image_presets" class="mt-3" role="tabpanel" aria-labelledby="system-settings-tab-image_presets">
        <ImagePresetsSettingsPanel />
      </section>
      <section v-if="section === 'wechat'" id="system-settings-panel-wechat" class="mt-3" role="tabpanel" aria-labelledby="system-settings-tab-wechat">
        <WechatSettingsPanel />
      </section>
      <section v-if="section === 'watermark'" id="system-settings-panel-watermark" class="mt-3" role="tabpanel" aria-labelledby="system-settings-tab-watermark">
        <WatermarkSettingsPanel />
      </section>
      <section v-if="section === 'forbidden_categories'" id="system-settings-panel-forbidden_categories" class="mt-3" role="tabpanel" aria-labelledby="system-settings-tab-forbidden_categories">
        <ForbiddenCategoriesPanel :editable="account.isAdmin" />
      </section>
      <section v-if="section === 'tariffs'" id="system-settings-panel-tariffs" class="mt-3" role="tabpanel" aria-labelledby="system-settings-tab-tariffs">
        <TariffSettingsPanel />
      </section>
      <section v-if="section === 'managed' && account.isAdmin" id="system-settings-panel-managed" class="mt-5 space-y-6" role="tabpanel" aria-labelledby="system-settings-tab-managed">
        <ManagedSettingsPanel />
        <ImageHostingSettingsPanel />
        <AdminVideoBgmPanel />
      </section>
      <section v-if="section === 'about'" id="system-settings-panel-about" class="mt-3" role="tabpanel" aria-labelledby="system-settings-tab-about">
        <AboutSettingsPanel />
      </section>
      <section v-if="section === 'yandex_warehouses'" id="system-settings-panel-yandex_warehouses" class="mt-3" role="tabpanel" aria-labelledby="system-settings-tab-yandex_warehouses">
        <YandexWarehouseSettings />
      </section>
      <section v-show="section === 'general'" id="system-settings-panel-general" class="mt-5 space-y-5" role="tabpanel" aria-labelledby="system-settings-tab-general">
        <section class="space-y-4 rounded-lg border border-accent-200 bg-accent-50 p-4 dark:border-dark-700 dark:bg-dark-950/70" aria-labelledby="appearance-settings-title">
          <h3 id="appearance-settings-title" class="font-semibold">颜色</h3>
          <div class="grid gap-4 sm:grid-cols-2">
            <label for="settings-color-mode" class="block text-sm font-medium">
              <span class="mb-2 block">颜色模式</span>
              <select id="settings-color-mode" v-model="colorMode" class="input">
                <option value="system">跟随系统</option>
                <option value="light">浅色模式</option>
                <option value="dark">深色模式</option>
              </select>
            </label>
          </div>
          <p class="muted text-sm">切换后立即生效，并自动保存到当前浏览器。</p>
        </section>
        <form id="system-settings-form" ref="generalForm" class="space-y-5 rounded-lg border border-accent-200 bg-accent-50 p-4 dark:border-dark-700 dark:bg-dark-950/70" @submit.prevent="save">
          <p v-if="loading" role="status" class="text-sm text-accent-500">正在读取设置…</p>
          <p v-if="error" role="alert" class="text-sm text-red-600 dark:text-red-400">{{ error }} <button v-if="savedHours === null" type="button" class="underline" :disabled="loading" @click="load">重试</button></p>
          <p v-if="message" role="status" class="text-sm text-green-700 dark:text-green-400">{{ message }}</p>
          <fieldset :disabled="loading || saving || savedHours === null" class="space-y-3">
            <legend class="mb-3 font-semibold">订单同步</legend>
            <label for="orders-auto-sync-hours" class="block text-sm font-medium">自动同步间隔</label>
            <div class="flex items-center gap-3">
              <input id="orders-auto-sync-hours" v-model.number="hours" type="number" min="5" step="1" required class="input w-32" aria-describedby="orders-auto-sync-help" @input="message = ''" />
              <span class="text-sm">小时</span>
            </div>
            <p id="orders-auto-sync-help" class="max-w-3xl text-sm leading-6 text-accent-500 dark:text-accent-300">至少 5 小时。进入订单中心时，距离上次自动同步达到此间隔才会同步订单、采购和仓库状态。手动同步不受限制。</p>
          </fieldset>
        </form>
      </section>
    </div>
  </section>
</template>
