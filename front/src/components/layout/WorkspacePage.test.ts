import { mount } from '@vue/test-utils'
import { it, expect } from 'vitest'
import SelectionBar from './SelectionBar.vue'
import ToolbarPopover from './ToolbarPopover.vue'
import WorkspacePage from './WorkspacePage.vue'

it('列表的操作、选择和分页均位于滚动正文之外，空槽不占空间', () => {
  const page = mount(WorkspacePage, {
    slots: { toolbar: '筛选', selection: '所选范围', default: '数据行', footer: '分页' },
  })
  expect(page.get('.workspace-page__body').text()).toBe('数据行')
  expect(Array.from((page.element as Element).children, child => child.textContent)).toEqual(['筛选', '所选范围', '数据行', '分页'])
})

it('文档模式只有一层吸顶头，正文独立于保存操作', () => {
  const page = mount(WorkspacePage, { props: { mode: 'document' }, slots: { header: '保存', default: '内容' } })
  expect(page.findAll('.page-header-sticky')).toHaveLength(1)
  expect(page.get('.page-header-sticky').text()).toBe('保存')
  expect(page.get('.workspace-page__body').text()).toBe('内容')
})

it('查看已选的查找只控制显示，用户明确移除才改变目标', async () => {
  const bar = mount(SelectionBar, {
    props: { items: [{ id: '1', label: '同名' }, { id: '2', label: '同名' }], disabled: false },
    global: { stubs: { teleport: true } },
  })
  await bar.get('button').trigger('click')
  await bar.get('input').setValue('2')
  expect(bar.findAll('li')).toHaveLength(1)
  expect(bar.emitted('remove')).toBeUndefined()
  await bar.get('li button').trigger('click')
  expect(bar.emitted('remove')).toEqual([[['2']]])
  bar.unmount()
})

it('浮层按 Escape 归还焦点，点击外部关闭且不抢回焦点', async () => {
  const popover = mount(ToolbarPopover, { attachTo: document.body, props: { label: '筛选' } })
  const trigger = popover.get('button')
  const panel = popover.get('[role="dialog"]')
  try {
    await trigger.trigger('click')
    await panel.trigger('keydown', { key: 'Escape' })
    expect(trigger.attributes('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(trigger.element)
    await trigger.trigger('click')
    expect(panel.isVisible()).toBe(true)
    await new Promise(resolve => setTimeout(resolve, 0))
    document.body.click()
    await popover.vm.$nextTick()
    expect(panel.isVisible()).toBe(false)
    expect(document.activeElement).not.toBe(trigger.element)
  } finally { popover.unmount() }
})
