import { describe, expect, it } from 'vitest'
import { formatDateTime } from '../format'

describe('formatDateTime', () => {
  it('将 ISO UTC 时间格式化为本地 24 小时制中文时间', () => {
    const iso = '2026-11-30T13:35:00Z'
    const formatted = formatDateTime(iso)
    expect(formatted).toBe(new Date(iso).toLocaleString('zh-CN', { hour12: false }))
    expect(formatted).not.toContain('T')
    expect(formatted).not.toContain('Z')
  })

  it('支持带偏移量和无时区偏移的 ISO 时间字符串', () => {
    const withOffset = '2026-11-30T13:35:00.123456+00:00'
    expect(formatDateTime(withOffset)).toBe(new Date(withOffset).toLocaleString('zh-CN', { hour12: false }))

    const localIso = '2026-11-30T21:35:00'
    expect(formatDateTime(localIso)).toBe(new Date(localIso).toLocaleString('zh-CN', { hour12: false }))
  })

  it('保留纯日期 YYYY-MM-DD 原样，不附加时分秒', () => {
    expect(formatDateTime('2026-10-04')).toBe('2026-10-04')
  })

  it('空值返回兜底文案，非法日期原样返回', () => {
    expect(formatDateTime('')).toBe('-')
    expect(formatDateTime(undefined, '未提供')).toBe('未提供')
    expect(formatDateTime(null, '—')).toBe('—')
    expect(formatDateTime('invalid-date')).toBe('invalid-date')
  })
})
