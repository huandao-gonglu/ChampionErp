/**
 * 浏览器选品扩展本机免登录桥接服务。
 *
 * 安全边界：
 * - 仅监听 127.0.0.1，与主进程渲染代理 frontendServer 隔离，不暴露 localRequestKey；
 * - 强制要求 Origin 为严格 32 位 ID 的 chrome-extension:// 来源；
 * - 首次连接需经桌面端用户显式确认配对，颁发绑定到该扩展 Origin 的随机密钥（落盘仅存 SHA-256 摘要）；
 * - 仅放行 5 个极窄端点（健康检查、首次配对、只读上下文、手动推入采集箱快照、唤起桌面采集箱），
 *   不提供通用后端代理，绝不暴露登录/改密/采购/支付/管理/本机执行器接口，且 Cookie/CSRF 始终留在主进程内存。
 */
const { createHash, randomBytes, timingSafeEqual } = require('node:crypto')
const fs = require('node:fs')
const http = require('node:http')
const https = require('node:https')
const path = require('node:path')
const { URL } = require('node:url')

const PACKAGED_BRIDGE_PORT = 18923
const DEV_BRIDGE_PORT = 18924
const EXTENSION_ORIGIN_RE = /^chrome-extension:\/\/[a-p]{32}$/
const MAX_BODY_BYTES = 24 * 1024 * 1024
const UPSTREAM_TIMEOUT_MS = 120000

function hashToken(token) {
  return createHash('sha256').update(String(token || ''), 'utf8').digest('hex')
}

function safeEqualHex(left, right) {
  if (typeof left !== 'string' || typeof right !== 'string' || !left || left.length !== right.length) {
    return false
  }
  try {
    return timingSafeEqual(Buffer.from(left, 'hex'), Buffer.from(right, 'hex'))
  } catch {
    return false
  }
}

function normalizeUrlIdentity(url) {
  return String(url || '').split('?')[0].split('#')[0].replace(/\/+$/, '')
}

function is1688Url(url) {
  try {
    const parsed = new URL(String(url || '').trim())
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return false
    const host = parsed.hostname.toLowerCase().replace(/\.+$/, '')
    return host === '1688.com' || host.endsWith('.1688.com')
  } catch {
    return false
  }
}

