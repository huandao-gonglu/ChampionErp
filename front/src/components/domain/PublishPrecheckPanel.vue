<script setup lang="ts">
import { computed, ref } from 'vue'
import { publishPrecheckPassed } from '@/utils/publishReadiness'
import { groupPrecheckIssues, precheckIssueIdentity as issueIdentity } from '@/utils/precheckIssues'
import PublishPrecheckAffectedCount from './PublishPrecheckAffectedCount.vue'
import PublishPrecheckRelatedIssues from './PublishPrecheckRelatedIssues.vue'
import type { DraftSku, MarketplaceOption, MarketplaceTargetSite, PayloadPreviewState, PrecheckIssue, PublishPrecheck, PublishPrecheckScope, UnknownRecord } from '@/types/workflow'

const props = defineProps<{
  target: MarketplaceTargetSite
  columnLayout?: boolean
  platformOptions: MarketplaceOption[]
  precheck: PublishPrecheck | null
  payloadPreview: PayloadPreviewState | null
  skuItems?: DraftSku[]
}>()

type PublishPrecheckScopeCard = PublishPrecheckScope & {
  key: string
  title: string
  meta: string
}

const MERCADOLIBRE_LEGACY_CATEGORY_LOGISTICS_ERROR = 'MERCADOLIBRE_CATEGORY_MARKET_LOGISTICS_UNSUPPORTED'
const MERCADOLIBRE_SHIPPING_MODE_NOT_SUPPORTED = 'MERCADOLIBRE_SHIPPING_MODE_NOT_SUPPORTED'

