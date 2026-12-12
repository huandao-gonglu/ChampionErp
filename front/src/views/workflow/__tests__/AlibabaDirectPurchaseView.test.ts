import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import WorkspaceDialog from '@/components/shared/WorkspaceDialog.vue'
import AlibabaDirectPurchaseView from '../AlibabaDirectPurchaseView.vue'
import * as api from '@/api/alibabaDirectPurchase'

const mountOpts = { global: { stubs: { teleport: true } } }
const pointer = { isPrimary: true, button: 0, pointerId: 1 }

vi.mock('@/api/alibabaDirectPurchase', () => ({
  fetchDirectPurchaseState: vi.fn(),
  fetchDirectPurchaseAddresses: vi.fn(),
  resolveDirectPurchaseProduct: vi.fn(),
  parseDirectPurchaseAddress: vi.fn(),
  previewDirectPurchase: vi.fn(),
  createDirectPurchase: vi.fn(),
  reconcileDirectPurchase: vi.fn(),
  fetchDirectPurchaseCashierUrl: vi.fn(),
  checkDirectPurchasePaymentStatus: vi.fn(),
  payDirectPurchase: vi.fn(),
}))

const basePreview = {
  offer_id: '7788990011',
  product_url: 'https://detail.1688.com/offer/7788990011.html',
  title: '日常办公收纳箱',
  supplier: '义乌日用百货厂',
  main_image: 'https://img.alicdn.com/main.jpg',
  items: [
    { offer_id: '7788990011', sku_id: '5001', spec_id: 'spec-1', specification: '颜色：白色', price: '25.00', image: '', quantity: 2 },
    { offer_id: '7788990011', sku_id: '5002', spec_id: 'spec-2', specification: '颜色：黑色', price: '30.00', image: '', quantity: 3 },
  ],
  total_quantity: 5,
  recipient: '张三',
  phone: '13800138000',
  address: '广东省 深圳市 南山区 科技园南路88号',
  goods_fen: 14000,
  shipping_fen: 800,
  total_fen: 14800,
  flow: 'general',
  pay_channels: ['alipay', 'shegou'],
  expires_at: Math.floor(Date.now() / 1000) + 600,
}