function extract1688OfferIdFromUrl(url) {
  const raw = String(url || '').trim()
  if (!raw || !is1688Url(raw)) return ''
  const pathMatch = raw.match(/\/offer\/(\d{6,})\.html(?:[/?#]|$)/i)
  if (pathMatch) return pathMatch[1]
  const queryMatch = raw.match(/[?&](?:offerId|offer_id|productId|product_id|itemId|item_id)=(\d{6,})(?:[&#]|$)/i)
  return queryMatch ? queryMatch[1] : ''
}

function sendJson(res, statusCode, payload) {
  if (res.headersSent || res.destroyed) return
  const raw = Buffer.from(JSON.stringify(payload), 'utf8')
  res.writeHead(statusCode, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': raw.length,
    'Cache-Control': 'no-store',
  })
  res.end(raw)
}

function readJsonBody(req, maxBytes = MAX_BODY_BYTES) {
  return new Promise((resolve, reject) => {
    const contentType = String(req.headers['content-type'] || '').split(';', 1)[0].trim().toLowerCase()
    if (contentType && contentType !== 'application/json') {
      const err = new Error('请求体必须使用 application/json。')
      err.statusCode = 415
      err.errorCode = 'UNSUPPORTED_CONTENT_TYPE'
      reject(err)
      return
    }
    const chunks = []
    let total = 0
    req.on('data', chunk => {
      total += chunk.length
      if (total > maxBytes) {
        const err = new Error('请求体超过大小限制。')
        err.statusCode = 413
        err.errorCode = 'REQUEST_BODY_TOO_LARGE'
        reject(err)
        req.destroy()
        return
      }
      chunks.push(chunk)
    })
    req.on('error', reject)
    req.on('end', () => {
      if (total === 0) {
        resolve({})
        return
      }
      try {
        const parsed = JSON.parse(Buffer.concat(chunks).toString('utf8'))
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          const err = new Error('请求体必须是 JSON 对象。')
          err.statusCode = 400
          err.errorCode = 'INVALID_JSON_OBJECT'
          reject(err)
          return
        }
        resolve(parsed)
      } catch {
        const err = new Error('请求体不是合法 JSON。')
        err.statusCode = 400
        err.errorCode = 'INVALID_JSON'
        reject(err)
      }
    })
  })
}

function backendJsonRequest(backendBaseUrl, requestPath, { method = 'GET', session, client = '', body = undefined, timeoutMs = UPSTREAM_TIMEOUT_MS }) {
  return new Promise((resolve, reject) => {
    const target = new URL(requestPath, backendBaseUrl)
    const transport = target.protocol === 'https:' ? https : http
    const payload = body !== undefined ? Buffer.from(JSON.stringify(body), 'utf8') : null
    const headers = {
      host: target.host,
      origin: target.origin,
      accept: 'application/json',
      'accept-encoding': 'identity',
      connection: 'close',
      ...session.headers(),
    }
    if (client) headers['x-champion-client'] = client
    if (payload !== null) {
      headers['content-type'] = 'application/json'
      headers['content-length'] = String(payload.length)
    }

    const req = transport.request(target, { method, headers, agent: false }, response => {
      const chunks = []
      response.on('data', chunk => chunks.push(chunk))
      response.on('error', reject)
      response.on('end', () => {
        const text = Buffer.concat(chunks).toString('utf8')
        let data = null
        try {
          data = text ? JSON.parse(text) : {}
        } catch {
          data = { ok: false, error: `后端返回非 JSON (HTTP ${response.statusCode || 502})` }
        }
        resolve({ status: response.statusCode || 502, data })
      })
    })
    req.setTimeout(timeoutMs, () => {
      req.destroy(Object.assign(new Error('连接业务后端超时。'), { code: 'ETIMEDOUT' }))
    })
    req.on('error', reject)
    if (payload !== null) req.write(payload)
    req.end()
  })
}

function createPairingStore(storageFile) {
  let memoryClients = {}

  function readAll() {
    if (!storageFile) return { ...memoryClients }
    try {
      if (!fs.existsSync(storageFile)) return {}
      const parsed = JSON.parse(fs.readFileSync(storageFile, 'utf8'))
      return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {}
    } catch {
      return {}
    }
  }

  function writeAll(records) {
    if (!storageFile) {
      memoryClients = { ...records }
      return
    }
    fs.mkdirSync(path.dirname(storageFile), { recursive: true, mode: 0o700 })
    const tmp = `${storageFile}.${randomBytes(8).toString('hex')}.tmp`
    fs.writeFileSync(tmp, JSON.stringify(records, null, 2), { mode: 0o600 })
    fs.renameSync(tmp, storageFile)
  }

  return {
    verify(extensionOrigin, token) {
      if (!extensionOrigin || !token) return false
      const record = readAll()[extensionOrigin]
      if (!record || typeof record.tokenHash !== 'string') return false
      return safeEqualHex(record.tokenHash, hashToken(token))
    },
    issue(extensionOrigin, name) {
      const token = randomBytes(32).toString('hex')
      const all = readAll()
      all[extensionOrigin] = {
        tokenHash: hashToken(token),
        name: String(name || 'gongluErp · 选品采集助手').slice(0, 120),
        approvedAt: new Date().toISOString(),
      }
      writeAll(all)
      return token
    },
    clear() {
      writeAll({})
    },
  }
}

function createExtensionBridge({
  backendBaseUrl,
  session,
  appName = 'gongluErp',
  isPackaged = false,
  client = '',
  port = isPackaged ? PACKAGED_BRIDGE_PORT : DEV_BRIDGE_PORT,
  storageFile = '',
  confirmPairing,
  onOpenLibrary = () => {},
  log = () => {},
}) {
  const store = createPairingStore(storageFile)
  const pendingPairings = new Map()
  const backendOrigin = new URL(backendBaseUrl).origin
  let server = null
  let actualPort = 0

  function validateOriginAndHost(req) {
    const host = String(req.headers.host || '').trim().toLowerCase()
    const allowedHosts = new Set([`127.0.0.1:${actualPort}`, `localhost:${actualPort}`])
    if (!actualPort || !allowedHosts.has(host)) {
      return { ok: false, code: 'UNTRUSTED_HOST', error: 'Host 不在允许的本机桥接地址中。' }
    }
    const origin = String(req.headers.origin || '').trim().replace(/\/+$/, '')
    if (!EXTENSION_ORIGIN_RE.test(origin)) {
      return { ok: false, code: 'UNTRUSTED_ORIGIN', error: '仅允许 Chrome 选品扩展访问本机桌面桥接。' }
    }
    return { ok: true, origin, extensionId: origin.slice('chrome-extension://'.length) }
  }

  function hasDesktopSession() {
    return Boolean(session && session.cookie && session.csrf)
  }

  async function handleHealth(req, res, origin) {
    const token = String(req.headers['x-extension-bridge-token'] || '').trim()
    const paired = store.verify(origin, token)
    const authenticated = hasDesktopSession()
    sendJson(res, 200, {
      ok: true,
      bridge: 'gonglu-desktop',
      appName,
      isPackaged: Boolean(isPackaged),
      port: actualPort,
      paired,
      authenticated,
      backendOrigin: paired ? backendOrigin : '',
      userEmail: paired && authenticated ? String(session.email || '') : '',
    })
  }

  async function handlePair(req, res, origin, extensionId) {
    const existingToken = String(req.headers['x-extension-bridge-token'] || '').trim()
    if (existingToken && store.verify(origin, existingToken)) {
      sendJson(res, 200, {
        ok: true,
        alreadyPaired: true,
        token: existingToken,
        appName,
        isPackaged: Boolean(isPackaged),
        authenticated: hasDesktopSession(),
      })
      return
    }
    let body = {}
    try {
      body = await readJsonBody(req, 64 * 1024)
    } catch (err) {
      sendJson(res, err.statusCode || 400, { ok: false, error_code: err.errorCode || 'INVALID_JSON', error: err.message })
      return
    }
    const extName = String(body.name || 'gongluErp · 选品采集助手').trim().slice(0, 120)
    if (typeof confirmPairing !== 'function') {
      sendJson(res, 403, { ok: false, error_code: 'PAIRING_UNAVAILABLE', error: '当前桌面端不支持扩展配对。' })
      return
    }
    let approvalPromise = pendingPairings.get(origin)
    if (!approvalPromise) {
      approvalPromise = Promise.resolve()
        .then(() => confirmPairing({ extensionOrigin: origin, extensionId, name: extName, appName }))
        .finally(() => {
          if (pendingPairings.get(origin) === approvalPromise) pendingPairings.delete(origin)
        })
      pendingPairings.set(origin, approvalPromise)
    }
    let approved = false
    try {
      approved = Boolean(await approvalPromise)
    } catch (err) {
      log(`pairing confirmation error: ${err?.message || err}`)
      approved = false
    }
    if (!approved) {
      sendJson(res, 403, {
        ok: false,
        error_code: 'PAIRING_DENIED',
        error: '桌面端已拒绝此次扩展连接请求。',
      })
      return
    }
    const token = store.issue(origin, extName)
    sendJson(res, 200, {
      ok: true,
      token,
      appName,
      isPackaged: Boolean(isPackaged),
      authenticated: hasDesktopSession(),
    })
  }

  function requirePaired(req, res, origin) {
    const token = String(req.headers['x-extension-bridge-token'] || '').trim()
    if (!store.verify(origin, token)) {
      sendJson(res, 401, {
        ok: false,
        error_code: 'BRIDGE_PAIRING_REQUIRED',
        error: '扩展尚未与本地 gongluErp 桌面端配对，请先点击「一键配对」。',
      })
      return false
    }
    return true
  }

  async function handleContext(req, res) {
    if (!hasDesktopSession()) {
      sendJson(res, 200, {
        ok: true,
        bridge: 'gonglu-desktop',
        appName,
        isPackaged: Boolean(isPackaged),
        backendOrigin,
        authenticated: false,
        user: null,
        imported: { ok: false, urls: [], offerIds: [], total: 0, alibabaCount: 0 },
      })
      return
    }
    if (req.method === 'POST') {
      try {
        await readJsonBody(req, 16 * 1024)
      } catch (err) {
        sendJson(res, err.statusCode || 400, { ok: false, error_code: err.errorCode || 'INVALID_JSON', error: err.message })
        return
      }
    }
    try {
      const sessionRes = await backendJsonRequest(backendBaseUrl, '/api/account/session', {
        method: 'GET', session, client,
      })
      const user = sessionRes.status === 200 && sessionRes.data?.user ? sessionRes.data.user : null
      if (!user) {
        sendJson(res, 200, {
          ok: true,
          bridge: 'gonglu-desktop',
          appName,
          isPackaged: Boolean(isPackaged),
          backendOrigin,
          authenticated: false,
          user: null,
          imported: { ok: false, urls: [], offerIds: [], total: 0, alibabaCount: 0 },
        })
        return
      }
      const productsRes = await backendJsonRequest(backendBaseUrl, '/api/products-index?view=list', {
        method: 'GET', session, client,
      }).catch(() => ({ status: 502, data: null }))

      let imported = { ok: false, urls: [], offerIds: [], total: 0, alibabaCount: 0 }
      if (productsRes.status === 200 && productsRes.data?.ok && Array.isArray(productsRes.data.items)) {
        const urls = []
        const offerIds = []
        const seenUrls = new Set()
        const seenOfferIds = new Set()
        for (const item of productsRes.data.items) {
          const rawUrl = String(item.source_url || item.sourceUrl || '')
          const sourceUrl = normalizeUrlIdentity(rawUrl)
          if (sourceUrl && !seenUrls.has(sourceUrl)) {
            seenUrls.add(sourceUrl)
            urls.push(sourceUrl)
          }
          const offerId = extract1688OfferIdFromUrl(rawUrl)
          if (offerId && !seenOfferIds.has(offerId)) {
            seenOfferIds.add(offerId)
            offerIds.push(offerId)
          }
        }
        imported = { ok: true, urls, offerIds, total: productsRes.data.items.length, alibabaCount: offerIds.length }
      }

      sendJson(res, 200, {
        ok: true,
        bridge: 'gonglu-desktop',
        appName,
        isPackaged: Boolean(isPackaged),
        backendOrigin,
        authenticated: true,
        user,
        imported,
      })
    } catch (err) {
      sendJson(res, 502, {
        ok: false,
        error_code: 'BACKEND_UNREACHABLE',
        error: `桌面端无法连接业务服务器 (${backendOrigin})：${err?.message || '请检查网络'}`,
      })
    }
  }

  async function handleCollectSnapshot(req, res) {
    if (!hasDesktopSession()) {
      sendJson(res, 401, {
        ok: false,
        error_code: 'DESKTOP_UNAUTHENTICATED',
        error: '请先在 gongluErp 桌面端登录账号，再点击加入采集箱。',
      })
      return
    }
    let body
    try {
      body = await readJsonBody(req)
    } catch (err) {
      sendJson(res, err.statusCode || 400, { ok: false, error_code: err.errorCode || 'INVALID_JSON', error: err.message })
      return
    }
    const sourceUrl = String(body.source_url || '').trim()
    const html = typeof body.html === 'string' ? body.html : ''
    const platform = String(body.platform || '1688').trim().toLowerCase()
    if (!sourceUrl || !is1688Url(sourceUrl) || !extract1688OfferIdFromUrl(sourceUrl) || platform !== '1688') {
      sendJson(res, 400, {
        ok: false,
        error_code: 'INVALID_EXTENSION_SNAPSHOT',
        error: '浏览器插件采集箱仅支持 1688 商品页，Ozon 商品请在插件内收藏后跳转 1688 找货源。',
      })
      return
    }
    if (!html.trim()) {
      sendJson(res, 400, {
        ok: false,
        error_code: 'INVALID_EXTENSION_SNAPSHOT',
        error: '缺少 1688 商品页 HTML 快照内容。',
      })
      return
    }
    try {
      const upstream = await backendJsonRequest(backendBaseUrl, '/api/collect-snapshot', {
        method: 'POST',
        session,
        client,
        body,
      })
      if (upstream.status === 401) {
        sendJson(res, 401, {
          ok: false,
          error_code: 'DESKTOP_UNAUTHENTICATED',
          error: 'gongluErp 桌面端登录已过期，请在桌面端重新登录。',
        })
        return
      }
      sendJson(res, upstream.status, upstream.data || { ok: false, error: '业务服务器响应异常' })
    } catch (err) {
      sendJson(res, 502, {
        ok: false,
        error_code: 'BACKEND_UNREACHABLE',
        error: `桌面端推送采集箱失败：${err?.message || '业务服务器连接异常'}`,
      })
    }
  }

  async function handleRequest(req, res) {
    const check = validateOriginAndHost(req)
    if (!check.ok) {
      sendJson(res, 403, { ok: false, error_code: check.code, error: check.error })
      return
    }
    const requestUrl = new URL(req.url || '/', 'http://127.0.0.1')
    const pathname = requestUrl.pathname

    if ((req.method === 'GET' || req.method === 'POST') && pathname === '/bridge/health') {
      await handleHealth(req, res, check.origin)
      return
    }
    if (req.method === 'POST' && pathname === '/bridge/pair') {
      await handlePair(req, res, check.origin, check.extensionId)
      return
    }
    if (!requirePaired(req, res, check.origin)) return

    if ((req.method === 'GET' || req.method === 'POST') && pathname === '/bridge/context') {
      await handleContext(req, res, requestUrl)
      return
    }
    if (req.method === 'POST' && pathname === '/bridge/collect-snapshot') {
      await handleCollectSnapshot(req, res)
      return
    }
    if (req.method === 'POST' && pathname === '/bridge/open-library') {
      try {
        await onOpenLibrary()
        sendJson(res, 200, { ok: true })
      } catch (err) {
        sendJson(res, 500, { ok: false, error: err?.message || '无法唤起桌面采集箱。' })
      }
      return
    }
    sendJson(res, 404, { ok: false, error_code: 'NOT_FOUND', error: '不支持的桌面桥接接口。' })
  }

  return {
    start() {
      if (server) return Promise.resolve({ port: actualPort })
      return new Promise((resolve, reject) => {
        const instance = http.createServer((req, res) => {
          void handleRequest(req, res).catch(err => {
            log(`unexpected bridge error: ${err?.message || err}`)
            sendJson(res, 500, { ok: false, error: '本机扩展桥接处理失败。' })
          })
        })
        instance.once('error', err => {
          reject(err)
        })
        instance.listen(port, '127.0.0.1', () => {
          server = instance
          const addr = instance.address()
          actualPort = typeof addr === 'object' && addr ? addr.port : port
          resolve({ port: actualPort })
        })
      })
    },
    stop() {
      if (!server) return
      const active = server
      server = null
      actualPort = 0
      active.close()
      active.closeAllConnections?.()
    },
    port() {
      return actualPort
    },
    clearPairings() {
      store.clear()
    },
  }
}

module.exports = {
  PACKAGED_BRIDGE_PORT,
  DEV_BRIDGE_PORT,
  createExtensionBridge,
}
