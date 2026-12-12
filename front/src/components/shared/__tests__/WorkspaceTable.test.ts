import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import WorkspaceTable from '../WorkspaceTable.vue'

describe('WorkspaceTable 统一表格组件', () => {
  it('仅在表格溢出时让键盘聚焦滚动区域，并提供区域名称', async () => {
    let resize = () => {}
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { resize = callback }
      observe() {}
      disconnect() {}
    })
    try {
      const wrapper = mount(WorkspaceTable, { props: { caption: '交易记录' } })
      await wrapper.vm.$nextTick()
      const viewport = wrapper.get('.ws-table-scroll')
      Object.defineProperties(viewport.element, {
        clientWidth: { value: 320 },
        scrollWidth: { value: 640, configurable: true },
      })
      resize()
      await wrapper.vm.$nextTick()
      expect(viewport.attributes('tabindex')).toBe('0')
      expect(viewport.attributes('aria-label')).toBe('交易记录')
      Object.defineProperty(viewport.element, 'scrollWidth', { value: 320 })
      resize()
      await wrapper.vm.$nextTick()
      expect(viewport.attributes('tabindex')).toBeUndefined()
      wrapper.unmount()
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('默认渲染统一边框容器、表头、数据行与底部栏', () => {
    const wrapper = mount(WorkspaceTable, {
      props: {
        caption: '示例表格',
        minWidth: '720px',
      },
      slots: {
        colgroup: '<col class="w-10" /><col />',
        head: '<tr><th>选</th><th>名称</th></tr>',
        default: '<tr data-selected="true"><td>1</td><td>商品 A</td></tr>',
        footer: '<span>共 1 条</span>',
      },
    })

    expect(wrapper.find('.ws-table-shell--bordered').exists()).toBe(true)
    expect(wrapper.find('.ws-table-shell--clipped').exists()).toBe(true)
    expect(wrapper.get('caption').text()).toBe('示例表格')
    expect(wrapper.get('table').attributes('style')).toContain('min-width: 720px')
    expect(wrapper.get('table').attributes('data-density')).toBe('compact')
    expect(wrapper.findAll('colgroup col')).toHaveLength(2)
    expect(wrapper.get('thead.ws-table__head').text()).toContain('名称')
    expect(wrapper.get('tbody.ws-table__body tr').attributes('data-selected')).toBe('true')
    expect(wrapper.get('footer.ws-table__footer').text()).toContain('共 1 条')
  })

  it('支持 overflow=visible 与行内 colspan 空态（草稿箱场景）', () => {
    const wrapper = mount(WorkspaceTable, {
      props: {
        overflow: 'visible',
        empty: true,
        emptyColspan: 4,
        emptyText: '暂无草稿',
      },
      slots: {
        head: '<tr><th>A</th><th>B</th><th>C</th><th>D</th></tr>',
      },
    })

    expect(wrapper.find('.ws-table-shell--visible').exists()).toBe(true)
    expect(wrapper.find('.ws-table-scroll--visible').exists()).toBe(true)
    const emptyTd = wrapper.get('tbody tr.ws-table__empty-row td')
    expect(emptyTd.attributes('colspan')).toBe('4')
    expect(emptyTd.text()).toBe('暂无草稿')
  })

  it('支持多 tbody 树形分组插槽、无外框模式、加载态与自定义富空态（在线商品场景）', () => {
    const wrapper = mount(WorkspaceTable, {
      props: {
        bordered: false,
        fixed: false,
        loading: true,
        empty: true,
      },
      slots: {
        head: '<tr><th>商品</th></tr>',
        bodies: '<tbody class="ws-table__body"><tr data-group="true"><td>组合 1</td></tr></tbody>',
        empty: '<div data-testid="rich-empty">自定义空状态</div>',
      },
    })

    expect(wrapper.find('.ws-table-shell--bordered').exists()).toBe(false)
    expect(wrapper.get('.ws-table-scroll').attributes('aria-busy')).toBe('true')
    expect(wrapper.get('table').classes()).not.toContain('ws-table--fixed')
    expect(wrapper.get('tbody tr[data-group="true"]').text()).toContain('组合 1')
    expect(wrapper.get('[data-testid="rich-empty"]').text()).toBe('自定义空状态')
  })

  it('支持粘性表头、限高滚动与 comfortable 密度', () => {
    const wrapper = mount(WorkspaceTable, {
      props: {
        stickyHeader: true,
        maxHeight: '420px',
        density: 'comfortable',
      },
      slots: {
        head: '<tr><th>规格</th></tr>',
        default: '<tr><td>白色</td></tr>',
      },
    })

    expect(wrapper.get('table').classes()).toContain('ws-table--sticky')
    expect(wrapper.get('table').attributes('data-density')).toBe('comfortable')
    expect(wrapper.get('.ws-table-scroll').attributes('style')).toContain('max-height: 420px')
  })
})