const blockingIssues = computed(() => groupPrecheckIssues(props.precheck?.errorItems || []))
const warningIssues = computed(() => groupPrecheckIssues(props.precheck?.warningItems || []))
const scopeCards = computed<PublishPrecheckScopeCard[]>(() => {
  const precheck = props.precheck
  if (!precheck) return []
  const cards: PublishPrecheckScopeCard[] = []
  if (precheck.parent) {
    const site = String(props.target.site || '').trim().toUpperCase()
    cards.push({
      ...precheck.parent,
      errors: groupPrecheckIssues(precheck.parent.errors),
      warnings: groupPrecheckIssues(precheck.parent.warnings),
      key: 'parent',
      title: site ? `共享刊登（${site}）` : '共享刊登',
      meta: '共享商品信息与刊登身份',
    })
  }
  for (const [index, market] of (precheck.marketChecks || []).entries()) {
    cards.push({
      ...market,
      errors: groupPrecheckIssues(market.errors),
      warnings: groupPrecheckIssues(market.warnings),
      key: `market:${index}:${market.siteId}:${market.logisticType}`,
      title: marketSiteLabel(market.siteId),
      meta: market.logisticType
        ? `物流方式：${logisticTypeLabel(market.logisticType)}`
        : '未提供物流方式',
    })
  }
  return cards
})
const effectivePrecheckPassed = computed(() => publishPrecheckPassed(props.precheck))
const scopedErrorKeys = computed(() => new Set(scopeCards.value.flatMap((scope) => (
  scope.errors.map(issueIdentity)
))))
const scopedWarningKeys = computed(() => new Set(scopeCards.value.flatMap((scope) => (
  scope.warnings.map(issueIdentity)
))))
const topLevelBlockingIssues = computed(() => (
  scopeCards.value.length
    ? blockingIssues.value.filter((issue) => !scopedErrorKeys.value.has(issueIdentity(issue)))
    : blockingIssues.value
))
const topLevelWarningIssues = computed(() => (
  scopeCards.value.length
    ? warningIssues.value.filter((issue) => !scopedWarningKeys.value.has(issueIdentity(issue)))
    : warningIssues.value
))
const blockingIssueCount = computed(() => {
  if (scopeCards.value.length) {
    return (
      scopeCards.value.reduce((count, scope) => (
        count
        + scope.errors.length
        + (scopeIsBlocked(scope) && scope.errors.length === 0 ? 1 : 0)
      ), 0)
      + topLevelBlockingIssues.value.length
    )
  }
  return blockingIssues.value.length
})
const warningIssueCount = computed(() => {
  if (scopeCards.value.length) {
    return (
      scopeCards.value.reduce((count, scope) => (
        count + scope.warnings.length
      ), 0)
      + topLevelWarningIssues.value.length
    )
  }
  return warningIssues.value.length
})
const skuCodeById = computed<Record<string, string>>(() => {
  const map: Record<string, string> = {}
  for (const row of props.skuItems || []) {
    const id = String(row.sku_id || '').trim()
    const code = String(row.sku || '').trim()
    if (id && code) map[id] = code
  }
  for (const row of props.payloadPreview?.summary?.skuItems || []) {
    const id = String(row.sku_id || '').trim()
    const code = String(row.sku || '').trim()
    if (id && code && !map[id]) map[id] = code
  }
  return map
})
const hasPayloadConfirmation = computed(() => Boolean(
  props.payloadPreview?.validationDigest && props.payloadPreview.targetKey === targetKey(props.target),
))
const videoSkuCount = computed(() => props.payloadPreview?.summary?.skuItems?.filter(row =>
  Array.isArray(row.video_names) && row.video_names.length,
).length ?? 0)
const publishReadiness = computed(() => {
  if (!props.precheck) return '执行发布预检后，这里会显示该市场的问题清单与发布摘要。'
  if (!effectivePrecheckPassed.value) return `还有 ${blockingIssueCount.value} 项未通过，请按处理建议修正后重新预检。`
  if (!hasPayloadConfirmation.value) return '已有历史预检记录，请重新执行发布预检以生成本次确认摘要。'
  return videoSkuCount.value
    ? '预检通过，请核对每个 SKU 的视频。确认发布后系统将给图片添加水印，并上传图片和所选视频。'
    : '预检通过，请核对发布摘要。确认发布后系统将自动合成水印并上传图片。'
})
const precheckResultSummary = computed(() => {
  if (!props.precheck) return '尚未执行预检。'
  if (!effectivePrecheckPassed.value) return '预检未通过。'
  return hasPayloadConfirmation.value ? '预检通过，等待确认发布。' : '预检通过，需重新预检以刷新确认摘要。'
})
function issueMessage(issue: PrecheckIssue) {
  if (
    issue.code === MERCADOLIBRE_LEGACY_CATEGORY_LOGISTICS_ERROR
    || issue.code === MERCADOLIBRE_SHIPPING_MODE_NOT_SUPPORTED
  ) return '当前发布方式不支持该市场的跨境物流。'
  return String(issue.message || '').trim() || '预检未通过'
}

function issueNextAction(issue: PrecheckIssue) {
  if (issue.code === MERCADOLIBRE_LEGACY_CATEGORY_LOGISTICS_ERROR) {
    return '重新执行上架预检，并按最新的店铺、市场与物流能力结果处理。'
  }
  return String(issue.nextAction || '').trim()
}

function scopeIsBlocked(scope: PublishPrecheckScope) {
  return scope.status === 'blocked' || scope.errors.length > 0 || !scope.ok
}

function scopeStatusLabel(scope: PublishPrecheckScope) {
  if (scopeIsBlocked(scope)) return '不通过'
  return '通过'
}

function scopeStatusClass(scope: PublishPrecheckScope) {
  if (scopeIsBlocked(scope)) return 'badge-danger'
  return 'badge-success'
}

function marketSiteLabel(siteId: string) {
  const code = String(siteId || '').trim().toUpperCase()
  const platform = props.platformOptions.find((item) => item.key === props.target.platform)
  const site = platform?.sites.find((item) => (
    item.code.toUpperCase() === code || item.key.toUpperCase() === code
  ))
  return site ? `${site.label}（${site.code}）` : code || '未知销售市场'
}

