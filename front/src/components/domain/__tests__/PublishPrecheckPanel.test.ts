// @vitest-environment jsdom

import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import PublishPrecheckPanel from '@/components/domain/PublishPrecheckPanel.vue'
import { normalizePublishPrecheck } from '@/api/workflow/normalizers'
import type { MarketplaceTargetSite, PayloadPreviewState, PublishPrecheck } from '@/types/workflow'

const target: MarketplaceTargetSite = {
  platform: 'ozon',
  site: 'global',
  language: 'ru-RU',
  listingCurrency: 'RUB',
}

function panelProps() {
  return {
    target: target,
    platformOptions: [],
    precheck: null,
    payloadPreview: null,
  }
}

function passedPrecheck(): PublishPrecheck {
  return { ok: true, errors: [], warnings: [], errorItems: [], warningItems: [], checkedAt: '2026-08-04T00:00:00Z' }
}

function layeredPrecheck(ok = true): PublishPrecheck {
  return {
    ok,
    errors: ok ? [] : ['阿根廷售价无效（重新核价）'],
    warnings: [],
    errorItems: ok ? [] : [{
      code: 'MARKET_PRICE_INVALID',
      field: 'price',
      message: '阿根廷售价无效',
      severity: 'error',
      nextAction: '重新核价',
    }],
    warningItems: [],
    checkedAt: '2026-08-30T00:00:00Z',
    parent: {
      ok: true,
      status: 'passed',
      errors: [],
      warnings: [],
    },
    marketChecks: [
      {
        siteId: 'MLA',
        logisticType: 'remote',
        ok,
        status: ok ? 'passed' : 'blocked',
        errors: ok ? [] : [{
          code: 'MARKET_PRICE_INVALID',
          field: 'price',
          message: '阿根廷售价无效',
          severity: 'error',
          nextAction: '重新核价',
        }],
        warnings: [],
      },
      {
        siteId: 'MLC',
        logisticType: 'remote',
        ok: true,
        status: 'passed',
        errors: [],
        warnings: [{
          code: 'SHIPPING_NOTICE',
          field: 'shipping',
          message: '请复核智利市场运费报价',
          severity: 'warning',
          nextAction: '返回核价页确认运费报价',
        }],
      },
    ],
  }
}

function payloadPreview(): PayloadPreviewState {
  return {
    platform: 'yandex',
    site: 'global',
    targetKey: 'yandex:global',
    status: 'preview_only',
    path: 'logs/payload.json',
    payload: { offerId: 'YDX-001' },
    warning: '',
    validationDigest: 'a1b2c3d4e5f60718'.repeat(4),
    summary: {
      productId: 'prod-1',
      draftId: 'draft-precheck',
      platform: 'yandex',
      site: 'global',
      storeIdentity: 'yandex:9f8e7d6c5b4a3210',
      storeLabel: '示例店铺',
      title: 'Настольный вентилятор',
      categoryId: '91596',
      listingCurrency: 'RUB',
      price: '1299',
      stock: '10',
      imageCount: 3,
      groupingMode: 'separate',
      skuItems: [{ sku_id: 'first', sku: 'YDX-001', stock: '10', price: '1299', currency: 'RUB', destinations: [] }, { sku_id: 'second', sku: 'YDX-002', stock: '5', price: '1599', currency: 'RUB', destinations: [] }],
    },
    warnings: [],
  }
}

