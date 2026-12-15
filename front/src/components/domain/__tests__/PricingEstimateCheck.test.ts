import { enableAutoUnmount, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'
import PricingSkuResults from '../PricingSkuResults.vue'
import PricingSkuDetails from '../PricingSkuDetails.vue'
import { buildSkuPricingEntries } from '@/utils/skuPricing'
import type { DraftSku, PricingTargetInput, ProductSku } from '@/types/workflow'

enableAutoUnmount(afterEach)

describe('估算包装核价展示（上端点报价与待核定/档内锁定）', () => {
  const target: PricingTargetInput = {
    targetKey: 'yandex:ru',
    platform: 'yandex',
    site: 'ru',
    sitesToSell: [],
    listingCurrency: 'RUB',
    paymentFeePercent: 0,
    otherFeePercent: 0,
    pricingMode: 'margin',
    targetMarginPercent: 30,
    markupPercent: 30,
    shippingQuoteMode: 'auto',
    shippingCurrency: 'CNY',
    shippingAmount: 0,
    manualPrice: null,
  }

  const skus: ProductSku[] = [
    {
      id: 'sku-cross',
      source_sku_id: 's1',
      name: '跨档规格',
      options: {},
      cost_cny: '20',
      supplier_stock: '10',
      image_asset_id: '',
      barcode: '',
      package_dimensions: { length_cm: '20', width_cm: '14', height_cm: '10', weight_kg: '0.3' },
      package_estimates: {
        length_cm: { low: 19, suggested: 20, high: 22, basis: '规则派生', origin: 'derived' },
      },
      active: true,
      source_snapshot: {},
    },
    {
      id: 'sku-lock',
      source_sku_id: 's2',
      name: '锁定规格',
      options: {},
      cost_cny: '15',
      supplier_stock: '10',
      image_asset_id: '',
      barcode: '',
      package_dimensions: { length_cm: '12', width_cm: '10', height_cm: '8', weight_kg: '0.2' },
      package_estimates: {
        length_cm: { low: 11, suggested: 12, high: 14, basis: '规则派生', origin: 'derived' },
      },
      active: true,
      source_snapshot: {},
    },
  ]

  const rows: DraftSku[] = [
    {
      sku_id: 'sku-cross',
      selected: true,
      sku: 'SKU-CROSS',
      stock: '10',
      overrides: {},
      attributes_by_target: {},
      publications: {},
      pricing: {
        applied: true,
        targets: {
          'yandex:ru': {
            ok: true,
            platform: 'yandex',
            site: 'ru',
            listing_currency: 'RUB',
            applied_price: { amount: 150, currency: 'RUB' },
            suggested_price: { amount: 150, currency: 'RUB' },
            shipping_cost_cny: 12,
            shipping_quote_mode: 'auto',
            profit_cny: 10,
            margin_percent: 30,
            commission_percent: 12,
            commission_cny: 5,
            is_loss: false,
            errors: [],
            calculation_basis: {
              commission_evidence: { purpose: 'prelisting', category_id: 'cat-1' },
              shipping_evidence: { route: '普通件', fulfillment_plan: { fingerprint: 'fp-1', publish_warehouse_id: 'wh-2', route_name: '普通件' } },
            },
            package_estimate_check: {
              status: 'pending_review',
              priced_endpoint: 'high',
              fields: ['length_cm'],
              field_origins: { length_cm: 'derived' },
              reason: '渠道变化（轻小件 → 普通件）；两端售价差 33.3%（100 → 150 RUB）',
              low: {
                package: { length_cm: '19', width_cm: '14', height_cm: '10', weight_kg: '0.3' },
                route: '轻小件',
                warehouse_id: 'wh-1',
                applied_price: { amount: 100, currency: 'RUB' },
              },
              high: {
                package: { length_cm: '22', width_cm: '14', height_cm: '10', weight_kg: '0.3' },
                route: '普通件',
                warehouse_id: 'wh-2',
                applied_price: { amount: 150, currency: 'RUB' },
              },
            },
          },
        },
      },
    },
    {
      sku_id: 'sku-lock',
      selected: true,
      sku: 'SKU-LOCK',
      stock: '10',
      overrides: {},
      attributes_by_target: {},
      publications: {},
      pricing: {
        applied: true,
        targets: {
          'yandex:ru': {
            ok: true,
            platform: 'yandex',
            site: 'ru',
            listing_currency: 'RUB',
            applied_price: { amount: 100, currency: 'RUB' },
            suggested_price: { amount: 100, currency: 'RUB' },
            shipping_cost_cny: 8,
            shipping_quote_mode: 'auto',
            profit_cny: 8,
            margin_percent: 30,
            commission_percent: 12,
            commission_cny: 4,
            is_loss: false,
            errors: [],
            calculation_basis: {
              commission_evidence: { purpose: 'prelisting', category_id: 'cat-1' },
              shipping_evidence: { route: '轻小件', fulfillment_plan: { fingerprint: 'fp-2', publish_warehouse_id: 'wh-1', route_name: '轻小件' } },
            },
            package_estimate_check: {
              status: 'locked',
              priced_endpoint: 'high',
              fields: ['length_cm'],
              field_origins: { length_cm: 'derived' },
              reason: '上下端点渠道、发布仓与售价在容差（≤1%）内一致，档内锁定',
              low: {
                package: { length_cm: '11', width_cm: '10', height_cm: '8', weight_kg: '0.2' },
                route: '轻小件',
                warehouse_id: 'wh-1',
                applied_price: { amount: 100, currency: 'RUB' },
              },
              high: {
                package: { length_cm: '14', width_cm: '10', height_cm: '8', weight_kg: '0.2' },
                route: '轻小件',
                warehouse_id: 'wh-1',
                applied_price: { amount: 100, currency: 'RUB' },
              },
            },
          },
        },
      },
    },
  ]

  it('在核价结果表展示上端点提示、待核定与档内锁定标签，明细抽屉展示两端对比与确认入口', async () => {
    const entries = buildSkuPricingEntries(rows, skus, [target])
    const resultsWrapper = mount(PricingSkuResults, {
      props: { entries, platformOptions: [], loading: false },
    })
    expect(resultsWrapper.get('[data-testid="pricing-pending-review-badge"]').text()).toBe('待核定')
    expect(resultsWrapper.get('[data-testid="pricing-locked-badge"]').text()).toBe('估算·档内锁定')
    expect(resultsWrapper.findAll('[data-testid="pricing-high-endpoint"]')[0].text()).toContain('22 × 14 × 10 cm')

    const detailWrapper = mount(PricingSkuDetails, {
      props: { entry: entries[0], loading: false },
    })
    const card = detailWrapper.get('[data-testid="package-estimate-check-detail"]')
    expect(card.text()).toContain('待核定')
    expect(card.text()).toContain('22 × 14 × 10 cm')
    expect(card.text()).toContain('19 × 14 × 10 cm')
    expect(card.text()).toContain('去商品确认实测')
    await card.get('[data-testid="pricing-go-confirm-package"]').trigger('click')
    expect(detailWrapper.emitted('repair')).toHaveLength(1)

    // 验证通过核价结果表打开明细抽屉后点击「去商品确认实测」会先关闭抽屉再跳转商品页，不残留遮罩
    const detailBtn = resultsWrapper.find('button[aria-label*="跨档规格"]')
    await detailBtn.trigger('click')
    expect(resultsWrapper.findComponent({ name: 'WorkspaceDialog' }).props('open')).toBe(true)
    const goConfirm = resultsWrapper.findComponent(PricingSkuDetails).get('[data-testid="pricing-go-confirm-package"]')
    await goConfirm.trigger('click')
    expect(resultsWrapper.emitted('repair')).toHaveLength(1)
    expect(resultsWrapper.emitted('repair')![0][0]).toEqual(entries[0])
    expect(resultsWrapper.findComponent({ name: 'WorkspaceDialog' }).props('open')).toBe(false)
  })
})
