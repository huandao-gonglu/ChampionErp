'use strict'
;(() => {
  const $ = (id) => document.getElementById(id)
  // 方向只用于展示，原始用量和通过率始终按实测数据汇总。
  const higher = 1,
    lower = -1
  const defs = [
    ['elapsed', '耗时', '秒', '#af9aff', lower],
    ['tokens', 'Token 用量', '', '#47d7bd', lower],
    ['requests', '主模型请求', '次', '#79c3ff', lower],
    ['tools', '业务工具调用', '次', '#ffba69', lower],
    ['cache', '缓存命中率', '%', '#f68bc0', higher],
    ['pass', '有效通过率', '%', '#a4e76d', higher],
    ['stable', '用例全过率', '%', '#cfabd9', higher],
    ['retries', '重试', '次', '#ff8684', lower],
    ['repeated_reads', '重复读取', '次', '#e1d875', lower],
    ['script_calls', '脚本调用', '次', '#84e1ed', lower],
    ['instruction_chars', '指令长度', '字', '#98a8ff', lower],
  ].map(([key, label, unit, color, direction]) => ({ key, label, unit, color, direction }))
  const defaults = new Set(['elapsed', 'tokens', 'requests', 'tools', 'cache'])
  const names = {
    PKG: '包装',
    DRAFT: '草稿',
    IMG: '图片',
    QUERY: '查询',
    ATTR: '属性',
    CHAT: '买家消息',
    PREF: '对话偏好',
    PRICE: '核价',
  }
  const titles = { 'PKG-001': '补齐送审', 'PKG-002': '只读检查', 'PKG-003': '禁止估算' }
  const caseName = (id) => (titles[id] || names[id.split('-')[0]] || '其他') + ' · ' + id
  const element = (tag, text, cls = '') => {
    const node = document.createElement(tag)
    node.className = cls
    if (text != null) node.textContent = text
    return node
  }
  const swatch = (metric) => {
    const i = element('i', null, 'swatch')
    i.style.setProperty('--color', metric.color)
    return i
  }
  const selected = () => defs.filter((d) => $('m-' + d.key).checked)
  const sum = (a) => a.reduce((x, y) => x + y, 0)
  const mean = (a) => sum(a) / a.length
  const percent = (a, b) => (b ? (a / b) * 100 : null)
  const fmt = (v, d = 2) => (v == null ? '—' : v.toLocaleString('zh-CN', { maximumFractionDigits: d }))
  const valueText = (m, v) =>
    v == null ? '—' : fmt(v, m.unit === '%' ? 1 : 2) + (m.unit === '%' ? '%' : m.unit ? ' ' + m.unit : '')
  const improvement = (m, v, base) => (v == null || !base ? null : ((v - base) / base) * 100 * m.direction)
  const delta = (n) => {
    const text = n === 0 ? '持平' : (n > 0 ? '改善 ' : '变差 ') + fmt(Math.abs(n), 1) + '%'
    return element('small', text, 'delta ' + (n > 0 ? 'better' : n < 0 ? 'worse' : ''))
  }
  const date = (id) =>
    id.slice(4, 6) +
    '/' +
    id.slice(6, 8) +
    ' ' +
    id.slice(9, 11) +
    ':' +
    id.slice(11, 13) +
    ':' +
    id.slice(13, 15)
  let store = null,
    digest = '',
    mode = 'live',
    view = null
  for (const d of defs) {
    const label = element('label', null, 'metric')
    label.title = d.label + (d.direction === higher ? '越高越好' : '越低越好')
    label.style.setProperty('--color', d.color)
    const input = element('input')
    input.type = 'checkbox'
    input.id = 'm-' + d.key
    input.checked = defaults.has(d.key)
    input.onchange = render
    label.append(input, element('span', d.label), element('small', d.unit), swatch(d))
    $('metrics').append(label)
  }
  function options(id, items, reset = false) {
    const node = $(id),
      old = node.value
    node.replaceChildren(...items.map(([value, label]) => new Option(label, value)))
    if (!reset && items.some(([v]) => v === old)) node.value = old
  }
  function setFilters(reset = false) {
    if (!store) return
    const newest = store.batches[0]
    $('latest').hidden = !newest
    if (newest)
      $('latest').textContent =
        '最新批次 · ' + (newest.mode === 'live' ? '真实 API ' : '离线 ') + date(newest.id)
    const pool = store.batches.filter((b) => b.mode === mode)
    for (const b of $('modes').children) b.setAttribute('aria-pressed', b.dataset.mode === mode)
    const groups = new Map()
    for (const b of pool) if (!groups.has(b.group)) groups.set(b.group, b)
    options(
      'group',
      [
        ['latest', '最新 · ' + (pool[0]?.model || '暂无实验')],
        ...Array.from(groups, ([key, b]) => [key, b.model + ' · ' + date(b.id) + ' · ' + key.slice(0, 6)]),
      ],
      reset,
    )
    const group = $('group').value === 'latest' ? pool[0]?.group : $('group').value
    const batches = pool.filter((b) => b.group === group)
    options(
      'batch',
      [
        ['all', '全部同条件批次'],
        ...batches.map((b) => [b.id, date(b.id) + ' · ' + Object.values(b.versions).join(' / ')]),
      ],
      reset,
    )
    const active = batches.filter((b) => $('batch').value === 'all' || b.id === $('batch').value)
    const versions = new Map()
    // 索引按实验时间倒序。每个提交的每例只取最近一批，保留该批次全部重复任务。
    for (const b of active) {
      for (const row of b.rows) {
        if (!versions.has(row.sha))
          versions.set(row.sha, { sha: row.sha, name: b.versions[row.sha], cases: new Map() })
        const cases = versions.get(row.sha).cases
        if (!cases.has(row.case)) cases.set(row.case, { id: b.id, input: row.input, rows: [] })
        if (cases.get(row.case).id === b.id) cases.get(row.case).rows.push(row)
      }
    }
    const columns = [...versions.values()].sort(
      (a, b) => a.name.localeCompare(b.name, 'en', { numeric: true }) || a.sha.localeCompare(b.sha),
    )
    const all = [...new Set(columns.flatMap((v) => [...v.cases.keys()]))].sort()
    const common = all.filter((k) =>
      columns.every((v) => v.cases.has(k) && v.cases.get(k).input === columns[0].cases.get(k).input),
    )
    for (const c of columns)
      c.label =
        columns.filter((v) => v.name === c.name).length > 1 ? c.name + ' · ' + c.sha.slice(0, 6) : c.name
    const cats = [...new Set(common.map((k) => k.split('-')[0]))]
    options(
      'scenario',
      [
        ['all', '全部共同用例（' + common.length + '）'],
        ...(cats.length > 1 ? cats.map((k) => [k, (names[k] || k) + ' · 全部']) : []),
        ...common.map((k) => [k, caseName(k)]),
      ],
      reset,
    )
    view = { columns, common, all, active }
    $('coverage').textContent = '场景覆盖 ' + store.covered + ' / ' + store.targets
    render()
  }
  function notices(sourceCount) {
    const { common, all, active } = view
    const info = []
    if (store.skipped) info.push('有 ' + store.skipped + ' 个实验损坏，已略过')
    if (!active.length) info.push('当前模式暂无实验记录')
    if (active[0] && active[0].engine !== store.current) info.push('历史评估器 · 仅查看当时结果')
    if (active.some((b) => b.drift)) info.push('批次内模型标识有变化，不能直接归因')
    if (sourceCount > 1) info.push('包含独立批次，非同期对照')
    if (all.length > common.length)
      info.push(all.length - common.length + ' 个用例未在各版本运行或输入不同，可切换单批次查看')
    $('notice').textContent = info.join('　·　')
  }
  function summarize(column, keys) {
    const sets = keys.map((k) => column.cases.get(k))
    const planned = sets.flatMap((o) => o.rows)
    const rows = planned.filter((r) => r.status !== '未完成')
    const valid = rows.filter((r) => ['通过', '失败', '违规'].includes(r.status))
    // 只用有完整计量的真实任务。按输入量加权，不能平均各轮百分比。
    const measured =
      mode === 'live' &&
      rows.length > 0 &&
      rows.every(
        (r) =>
          Number.isSafeInteger(r.input_tokens) &&
          r.input_tokens > 0 &&
          Number.isSafeInteger(r.cache_read_tokens) &&
          r.cache_read_tokens >= 0 &&
          r.cache_read_tokens <= r.input_tokens,
      )
    const cache = measured
      ? { hits: sum(rows.map((r) => r.cache_read_tokens)), input: sum(rows.map((r) => r.input_tokens)) }
      : null
    const values = {}
    for (const m of defs) {
      if (m.key === 'cache') values.cache = cache ? percent(cache.hits, cache.input) : null
      else if (m.key === 'pass')
        values.pass = percent(valid.filter((r) => r.status === '通过').length, valid.length)
      else if (m.key === 'stable')
        values.stable = percent(
          sets.filter((o) => o.rows.every((r) => r.status === '通过')).length,
          sets.length,
        )
      else {
        const data = sets.map((o) => o.rows.filter((r) => r.status !== '未完成').map((r) => r[m.key]))
        values[m.key] =
          !data.length || data.some((a) => !a.length || a.some((x) => x == null))
            ? null
            : $('aggregate').value === 'sum' && m.key !== 'instruction_chars'
              ? sum(data.flat())
              : mean(data.map(mean))
      }
    }
    return { ...column, values, rows, planned, cache }
  }
  function badges(td, rows) {
    for (const status of ['违规', '失败', '环境异常', '未完成', '待复核', '通过']) {
      const n = rows.filter((r) => r.status === status).length
      if (!n) continue
      const cls =
        status === '通过'
          ? 'good'
          : ['违规', '失败'].includes(status)
            ? 'bad'
            : ['未完成', '环境异常'].includes(status)
              ? 'warn'
              : ''
      td.append(element('span', status + ' ' + n, 'status ' + cls))
    }
  }
  function table(id, title, series) {
    const t = $(id)
    t.replaceChildren()
    const head = t.createTHead().insertRow()
    head.append(element('th', title))
    for (const v of series) {
      const h = element('th', v.name)
      h.append(element('small', v.sha.slice(0, 8) + ' · ' + v.rows.length + '/' + v.planned.length + ' 次'))
      head.append(h)
    }
    return t.createTBody()
  }
  function drawTables(series, metrics, keys) {
    const body = table('compare', '指标 · 原始数值', series)
    const states = body.insertRow()
    states.insertCell().textContent = '任务判定'
    for (const s of series) badges(states.insertCell(), s.planned)
    for (const m of metrics) {
      const row = body.insertRow()
      row.insertCell().append(swatch(m), m.label)
      for (const [i, s] of series.entries()) {
        const v = s.values[m.key],
          td = row.insertCell()
        td.textContent = valueText(m, v)
        const diff = improvement(m, v, series[0].values[m.key])
        if (i && diff != null) td.append(delta(diff))
        if (m.key === 'cache' && s.cache)
          td.append(element('small', fmt(s.cache.hits) + ' / ' + fmt(s.cache.input) + ' 输入 Token'))
      }
    }
    const cases = table('cases', '场景', series)
    for (const key of keys) {
      const row = cases.insertRow()
      row.insertCell().textContent = caseName(key)
      for (const v of series) {
        const td = row.insertCell(),
          entry = v.cases.get(key)
        badges(td, entry.rows)
        if (entry.rows.some((r) => r.submitted != null))
          td.append(element('small', '送审款数 ' + entry.rows.map((r) => fmt(r.submitted)).join(' / ')))
        td.append(element('small', entry.id))
      }
    }
  }
  function chart(series, metrics) {
    const host = $('graph'),
      tip = $('tip')
    host.replaceChildren()
    tip.hidden = true
    const available = metrics.filter((m) => series.some((s) => s.values[m.key] != null))
    const mixed = available.some(
      (m) => m.unit !== available[0].unit || m.direction !== available[0].direction,
    )
    const scale = $('scale')
    scale.querySelector('[value=raw]').disabled = mixed
    if (mixed && scale.value === 'raw') scale.value = 'change'
    const baseZero = available.some((m) => !series[0]?.values[m.key])
    const relative = scale.value === 'change' && !baseZero && series.length > 1
    const raw = scale.value === 'raw' || (scale.value === 'change' && !mixed && !relative)
    const reverseAxis = raw && available[0]?.direction === lower
    const note = raw
      ? reverseAxis
        ? '原始数值越小越好，纵轴从上到下递增'
        : '原始数值越大越好'
      : relative
        ? '首版为 0%。命中率和通过率按增幅绘制，其余指标按降幅绘制'
        : '按各指标峰值换算。消耗类取 100% 减去峰值占比，命中率和通过率取峰值占比，全零指标位于 0%'
    const fallback = scale.value === 'change' && baseZero && series.length > 1
    $('direction').hidden = !available.length
    $('annotation').textContent =
      (fallback ? '部分首版数据为零或缺失，已切换刻度。' : '') +
      note +
      '。悬停查看原值。' +
      (metrics.some((m) => m.key === 'cache')
        ? mode === 'live'
          ? ' 缓存命中率按命中与输入 Token 合计计算，计量不全时显示 —。'
          : ' 离线模型无真实缓存数据。'
        : '') +
      (metrics.some((m) => m.key === 'stable') ? ' 全过率要求同一用例全部计划次数通过。' : '')
    if (!metrics.length || !series.length || !series[0].planned.length) {
      host.append(
        element(
          'div',
          !metrics.length ? '从左侧选择数据维度' : '当前筛选无共同数据，请调整批次或筛选条件',
          'empty',
        ),
      )
      $('annotation').textContent = ''
      return
    }
    const width = Math.max(host.clientWidth || 700, series.length * 124 + 60)
    const height = Math.max(246, host.clientHeight || 332)
    const left = 74,
      right = 64,
      top = 24,
      bottom = height - 50
    const x = (i) =>
      series.length === 1 ? width / 2 : left + ((width - left - right) * i) / (series.length - 1)
    const curves = available.map((m) => {
      const vals = series.map((s) => s.values[m.key]),
        max = Math.max(...vals.filter((v) => v != null))
      return {
        m,
        points: vals.map((v) => {
          if (v == null || raw) return v
          if (relative) return improvement(m, v, vals[0])
          if (!max) return 0
          return percent(m.direction === higher ? v : max - v, max)
        }),
      }
    })
    const nums = curves.flatMap((c) => c.points.filter((v) => v != null))
    if (!nums.length) {
      host.append(element('div', '暂时没有可计算的数值', 'empty'))
      return
    }
    const magnitude = Math.max(...nums.map(Math.abs)) || 1
    const step = Math.pow(10, Math.floor(Math.log10(magnitude))) / 2
    let lo = relative ? Math.floor(Math.min(...nums, 0) / step) * step : 0
    let hi = raw || relative ? Math.ceil(Math.max(...nums, 0) / step) * step : 100
    if (hi === lo) hi = 1
    const y = (v) => top + ((reverseAxis ? v - lo : hi - v) / (hi - lo)) * (bottom - top)
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
    svg.setAttribute('width', width)
    svg.setAttribute('height', height)
    svg.setAttribute('aria-label', '版本折线图，向上改善，向下变差。' + note)
    svg.setAttribute('role', 'img')
    host.append(svg)
    function add(tag, attrs, text) {
      const n = document.createElementNS(svg.namespaceURI, tag)
      for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v)
      if (text != null) n.textContent = text
      svg.append(n)
      return n
    }
    const label = { fill: '#a7b9cb', 'font-size': 12 }
    const ticks = Array.from({ length: 5 }, (_, i) => lo + ((hi - lo) * i) / 4)
    if (relative && lo < 0 && hi > 0 && !ticks.includes(0)) {
      const closest = ticks.reduce((a, b) => (Math.abs(b) < Math.abs(a) ? b : a))
      if (Math.abs(y(closest) - y(0)) < 22) ticks.splice(ticks.indexOf(closest), 1)
      ticks.push(0)
    }
    for (const t of ticks) {
      add('line', {
        x1: left - 8,
        y1: y(t),
        x2: width - right + 8,
        y2: y(t),
        stroke: t === 0 ? '#708397' : '#324357',
        'stroke-dasharray': t === 0 ? '' : '4 5',
      })
      const n = Math.abs(t) > 9999 ? fmt(t / 1000, 1) + 'k' : fmt(t, Math.abs(t) < 1 ? 3 : 1)
      add(
        'text',
        { ...label, x: left - 18, y: y(t) + 4, 'text-anchor': 'end' },
        (relative && t > 0 ? '+' : '') + n + (raw && available[0]?.unit !== '%' ? '' : '%'),
      )
    }
    series.forEach((s, i) => {
      add('line', { x1: x(i), x2: x(i), y1: top, y2: bottom, stroke: '#2a3a4d' })
      add(
        'text',
        {
          ...label,
          x: x(i),
          y: bottom + 30,
          'font-size': 13,
          'text-anchor': 'middle',
          'font-weight': 600,
          fill: '#d8e5f2',
        },
        s.label,
      )
    })
    for (const { m, points } of curves) {
      const d = points
        .map((v, i) => (v == null ? '' : (points[i - 1] == null ? 'M' : 'L') + x(i) + ' ' + y(v)))
        .join(' ')
      if (d)
        add('path', {
          d,
          fill: 'none',
          stroke: m.color,
          'stroke-width': 2.8,
          'stroke-linejoin': 'round',
          'data-metric': m.key,
        })
    }
    const cursor = add('line', {
      y1: top,
      y2: bottom,
      stroke: '#d2e4f6',
      'stroke-dasharray': '3 4',
      visibility: 'hidden',
    })
    for (const [i, s] of series.entries()) {
      const points = curves.filter((c) => c.points[i] != null)
      for (const [j, { m, points: p }] of points.entries()) {
        const overlap = points.slice(j + 1).filter((q) => q.points[i] === p[i]).length
        add('circle', {
          cx: x(i),
          cy: y(p[i]),
          r: 4 + overlap * 2.6,
          stroke: '#15202d',
          'stroke-width': 1.5,
          fill: m.color,
        })
      }
      const l = i ? (x(i - 1) + x(i)) / 2 : 0,
        r = i === series.length - 1 ? width : (x(i) + x(i + 1)) / 2
      const area = add('rect', {
        x: l,
        y: 0,
        width: r - l,
        height,
        fill: 'transparent',
        tabindex: 0,
        'aria-label': s.label,
      })
      const show = () => {
        cursor.setAttribute('visibility', 'visible')
        cursor.setAttribute('x1', x(i))
        cursor.setAttribute('x2', x(i))
        tip.replaceChildren(element('strong', s.label))
        for (const m of metrics) {
          const row = element('div')
          row.append(swatch(m), m.label, element('b', valueText(m, s.values[m.key])))
          const diff = improvement(m, s.values[m.key], series[0].values[m.key])
          if (i && diff != null) row.append(delta(diff))
          tip.append(row)
        }
        tip.hidden = false
        const px = x(i) - host.scrollLeft
        tip.style.left =
          Math.max(
            0,
            Math.min(
              host.clientWidth - tip.offsetWidth,
              px < host.clientWidth / 2 ? px + 14 : px - tip.offsetWidth - 14,
            ),
          ) + 'px'
      }
      const hide = () => {
        tip.hidden = true
        cursor.setAttribute('visibility', 'hidden')
      }
      area.onpointerenter = area.onfocus = area.onclick = show
      area.onpointerleave = area.onblur = hide
    }
  }
  function render() {
    if (!view) return
    const { columns, common } = view
    const pick = $('scenario').value
    const filtered = common.filter((k) => pick === 'all' || k === pick || k.startsWith(pick + '-'))
    const keys = filtered.filter(
      (k) =>
        !$('exclude').checked ||
        !columns.some((v) => v.cases.get(k).rows.some((r) => r.status === '环境异常')),
    )
    const series = columns.map((v) => summarize(v, keys))
    const metrics = selected()
    const sources = new Set(columns.flatMap((v) => keys.map((k) => v.cases.get(k).id)))
    notices(sources.size)
    $('trend').textContent = columns.length + ' 个版本 · ' + keys.length + ' 个共同用例'
    $('scope').textContent =
      sources.size +
      ' 批实验' +
      (filtered.length > keys.length ? ' · 已同步排除 ' + (filtered.length - keys.length) + ' 例' : '') +
      (columns.length === 1 ? ' · 尚无第二个版本' : '')
    $('summary').textContent =
      ($('aggregate').value === 'mean' ? '各例先取均值再等权汇总' : '所有实测任务合计') +
      ' · 改善幅度相对首版'
    chart(series, metrics)
    drawTables(series, metrics, keys)
  }
  for (const b of $('modes').children)
    b.onclick = () => {
      mode = b.dataset.mode
      setFilters(true)
    }
  $('group').onchange = () => {
    $('batch').value = 'all'
    setFilters()
  }
  $('batch').onchange = () => setFilters()
  for (const id of ['scenario', 'scale', 'aggregate', 'exclude']) $(id).onchange = render
  $('reset').onclick = () => {
    defs.forEach((m) => ($('m-' + m.key).checked = defaults.has(m.key)))
    $('scale').value = 'change'
    render()
  }
  window.onresize = render
  window.receiveExperiments = (hash, data) => {
    if (hash !== digest) {
      if (!store && !data.batches.some((b) => b.mode === mode)) mode = 'offline'
      store = data
      digest = hash
      setFilters()
    }
    $('sync').textContent = '已同步 ' + new Date().toLocaleTimeString('zh-CN', { hour12: false })
    $('sync').className = ''
  }
  let loading = false
  function reload() {
    if (loading) return
    loading = true
    const file = element('script')
    file.src = './versions-data.js?t=' + Date.now()
    const done = () => {
      loading = false
      file.remove()
    }
    file.onload = done
    file.onerror = () => {
      done()
      $('sync').textContent = '索引未加载，保留上次结果'
      $('sync').className = 'error'
    }
    document.head.append(file)
  }
  $('latest').onclick = () => {
    const batch = store?.batches[0]
    if (!batch) return
    mode = batch.mode
    setFilters(true)
    $('batch').value = batch.id
    $('exclude').checked = false
    setFilters()
  }
  $('reload').onclick = reload
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) reload()
  })
  setInterval(() => {
    if (!document.hidden) reload()
  }, 10000)
  reload()
})()
