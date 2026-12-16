export interface WorkflowNavBadge {
  text: string
  tone?: 'warning' | 'info' | 'danger' | 'neutral'
}

export interface WorkflowNavItem {
  key: string
  title: string
  subtitle: string
  disabled?: boolean
  group?: 'settings'
}

export const workflowNavItems: WorkflowNavItem[] = [
  { key: 'dashboard', title: '仪表盘', subtitle: '流程总览' },
  { key: 'orders', title: '订单中心', subtitle: '订单、采购与履约' },
  { key: 'library', title: '采集箱', subtitle: '采集链接与商品管理' },
  { key: 'drafts', title: '草稿箱', subtitle: '平台草稿、继续编辑' },
  { key: 'publish', title: '任务队列', subtitle: '任务状态、日志' },
  { key: 'onlineProducts', title: '在线商品', subtitle: '店铺商品、价格与库存' },
  { key: 'directPurchase', title: '1688 直购', subtitle: '经万邦自购下单，不进入 ERP 业务流程' },
  { key: 'auth', title: '平台授权', subtitle: '授权、AI、汇率' },
  { key: 'account', title: '账号中心', subtitle: '个人资料、登录设备与用户管理', group: 'settings' },
  { key: 'systemSettings', title: '系统设置', subtitle: '应用偏好', group: 'settings' },
]
