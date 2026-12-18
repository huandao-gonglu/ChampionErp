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
  return { $, update, choose }
}

function batch(number, name, mode = 'live') {
  const id = '20261218-12000' + number + '-deadbeef'
  const sha = 'abcdef' + number
  const common = { sha, tokens: number * 420, tools: 4, requests: 5, elapsed: 12 * number, status: '通过' }
  return {
    id,
    mode,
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

test('按最新批次取值，缺失、零基准、全部取消和不匹配输入均不画伪数据', (t) => {
  const { $, update, choose } = create(t)
  const a = batch(1, '1.2.9'),
    b = batch(2, '1.2.10'),
    c = batch(3, '1.2.11')
  const newer = { ...a, id: '20261218-130000-abcdef01', rows: a.rows.map((row) => ({ ...row, elapsed: 0 })) }
  update('initial', [newer, b, a])
  assert.equal($('compare').rows[2].cells[1].textContent, '0 秒')
  assert.match($('scope').textContent, /^2 批实验/)
  assert.match($('annotation').textContent, /峰值/)
  assert.deepEqual(directions($, 'elapsed'), [-1])
  choose('batch', a.id)
  assert.equal($('compare').rows[2].cells[1].textContent, '12 秒')
  for (const box of $('metrics').querySelectorAll('input:checked')) box.click()
  assert.match($('graph').textContent, /选择数据维度/)
  $('reset').click()
  $('m-pass').click()
  $('m-stable').click()
  c.rows[0].input = 'new-fixture'
  c.rows[1].status = '未完成'
  update('added', [c, newer, b, a])
  choose('batch', 'all')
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

test('三版同图时，命中率提高和 Token 减少都向上，原值与相对改善率同时可查', (t) => {
  const { $, update, choose } = create(t)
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
  const tipAt = (i) => {
    $('graph').querySelectorAll('rect')[i].onfocus()
    return $('tip').textContent
  }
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