function logisticTypeLabel(logisticType: string) {
  const type = String(logisticType || '').trim().toLowerCase()
  const labels: Record<string, string> = {
    remote: '跨境直发',
    fulfillment: '平台仓配',
    cross_docking: '平台转运',
    drop_off: '卖家送仓',
    xd_drop_off: '卖家送至转运点',
    self_service: '卖家配送',
  }
  return labels[type] || '平台指定物流'
}

function targetKey(target: MarketplaceTargetSite) {
  return `${String(target.platform || '').trim().toLowerCase()}:${String(target.site || '').trim().toLowerCase()}`
}

function targetLabel(target: MarketplaceTargetSite) {
  if (!target.platform || !target.site) return '尚未选择目标站点'
  const platform = props.platformOptions.find((item) => item.key === target.platform)
  const site = platform?.sites.find((item) => item.code.toLowerCase() === String(target.site || '').toLowerCase())
  const platformLabel = platform?.label || target.platform || '目标平台'
  const siteLabel = site?.label || target.site || '默认站点'
  const language = target.language || site?.language || ''
  // 发布币种只展示店铺配置快照；未就绪统一提示待配置，不回退站点币种。
  const currency = target.listingCurrency || '店铺发布货币待配置'
  return `${platformLabel} - ${siteLabel}（${target.site || site?.code || '-'} / ${language || '-'} / ${currency || '-'}）`
}

const issueQuery = ref('')
function matchingIssues<T extends PrecheckIssue>(issues: T[]) {
  const q = issueQuery.value.trim().toLowerCase()
  return q ? issues.filter(issue => [issueMessage(issue), issueNextAction(issue), issueIdentity(issue)]
    .some(value => String(value || '').toLowerCase().includes(q))) : issues
}
const shownIssues = computed(() => matchingIssues(topLevelBlockingIssues.value).length + matchingIssues(topLevelWarningIssues.value).length +
  scopeCards.value.reduce((count, scope) => count + matchingIssues(scope.errors).length + matchingIssues(scope.warnings).length, 0))
</script>

