// 开发评估只借用已保存的本机连接。通过父子进程管道接收 SDK 请求，不启动窗口或监听端口。
const path = require('node:path')
const readline = require('node:readline')
const { LocalApi } = require('../front/desktop/local-api.cjs')

function checkRequest(call, model) {
  const p = call.params
  if (call.operation !== 'api.request' || p?.method !== 'POST' ||
      p.reference !== model.api_connection_id || p.provider !== model.provider_id || p.base !== model.base_url) {
    throw new Error('请求与主模型绑定不一致。')
  }
  const endpoint = new URL(p.url).pathname
  const google = endpoint.match(/\/models\/([^/]+):(?:streamGenerateContent|generateContent)$/)
  const valid = model.provider_id === 'google'
    ? google && google[1] === model.model.replace(/^models\//, '')
    : /\/(?:chat\/completions|responses|messages)$/.test(endpoint) &&
      JSON.parse(Buffer.from(p.data, 'base64')).model === model.model
  if (!valid) throw new Error('仅允许当前主模型的对话请求。')
}

async function main() {
  const { app, safeStorage, session } = require('electron')
  app.setName('gongluErpDev')
  if (process.platform === 'darwin') app.setActivationPolicy('prohibited')
  app.setPath('userData', process.argv[2])
  app.disableHardwareAcceleration()
  await app.whenReady()
  const send = data => new Promise((resolve, reject) => {
    process.stdout.write(JSON.stringify(data) + '\n', error => error ? reject(error) : resolve())
  })
  const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
  const lines = input[Symbol.asyncIterator]()
  const { email, origin, model, limit } = JSON.parse((await lines.next()).value)
  const directory = path.join(app.getPath('appData'), require('../front/package.json').name)
  const api = new LocalApi(directory, origin, email, safeStorage,
    (url, options) => session.fromPartition('model-api').fetch(url, options), { create: false })
  if (api.device !== model.api_device_id) throw new Error('设备不匹配。')
  const entry = api.resolve(model.api_connection_id)
  if (entry.provider !== model.provider_id || entry.base !== model.base_url.replace(/\/+$/, '')) {
    throw new Error('模型连接不匹配。')
  }
  if (!limit) {
    await send({ ready: true })
    return
  }
  await send({ ready: true, api_device_token: api.token })
  const active = new Map()
  let count = 0
  async function execute(call) {
    const abort = new AbortController()
    active.set(call.id, abort)
    const timer = setTimeout(() => abort.abort(), call.timeout * 1000)
    try {
      checkRequest(call, model)
      if (++count > limit) throw new Error('已达主模型请求上限。')
      await api.perform(call, part => send({ id: call.id, ok: true, api_part: part }), abort.signal)
      await send({ id: call.id, ok: true, result: {} })
    } catch {
      await send({ id: call.id, ok: false, error: '本机模型请求未完成，请检查当前连接。' })
    } finally {
      clearTimeout(timer)
      active.delete(call.id)
    }
  }
  for await (const line of lines) {
    const call = JSON.parse(line)
    if (call.cancel) active.get(call.id)?.abort()
    else execute(call).catch(() => app.exit(1))
  }
  for (const abort of active.values()) abort.abort()
}

if (process.versions.electron) {
  const { app } = require('electron')
  main().then(() => app.exit(0), () => app.exit(1))
}

module.exports = { checkRequest }
