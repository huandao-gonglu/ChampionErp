// 桌面视频的控制回执和分片走不同请求。任务工作区只由本机账号身份和服务器随机编号派生。
const crypto = require('node:crypto')
const fs = require('node:fs/promises')
const path = require('node:path')
const http = require('node:http')
const https = require('node:https')
const { setTimeout: delay } = require('node:timers/promises')

const chunkBytes = 5 * 1024 * 1024
const operations = new Set(['video.normalize', 'video.inspect', 'video.audio', 'video.render', 'video.preview', 'video.ocr'])
const mediaName = /^(input|bgm|image_\d{1,2}|source_\d{1,2}|movie|poster|audio|preview_\d{1,2})$/
const validId = /^[0-9a-f]{32}$/
const hash = data => crypto.createHash('sha256').update(data).digest('hex')
const activeSteps = new Map()

class InvalidLocalFile extends Error {}

function transfer({ baseUrl, headers, signal }, action, fields, data) {
  const url = new URL('/api/desktop/video/' + action, baseUrl)
  const body = data || Buffer.from(JSON.stringify(fields))
  const extra = data ? Object.fromEntries(Object.entries(fields).map(([key, value]) =>
    ['X-Video-' + key.replaceAll('_', '-'), String(value)])) : {}
  return new Promise((resolve, reject) => {
    const request = (url.protocol === 'https:' ? https : http).request(url, {
      method: 'POST', agent: false, signal,
      headers: { ...headers, ...extra, 'Content-Length': body.length,
        'Content-Type': data ? 'application/octet-stream' : 'application/json' },
    }, response => {
      const chunks = []
      let size = 0
      response.on('data', chunk => {
        size += chunk.length
        if (size > chunkBytes) response.destroy(new Error('视频分片超过上限'))
        else chunks.push(chunk)
      })
      response.on('error', reject)
      response.on('end', () => {
        if (response.statusCode !== 200) {
          reject(Object.assign(new Error('视频文件传输失败'), { status: response.statusCode }))
          return
        }
        const bytes = Buffer.concat(chunks)
        if (!data) return resolve(bytes)
        try {
          const result = JSON.parse(bytes.toString('utf8'))
          if (!result.ok || result.offset !== fields.offset + data.length) throw new Error()
          resolve()
        } catch { reject(new Error('视频分片回执不一致')) }
      })
    })
    request.setTimeout(90000, () => request.destroy(new Error('视频文件传输超时')))
    request.on('error', reject)
    request.end(body)
  })
}

async function exchangeFile(transport, folder, target, file, upload) {
  if (!mediaName.test(file.name) || !/^[0-9a-f]{64}$/.test(file.sha256)
      || !Number.isSafeInteger(file.size) || file.size < 1 || file.size > 100_000_000) {
    throw new InvalidLocalFile('本机视频文件引用无效')
  }
  const filename = path.join(folder, file.name)
  const partial = filename + '.part'
  const handle = await fs.open(upload ? filename : partial, upload ? 'r' : 'w', 0o600)
  const digest = crypto.createHash('sha256')
  try {
    for (let offset = 0; offset < file.size; offset += chunkBytes) {
      const size = Math.min(chunkBytes, file.size - offset)
      const fields = { ...target, name: file.name, offset }
      if (upload) {
        const data = Buffer.alloc(size)
        if ((await handle.read(data, 0, size, offset)).bytesRead !== size) throw new InvalidLocalFile('本机成片内容缺失')
        digest.update(data)
        await transfer(transport, 'write', { ...fields, size: file.size }, data)
      } else {
        const data = await transfer(transport, 'read', fields)
        if (data.length !== size) throw new Error('素材分片不完整')
        digest.update(data)
        await handle.writeFile(data)
      }
    }
    if (digest.digest('hex') !== file.sha256) throw new InvalidLocalFile('本机视频文件摘要不一致')
  } finally { await handle.close() }
  if (!upload) await fs.rename(partial, filename)
}

async function saveReceipt(folder, result) {
  const temporary = path.join(folder, 'receipt.tmp')
  await fs.writeFile(temporary, JSON.stringify(result), { mode: 0o600 })
  await fs.rename(temporary, path.join(folder, 'receipt.json'))
}

async function executeTask(task, options) {
  const { root, scope } = options
  const { task_id, ticket } = task.params
  if (!operations.has(task.operation) || !validId.test(task_id) || !validId.test(ticket)
      || !/^[0-9a-f]{64}$/.test(scope)) throw new Error('本机视频操作无效')
  const folder = path.join(root, scope, task_id, ticket)
  // 断线不放弃正在本机计算的步骤。新连接接管心跳，等原调用落盘后再领取回执。
  const active = activeSteps.get(folder)
  if (active) {
    active.connection = options
    await active.done.catch(() => {})
    return
  }
  const step = { connection: options }
  step.done = performStep(task, options, folder, step)
  activeSteps.set(folder, step)
  try { await step.done }
  finally { activeSteps.delete(folder) }
}

