// 只有选中项进入页面 Tab 顺序。方向键移动焦点，回车或空格沿用按钮的原生激活行为，
// 避免浏览页签时触发远端加载或切走正在编辑的内容。
export function tabState(selected: boolean) {
  return { 'aria-selected': selected, tabindex: selected ? 0 : -1 }
}

export function focusTab(event: KeyboardEvent) {
  if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  if (!(event.currentTarget instanceof HTMLElement) || !(event.target instanceof HTMLButtonElement)) return
  const tabs = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>(
    'button[role="tab"]:enabled:not([hidden]):not([aria-disabled="true"])',
  ))
  const index = tabs.indexOf(event.target)
  if (index < 0) return
  event.preventDefault()
  const offset = event.key === 'ArrowRight' ? 1 : -1
  const next = (index + offset + tabs.length) % tabs.length
  tabs[event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : next].focus()
}
