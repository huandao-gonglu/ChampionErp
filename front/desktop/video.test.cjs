const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { setTimeout: delay } = require('node:timers/promises')
const { executeTask } = require('./video.cjs')
const { movieResponse } = require('./video-ocr.cjs')

async function fixture(t) {
  const root = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'video-client-')))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  const params = { task_id: 'a'.repeat(32), ticket: 'b'.repeat(32), inputs: [], options: {} }
  const task = { operation: 'video.ocr', params }
  const scope = 'c'.repeat(64)
  const folder = path.join(root, scope, params.task_id, params.ticket)
  const actions = []
  const controller = new AbortController()
  const options = {
    scope, root, signal: controller.signal,
    runtime: { cancel: id => actions.push(['取消', id]), perform: () => assert.fail('不能在 Python 运行识别') },
    send: async (name, body) => { actions.push([name, body]); return { active: true } },
    ocr: async () => { actions.push(['识别']); return { files: [], ocr: { count: 8 } } },
  }
  return { task, options, controller, folder, actions }
}

test('回传途中连接中断，重连只提交已保存的桌面结果', async t => {
  const { task, options, folder, actions } = await fixture(t)
  const dropReport = (name, body) => {
    if (name === 'report') throw new Error('连接已中断')
    return options.send(name, body)
  }
  await assert.rejects(executeTask(task, { ...options, send: dropReport }), /中断/)
  assert.equal(JSON.parse(await fs.readFile(path.join(folder, 'receipt.json'))).ocr.count, 8)
  await executeTask({ ...task, recover: true }, options)
  assert.deepEqual(actions.map(([name]) => name), ['progress', '识别', 'report'])
  assert.equal(actions.at(-1)[1].result.ocr.count, 8)
  await assert.rejects(fs.stat(folder), { code: 'ENOENT' })
})

test('正在识别时重连，等待原调用结束再核对，不能提前报未知或重复识别', async t => {
  const { task, options, controller, actions } = await fixture(t)
  const begun = Promise.withResolvers()
  const resume = Promise.withResolvers()
  const first = executeTask(task, { ...options, ocr: async () => {
    begun.resolve()
    await resume.promise
    return options.ocr()
  } })
  await begun.promise
  controller.abort()
  const reconnected = { ...options, signal: new AbortController().signal }
  const attempt = executeTask({ ...task, recover: true }, reconnected)
  await delay(20)
  assert.deepEqual(actions.map(([name]) => name), ['progress'])
  resume.resolve()
  await Promise.all([first, attempt])
  await executeTask({ ...task, recover: true }, reconnected)
  assert.deepEqual(actions.map(([name]) => name), ['progress', '识别', 'report'])
  assert.equal(actions.at(-1)[1].ok, true)
})

test('服务端已记开始，本机结果缺失或损坏时按未知处理', async t => {
  const { task, options, folder, actions } = await fixture(t)
  const recovery = { ...task, recover: true, operation: 'video.render' }
  await executeTask(recovery, options)
  for (const contents of ['{', '{}', JSON.stringify({ files: [{ name: 'movie', size: 4, sha256: '0'.repeat(64) }] })]) {
    await fs.writeFile(path.join(folder, 'receipt.json'), contents)
    await executeTask(recovery, options)
  }
  assert.equal(actions.length, 4)
  for (const [name, body] of actions) {
    assert.equal(name, 'report')
    assert.equal(body.ok, false)
    assert.equal(body.outcome_unknown, true)
    assert.ok(!body.error.includes(folder))
  }
})

test('制作中取消时结束对应执行器调用并清空文件，不上传失败或成功回执', async t => {
  const { task, options, actions, folder } = await fixture(t)
  const reply = Promise.withResolvers()
  const send = async (name, body) => {
    assert.equal(name, 'progress')
    return { active: Boolean(body.start) }
  }
  const runtime = {
    perform: () => reply.promise,
    cancel(id) { options.runtime.cancel(id); reply.resolve({ ok: false, error: '已取消' }) },
  }
  const work = executeTask({ ...task, operation: 'video.render' }, { ...options, runtime, send })
  const timeout = new AbortController()
  try {
    await Promise.race([work, delay(5000, null, { signal: timeout.signal }).then(() => assert.fail('未能取消'))])
  } finally { timeout.abort() }
  assert.deepEqual(actions, [['取消', 'video-' + task.params.ticket]])
  await assert.rejects(fs.stat(folder), { code: 'ENOENT' })
})

test('缺少合法工作区身份禁止读写，识别页面只读指定字节区间', async t => {
  const { task, options, actions } = await fixture(t)
  await assert.rejects(executeTask(task, { ...options, scope: '..' }), /操作无效/)
  await assert.rejects(executeTask({ ...task, params: { ...task.params, ticket: '../other' } }, options), /操作无效/)
  assert.deepEqual(actions, [])
  const movie = path.join(options.root, 'sample')
  await fs.writeFile(movie, '0123456789')
  const response = movieResponse(movie, 'bytes=2-5')
  assert.equal(response.status, 206)
  assert.equal(await response.text(), '2345')
  assert.equal(response.headers.get('content-range'), 'bytes 2-5/10')
  assert.equal(movieResponse(movie, 'bytes=12-').status, 416)
})
