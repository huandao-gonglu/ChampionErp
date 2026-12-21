// 对看板的数据联动做内存 DOM 测试，无需启动浏览器、服务或真实模型。
const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { JSDOM } = require('../../front/node_modules/jsdom')
const source = (name) => readFileSync(join(__dirname, name), 'utf8')

function create(t) {
  const dom = new JSDOM(source('index.html').replace('{{style.css}}', source('style.css')), {
    runScripts: 'outside-only',
  })
  t.after(() => dom.window.close())
  const { window } = dom
  const $ = (id) => window.document.getElementById(id)
  window.eval(source('app.js'))
  function update(hash, batches) {
    window.receiveExperiments(hash, { batches, current: 'current', covered: 41, targets: 41 })
  }
  function choose(id, value) {
    $(id).value = value
    $(id).dispatchEvent(new window.Event('change'))
  }
  function hover(key, enter = true) {
    const label = $('m-' + key).closest('label')
    label.dispatchEvent(new window.MouseEvent(enter ? 'mouseenter' : 'mouseleave'))
  }
  function tipAt(i) {
    $('graph').querySelectorAll('rect')[i].onfocus()
    return $('tip').textContent
  }
  return { $, update, choose, hover, tipAt }
}

function batch(number, name, mode = 'live') {
  const id = '20261218-12000' + number + '-deadbeef'
  const sha = 'abcdef' + number
  const common = { sha, tokens: number * 420, tools: 4, requests: 5, elapsed: 12 * number, status: '通过' }
  return {
    id,
    mode,
    complete: true,
    full: true,
    group: mode,
    engine: 'current',
    model: 'demo',
    versions: { [sha]: name },
    rows: [
      { ...common, case: 'PKG-001', input: 'one' },
      { ...common, case: 'PKG-002', input: 'two', status: number === 1 ? '环境异常' : '待复核' },
    ],
  }
}

test('新增实验后自动按版本排序，换指标和筛选时原值表同步更新', (t) => {
  const { $, update, choose } = create(t)
  const a = batch(1, '1.2.9'),
    b = batch(2, '1.2.10')
  update('v1', [a])
  assert.match($('trend').textContent, /1 个版本/)
  update('v2', [b, a, batch(3, '1.2.11', 'offline')])
  assert.equal($('trend').textContent, '2 个版本 · 1 个共同用例')
  assert.match($('compare').rows[0].cells[1].textContent, /^1.2.9/)
  assert.equal($('graph').querySelectorAll('path').length, 4)
  assert.equal($('compare').rows[2].cells[1].textContent, '12 秒')
  assert.equal($('compare').rows[2].cells[2].textContent, '24 秒变差 100%')
  $('m-elapsed').click()
  assert.equal($('graph').querySelectorAll('path').length, 3)
  assert.doesNotMatch($('compare').textContent, /耗时/)
  $('exclude').click()
  choose('aggregate', 'sum')
  assert.equal($('compare').rows[2].cells[1].textContent, '840')
  choose('scenario', 'PKG-002')
  assert.match($('compare').textContent, /待复核/)
  $('modes').lastElementChild.click()
  assert.match($('compare').textContent, /1.2.11/)
  assert.doesNotMatch($('compare').textContent, /1.2.9/)
})