describe('AlibabaDirectPurchaseView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.mocked(api.fetchDirectPurchaseState).mockResolvedValue({
      ok: true,
      configured: true,
      authorized: true,
      session_ready: true,
      member_id: 'b2b-user-1',
      account_name: '自购买家',
      blocked_reason: '',
      records: [], page: 1, per_page: 50, total: 0, record_count: 0, unpaid_count: 0,
    })
    vi.mocked(api.fetchDirectPurchaseAddresses).mockResolvedValue({
      ok: true,
      items: [
        {
          id: '1688:addr-1',
          kind: '1688',
          label: '1688 保存地址',
          text: '张三\n13800138000\n广东省 深圳市 南山区 科技园南路88号',
          is_default: true,
          blocked_reason: '',
        },
      ],
      notice: '',
    })
    vi.mocked(api.resolveDirectPurchaseProduct).mockResolvedValue({
      ok: true,
      resolve_token: 'tok-1',
      offer_id: '7788990011',
      product_url: 'https://detail.1688.com/offer/7788990011.html',
      title: '日常办公收纳箱',
      supplier: '义乌日用百货厂',
      main_image: 'https://img.alicdn.com/main.jpg',
      skus: [
        { sku_id: '5001', spec_id: 'spec-1', specification: '颜色：白色', price: '25.00', stock: '100', image: '', purchasable: true, block_reason: '' },
        { sku_id: '5002', spec_id: 'spec-2', specification: '颜色：黑色', price: '30.00', stock: '50', image: '', purchasable: true, block_reason: '' },
        { sku_id: '5003', spec_id: '', specification: '颜色：缺标款', price: '18.00', stock: '5', image: '', purchasable: false, block_reason: '缺少 specId' },
      ],
    })
  })

  it('直购记录重试和返回沿用搜索条件，无匹配时显示筛选空态', async () => {
    const wrapper = mount(AlibabaDirectPurchaseView, mountOpts)
    await flushPromises()
    await wrapper.findAll('button').find(button => button.text().includes('直购记录'))!.trigger('click')
    const input = wrapper.get('[aria-label="搜索直购记录"]')
    vi.mocked(api.fetchDirectPurchaseState).mockRejectedValueOnce(new Error('读取异常'))
    await input.setValue('订单-51')
    await input.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.text()).toContain('读取异常')
    await wrapper.findAll('button').find(button => button.text() === '重试读取')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('当前筛选下暂无直购记录')
    wrapper.unmount()
    const next = mount(AlibabaDirectPurchaseView, mountOpts)
    await flushPromises()
    expect(api.fetchDirectPurchaseState).toHaveBeenLastCalledWith({ q: '订单-51', payment: 'all', page: 1 })
    next.unmount()
  })

  it('支持复选多个 SKU、选取 1688 地址下单、打开收银台并刷新同步额度', async () => {
    vi.mocked(api.previewDirectPurchase).mockResolvedValue({
      id: 'dp-1',
      state: 'preview',
      preview: basePreview,
      payment: null,
      order_numbers: [],
      order_status: '',
      order_status_code: '',
      message: '',
      pay_channel: '',
      quota_credited: false,
      created_at: '2026-11-23T07:00:00Z',
      updated_at: '2026-11-23T07:00:00Z',
    })
    vi.mocked(api.createDirectPurchase).mockResolvedValue({
      id: 'dp-1',
      state: 'created',
      preview: basePreview,
      payment: null,
      order_numbers: ['88001001'],
      order_status: '等待买家付款',
      order_status_code: 'waitbuyerpay',
      message: '1688 订单已创建（未自动扣款）。',
      pay_channel: 'alipay',
      quota_credited: false,
      created_at: '2026-11-23T07:00:01Z',
      updated_at: '2026-11-23T07:00:01Z',
    })
    vi.mocked(api.fetchDirectPurchaseCashierUrl).mockResolvedValue('https://cashier.1688.com/pay?order=88001001')
    vi.mocked(api.reconcileDirectPurchase).mockResolvedValue({
      id: 'dp-1',
      state: 'created',
      preview: basePreview,
      payment: null,
      order_numbers: ['88001001'],
      order_status: '等待卖家发货',
      order_status_code: 'waitsellersend',
      message: '已同步最新状态',
      pay_channel: 'alipay',
      quota_credited: true,
      created_at: '2026-11-23T07:00:01Z',
      updated_at: '2026-11-23T07:02:00Z',
    })

    const wrapper = mount(AlibabaDirectPurchaseView)
    await flushPromises()
    expect(wrapper.text()).toContain('万邦买家：自购买家')

    await wrapper.get('input[aria-label="1688 商品链接或分享文案"]').setValue('https://detail.1688.com/offer/7788990011.html')
    await wrapper.findAll('button').find((b) => b.text().includes('解析商品'))!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('日常办公收纳箱')
    expect(wrapper.get('input[aria-label="选择规格 颜色：缺标款"]').attributes('disabled')).toBeDefined()

    // 复选两个 SKU 并分别设置数量
    await wrapper.get('input[aria-label="选择规格 颜色：白色"]').setValue(true)
    await wrapper.get('input[aria-label="颜色：白色 购买数量"]').setValue('2')
    await wrapper.get('input[aria-label="选择规格 颜色：黑色"]').setValue(true)
    await wrapper.get('input[aria-label="颜色：黑色 购买数量"]').setValue('3')

    const previewBtn = wrapper.findAll('button').find((b) => b.text().includes('预览订单与运费'))!
    await previewBtn.trigger('click')
    await flushPromises()

    expect(api.previewDirectPurchase).toHaveBeenCalledWith({
      resolve_token: 'tok-1',
      items: [
        { sku_id: '5001', quantity: 2 },
        { sku_id: '5002', quantity: 3 },
      ],
      address_id: '1688:addr-1',
    })
    expect(wrapper.text()).toContain('¥148.00')

    await wrapper.get('input[aria-label="确认创建直购订单"]').setValue(true)
    await wrapper.findAll('button').find((b) => b.text().includes('确认创建 1688 订单'))!.trigger('click')
    await flushPromises()

    expect(api.createDirectPurchase).toHaveBeenCalledWith('dp-1', 'alipay')
    expect(wrapper.text()).toContain('88001001')

    await wrapper.findAll('button').find((b) => b.text().includes('获取 1688 收银台链接'))!.trigger('click')
    await flushPromises()
    expect(wrapper.find('a[href="https://cashier.1688.com/pay?order=88001001"]').exists()).toBe(true)

    await wrapper.findAll('button').find((b) => b.text() === '刷新状态')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('等待卖家发货')
    expect(wrapper.text()).toContain('已按实付金额计入万邦调用额度')
  })

  it('支持切换手动输入地址（智能解析 + 手动修改并核对确认后预览）', async () => {
    vi.mocked(api.parseDirectPurchaseAddress).mockResolvedValue({
      ok: true,
      address: {
        fullName: '李四',
        mobile: '13900139000',
        phone: '',
        provinceText: '浙江省',
        cityText: '杭州市',
        areaText: '西湖区',
        townText: '',
        address: '文三路100号',
        postCode: '',
      },
      warnings: [],
    })
    vi.mocked(api.previewDirectPurchase).mockResolvedValue({
      id: 'dp-2',
      state: 'preview',
      preview: { ...basePreview, recipient: '李四', phone: '13900139000', address: '浙江省 杭州市 西湖区 文三路100号' },
      payment: null,
      order_numbers: [],
      order_status: '',
      order_status_code: '',
      message: '',
      pay_channel: '',
      quota_credited: false,
      created_at: '2026-11-23T07:05:00Z',
      updated_at: '2026-11-23T07:05:00Z',
    })

    const wrapper = mount(AlibabaDirectPurchaseView, mountOpts)
    await flushPromises()

    await wrapper.get('input[aria-label="1688 商品链接或分享文案"]').setValue('https://detail.1688.com/offer/7788990011.html')
    await wrapper.findAll('button').find((b) => b.text().includes('解析商品'))!.trigger('click')
    await flushPromises()
    await wrapper.get('input[aria-label="选择规格 颜色：白色"]').setValue(true)

    // 地址条默认收起，点「切换 / 手动填写」展开后切至手动输入
    await wrapper.findAll('button').find((b) => b.text().includes('切换 / 手动填写'))!.trigger('click')
    await wrapper.findAll('button').find((b) => b.text() === '手动输入地址')!.trigger('click')
    await wrapper.get('textarea[aria-label="粘贴完整地址"]').setValue('李四 13900139000 浙江省杭州市西湖区文三路100号')
    await wrapper.findAll('button').find((b) => b.text().includes('智能解析填充'))!.trigger('click')
    await flushPromises()

    // 未勾选确认前预览按钮禁用
    const previewBtn = wrapper.findAll('button').find((b) => b.text().includes('预览订单与运费'))!
    expect(previewBtn.attributes('disabled')).toBeDefined()

    await wrapper.get('input[aria-label="确认手动收货地址"]').setValue(true)
    expect(previewBtn.attributes('disabled')).toBeUndefined()

    await previewBtn.trigger('click')
    await flushPromises()

    expect(api.previewDirectPurchase).toHaveBeenCalledWith({
      resolve_token: 'tok-1',
      items: [{ sku_id: '5001', quantity: 1 }],
      address: {
        fullName: '李四',
        mobile: '13900139000',
        phone: '',
        provinceText: '浙江省',
        cityText: '杭州市',
        areaText: '西湖区',
        townText: '',
        address: '文三路100号',
        postCode: '',
      },
      address_confirmed: true,
    })
  })

  it('未授权万邦买家时提示拦截并支持跳转平台授权', async () => {
    vi.mocked(api.fetchDirectPurchaseState).mockResolvedValue({
      ok: true,
      configured: true,
      authorized: false,
      session_ready: false,
      member_id: '',
      account_name: '',
      blocked_reason: '请先在「平台授权 → 万邦 1688」完成个人 1688 买家自助授权',
      records: [], page: 1, per_page: 50, total: 0, record_count: 0, unpaid_count: 0,
    })

    const wrapper = mount(AlibabaDirectPurchaseView)
    await flushPromises()

    expect(wrapper.text()).toContain('当前暂不能使用 1688 万邦直购')
    await wrapper.findAll('button').find((b) => b.text().includes('去配置 / 授权万邦 1688'))!.trigger('click')
    expect(wrapper.emitted('openAuth')).toHaveLength(1)
  })

  it('图片使用 no-referrer 避免 1688 防盗链拦截，且切换 Tab 重新挂载后保留已拉取商品与勾选状态', async () => {
    const first = mount(AlibabaDirectPurchaseView)
    await flushPromises()
    expect(api.fetchDirectPurchaseAddresses).toHaveBeenCalledWith(false)

    await first.findAll('button').find((b) => b.text().includes('刷新 1688 地址'))!.trigger('click')
    await flushPromises()
    expect(api.fetchDirectPurchaseAddresses).toHaveBeenCalledWith(true)

    await first.get('input[aria-label="1688 商品链接或分享文案"]').setValue('https://detail.1688.com/offer/7788990011.html')
    await first.findAll('button').find((b) => b.text().includes('解析商品'))!.trigger('click')
    await flushPromises()

    const imgs = first.findAll('img')
    expect(imgs.length).toBeGreaterThan(0)
    expect(imgs.every((img) => img.attributes('referrerpolicy') === 'no-referrer')).toBe(true)

    await first.get('input[aria-label="选择规格 颜色：白色"]').setValue(true)
    await first.get('input[aria-label="颜色：白色 购买数量"]').setValue('4')
    first.unmount()

    // 模拟切走 Tab 后再回到 1688 直购
    const second = mount(AlibabaDirectPurchaseView)
    await flushPromises()
    expect(second.text()).toContain('日常办公收纳箱')
    expect((second.get('input[aria-label="选择规格 颜色：白色"]').element as HTMLInputElement).checked).toBe(true)
    expect((second.get('input[aria-label="颜色：白色 购买数量"]').element as HTMLInputElement).value).toBe('4')
  })

  it('买完第一个商品后不刷新页面继续解析第二个商品时，清空旧订单结果区并可正常预览下单', async () => {
    const secondPreview = {
      ...basePreview,
      offer_id: '9988776655',
      product_url: 'https://detail.1688.com/offer/9988776655.html',
      title: '桌面折叠支架',
      items: [
        { offer_id: '9988776655', sku_id: '6001', spec_id: 'spec-s2', specification: '颜色：银色', price: '18.00', image: '', quantity: 1 },
      ],
      total_quantity: 1,
      goods_fen: 1800,
      shipping_fen: 500,
      total_fen: 2300,
    }
    vi.mocked(api.resolveDirectPurchaseProduct)
      .mockResolvedValueOnce({
        ok: true,
        resolve_token: 'tok-1',
        offer_id: '7788990011',
        product_url: 'https://detail.1688.com/offer/7788990011.html',
        title: '日常办公收纳箱',
        supplier: '义乌日用百货厂',
        main_image: 'https://img.alicdn.com/main.jpg',
        skus: [
          { sku_id: '5001', spec_id: 'spec-1', specification: '颜色：白色', price: '25.00', stock: '100', image: '', purchasable: true, block_reason: '' },
        ],
      })
      .mockResolvedValueOnce({
        ok: true,
        resolve_token: 'tok-2',
        offer_id: '9988776655',
        product_url: 'https://detail.1688.com/offer/9988776655.html',
        title: '桌面折叠支架',
        supplier: '深圳数码配件厂',
        main_image: 'https://img.alicdn.com/main2.jpg',
        skus: [
          { sku_id: '6001', spec_id: 'spec-s2', specification: '颜色：银色', price: '18.00', stock: '80', image: '', purchasable: true, block_reason: '' },
        ],
      })
    vi.mocked(api.previewDirectPurchase)
      .mockResolvedValueOnce({
        id: 'dp-1',
        state: 'preview',
        preview: basePreview,
        payment: null,
        order_numbers: [],
        order_status: '',
        order_status_code: '',
        message: '',
        pay_channel: '',
        quota_credited: false,
        created_at: '2026-11-23T07:00:00Z',
        updated_at: '2026-11-23T07:00:00Z',
      })
      .mockResolvedValueOnce({
        id: 'dp-2',
        state: 'preview',
        preview: secondPreview,
        payment: null,
        order_numbers: [],
        order_status: '',
        order_status_code: '',
        message: '',
        pay_channel: '',
        quota_credited: false,
        created_at: '2026-11-23T07:10:00Z',
        updated_at: '2026-11-23T07:10:00Z',
      })
    vi.mocked(api.createDirectPurchase)
      .mockResolvedValueOnce({
        id: 'dp-1',
        state: 'created',
        preview: basePreview,
        payment: null,
        order_numbers: ['88001001'],
        order_status: '等待买家付款',
        order_status_code: 'waitbuyerpay',
        message: '第一单已创建',
        pay_channel: 'alipay',
        quota_credited: false,
        created_at: '2026-11-23T07:00:01Z',
        updated_at: '2026-11-23T07:00:01Z',
      })
      .mockResolvedValueOnce({
        id: 'dp-2',
        state: 'created',
        preview: secondPreview,
        payment: null,
        order_numbers: ['88002002'],
        order_status: '等待买家付款',
        order_status_code: 'waitbuyerpay',
        message: '第二单已创建',
        pay_channel: 'alipay',
        quota_credited: false,
        created_at: '2026-11-23T07:10:01Z',
        updated_at: '2026-11-23T07:10:01Z',
      })

    const wrapper = mount(AlibabaDirectPurchaseView, mountOpts)
    await flushPromises()

    const initial = await vi.mocked(api.fetchDirectPurchaseState).mock.results.at(-1)!.value
    vi.mocked(api.fetchDirectPurchaseState).mockImplementation(async () => {
      const records = await Promise.all(vi.mocked(api.createDirectPurchase).mock.results.map(call => call.value))
      return { ...initial, records, total: records.length, record_count: records.length, unpaid_count: records.length }
    })
    // 第一单
    await wrapper.get('input[aria-label="1688 商品链接或分享文案"]').setValue('https://detail.1688.com/offer/7788990011.html')
    await wrapper.findAll('button').find((b) => b.text().includes('解析商品'))!.trigger('click')
    await flushPromises()
    await wrapper.findAll('button').find((b) => b.text().includes('预览订单与运费'))!.trigger('click')
    await flushPromises()
    await wrapper.get('input[aria-label="确认创建直购订单"]').setValue(true)
    await wrapper.findAll('button').find((b) => b.text().includes('确认创建 1688 订单'))!.trigger('click')
    await flushPromises()
    expect(wrapper.get('section[aria-label="直购预览与订单结果"]').text()).toContain('88001001')

    // 不刷新页面，直接粘贴并解析第二个商品
    await wrapper.get('input[aria-label="1688 商品链接或分享文案"]').setValue('https://detail.1688.com/offer/9988776655.html')
    await wrapper.findAll('button').find((b) => b.text().includes('解析商品'))!.trigger('click')
    await flushPromises()

    // 右侧吸顶结算台应回到待预览汇总态（不含第一单单号），第一单保留在直购记录抽屉
    expect(wrapper.get('section[aria-label="直购预览与订单结果"]').text()).toContain('实时结算台')
    expect(wrapper.get('section[aria-label="直购预览与订单结果"]').text()).not.toContain('88001001')
    expect(wrapper.text()).toContain('桌面折叠支架')

    // 打开直购记录抽屉确认第一单仍在，且支持查看与遮罩手势规范关闭
    await wrapper.findAll('button').find((b) => b.text().includes('直购记录'))!.trigger('click')
    await flushPromises()
    expect(wrapper.findComponent(WorkspaceDialog).props('open')).toBe(true)
    expect(wrapper.get('dialog').text()).toContain('88001001')

    // 内部按下、外部松开不关闭抽屉
    const backdrop = wrapper.get('[data-testid="workspace-dialog-backdrop"]')
    await wrapper.get('dialog article').trigger('pointerdown', pointer)
    await backdrop.trigger('pointerup', pointer)
    expect(wrapper.findComponent(WorkspaceDialog).props('open')).toBe(true)

    // 正常遮罩点击关闭抽屉
    await backdrop.trigger('pointerdown', pointer)
    await backdrop.trigger('pointerup', pointer)
    expect(wrapper.findComponent(WorkspaceDialog).props('open')).toBe(false)

    // 预览并创建第二单
    await wrapper.findAll('button').find((b) => b.text().includes('预览订单与运费'))!.trigger('click')
    await flushPromises()
    expect(api.previewDirectPurchase).toHaveBeenLastCalledWith({
      resolve_token: 'tok-2',
      items: [{ sku_id: '6001', quantity: 1 }],
      address_id: '1688:addr-1',
    })
    await wrapper.get('input[aria-label="确认创建直购订单"]').setValue(true)
    await wrapper.findAll('button').find((b) => b.text().includes('确认创建 1688 订单'))!.trigger('click')
    await flushPromises()
    expect(api.createDirectPurchase).toHaveBeenLastCalledWith('dp-2', 'alipay')
    expect(wrapper.get('section[aria-label="直购预览与订单结果"]').text()).toContain('88002002')

    // 点击「继续买下一件」清空商品与结果，方便连续下单
    await wrapper.findAll('button').find((b) => b.text().includes('继续买下一件'))!.trigger('click')
    await flushPromises()
    expect((wrapper.get('input[aria-label="1688 商品链接或分享文案"]').element as HTMLInputElement).value).toBe('')
    expect(wrapper.get('section[aria-label="直购预览与订单结果"]').text()).toContain('实时结算台')
  })

  it('全选可购仅作用于筛选命中，返回不丢输入，清除条件不恢复已取消目标', async () => {
    const wrapper = mount(AlibabaDirectPurchaseView, mountOpts)
    await flushPromises()
    await wrapper.get('input[aria-label="1688 商品链接或分享文案"]').setValue('https://detail.1688.com/offer/7788990011.html')
    await wrapper.findAll('button').find(b => b.text().includes('解析商品'))!.trigger('click')
    await flushPromises()
    const input = wrapper.get('[aria-label="筛选规格"]')
    await input.setValue('白色')
    await wrapper.findAll('button').find(b => b.text().includes('全选可购规格'))!.trigger('click')
    expect(wrapper.findAll('tbody input[type="checkbox"]:checked')).toHaveLength(1)
    wrapper.unmount()
    const next = mount(AlibabaDirectPurchaseView, mountOpts)
    await flushPromises()
    const restored = next.get<HTMLInputElement>('[aria-label="筛选规格"]')
    expect(restored.element.value).toBe('白色')
    await restored.setValue('无匹配规格')
    expect(next.text()).toContain('已取消 1 项')
    await restored.setValue('')
    expect(next.findAll('tbody input[type="checkbox"]:checked')).toHaveLength(0)
    next.unmount()
  })

  it('支持规格搜索、仅看可购筛选以及加减步进器调整数量与实时参考合计', async () => {
    const wrapper = mount(AlibabaDirectPurchaseView, mountOpts)
    await flushPromises()

    await wrapper.get('input[aria-label="1688 商品链接或分享文案"]').setValue('https://detail.1688.com/offer/7788990011.html')
    await wrapper.findAll('button').find((b) => b.text().includes('解析商品'))!.trigger('click')
    await flushPromises()

    // 仅看可购过滤掉缺标款
    await wrapper.get('input[aria-label="仅看可购规格"]').setValue(true)
    expect(wrapper.text()).not.toContain('颜色：缺标款')

    // 按规格筛选
    await wrapper.get('input[aria-label="筛选规格"]').setValue('白色')
    expect(wrapper.text()).toContain('颜色：白色')
    expect(wrapper.text()).not.toContain('颜色：黑色')

    // 使用步进器 + 自动勾选并递增，右侧实时结算台同步显示参考小计
    await wrapper.get('button[aria-label="增加 颜色：白色 数量"]').trigger('click')
    expect((wrapper.get('input[aria-label="选择规格 颜色：白色"]').element as HTMLInputElement).checked).toBe(true)
    expect(wrapper.get('section[aria-label="直购预览与订单结果"]').text()).toContain('¥25.00')

    await wrapper.get('button[aria-label="增加 颜色：白色 数量"]').trigger('click')
    expect((wrapper.get('input[aria-label="颜色：白色 购买数量"]').element as HTMLInputElement).value).toBe('2')
    expect(wrapper.get('section[aria-label="直购预览与订单结果"]').text()).toContain('¥50.00')

    // 递减至 0 自动取消勾选
    await wrapper.get('button[aria-label="减少 颜色：白色 数量"]').trigger('click')
    await wrapper.get('button[aria-label="减少 颜色：白色 数量"]').trigger('click')
    expect((wrapper.get('input[aria-label="选择规格 颜色：白色"]').element as HTMLInputElement).checked).toBe(false)
  })

  it('切离再返回 1688 直购页时清理上次残留的解析错误提示', async () => {
    vi.mocked(api.resolveDirectPurchaseProduct).mockRejectedValueOnce(new Error('万邦 1688 请求已暂停：万邦企业 Key 已于 2026-11-30 到期'))
    const first = mount(AlibabaDirectPurchaseView, mountOpts)
    await flushPromises()
    await first.get('input[aria-label="1688 商品链接或分享文案"]').setValue('https://detail.1688.com/offer/7788990011.html')
    await first.findAll('button').find((b) => b.text().includes('解析商品'))!.trigger('click')
    await flushPromises()
    expect(first.text()).toContain('万邦企业 Key 已于 2026-11-30 到期')
    first.unmount()

    const second = mount(AlibabaDirectPurchaseView, mountOpts)
    await flushPromises()
    expect(second.text()).not.toContain('万邦企业 Key 已于 2026-11-30 到期')
  })
})
