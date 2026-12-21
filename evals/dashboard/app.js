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
    view = null,
    hoveredMetric = null
  function previewMetric(metric) {
    hoveredMetric = metric
    if (view?.series) chart(view.series, selected())
  }
  for (const d of defs) {
    const label = element('label', null, 'metric')
    label.title = d.label + (d.direction === higher ? '越高越好' : '越低越好')
    label.style.setProperty('--color', d.color)
    const input = element('input')
    input.type = 'checkbox'
    input.id = 'm-' + d.key
    input.checked = defaults.has(d.key)
    input.onchange = render
    label.onmouseenter = () => previewMetric(d)
    label.onmouseleave = () => previewMetric(null)
    label.append(input, element('span', d.label), element('small', d.unit), swatch(d))
    $('metrics').append(label)
  }
  function options(id, items, reset = false) {
    const node = $(id),
      old = node.value
    node.replaceChildren(...items.map(([value, label]) => new Option(label, value)))
    if (!reset && items.some(([v]) => v === old)) node.value = old
  }
  let tuning = false
  const hiddenVersions = new Set()
  const hiddenBatches = new Set()
  const versionOrder = (a, b) => a.localeCompare(b, 'en', { numeric: true })
  const batchType = (b) => (!b.complete ? '未完成' : b.full ? '全量' : '局部')
  const baseline = () => (tuning ? '首批' : '首版')
  const baselineLabel = (first) => (tuning ? '基准批次' : '基准版本') + (first ? ' ' + first.label : '')
  function splitBatch(batch) {
    // 一次双版本实验可产生两列。每列保留该提交在本批的所有重复记录。
    const byCommit = new Map()
    for (const row of batch.rows) {
      const sha = row.sha
      if (!byCommit.has(sha))
        byCommit.set(sha, { batch, sha, release: batch.versions[sha], cases: new Map() })
      const cases = byCommit.get(sha).cases
      if (!cases.has(row.case)) cases.set(row.case, { input: row.input, rows: [] })
      cases.get(row.case).rows.push(row)
    }
    // 同版本的双提交对照以 B 为候选，调优视图仍可同时查看 A 和 B。
    return Object.keys(batch.versions)
      .reverse()
      .map((sha) => byCommit.get(sha))
      .filter(Boolean)
  }
  function representatives(pool) {
    // 索引按时间倒序。先固定各版的整批记录，再筛选条件和用例，避免局部复测覆盖全量。
    const latest = new Map()
    for (const col of pool) {
      if (col.batch.full && !latest.has(col.release)) latest.set(col.release, col)
    }
    return [...latest.values()].sort((a, b) => versionOrder(a.release, b.release))
  }
  const choiceKey = (v) => (tuning ? v.batch.id + '/' + v.sha : v.release)
  const hiddenChoices = () => (tuning ? hiddenBatches : hiddenVersions)
  function columnChoices(columns) {
    const list = $('versions')
    const hidden = hiddenChoices()
    list.replaceChildren()
    $('choiceLabel').textContent = tuning ? '对比批次' : '对比版本'
    for (const col of columns) {
      const key = choiceKey(col)
      const label = element('label', tuning ? col.label + ' · ' + batchType(col.batch) : col.release)
      label.title = date(col.batch.id) + ' · ' + col.sha.slice(0, 8) + ' · ' + col.cases.size + ' 例'
      const box = element('input')
      box.type = 'checkbox'
      box.value = key
      box.checked = !hidden.has(key)
      box.onchange = () => {
        if (box.checked) hidden.delete(key)
        else hidden.add(key)
        filterCases()
      }
      label.prepend(box)
      list.append(label)
    }
    $('releases').hidden = !columns.length || (columns.length === 1 && !hidden.has(choiceKey(columns[0])))
  }
  function batchChoices(pool, reset, target) {
    const versions = [...new Set(pool.map((v) => v.release))].sort(versionOrder).reverse()
    options(
      'version',
      versions.map((name) => [name, name]),
      reset,
    )
    if (target && versions.includes(target.release)) $('version').value = target.release
    const runs = pool.filter((v) => v.release === $('version').value)
    const choices = [
      ['all', '全部已完成批次'],
      ['full', '仅全量测试'],
      ['partial', '仅局部测试'],
    ]
    const batches = new Map(runs.map((v) => [v.batch.id, v]))
    for (const [id, v] of batches) {
      choices.push([id, date(id) + ' · ' + batchType(v.batch) + ' · ' + v.cases.size + ' 例'])
    }
    options('batch', choices, reset)
    if (target?.id) $('batch').value = target.id
    return runs
      .filter(({ batch }) => {
        const pick = $('batch').value
        if (pick === 'all') return batch.complete
        if (pick === 'full') return batch.full
        if (pick === 'partial') return batch.complete && !batch.full
        return batch.id === pick
      })
      .reverse()
  }
  function setFilters(reset = false, target = null) {
    if (!store) return
    const newest = store.batches[0]
    $('latest').hidden = !newest
    if (newest)
      $('latest').textContent =
        '最新批次 · ' + (newest.mode === 'live' ? '真实 API ' : '离线 ') + date(newest.id)
    for (const b of $('modes').children) b.setAttribute('aria-pressed', b.dataset.mode === mode)
    $('trendView').setAttribute('aria-pressed', !tuning)
    $('tuningView').setAttribute('aria-pressed', tuning)
    $('versionFilter').hidden = $('batchFilter').hidden = !tuning
    $('scale').querySelector('[value=change]').textContent = '相对' + baseline() + '改善率'
    const pool = store.batches.filter((b) => b.mode === mode).flatMap(splitBatch)
    const candidates = tuning ? batchChoices(pool, reset, target) : representatives(pool)
    const groups = new Map()
    for (const col of candidates) {
      const b = col.batch
      col.label = tuning ? date(b.id) : col.release
      if (tuning && candidates.some((v) => v !== col && date(v.batch.id) === col.label)) {
        const sameBatch = candidates.some((v) => v !== col && v.batch === b)
        col.label += ' · ' + (sameBatch ? col.sha.slice(0, 6) : b.id.slice(-6))
      }
      if (!groups.has(b.group)) groups.set(b.group, { model: b.model, labels: [] })
      groups.get(b.group).labels.push(col.label)
    }
    const filters = [...groups].map(([key, group]) => [
      key,
      group.labels.join(' / ') + ' · ' + group.model + ' · ' + key.slice(0, 6),
    ])
    options('group', [['all', '全部条件'], ...filters], reset)
    $('conditionFilter').hidden = groups.size < 2
    view = { candidates, hasData: pool.length > 0 }
    $('coverage').textContent = '场景覆盖 ' + store.covered + ' / ' + store.targets
    filterConditions(reset)
  }
  function filterConditions(reset = false) {
    const group = $('group').value
    view.eligible = view.candidates.filter((v) => group === 'all' || v.batch.group === group)
    columnChoices(view.eligible)
    filterCases(reset)
  }
  const caseKeys = (columns) => [...new Set(columns.flatMap((v) => [...v.cases.keys()]))].sort()
  const commonKeys = (columns, keys) =>
    keys.filter((k) =>
      columns.every((v) => v.cases.has(k) && v.cases.get(k).input === columns[0].cases.get(k).input),
    )
  function filterCases(reset = false) {
    const runs = view.eligible.filter((v) => !hiddenChoices().has(choiceKey(v)))
    view.runs = runs
    $('selectAll').disabled = runs.length === view.eligible.length
    const all = caseKeys(runs)
    const common = commonKeys(runs, all)
    // 调优可从任一批次挑选单例，未测该例的批次不参加这次比较。
    const choices = tuning ? all : common
    const cats = [...new Set(choices.map((k) => k.split('-')[0]))]
    options(
      'scenario',
      [
        ['all', tuning ? '全部共同用例' : '全部共同用例（' + common.length + '）'],
        ...(cats.length > 1 ? cats.map((k) => [k, (names[k] || k) + ' · 全部']) : []),
        ...choices.map((k) => [k, caseName(k)]),
      ],
      reset,
    )
    render()
  }
  function notices(columns, mismatched, skipped) {
    const batches = columns.map((v) => v.batch)
    const distinct = (key) => new Set(batches.map((b) => b[key])).size
    const info = []
    if (store.skipped) info.push('有 ' + store.skipped + ' 个实验损坏，已略过')
    if (!view.hasData) info.push('当前模式暂无实验记录')
    if (distinct('engine') > 1) info.push('跨 ' + distinct('engine') + ' 个评估器版本，判定沿用各批次原结果')
    if (distinct('conditions') > 1) info.push('模型或运行条件不同')
    if (batches.some((b) => b.drift)) info.push('批次内模型标识有变化')
    if (distinct('id') > 1) info.push('独立批次，仅供趋势参考')
    if (mismatched) info.push(mismatched + ' 例未共同运行或输入不同')
    if (skipped) info.push(skipped + ' 批仅有环境异常')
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
      const h = element('th')
      if (!tuning && id === 'compare') {
        const drill = element('button', v.release + ' ↗', 'link drill')
        drill.title = '查看 ' + v.release + ' 的版本内调优'
        drill.onclick = () => switchView(true, { release: v.release })
        h.append(drill)
      } else h.textContent = v.label
      h.title = v.batch.id + ' · ' + v.sha
      h.append(
        element('small', (tuning ? batchType(v.batch) : date(v.batch.id)) + ' · ' + v.sha.slice(0, 8)),
        element('small', v.batch.model + ' · ' + v.rows.length + '/' + v.planned.length + ' 次'),
      )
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
        td.append(element('small', v.batch.id))
      }
    }
  }
  const mixedScale = (list) => list.some((m) => m.unit !== list[0].unit || m.direction !== list[0].direction)
  function chart(series, checked) {
    const host = $('graph'),
      tip = $('tip'),
      scrollLeft = host.scrollLeft
    host.replaceChildren()
    tip.hidden = true
    const hasData = (m) => series.some((s) => s.values[m.key] != null)
    // 只有勾选项能改变刻度选项。预览异单位指标时临时换算，移开后恢复原刻度。
    const checkedMixed = mixedScale(checked.filter(hasData))
    const scale = $('scale')
    scale.querySelector('[value=raw]').disabled = checkedMixed
    if (checkedMixed && scale.value === 'raw') scale.value = 'change'
    const preview = hoveredMetric && hasData(hoveredMetric) ? hoveredMetric : null
    const metrics = preview ? [...checked.filter((m) => m !== preview), preview] : checked
    const available = metrics.filter(hasData)
    const mixed = mixedScale(available)
    const baseZero = available.some((m) => !series[0]?.values[m.key])
    const relative = scale.value === 'change' && !baseZero && series.length > 1
    const raw = !mixed && (scale.value === 'raw' || (scale.value === 'change' && !relative))
    const reverseAxis = raw && available[0]?.direction === lower
    const note = raw
      ? reverseAxis
        ? '原始数值越小越好，纵轴从上到下递增'
        : '原始数值越大越好'
      : relative
        ? baseline() + '为 0%。命中率和通过率按增幅绘制，其余指标按降幅绘制'
        : '按各指标峰值换算。消耗类取 100% 减去峰值占比，命中率和通过率取峰值占比，全零指标位于 0%'
    const fallback = scale.value === 'change' && baseZero && series.length > 1
    $('direction').hidden = !available.length
    $('annotation').textContent =
      (fallback ? baseline() + '部分数据为零或缺失，已切换刻度。' : '') +
      note +
      '。悬停查看原值。' +
      (metrics.some((m) => m.key === 'cache')
        ? mode === 'live'
          ? ' 缓存命中率按命中与输入 Token 合计计算，计量不全时显示 —。'
          : ' 离线模型无真实缓存数据。'
        : '') +
      (metrics.some((m) => m.key === 'stable') ? ' 全过率要求同一用例全部计划次数通过。' : '')
    if (!metrics.length || !series.length || !series[0].planned.length) {
      let message = '当前筛选无共同数据，请调整批次或筛选条件'
      if (!metrics.length) message = '从左侧选择数据维度'
      else if (!view.hasData) message = '当前模式暂无实验记录'
      else if (!tuning && !view.candidates.length)
        message = '尚无完整全量测试，可在「版本内调优」查看已有记录'
      else if (tuning && !view.candidates.length) message = '没有符合条件的批次，可在「批次」中选择单次记录'
      else if (!view.runs.length) message = '请至少勾选一个' + (tuning ? '批次' : '版本')
      else if (tuning && !series.length && $('exclude').checked)
        message = '仅有环境异常，取消剔除可查看原始结果'
      host.append(element('div', message, 'empty'))
      $('annotation').textContent = ''
      return
    }
    const width = Math.max(host.clientWidth || 700, series.length * (tuning ? 150 : 124) + 60)
    const height = Math.max(246, host.clientHeight || 332)
    const left = 74,
      right = tuning ? 90 : 64,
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
    svg.setAttribute('aria-label', (tuning ? '批次' : '版本') + '折线图，向上改善，向下变差。' + note)
    svg.setAttribute('role', 'img')
    host.append(svg)
    host.scrollLeft = scrollLeft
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
          'stroke-width': m === preview ? 3.4 : 2.8,
          ...(m === preview ? { 'stroke-dasharray': '8 5', 'stroke-linecap': 'round' } : {}),
          'stroke-linejoin': 'round',
          'data-metric': m.key,
          opacity: preview && m !== preview ? 0.3 : 1,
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
          r: m === preview ? 5 : 4 + overlap * 2.6,
          stroke: '#15202d',
          'stroke-width': 1.5,
          fill: m.color,
          opacity: preview && m !== preview ? 0.3 : 1,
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
        const heading = element('div', null, 'tip-heading')
        heading.append(element('strong', s.label))
        if (series.length > 1)
          heading.append(element('span', baselineLabel(i ? series[0] : null), 'tip-baseline'))
        const meta = tuning ? s.release + ' · ' + batchType(s.batch) : date(s.batch.id)
        tip.replaceChildren(heading, element('p', meta + ' · ' + s.batch.model))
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
    const pick = $('scenario').value
    const matches = (k) => pick === 'all' || k === pick || k.startsWith(pick + '-')
    const exclude = $('exclude').checked
    const matching = view.runs.filter((v) => !tuning || [...v.cases.keys()].some(matches))
    // 调优时保留有效单例的轨迹，纯环境故障批次仍可单独打开。
    const columns = matching.filter(
      (v) =>
        !tuning ||
        !exclude ||
        [...v.cases].some(([k, entry]) => matches(k) && entry.rows.some((r) => r.status !== '环境异常')),
    )
    const all = caseKeys(columns).filter(matches)
    const common = commonKeys(columns, all)
    const keys = common.filter(
      (k) => !exclude || !columns.some((v) => v.cases.get(k).rows.some((r) => r.status === '环境异常')),
    )
    const series = columns.map((v) => summarize(v, keys))
    view.series = series
    const metrics = selected()
    notices(columns, all.length - common.length, matching.length - columns.length)
    $('trend').textContent =
      (tuning ? $('version').value + ' · ' + columns.length + ' 个批次' : columns.length + ' 个版本') +
      ' · ' +
      keys.length +
      ' 个共同用例'
    $('scope').textContent =
      (tuning ? '按批次时间排列' : '各版最近一次完整全量测试') +
      (common.length > keys.length ? ' · 已同步排除 ' + (common.length - keys.length) + ' 例环境异常' : '') +
      (columns.length === 1 ? ' · 尚无第二个' + (tuning ? '批次' : '版本') : '')
    $('summary').textContent =
      ($('aggregate').value === 'mean' ? '各例先取均值再等权汇总' : '所有实测任务合计') +
      (series.length > 1 ? ' · ' + baselineLabel(series[0]) : '')
    chart(series, metrics)
    drawTables(series, metrics, keys)
  }
  function switchView(next, target = null) {
    tuning = next
    hiddenBatches.clear()
    $('exclude').checked = !target?.id
    setFilters(true, target)
  }
  $('trendView').onclick = () => switchView(false)
  $('tuningView').onclick = () => switchView(true)
  for (const b of $('modes').children)
    b.onclick = () => {
      mode = b.dataset.mode
      hiddenVersions.clear()
      switchView(tuning)
    }
  $('selectAll').onclick = () => {
    hiddenChoices().clear()
    filterConditions()
  }
  $('version').onchange = () => switchView(true, { release: $('version').value })
  $('batch').onchange = () => {
    hiddenBatches.clear()
    $('group').value = 'all'
    $('exclude').checked = ['all', 'full', 'partial'].includes($('batch').value)
    setFilters()
  }
  $('group').onchange = () => {
    hiddenChoices().clear()
    filterConditions()
  }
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
    switchView(true, { release: Object.values(batch.versions)[0], id: batch.id })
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