<template>
  <section class="rounded-lg border border-accent-200 bg-white p-5 shadow-card dark:border-dark-700 dark:bg-dark-900/80">
    <div>
      <h3 class="card-title">{{ targetLabel(props.target) }}</h3>
      <p class="muted mt-1">该市场的检查结果与发布摘要。</p>
      <div v-if="blockingIssueCount || warningIssueCount" class="control-row mt-3 flex flex-wrap items-center gap-2">
        <input v-model="issueQuery" class="input" type="search" aria-label="查找预检问题" placeholder="查找问题或处理建议" @keydown.enter.prevent />
        <span v-if="issueQuery" role="status">匹配 {{ shownIssues }} 组问题，发布检查仍覆盖全部项目。</span>
      </div>
    </div>

    <div class="mt-5 grid min-w-0 gap-6" :class="props.columnLayout ? '' : 'xl:grid-cols-[minmax(0,0.95fr)_minmax(0,1.05fr)]'">
      <article
        class="min-w-0 rounded-lg border p-4"
        :class="effectivePrecheckPassed
          ? 'border-emerald-200 bg-emerald-50 dark:border-emerald-500/30 dark:bg-emerald-500/10'
          : 'border-accent-200 bg-accent-50 dark:border-dark-700 dark:bg-dark-950/70'"
      >
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 class="font-semibold text-accent-950 dark:text-white">预检结果</h3>
            <p
              class="mt-2 text-sm"
              :class="effectivePrecheckPassed
                ? 'text-emerald-700 dark:text-emerald-200'
                : 'text-accent-600 dark:text-accent-300'"
            >
              {{ precheckResultSummary }}
            </p>
            <p class="muted mt-1">{{ publishReadiness }}</p>
          </div>
          <span v-if="props.precheck" class="badge-muted">{{ blockingIssueCount }} 项不通过 / {{ warningIssueCount }} 项提醒</span>
        </div>
        <section v-if="scopeCards.length" data-testid="publish-precheck-scopes" class="mt-4">
          <div>
            <h4 class="text-sm font-semibold text-accent-950 dark:text-white">分市场检查</h4>
            <p class="mt-1 text-xs text-accent-500 dark:text-accent-400">共享刊登和每个销售市场分别检查，任一项不通过都不能发布。</p>
          </div>
          <div class="mt-3 grid gap-3" :class="props.columnLayout ? '' : 'md:grid-cols-2'">
            <article
              v-for="scope in scopeCards"
              :key="scope.key"
              :data-testid="`publish-precheck-scope-${scope.key}`"
              class="rounded-lg border border-accent-200 bg-white/80 p-3 dark:border-dark-700 dark:bg-dark-900/70"
            >
              <div class="flex items-start justify-between gap-3">
                <div class="min-w-0">
                  <h5 class="font-semibold text-accent-950 dark:text-white">{{ scope.title }}</h5>
                  <p class="mt-0.5 text-xs text-accent-500 dark:text-accent-400">{{ scope.meta }}</p>
                </div>
                <span :class="scopeStatusClass(scope)">{{ scopeStatusLabel(scope) }}</span>
              </div>
              <ul v-if="scope.errors.length" class="mt-3 space-y-1.5 text-xs text-rose-700 dark:text-rose-200">
                <li v-for="issue in matchingIssues(scope.errors)" :key="issueIdentity(issue)" class="space-y-1">
                  <p><span class="font-semibold">原因：</span>{{ issueMessage(issue) }}</p>
                  <p v-if="issueNextAction(issue)" class="text-rose-600 dark:text-rose-300"><span class="font-semibold">处理建议：</span>{{ issueNextAction(issue) }}</p>
                  <PublishPrecheckRelatedIssues :issues="issue.relatedIssues" />
                  <PublishPrecheckAffectedCount :sku-ids="issue.affectedSkuIds" :asset-ids="issue.affectedAssetIds" :sku-code-by-id="skuCodeById" />
                </li>
              </ul>
              <ul v-if="scope.warnings.length" class="mt-3 space-y-1.5 text-xs text-amber-700 dark:text-amber-200">
                <li v-for="issue in matchingIssues(scope.warnings)" :key="issueIdentity(issue)" class="space-y-1">
                  <p><span class="font-semibold">提醒：</span>{{ issueMessage(issue) }}</p>
                  <p v-if="issueNextAction(issue)" class="text-amber-600 dark:text-amber-300"><span class="font-semibold">处理建议：</span>{{ issueNextAction(issue) }}</p>
                  <PublishPrecheckRelatedIssues :issues="issue.relatedIssues" />
                  <PublishPrecheckAffectedCount :sku-ids="issue.affectedSkuIds" :asset-ids="issue.affectedAssetIds" :sku-code-by-id="skuCodeById" />
                </li>
              </ul>
              <p v-if="!scope.errors.length && !scope.warnings.length" class="mt-3 text-xs text-accent-500 dark:text-accent-400">
                {{ scopeIsBlocked(scope) ? '该项未通过，但暂未返回具体原因。' : '已知规则检查通过。' }}
              </p>
            </article>
          </div>
        </section>
        <section
          v-if="topLevelBlockingIssues.length"
          data-testid="publish-precheck-top-level-errors"
          class="mt-3"
        >
          <h4 v-if="scopeCards.length" class="mb-2 text-sm font-semibold text-rose-700 dark:text-rose-200">其他发布条件</h4>
          <ul class="space-y-2 text-sm text-rose-700 dark:text-rose-200">
            <li v-for="issue in matchingIssues(topLevelBlockingIssues)" :key="issueIdentity(issue)" class="rounded-lg bg-white/70 p-3 ring-1 ring-rose-100 dark:bg-rose-500/10 dark:ring-rose-500/20">
              <div class="font-semibold">原因：{{ issueMessage(issue) }}</div>
              <div v-if="issueNextAction(issue)" class="mt-1 text-rose-600 dark:text-rose-300">处理建议：{{ issueNextAction(issue) }}</div>
              <PublishPrecheckRelatedIssues :issues="issue.relatedIssues" />
              <PublishPrecheckAffectedCount :sku-ids="issue.affectedSkuIds" :asset-ids="issue.affectedAssetIds" :sku-code-by-id="skuCodeById" />
            </li>
          </ul>
        </section>
        <section
          v-if="topLevelWarningIssues.length"
          data-testid="publish-precheck-top-level-warnings"
          class="mt-3"
        >
          <h4 v-if="scopeCards.length" class="mb-2 text-sm font-semibold text-amber-700 dark:text-amber-200">其他提醒</h4>
          <ul class="space-y-2 text-sm text-amber-700 dark:text-amber-200">
            <li v-for="issue in matchingIssues(topLevelWarningIssues)" :key="issueIdentity(issue)" class="rounded-lg bg-white/70 p-3 ring-1 ring-amber-100 dark:bg-amber-500/10 dark:ring-amber-500/20">
              <div class="font-semibold">提醒：{{ issueMessage(issue) }}</div>
              <div v-if="issueNextAction(issue)" class="mt-1 text-amber-600 dark:text-amber-300">处理建议：{{ issueNextAction(issue) }}</div>
              <PublishPrecheckRelatedIssues :issues="issue.relatedIssues" />
              <PublishPrecheckAffectedCount :sku-ids="issue.affectedSkuIds" :asset-ids="issue.affectedAssetIds" :sku-code-by-id="skuCodeById" />
            </li>
          </ul>
        </section>
      </article>

      <article class="min-w-0 rounded-lg border border-accent-200 bg-accent-50 p-4 dark:border-dark-700 dark:bg-dark-950/70">
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="min-w-0">
            <h3 class="font-semibold text-accent-950 dark:text-white">Payload 预览</h3>
            <p v-if="props.payloadPreview?.validationDigest" class="mt-1 text-xs text-accent-500 dark:text-accent-400">
              确认指纹 <span class="font-mono">{{ props.payloadPreview.validationDigest.slice(0, 16) }}…</span>，入队时将校验该指纹与当前草稿一致。
            </p>
            <p v-else class="mt-1 text-xs text-accent-500 dark:text-accent-400">尚未生成预览。执行发布预检通过后将在此展示确认摘要。</p>
          </div>
          <span v-if="hasPayloadConfirmation" class="badge-info">预览已就绪</span>
        </div>
        <div v-if="props.payloadPreview?.summary" class="mt-3 grid gap-2 md:grid-cols-2">
          <div class="rounded-lg border border-accent-200 bg-white px-3 py-2 text-sm dark:border-dark-700 dark:bg-dark-900">
            <div class="text-xs font-semibold text-accent-500 dark:text-accent-400">店铺身份</div>
            <div class="mt-1 truncate font-mono text-accent-700 dark:text-accent-200">{{ props.payloadPreview.summary.storeIdentity || '-' }}</div>
            <div v-if="props.payloadPreview.summary.storeLabel" class="mt-0.5 truncate text-xs text-accent-500 dark:text-accent-400">{{ props.payloadPreview.summary.storeLabel }}</div>
          </div>
          <div class="rounded-lg border border-accent-200 bg-white px-3 py-2 text-sm dark:border-dark-700 dark:bg-dark-900">
            <div class="text-xs font-semibold text-accent-500 dark:text-accent-400">标题 / 类目</div>
            <div class="mt-1 truncate text-accent-700 dark:text-accent-200">{{ props.payloadPreview.summary.title || '-' }}</div>
            <div class="mt-0.5 truncate text-xs text-accent-500 dark:text-accent-400">{{ props.payloadPreview.summary.categoryId || '无类目' }}</div>
          </div>
          <div class="rounded-lg border border-accent-200 bg-white px-3 py-2 text-sm dark:border-dark-700 dark:bg-dark-900">
            <div class="text-xs font-semibold text-accent-500 dark:text-accent-400">{{ props.target.platform === 'yandex' ? '发布规格 / 素材' : '发布规格 / 图片' }}</div>
            <div class="mt-1 text-accent-700 dark:text-accent-200">{{ props.payloadPreview.summary.skuItems?.length || 0 }} 个 SKU · {{ props.payloadPreview.summary.imageCount }} 张共用图片</div>
            <div class="mt-0.5 text-xs text-accent-500 dark:text-accent-400">
              <span v-if="props.target.platform === 'yandex'">{{ videoSkuCount }} 个 SKU 带视频 · </span>各规格售价和库存见下表
            </div>
          </div>
          <div class="rounded-lg border border-accent-200 bg-white px-3 py-2 text-sm dark:border-dark-700 dark:bg-dark-900">
            <div class="text-xs font-semibold text-accent-500 dark:text-accent-400">草稿 / 平台</div>
            <div class="mt-1 truncate font-mono text-accent-700 dark:text-accent-200">{{ props.payloadPreview.summary.draftId || '-' }}</div>
            <div class="mt-0.5 truncate text-xs text-accent-500 dark:text-accent-400">{{ props.payloadPreview.summary.platform }}{{ props.payloadPreview.summary.site ? ` / ${props.payloadPreview.summary.site}` : '' }}</div>
          </div>
        </div>
        <div v-if="props.payloadPreview?.summary?.skuItems?.length" class="mt-3 overflow-auto text-sm">
          <p class="font-semibold">本次发布 {{ props.payloadPreview.summary.skuItems.length }} 个 SKU · {{ props.payloadPreview.summary.groupingMode === 'combined' ? '组合展示' : '独立刊登' }}</p>
          <table class="mt-2 w-full text-left">
            <thead><tr><th>卖家编码</th><th>库存</th><th>售价</th></tr></thead>
            <tbody>
              <tr v-for="row in props.payloadPreview.summary.skuItems" :key="String(row.sku_id)">
                <td class="py-2">
                  {{ row.sku }}
                  <p v-if="Array.isArray(row.video_names) && row.video_names.length" class="mt-1 break-all text-xs">
                    视频 {{ row.video_names.join('、') }}
                  </p>
                  <p v-else-if="props.target.platform === 'yandex'" class="muted mt-1 text-xs">不带视频</p>
                </td>
                <td>{{ row.stock }}</td>
                <td>
                  {{ row.price }} {{ row.currency }}
                  <p v-for="(destination, index) in (row.destinations as UnknownRecord[] || [])" :key="index" class="text-xs">
                    {{ destination.site_id }} / {{ destination.logistic_type }}：{{ destination.net_proceeds != null ? '净收入 ' + destination.net_proceeds : destination.price }}
                  </p>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="props.payloadPreview?.warning" class="mt-3 text-sm text-amber-700">{{ props.payloadPreview.warning }}</p>
        <details
          v-if="props.payloadPreview"
          class="mt-3 rounded-lg border border-accent-200 bg-white/80 p-3 dark:border-dark-700 dark:bg-dark-900/70"
          data-testid="payload-raw-json-details"
        >
          <summary class="cursor-pointer select-none text-xs font-medium text-accent-600 hover:text-accent-900 dark:text-accent-300 dark:hover:text-white">
            查看原始请求 JSON
          </summary>
          <pre class="mt-2 max-h-80 w-full max-w-full overflow-auto rounded-lg bg-slate-950 p-3 text-xs text-slate-100">{{ JSON.stringify(props.payloadPreview.payload, null, 2) }}</pre>
        </details>
      </article>
    </div>
  </section>
</template>