test('同版本整批替换，缺失、零基准、全部取消和不匹配输入均不画伪数据', (t) => {
  const { $, update, choose } = create(t)
  const a = batch(1, '1.2.9'),
    b = batch(2, '1.2.10'),
    c = batch(3, '1.2.11')
  const newer = { ...a, id: '20261218-130000-abcdef01', rows: a.rows.map((row) => ({ ...row, elapsed: 0 })) }
  update('initial', [newer, b, a])
  assert.equal($('compare').rows[2].cells[1].textContent, '0 秒')
  assert.match($('scope').textContent, /全量测试/)
  assert.match($('annotation').textContent, /峰值/)
  assert.deepEqual(directions($, 'elapsed'), [-1])
  $('compare').querySelector('.drill').click()
  choose('batch', a.id)
  assert.equal($('compare').rows[2].cells[1].textContent, '12 秒')
  for (const box of $('metrics').querySelectorAll('input:checked')) box.click()
  assert.match($('graph').textContent, /选择数据维度/)
  $('reset').click()
  $('m-pass').click()
  $('m-stable').click()
  $('trendView').click()
  c.rows[0].input = 'new-fixture'
  c.rows[1].status = '未完成'
  update('added', [c, newer, b, a])
  assert.match($('graph').textContent, /无共同数据/)
  $('exclude').click()
  assert.equal($('trend').textContent, '3 个版本 · 1 个共同用例')
  assert.match($('compare').textContent, /未完成/)
  assert.doesNotMatch($('graph').outerHTML, /NaN|Infinity/)
  assert.equal($('compare').rows[2].cells[3].textContent, '—')
  update('empty', [])
  assert.match($('notice').textContent, /暂无实验/)
})

// SVG 的 y 坐标从上到下递增，返回 1 表示折线上升。
function directions($, metric) {
  const path = $('graph').querySelector('path[data-metric="' + metric + '"]')
  const y = path
    .getAttribute('d')
    .split(' ')
    .filter((_, i) => i % 2)
    .map(Number)
  return y.slice(1).map((value, i) => Math.sign(y[i] - value))
}

test('图例悬停只突出对应虚线，未勾选项可预览，移开后按实际勾选状态绘制', (t) => {
  const { $, update, hover } = create(t)
  update('preview', [batch(2, '1.2.429'), batch(1, '1.2.415')])
  const dashed = () => [...$('graph').querySelectorAll('path[stroke-dasharray]')].map((p) => p.dataset.metric)
  const paths = () => [...$('graph').querySelectorAll('path')].map((p) => p.dataset.metric)
  const original = paths()
  const table = $('compare').innerHTML
  hover('elapsed')
  assert.deepEqual(dashed(), ['elapsed'])
  assert.equal(paths().at(-1), 'elapsed')
  assert.equal(paths().length, original.length)
  hover('elapsed', false)
  assert.deepEqual(dashed(), [])
  assert.deepEqual(paths(), original)
  hover('pass')
  assert.deepEqual(paths(), [...original, 'pass'])
  assert.deepEqual(dashed(), ['pass'])
  assert.equal($('m-pass').checked, false)
  assert.equal($('compare').innerHTML, table)
  hover('pass', false)
  assert.deepEqual(paths(), original)
  hover('pass')
  $('m-pass').click()
  assert.deepEqual(dashed(), ['pass'])
  hover('pass', false)
  assert.deepEqual(dashed(), [])
  assert.deepEqual(paths(), [...original, 'pass'])
  hover('cache')
  assert.deepEqual(dashed(), [])
  assert.deepEqual(paths(), [...original, 'pass'])
})

test('预览不同单位或无勾选的指标，不改动原始刻度和筛选', (t) => {
  const { $, update, choose, hover } = create(t)
  update('scale', [batch(2, '1.2.429'), batch(1, '1.2.415')])
  for (const key of ['tokens', 'requests', 'tools', 'cache']) $('m-' + key).click()
  choose('scale', 'raw')
  const before = $('graph').innerHTML
  hover('pass')
  assert.ok($('graph').querySelector('path[data-metric="pass"][stroke-dasharray]'))
  assert.match($('annotation').textContent, /峰值/)
  hover('pass', false)
  assert.equal($('scale').value, 'raw')
  assert.equal($('scale').querySelector('[value=raw]').disabled, false)
  assert.equal($('graph').innerHTML, before)
  $('m-elapsed').click()
  hover('tokens')
  assert.ok($('graph').querySelector('path[data-metric="tokens"][stroke-dasharray]'))
  hover('tokens', false)
  assert.equal($('metrics').querySelector('input:checked'), null)
  assert.match($('graph').textContent, /选择数据维度/)
})

