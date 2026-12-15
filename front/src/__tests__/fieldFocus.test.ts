import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import styles from '@/style.css?inline'

function expectSingleOutline(field: HTMLElement) {
  const css = getComputedStyle(field)
  expect(css.outline).toBe('2px solid var(--focus-color)')
  expect(css.outlineOffset).toBe('-1px')
  expect(css.boxShadow).toBe('none')
}

describe.each(['浅色', '深色'])('%s主题下的表单焦点', theme => {
  const style = document.createElement('style')
  style.textContent = styles
  const fields = document.createElement('div')
  const root = document.documentElement
  let wasDark: boolean

  beforeEach(() => {
    wasDark = root.classList.contains('dark')
    root.classList.toggle('dark', theme === '深色')
    document.head.append(style)
    document.body.append(fields)
  })

  afterEach(() => {
    fields.remove()
    style.remove()
    root.classList.toggle('dark', wasDark)
  })

  it('输入框和下拉框只在控件边缘显示一圈焦点', () => {
    fields.innerHTML = `
      <input class="input">
      <input type="password" class="input">
      <input type="search">
      <input type="number" class="pricing-input">
      <input type="date" class="order-input">
      <textarea class="input"></textarea>
      <select class="input"></select>
      <select class="pricing-input"></select>
      <select class="order-input"></select>
      <input class="input" role="combobox">
      <input class="input" list="options">
    `
    for (const field of fields.querySelectorAll<HTMLElement>('select, input, textarea')) {
      field.focus()
      expectSingleOutline(field)
    }
  })

  it('带单位的金额框和消息输入框只高亮外框', () => {
    fields.innerHTML = `
      <span class="input-shell"><span>¥</span><input type="number"></span>
      <div class="input-shell"><textarea></textarea></div>
    `
    for (const field of fields.querySelectorAll<HTMLElement>('input, textarea')) {
      field.focus()
      expectSingleOutline(field.parentElement!)
      expect(getComputedStyle(field).outline).toBe('none')
    }
  })

  it('焦点移到内部按钮时取消外框高亮，按钮和勾选控件保留键盘焦点', () => {
    fields.innerHTML = `
      <div class="input-shell"><textarea></textarea><div><button>发送</button></div></div>
      <input type="checkbox">
      <input type="radio">
    `
    const shell = fields.querySelector('.input-shell')!
    shell.querySelector('textarea')!.focus()
    for (const control of fields.querySelectorAll<HTMLElement>('button, input')) {
      control.focus()
      expect(getComputedStyle(shell).outline).not.toContain('solid')
      expect(getComputedStyle(control).outlineOffset).toBe('2px')
    }
  })
})
