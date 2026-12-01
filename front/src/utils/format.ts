const DATE_ONLY_PATTERN = /^\d{4}-\d{2}-\d{2}$/

export function formatDateTime(
  value: string | number | Date | null | undefined,
  fallback = '-',
): string {
  if (value == null || value === '') return fallback
  if (typeof value === 'string') {
    const trimmed = value.trim()
    if (!trimmed) return fallback
    if (DATE_ONLY_PATTERN.test(trimmed)) return trimmed
    const date = new Date(trimmed)
    if (Number.isNaN(date.getTime())) return trimmed
    return date.toLocaleString('zh-CN', { hour12: false })
  }
  const date = value instanceof Date ? value : new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return date.toLocaleString('zh-CN', { hour12: false })
}

export function formatPercent(value: number | undefined, digits = 0): string {
  if (!Number.isFinite(value)) return '-'
  return `${Number(value).toFixed(digits)}%`
}
