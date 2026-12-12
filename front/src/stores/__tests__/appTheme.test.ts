import { createPinia, setActivePinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import { useAppStore } from '../app'

afterEach(() => {
  vi.unstubAllGlobals()
  document.documentElement.classList.remove('dark')
})

it('默认跟随系统，不把首次检测结果当作用户选择，手动指定后可恢复跟随', () => {
  const media = Object.assign(new EventTarget(), { matches: true })
  const storage = { getItem: () => null, setItem: vi.fn() }
  vi.stubGlobal('matchMedia', () => media)
  vi.stubGlobal('localStorage', storage)
  setActivePinia(createPinia())
  const app = useAppStore()
  const dark = () => document.documentElement.classList.contains('dark')
  expect(app.preference).toBe('system')
  expect(storage.setItem).not.toHaveBeenCalled()
  expect(dark()).toBe(true)
  media.matches = false
  media.dispatchEvent(new Event('change'))
  expect(dark()).toBe(false)
  app.setTheme('light')
  media.matches = true
  media.dispatchEvent(new Event('change'))
  expect(dark()).toBe(false)
  app.setTheme('system')
  expect(dark()).toBe(true)
  expect(storage.setItem).toHaveBeenLastCalledWith('theme', 'system')
  app.$dispose()
  media.matches = false
  media.dispatchEvent(new Event('change'))
  expect(dark()).toBe(true)
})

it.each(['dark', 'light'])('保留之前保存的 %s 模式', value => {
  vi.stubGlobal('localStorage', { getItem: () => value })
  vi.stubGlobal('matchMedia', () => ({ matches: value !== 'dark' }))
  setActivePinia(createPinia())
  const app = useAppStore()
  expect(app.preference).toBe(value)
  expect(app.darkMode).toBe(value === 'dark')
  app.$dispose()
})
