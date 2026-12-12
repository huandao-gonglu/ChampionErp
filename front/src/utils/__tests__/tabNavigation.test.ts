import { expect, it, vi } from 'vitest'
import { focusTab, tabState } from '../tabNavigation'

it('方向键循环跳过禁用项，Home 和 End 定位首尾，不自动切换业务页', () => {
  const list = document.createElement('div')
  const activate = vi.fn()
  const buttons = [true, false, false, false].map((selected, index) => {
    const button = document.createElement('button')
    button.setAttribute('role', 'tab')
    button.tabIndex = tabState(selected).tabindex
    button.disabled = index === 1
    list.append(button)
    return button
  })
  list.addEventListener('keydown', focusTab)
  list.addEventListener('click', activate)
  document.body.append(list)
  try {
    buttons[0].focus()
    for (const [key, index] of [['ArrowRight', 2], ['Home', 0], ['ArrowLeft', 3], ['ArrowRight', 0], ['End', 3]] as const) {
      document.activeElement?.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }))
      expect(document.activeElement).toBe(buttons[index])
    }
    expect(activate).not.toHaveBeenCalled()
  } finally {
    list.remove()
  }
})