describe('PublishPrecheckPanel', () => {
  it('Yandex 按 SKU 展示实际发布的视频顺序和不带视频的规格', () => {
    const preview = payloadPreview()
    preview.summary!.skuItems![0]!.video_names = ['实拍.mp4', '演示.mp4']
    const wrapper = mount(PublishPrecheckPanel, {
      props: { ...panelProps(), target: { ...target, platform: 'yandex' }, precheck: passedPrecheck(), payloadPreview: preview },
    })
    const rows = wrapper.findAll('tbody tr')
    expect(wrapper.text()).toContain('1 个 SKU 带视频')
    expect(rows[0]!.text()).toContain('视频 实拍.mp4、演示.mp4')
    expect(rows[1]!.text()).toContain('不带视频')
    expect(wrapper.text()).toContain('上传图片和所选视频')
  })

  it('旧预检合并为身份与数量，不再展示逐 SKU 明细', async () => {
    const affected = Array.from({ length: 29 }, (_, index) => ({ sku_id: `sku-${index}`, sku: `SELL-${index}`, name: `规格 ${index}` }))
    const result = normalizePublishPrecheck({
      ok: false,
      errors: [
        {
          code: 'REQUIRED_ATTRIBUTE_MISSING', field: 'attributes.10096', message: '缺少 Ozon 必填属性：10096（Цвет товара）', severity: 'error',
          next_action: '前往 SKU → 属性 / 详情（当前目标市场）补齐必填属性', affected_skus: affected,
          related_issues: [{ code: 'SKU_VARIATION_ATTRIBUTES_EMPTY', field: 'sku_items', message: '所选 29 个 SKU 的平台差异属性全部为空，无需填满所有可选字段', severity: 'error', next_action: '补齐后检查规格组合是否重复' }],
        },
      ],
      warnings: [{ code: 'NEED_REVIEW_ATTRIBUTES', field: 'attributes.10096', message: '属性待复核：10096', severity: 'warning', affected_skus: affected }],
    })
    const wrapper = mount(PublishPrecheckPanel, { props: { ...panelProps(), precheck: result } })

    expect(result.errorItems[0].affectedSkuIds?.[28]).toBe('sku-28')
    expect(wrapper.text()).toContain('1 项不通过 / 1 项提醒')
    expect(wrapper.text().match(/缺少 Ozon 必填属性：10096/g)).toHaveLength(1)
    expect(wrapper.text().match(/属性待复核：10096/g)).toHaveLength(1)
    const errors = wrapper.get('[data-testid="publish-precheck-top-level-errors"]')
    expect(errors.findAll(':scope > ul > li')).toHaveLength(1)
    expect(errors.get('[aria-label="关联说明"]').text()).toContain('无需填满所有可选字段')
    expect(errors.text()).toContain('SKU → 属性 / 详情（当前目标市场）')
    expect(errors.text()).not.toContain('类目属性页')
    expect(result.errorItems[0].relatedIssues?.[0].code).toBe('SKU_VARIATION_ATTRIBUTES_EMPTY')
    expect(errors.get('[data-testid="precheck-affected-count"]').text()).toBe('受影响的 29 个 SKU')
    expect(errors.find('details').exists()).toBe(false)
    expect(errors.text()).not.toContain('SELL-28')
    expect(errors.text()).not.toContain('规格 28')
  })

  it('合并图片错误只显示一次原因及影响数量，不展开逐项详情', () => {
    const precheck = normalizePublishPrecheck({
      ok: false,
      errors: [{ code: 'IMAGE_NOT_PREPARED', field: 'images', message: '图片尚未准备', severity: 'error',
        affected_sku_ids: Array.from({ length: 74 }, (_, index) => `sku-${index}`),
        affected_asset_ids: Array.from({ length: 115 }, (_, index) => `asset-${index}`) }],
      warnings: [],
    })
    const wrapper = mount(PublishPrecheckPanel, { props: { ...panelProps(), precheck } })
    const errors = wrapper.get('[data-testid="publish-precheck-top-level-errors"]')
    expect(errors.text().match(/图片尚未准备/g)).toHaveLength(1)
    expect(errors.text()).toContain('受影响的 74 个 SKU')
    expect(errors.text()).toContain('涉及 115 张图片')
    expect(errors.find('details').exists()).toBe(false)
    expect(errors.text()).not.toContain('asset-')
  })

  it('右栏不再重复渲染 payloadWarnings，警告仅在左栏展示且保留关联说明', () => {
    const warning = {
      code: 'ATTRIBUTE_REVIEW', field: 'attributes.color', message: '核对颜色', severity: 'warning', nextAction: '核对规格',
      relatedIssues: [{ code: 'RELATED_CHECK', field: 'sku_items', message: '相关规格仍需核对', severity: 'warning', nextAction: '确认后重新预检' }],
    }
    const preview = payloadPreview()
    preview.warnings = [warning]
    const precheck = { ...passedPrecheck(), warnings: [warning.message], warningItems: [warning] }
    const wrapper = mount(PublishPrecheckPanel, { props: { ...panelProps(), precheck, payloadPreview: preview } })
    expect(wrapper.text().match(/核对颜色/g)).toHaveLength(1)
    expect(wrapper.get('[aria-label="关联说明"]').text()).toContain('相关规格仍需核对')
  })

  it('提供 skuItems 时受影响 SKU 映射展示具体卖家编码，且草稿级与 SKU 级同类错误不重复展示', () => {
    const skuItems = Array.from({ length: 5 }, (_, index) => ({
      sku_id: `sku-${index}`,
      selected: true,
      sku: `SELL-${index}`,
      stock: '10',
      overrides: {},
      attributes_by_target: {},
      pricing: {},
      publications: {},
    }))
    const precheck = layeredPrecheck(false)
    precheck.parent!.ok = false
    precheck.parent!.status = 'blocked'
    precheck.parent!.errors = [{
      code: 'TITLE_MISSING',
      field: 'title',
      message: '缺少标题',
      severity: 'error',
      nextAction: '补齐标题',
      affectedSkuIds: ['sku-0', 'sku-1', 'sku-2', 'sku-3', 'sku-4'],
    }]
    precheck.marketChecks![0].errors[0].affectedSkuIds = ['sku-2']
    precheck.errorItems = [
      { code: 'TITLE_MISSING', field: 'title', message: '缺少标题', severity: 'error', nextAction: '补齐标题' },
      { ...precheck.marketChecks![0].errors[0] },
    ]
    const wrapper = mount(PublishPrecheckPanel, {
      props: { ...panelProps(), precheck, skuItems },
    })

    const parentCard = wrapper.get('[data-testid="publish-precheck-scope-parent"]')
    expect(parentCard.get('[data-testid="precheck-affected-count"]').text()).toBe('受影响 SKU：SELL-0、SELL-1、SELL-2 等共 5 个')
    const marketCard = wrapper.get('[data-testid="publish-precheck-scope-market:0:MLA:remote"]')
    expect(marketCard.get('[data-testid="precheck-affected-count"]').text()).toBe('受影响 SKU：SELL-2')
    expect(wrapper.find('[data-testid="publish-precheck-top-level-errors"]').exists()).toBe(false)
    expect(wrapper.text().match(/缺少标题/g)).toHaveLength(1)
  })

  it('重复提醒只渲染一次，数量与列表一致', () => {
    const warning = { code: 'NEED_REVIEW_ATTRIBUTES', field: 'attributes.10096', message: '属性待复核：10096', severity: 'warning', nextAction: '填写属性' }
    const precheck = { ...passedPrecheck(), warnings: [warning.message], warningItems: Array.from({ length: 29 }, () => ({ ...warning })) }
    const wrapper = mount(PublishPrecheckPanel, { props: { ...panelProps(), precheck } })

    expect(wrapper.text()).toContain('0 项不通过 / 1 项提醒')
    expect(wrapper.get('[data-testid="publish-precheck-top-level-warnings"]').findAll('li')).toHaveLength(1)
  })

  it('范围内去重且不合并不同销售市场的问题', () => {
    const precheck = layeredPrecheck(false)
    const first = precheck.marketChecks![0]
    first.errors.push({ ...first.errors[0] })
    precheck.marketChecks![1].errors = [...first.errors]
    precheck.marketChecks![1].ok = false
    precheck.marketChecks![1].status = 'blocked'
    const wrapper = mount(PublishPrecheckPanel, { props: { ...panelProps(), precheck } })

    expect(wrapper.text()).toContain('2 项不通过 / 1 项提醒')
    for (const card of wrapper.findAll('[data-testid^="publish-precheck-scope-market:"]')) {
      expect(card.text().match(/阿根廷售价无效/g)).toHaveLength(1)
    }
  })

  it('直接展示目标名称，不提供目标切换控件', () => {
    const wrapper = mount(PublishPrecheckPanel, { props: panelProps() })
    expect(wrapper.get('h3').text()).toContain('ozon')
    expect(wrapper.findAll('select').every((select) => select.attributes('data-publish-draft-field'))).toBe(true)
  })

  it('有分层 scope 时分别展示父级、销售市场和提醒项', () => {
    const props = panelProps()
    const mercadoTarget: MarketplaceTargetSite = {
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'es',
      listingCurrency: 'USD',
    }
    const wrapper = mount(PublishPrecheckPanel, {
      props: {
        ...props,
        target: mercadoTarget,
        platformOptions: [{
          key: 'mercadolibre',
          label: '美客多',
          sites: [
            { key: 'CBT', code: 'CBT', label: 'Global Selling 全局刊登', language: 'es' },
            { key: 'MLA', code: 'MLA', label: '阿根廷', language: 'es' },
            { key: 'MLC', code: 'MLC', label: '智利', language: 'es' },
          ],
        }],
        precheck: layeredPrecheck(),
      },
    })

    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).toContain('共享刊登（CBT）')
    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).toContain('分市场检查')
    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).toContain('任一项不通过都不能发布')
    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).toContain('已知规则检查通过')
    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).not.toContain('分层预检')
    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).not.toContain('确定性')
    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).toContain('阿根廷（MLA）')
    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).toContain('智利（MLC）')
    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).toContain('物流方式：跨境直发')
    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).not.toContain('remote')
    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).toContain('通过')
    expect(wrapper.get('[data-testid="publish-precheck-scopes"]').text()).toContain('请复核智利市场运费报价')
    expect(wrapper.text()).toContain('已有历史预检记录，请重新执行发布预检以生成本次确认摘要。')
  })

  it('主界面隐藏技术field与错误码，并按市场分别统计相同问题', () => {
    const repeatedError = {
      code: 'MERCADOLIBRE_CATEGORY_MARKET_LOGISTICS_UNSUPPORTED',
      field: 'sites_to_sell[0].category_id',
      message: '内部实验诊断不得展示',
      severity: 'error',
      nextAction: '内部技术对照不得展示',
    }
    const repeatedWarning = {
      code: 'INTERNAL_MARKET_NOTICE',
      field: 'sites_to_sell[0].shipping',
      message: '请复核市场运费报价',
      severity: 'warning',
      nextAction: '返回核价页确认运费',
    }
    const mercadoTarget: MarketplaceTargetSite = {
      platform: 'mercadolibre',
      site: 'CBT',
      language: 'es',
      listingCurrency: 'USD',
    }
    const precheck: PublishPrecheck = {
      ok: false,
      errors: [`${repeatedError.message}（${repeatedError.nextAction}）`],
      warnings: [`${repeatedWarning.message}（${repeatedWarning.nextAction}）`],
      errorItems: [repeatedError],
      warningItems: [repeatedWarning],
      checkedAt: '2026-08-31T00:00:00Z',
      parent: { ok: true, status: 'passed', errors: [], warnings: [] },
      marketChecks: ['MCO', 'MLC'].map((siteId) => ({
        siteId,
        logisticType: 'remote',
        ok: false,
        status: 'blocked' as const,
        errors: [{ ...repeatedError }],
        warnings: [{ ...repeatedWarning }],
      })),
    }
    const wrapper = mount(PublishPrecheckPanel, {
      props: {
        ...panelProps(),
        target: mercadoTarget,
        precheck,
      },
    })

    expect(wrapper.text()).toContain('2 项不通过 / 2 项提醒')
    expect(wrapper.text()).not.toContain(repeatedError.field)
    expect(wrapper.text()).not.toContain(repeatedError.code)
    expect(wrapper.text()).not.toContain(repeatedWarning.field)
    expect(wrapper.text()).not.toContain(repeatedWarning.code)
    expect(wrapper.text()).not.toContain('内部实验诊断不得展示')
    expect(wrapper.text()).not.toContain('内部技术对照不得展示')
    const firstMarket = wrapper.get('[data-testid="publish-precheck-scope-market:0:MCO:remote"]')
    expect(firstMarket.findAll('li')[0].findAll('p').map((item) => item.text())).toEqual([
      '原因：当前发布方式不支持该市场的跨境物流。',
      '处理建议：重新执行上架预检，并按最新的店铺、市场与物流能力结果处理。',
    ])
  })


  it('重复或空市场身份仍生成独立 scope 卡片', () => {
    const precheck = layeredPrecheck(true)
    const emptyMarket = {
      ...precheck.marketChecks![0],
      siteId: '',
      logisticType: '',
    }
    precheck.marketChecks = [emptyMarket, { ...emptyMarket }]
    const wrapper = mount(PublishPrecheckPanel, {
      props: {
        ...panelProps(),
        precheck,
      },
    })

    expect(wrapper.findAll('[data-testid^="publish-precheck-scope-market:"]')).toHaveLength(2)
  })


  it('分层预检存在错误时即使顶层 ok=true 也显示未通过', () => {
    const props = panelProps()
    const inconsistentPrecheck = layeredPrecheck(false)
    inconsistentPrecheck.ok = true
    inconsistentPrecheck.errors = []
    inconsistentPrecheck.errorItems = []
    const wrapper = mount(PublishPrecheckPanel, {
      props: {
        ...props,
        precheck: inconsistentPrecheck,
        payloadPreview: payloadPreview(),
      },
    })

    expect(wrapper.text()).toContain('阿根廷售价无效')
    expect(wrapper.text()).toContain('不通过')
    expect(wrapper.text()).toContain('预检未通过')
  })

  it('分层 status=blocked 即使没有错误明细也显示未通过', () => {
    const precheck = layeredPrecheck(true)
    precheck.marketChecks![0] = {
      ...precheck.marketChecks![0],
      ok: true,
      status: 'blocked',
      errors: [],
    }
    const wrapper = mount(PublishPrecheckPanel, {
      props: {
        ...panelProps(),
        precheck,
        payloadPreview: payloadPreview(),
      },
    })

    expect(wrapper.text()).toContain('预检未通过')
    expect(wrapper.text()).toContain('还有 1 项未通过')
  })

  it('scope 卡片存在时仍展示 normalizer 合成的顶层不一致问题', () => {
    const precheck = layeredPrecheck(false)
    precheck.errorItems.push({
      code: 'LAYERED_PRECHECK_MARKETS_MISMATCH',
      field: 'sites_to_sell',
      message: '已选销售市场与预检结果不一致',
      severity: 'error',
      nextAction: '重新执行上架预检',
    })
    precheck.errors.push('已选销售市场与预检结果不一致（重新执行上架预检）')
    precheck.warningItems.push({
      code: 'GLOBAL_WARNING',
      field: 'description',
      message: '描述建议补充',
      severity: 'warning',
      nextAction: '完善描述',
    })
    precheck.warnings.push('描述建议补充（完善描述）')
    const wrapper = mount(PublishPrecheckPanel, {
      props: {
        ...panelProps(),
        precheck,
      },
    })

    expect(wrapper.get('[data-testid="publish-precheck-top-level-errors"]').text()).toContain('已选销售市场与预检结果不一致')
    expect(wrapper.get('[data-testid="publish-precheck-top-level-errors"]').text()).not.toContain('sites_to_sell')
    expect(wrapper.get('[data-testid="publish-precheck-top-level-errors"]').text()).not.toContain('LAYERED_PRECHECK_MARKETS_MISMATCH')
    expect(wrapper.get('[data-testid="publish-precheck-top-level-warnings"]').text()).toContain('描述建议补充')
    expect(wrapper.text()).toContain('2 项不通过 / 2 项提醒')
    expect(wrapper.text().match(/阿根廷售价无效/g)).toHaveLength(1)
  })

  it('没有分层 scope 时保持其他平台的原有预检展示', () => {
    const wrapper = mount(PublishPrecheckPanel, {
      props: {
        ...panelProps(),
        precheck: passedPrecheck(),
      },
    })

    expect(wrapper.find('[data-testid="publish-precheck-scopes"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('预检通过，需重新预检以刷新确认摘要。')
  })

  it('预览就绪后展示摘要与指纹，发布统一确认', async () => {
    const preview = payloadPreview()
    const wrapper = mount(PublishPrecheckPanel, {
      props: {
        ...panelProps(),
        precheck: passedPrecheck(),
        payloadPreview: preview,
        target: { ...target, platform: 'yandex' },
      },
    })

    const text = wrapper.text()
    const summary = preview.summary!
    expect(text).toContain('预览已就绪')
    expect(text).toContain(summary.storeIdentity)
    expect(text).toContain('1299 RUB')
    expect(text).toContain('1599 RUB')
    expect(text).toContain('2 个 SKU · 3 张共用图片')
    expect(text).toContain(`${preview.validationDigest.slice(0, 16)}…`)
    const jsonDetails = wrapper.get('[data-testid="payload-raw-json-details"]')
    expect(jsonDetails.attributes('open')).toBeUndefined()
    expect(jsonDetails.text()).toContain('查看原始请求 JSON')
    expect(jsonDetails.get('pre').text()).toContain('"offerId": "YDX-001"')

    expect(wrapper.findAll('button')).toHaveLength(0)
  })
})
