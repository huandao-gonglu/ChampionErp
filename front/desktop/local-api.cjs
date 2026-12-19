const fs = require('node:fs')
const path = require('node:path')
const { secureStorageAvailable } = require('./saved-login.cjs')
const { createHash, createHmac, randomBytes, randomUUID } = require('node:crypto')

const digest = value => createHash('sha256').update(value).digest('hex')
const providers = new Set(['openai', 'omlx', 'alibaba', 'deepseek', 'anthropic', 'google'])

function baseAddress(value) {
  let url
  try { url = new URL(value) } catch { throw new Error('请填写有效的 API 地址。') }
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
    throw new Error('API 地址只能包含 HTTP 或 HTTPS 站点和路径。')
  }
  return url.href.replace(/\/+$/, '')
}

// 站点和账号各自持有设备凭据。服务器只保存其摘要，模型引用不能用来注册另一台设备。
class LocalApi {
  constructor(directory, origin, email, storage, fetchApi, { create = true } = {}) {
    this.storage = storage
    this.fetchApi = fetchApi
    this.directory = path.join(directory, 'model-api', digest(JSON.stringify([origin, email])))
    const identity = path.join(this.directory, 'identity')
    if (create) {
      fs.mkdirSync(this.directory, { mode: 0o700, recursive: true })
      if (!fs.existsSync(identity)) fs.writeFileSync(identity, randomBytes(32), { flag: 'wx', mode: 0o600 })
    }
    this.secret = fs.readFileSync(identity)
    if (this.secret.length !== 32) throw new Error('本机 API 设备信息损坏。')
    this.token = digest(this.secret)
    this.device = digest(this.token)
    this.previews = new Map()
  }

  configure({ provider, base, key, persist }) {
    if (!providers.has(provider) || typeof base !== 'string' || base.length > 4096 ||
        typeof key !== 'string' || key.length > 8192 || /[\r\n]/.test(key)) throw new Error('本机 API 配置无效。')
    const entry = { provider, base: baseAddress(base), key }
    const raw = JSON.stringify(entry)
    const reference = createHmac('sha256', this.secret).update(raw).digest('hex')
    if (persist) {
      if (!secureStorageAvailable(this.storage)) {
        throw new Error('系统密码存储不可用，无法保存本机 API。')
      }
      const target = path.join(this.directory, reference + '.bin')
      const temp = target + '.' + randomUUID()
      try {
        fs.writeFileSync(temp, this.storage.encryptString(raw), { flag: 'wx', mode: 0o600 })
        fs.renameSync(temp, target)
      } finally { fs.rmSync(temp, { force: true }) }
      this.previews.delete(reference)
    } else {
      // 读取目录或探测能力不覆盖已经保存的密钥。
      if (this.previews.size >= 32) this.previews.delete(this.previews.keys().next().value)
      this.previews.set(reference, { entry, until: Date.now() + 30 * 60 * 1000 })
    }
    return { api_device_id: this.device, api_connection_id: reference }
  }

  resolve(reference) {
    if (!/^[0-9a-f]{64}$/.test(reference)) throw new Error('本机 API 连接标识无效。')
    const preview = this.previews.get(reference)
    if (preview && preview.until > Date.now()) return preview.entry
    try {
      const raw = this.storage.decryptString(fs.readFileSync(path.join(this.directory, reference + '.bin')))
      if (createHmac('sha256', this.secret).update(raw).digest('hex') !== reference) throw new Error()
      return JSON.parse(raw)
    } catch { throw new Error('未找到本机 API，请在这台电脑上重新配置。') }
  }

  async perform(call, send, signal) {
    const params = call.params
    const entry = this.resolve(params.reference)
    const url = modelEndpoint(entry, params)
    const headers = {}
    for (const name of ['content-type', 'accept', 'anthropic-version', 'anthropic-beta']) {
      if (params.headers?.[name]) headers[name] = params.headers[name]
    }
    if (entry.key) {
      if (entry.provider === 'anthropic') headers['x-api-key'] = entry.key
      else if (entry.provider === 'google') headers['x-goog-api-key'] = entry.key
      else headers.authorization = 'Bearer ' + entry.key
    }
    const response = await this.fetchApi(url.href, {
      method: params.method, headers, signal, credentials: 'omit', redirect: 'error', cache: 'no-store',
      ...(params.method === 'POST' ? { body: Buffer.from(params.data, 'base64') } : {}),
    }).catch(() => { throw new Error('本机无法连接模型服务，请检查地址和网络。') })
    // 仅回传 SDK 要区分的媒体类型，避免泄露响应头中的鉴权信息。
    const media = response.headers.get('content-type')?.split(';', 1)[0].trim().toLowerCase()
    const type = media === 'text/event-stream' ? media : 'application/json'
    await send({ seq: 0, status: response.status, content_type: type })
    if (response.body) await relayBody(response.body, entry.key, send)
  }
}

// 仅允许配置的地址和 SDK 实际使用的相对路径。服务端无法指定任意目标、认证头或重定向。
function modelEndpoint(entry, params) {
  const url = new URL(params.url)
  const root = entry.base + '/'
  const target = url.origin + url.pathname
  const suffix = target.slice(root.length)
  const google = entry.provider === 'google'
  const valid = params.method === 'GET'
    ? (google ? /^(?:v1(?:beta\d*)?\/)?models$/ : entry.provider === 'anthropic' ? /^v1\/models$/ : /^models$/)
    : google ? /^(?:v1(?:beta\d*)?\/)?models\/[a-zA-Z0-9._-]+:(?:streamGenerateContent|generateContent)$/
      : entry.provider === 'anthropic' ? /^v1\/messages$/ : /^(?:chat\/completions|responses|images\/(?:generations|edits))$/
  if (entry.provider !== params.provider || entry.base !== baseAddress(params.base) || url.username || url.password ||
      url.hash || !target.startsWith(root) || !['GET', 'POST'].includes(params.method) || !valid.test(suffix) ||
      [...url.searchParams.keys()].some(key => !['pageSize', 'pageToken', 'alt', 'limit', 'after_id', 'before_id', 'beta'].includes(key))) {
    throw new Error('请求与本机保存的模型 API 不匹配。')
  }
  return url
}

// 分块转发原始字节。在途回执期间合并后续片段，避免逐 token 发 HTTP 请求。
async function relayBody(body, key, send) {
  let seq = 1, pending, failed, size = 0
  let queue = []
  const secret = key ? Buffer.from(key) : null
  let tail = Buffer.alloc(0)
  function flush() {
    if (!size || pending || failed) return
    const raw = Buffer.concat(queue, size)
    queue = []
    size = 0
    pending = send({ seq: seq++, data: raw.toString('base64') })
      .catch(error => { failed = error })
      .finally(() => { pending = null; flush() })
  }
  for await (const chunk of body) {
    let data = Buffer.concat([tail, chunk])
    if (secret) {
      if (data.includes(secret)) throw new Error('模型服务在响应中返回了密钥，已中止传输。')
      let count = Math.min(data.length, secret.length - 1)
      while (count && !data.subarray(-count).equals(secret.subarray(0, count))) count--
      tail = data.subarray(data.length - count)
      data = data.subarray(0, data.length - count)
    }
    for (let offset = 0; offset < data.length; offset += 512 * 1024) {
      if (size >= 512 * 1024) await pending
      if (failed) throw failed
      const piece = data.subarray(offset, offset + 512 * 1024)
      queue.push(piece)
      size += piece.length
      flush()
    }
  }
  if (tail.length) { queue.push(tail); size += tail.length; flush() }
  while (pending) await pending
  if (failed) throw failed
}

module.exports = { LocalApi }