async function performStep({ operation, params, recover }, options, folder, step) {
  const { runtime, scope, send, signal, ocr } = options
  const { task_id, ticket } = params
  const target = { task_id, ticket }
  await fs.mkdir(folder, { recursive: true, mode: 0o700 })
  if (await fs.realpath(folder) !== path.resolve(folder)) throw new Error('视频工作区无效')
  const controller = new AbortController()
  const id = 'video-' + ticket
  let stopped = false
  let progress = 1
  const stop = () => {
    if (stopped) return
    stopped = true
    controller.abort()
    runtime.cancel(id)
  }
  let running = false
  const heartbeat = setInterval(async () => {
    const connection = step.connection
    if (running || connection.signal.aborted || stopped) return
    running = true
    try {
      const response = await connection.send('progress', { ...target, progress })
      if (!response.active && step.connection === connection) stop()
    } catch { /* 网络中断时先保留本地计算结果。 */ }
    finally { running = false }
  }, 2000)
  heartbeat.unref?.()
  const transport = { ...options, signal: AbortSignal.any([signal, controller.signal]) }
  let result
  let known = false
  let started = false
  try {
    if (recover) {
      // 服务端已记录开始，只有确定落盘的回执可以续传，不能重新启动计算。
      try {
        result = JSON.parse(await fs.readFile(path.join(folder, 'receipt.json'), 'utf8'))
        if (!Array.isArray(result.files)) throw new InvalidLocalFile()
      } catch {
        await send('report', { ...target, ok: false, outcome_unknown: true, error: '未找到已开始步骤的本机回执，请核对原设备' })
        return
      }
    } else {
      for (const file of params.inputs) await exchangeFile(transport, folder, target, file, false)
      progress = 8
      const ready = await send('progress', { ...target, start: true, progress })
      if (!ready.active) { stop(); return }
      started = true
      if (operation === 'video.ocr') {
        result = await ocr({ folder, params, signal: controller.signal, onProgress: value => { progress = value } })
        await saveReceipt(folder, result)
      } else {
        const reply = await runtime.perform({ id, operation, params: { ...params, scope }, timeout: 7200 })
        if (!reply.ok) {
          known = !reply.outcome_unknown
          throw new Error(reply.error || '本机视频计算失败')
        }
        result = reply.result
      }
    }
    if (operation === 'video.render' && params.options.verify && !result.quality.residual) {
      progress = 87
      try {
        const checked = await ocr({ folder, params, signal: controller.signal, verify: params.options.verify })
        result.quality.residual = checked
        result.quality.review_points.push(...checked.issues)
      } catch {
        if (stopped) return
        result.quality.review_points.push({ time: 0, reason: '未能完成原字残留抽查' })
        result.quality.residual = { checks: [], issues: result.quality.review_points }
      }
      if (result.quality.review_points.length) {
        result.quality.passed = false
        result.quality.reason = result.quality.review_points[0].reason
      }
      await saveReceipt(folder, result)
    }
    if (signal.aborted || stopped) return
    progress = 94
    for (const file of result.files || []) await exchangeFile(transport, folder, target, file, true)
    await send('report', { ...target, ok: true, result })
    known = true
  } catch (error) {
    if (signal.aborted || stopped) return
    const damaged = error instanceof InvalidLocalFile || error.code === 'ENOENT'
    if (result && !damaged && (!error.status || error.status >= 500)) throw error
    const unknown = (result && damaged) || (started && !known && operation !== 'video.ocr' && !result)
    await send('report', { ...target, ok: false, outcome_unknown: unknown,
      error: error.message?.includes(folder) ? '桌面素材处理失败，请核对输入' : String(error.message).slice(0, 300) })
    known = !unknown
  } finally {
    clearInterval(heartbeat)
    if (known || stopped) await fs.rm(folder, { recursive: true, force: true })
  }
}

function startVideoWorker(options) {
  const { baseUrl, deviceToken, signal, send, root } = options
  const scope = hash(JSON.stringify([baseUrl, deviceToken]))
  async function work(lane) {
    while (!signal.aborted) {
      let wait = options.idleMs || 2500
      try {
        const { task } = await send('claim', { lane })
        if (task) {
          await executeTask(task, { ...options, scope, root: await fs.realpath(root) })
          wait = 30
        }
      } catch (error) {
        if (signal.aborted || [401, 403, 426].includes(error.status)) return
        wait = 3000
      }
      await delay(wait, undefined, { signal, ref: false }).catch(() => {})
    }
  }
  void fs.mkdir(root, { recursive: true, mode: 0o700 }).then(() => {
    void work('render')
    if (options.ocr) void work('ocr')
  }).catch(() => console.warn('本机视频工作区创建失败'))
}

module.exports = { startVideoWorker, executeTask, transfer }