test('提示框和横向对比共用筛选后的基准版本，单版本不显示对比', (t) => {
  const { $, update, tipAt } = create(t)
  update('baseline', [batch(3, '1.2.429'), batch(2, '1.2.415'), batch(1, '1.2.383')])
  tipAt(0)
  assert.equal($('tip').querySelector('.tip-baseline').textContent, '基准版本')
  assert.equal($('tip').querySelector('.delta'), null)
  assert.match(tipAt(2), /耗时36 秒变差 200%/)
  assert.equal($('tip').querySelector('strong').textContent, '1.2.429')
  assert.equal($('tip').querySelector('.tip-baseline').textContent, '基准版本 1.2.383')
  assert.match($('summary').textContent, /基准版本 1\.2\.383/)
  $('versions').querySelector('input:checked').click()
  assert.match(tipAt(1), /耗时36 秒变差 50%/)
  assert.equal($('tip').querySelector('.tip-baseline').textContent, '基准版本 1.2.415')
  assert.match($('summary').textContent, /基准版本 1\.2\.415/)
  $('versions').querySelector('input:checked').click()
  assert.doesNotMatch(tipAt(0), /基准|变差|改善/)
  assert.doesNotMatch($('summary').textContent, /基准/)
})

test('三版同图时，命中率提高和 Token 减少都向上，原值与相对改善率同时可查', (t) => {
  const { $, update, choose, tipAt } = create(t)
  const batches = [1, 2, 3].map((i) => {
    const b = batch(i, '1.2.' + i)
    Object.assign(b.rows[0], {
      tokens: [1000, 1500, 500][i - 1],
      input_tokens: 400,
      cache_read_tokens: [200, 300, 100][i - 1],
    })
    return b
  })
  update('mixed', batches.reverse())
  assert.equal($('direction').hidden, false)
  assert.deepEqual(directions($, 'tokens'), [-1, 1])
  assert.deepEqual(directions($, 'cache'), [1, -1])
  assert.match($('graph').textContent, /\+50%/)
  assert.match(tipAt(1), /Token 用量1,500变差 50%/)
  assert.match(tipAt(1), /缓存命中率75%改善 50%/)
  assert.match(tipAt(2), /Token 用量500改善 50%/)
  assert.match(tipAt(2), /缓存命中率25%变差 50%/)
  assert.match($('compare').textContent, /1,500变差 50%500改善 50%/)
  choose('scale', 'peak')
  assert.deepEqual(directions($, 'tokens'), [-1, 1])
  assert.deepEqual(directions($, 'cache'), [1, -1])
  assert.ok($('scale').querySelector('[value=raw]').disabled)
  for (const key of ['elapsed', 'requests', 'tools', 'cache']) $('m-' + key).click()
  choose('scale', 'raw')
  assert.deepEqual(directions($, 'tokens'), [-1, 1])
  assert.match($('annotation').textContent, /越小越好/)
  assert.match($('graph').textContent, /1,500/)
  $('m-tokens').click()
  $('m-cache').click()
  assert.deepEqual(directions($, 'cache'), [1, -1])
  assert.match($('annotation').textContent, /越大越好/)
})

test('通过率越高越好，消耗、重试和指令长度越小越好，持平时折线水平', (t) => {
  const { $, update } = create(t)
  const a = batch(1, '1.2.9'),
    b = batch(2, '1.2.10')
  const extra = ['retries', 'repeated_reads', 'script_calls', 'instruction_chars']
  for (const [i, item] of [a, b].entries()) {
    for (const row of item.rows) {
      row.status = i === 1 || row.case === 'PKG-001' ? '通过' : '失败'
      for (const key of extra) row[key] = 2 - i
    }
  }
  update('all', [b, a])
  for (const key of [...extra, 'pass', 'stable']) {
    $('m-' + key).click()
    assert.deepEqual(directions($, key), [1])
  }
  assert.deepEqual(directions($, 'requests'), [0])
  assert.deepEqual(directions($, 'tools'), [0])
  assert.deepEqual(directions($, 'elapsed'), [-1])
  assert.match($('compare').textContent, /5 次持平/)
})

