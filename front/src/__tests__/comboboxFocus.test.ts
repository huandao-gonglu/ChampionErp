import { expect, it } from 'vitest'
import styles from '@/style.css?inline'

it.each(['浅色', '深色'])('%s主题的下拉框只在控件边缘显示一圈焦点', theme => {
  const style = document.createElement('style')
  style.textContent = styles
  const fields = document.createElement('div')
  fields.innerHTML = `
    <select class="input"></select>
    <select class="pricing-input"></select>
    <select class="order-input"></select>
    <input class="input" role="combobox">
    <input class="input" list="options">
    <button>查询</button>
  `
  const root = document.documentElement
  const wasDark = root.classList.contains('dark')
  root.classList.toggle('dark', theme === '深色')
  document.head.append(style)
  document.body.append(fields)
  try {
    for (const field of fields.querySelectorAll<HTMLElement>('select, input')) {
      field.focus()
      const css = getComputedStyle(field)
      expect(css.outline).toBe('2px solid var(--focus-color)')
      expect(css.outlineOffset).toBe('-1px')
      expect(css.boxShadow).toBe('none')
    }
    const button = fields.querySelector('button')!
    button.focus()
    expect(getComputedStyle(button).outlineOffset).toBe('2px')
  } finally {
    fields.remove()
    style.remove()
    root.classList.toggle('dark', wasDark)
  }
})