test('打开最新批次后可以看到该批次的异常项', (t) => {
  const { $, update } = create(t)
  const b = batch(1, '1.2.400', 'offline')
  update('initial', [b, batch(2, '1.2.401')])
  $('latest').click()
  assert.equal($('batch').value, b.id)
  assert.match($('compare').textContent, /环境异常/)
})

test('主线跨评估器按版本取最后一批全量，忽略单例、未完成批次和未跑全量的版本', (t) => {
  const { $, update, choose } = create(t)
  const old = batch(2, '1.2.407')
  const current = { ...batch(3, '1.2.407'), group: 'v2', engine: 'v2' }
  current.rows[0].status = '失败'
  const partial = { ...batch(4, '1.2.407'), full: false }
  partial.rows.pop()
  const stopped = { ...batch(5, '1.2.407'), complete: false, full: false }
  stopped.rows[1].status = '未完成'
  const other = { ...batch(6, '1.2.415'), conditions: 'different' }
  const items = [other, stopped, partial, current, old]
  update('first', items)
  assert.equal($('trend').textContent, '2 个版本 · 2 个共同用例')
  assert.match($('notice').textContent, /跨 2 个评估器版本/)
  assert.match($('notice').textContent, /模型或运行条件不同/)
  assert.match($('compare').rows[1].cells[1].textContent, /失败 1/)
  assert.equal($('compare').rows[2].cells[1].textContent, '36 秒')
  assert.match($('cases').textContent, new RegExp(current.id))
  assert.doesNotMatch($('cases').textContent, new RegExp([old.id, partial.id, stopped.id].join('|')))
  choose('group', 'v2')
  assert.equal($('trend').textContent, '1 个版本 · 2 个共同用例')
  choose('group', 'all')
  const extra = { ...batch(7, '1.2.416'), full: false }
  update('partial', [extra, ...items])
  assert.equal($('versions').children.length, 2)
  update('full', [batch(8, '1.2.416'), extra, ...items])
  assert.equal($('versions').children.length, 3)
  update('only-partial', [extra])
  assert.match($('graph').textContent, /尚无完整全量测试/)
  $('tuningView').click()
  assert.match($('trend').textContent, /1.2.416 · 1 个批次/)
})

test('同版本双提交对照的主线取候选提交，调优保留两列和每列的重复记录', (t) => {
  const { $, update, tipAt } = create(t)
  const pair = batch(2, '1.2.415')
  const extra = pair.rows.map((r) => ({ ...r, sha: '9999999abcdef', elapsed: 60 }))
  pair.versions['9999999abcdef'] = '1.2.415'
  pair.rows = [...extra, ...pair.rows, ...extra.map((r) => ({ ...r, elapsed: 40 }))]
  update('paired', [pair])
  assert.equal($('trend').textContent, '1 个版本 · 2 个共同用例')
  assert.equal($('compare').rows[2].cells[1].textContent, '50 秒')
  $('tuningView').click()
  assert.equal($('compare').rows[2].cells[1].textContent, '24 秒')
  assert.match($('compare').rows[2].cells[2].textContent, /^50 秒/)
  assert.match($('graph').textContent, /abcdef.*999999/)
  assert.match(tipAt(1), /基准批次 12\/18 12:00:02 · abcdef/)
  assert.match($('tip').querySelector('p').textContent, /1\.2\.415/)
})

test('勾选部分版本重算相同输入和环境异常交集，保留版本筛选并自动纳入新版本', (t) => {
  const { $, update } = create(t)
  const a = batch(1, '1.2.383'),
    b = batch(2, '1.2.410'),
    c = batch(3, '1.2.415')
  a.rows[0].input = '旧版'
  update('all', [c, b, a])
  assert.equal($('trend').textContent, '3 个版本 · 0 个共同用例')
  $('versions').querySelector('input').click()
  assert.equal($('trend').textContent, '2 个版本 · 2 个共同用例')
  assert.equal($('compare').rows[2].cells[1].textContent, '24 秒')
  update('new', [batch(4, '1.2.416'), c, b, a])
  assert.equal($('trend').textContent, '3 个版本 · 2 个共同用例')
  $('selectAll').click()
  assert.equal($('trend').textContent, '4 个版本 · 0 个共同用例')
})

test('版本内按时间对比全量与局部测试，选单例只看包含它的批次，并可查中断详情', (t) => {
  const { $, update, choose } = create(t)
  const a = batch(2, '1.2.415'),
    b = batch(3, '1.2.415')
  const c = { ...batch(4, '1.2.415'), full: false }
  c.rows.pop()
  const d = { ...batch(5, '1.2.415'), full: false }
  d.rows.shift()
  const failed = { ...batch(6, '1.2.415'), full: false }
  failed.rows.forEach((row) => {
    row.status = '环境异常'
  })
  const stopped = { ...batch(7, '1.2.415'), full: false, complete: false }
  stopped.rows[0].status = '未完成'
  update('all', [stopped, failed, d, c, b, a, batch(1, '1.2.410')])
  $('compare').querySelectorAll('.drill')[1].click()
  assert.equal($('version').value, '1.2.415')
  assert.match($('notice').textContent, /1 批仅有环境异常/)
  choose('scenario', 'PKG-001')
  assert.equal($('trend').textContent, '1.2.415 · 3 个批次 · 1 个共同用例')
  assert.match($('graph').textContent, /12:00:02.*12:00:03.*12:00:04/)
  assert.match($('annotation').textContent, /首批为 0%/)
  assert.equal($('compare').rows[2].cells[3].textContent, '48 秒变差 100%')
  $('versions').querySelectorAll('input')[1].click()
  assert.equal($('trend').textContent, '1.2.415 · 2 个批次 · 1 个共同用例')
  assert.doesNotMatch($('cases').textContent, new RegExp(b.id))
  choose('batch', 'full')
  choose('scenario', 'all')
  assert.equal($('trend').textContent, '1.2.415 · 2 个批次 · 2 个共同用例')
  choose('batch', 'partial')
  choose('scenario', 'PKG-002')
  assert.match($('cases').textContent, new RegExp(d.id))
  choose('batch', stopped.id)
  choose('scenario', 'all')
  assert.match($('compare').textContent, /未完成/)
  choose('version', '1.2.410')
  assert.equal($('batch').value, 'all')
  assert.equal($('trend').textContent, '1.2.410 · 1 个批次 · 1 个共同用例')
  $('trendView').click()
  assert.equal($('trend').textContent, '2 个版本 · 1 个共同用例')
})

test('缓存命中率按输入量加权，随用例和异常筛选变化，缺测不作零处理', (t) => {
  const { $, update, choose } = create(t)
  const a = batch(1, '1.2.9'),
    b = batch(2, '1.2.10')
  for (const entry of [a, b]) {
    Object.assign(entry.rows[0], { input_tokens: 100, cache_read_tokens: 0 })
    Object.assign(entry.rows[1], { input_tokens: 900, cache_read_tokens: 800 })
  }
  update('cache', [b, a])
  const cacheRow = () => [...$('compare').rows].find((r) => r.cells[0].textContent === '缓存命中率')
  assert.equal(cacheRow().cells[1].firstChild.textContent, '0%')
  assert.ok($('graph').querySelector('path[data-metric=cache]'))
  $('exclude').click()
  assert.equal(cacheRow().cells[1].firstChild.textContent, '80%')
  assert.match(cacheRow().cells[1].textContent, /800 \/ 1,000 输入 Token/)
  choose('aggregate', 'sum')
  assert.equal(cacheRow().cells[1].firstChild.textContent, '80%')
  choose('scenario', 'PKG-002')
  assert.equal(cacheRow().cells[1].firstChild.textContent, '88.9%')
  choose('scenario', 'all')
  delete b.rows[1].cache_read_tokens
  update('missing', [b, a])
  assert.equal(cacheRow().cells[2].textContent, '—')
  update('offline', [{ ...a, mode: 'offline' }])
  $('modes').lastElementChild.click()
  assert.equal(cacheRow().cells[1].textContent, '—')
  assert.equal($('graph').querySelector('path[data-metric=cache]'), null)
  $('m-cache').click()
  assert.equal(cacheRow(), undefined)
})
