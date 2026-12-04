const http = require('node:http')
const https = require('node:https')

// 仅对只读 GET /file 图片回源启用短生命周期 Keep-Alive 连接池，避免每张图重复 TCP+TLS 握手。
const fileHttpAgent = new http.Agent({ keepAlive: true, maxSockets: 16, keepAliveMsecs: 15000 })
const fileHttpsAgent = new https.Agent({ keepAlive: true, maxSockets: 16, keepAliveMsecs: 15000 })
const RETRYABLE_SOCKET_CODES = new Set(['ECONNRESET', 'EPIPE', 'ECONNABORTED', 'ERR_SOCKET_CLOSED'])

function isRetryableSocketError(error) {
  if (!error) return false
  if (RETRYABLE_SOCKET_CODES.has(error.code)) return true
  return typeof error.message === 'string' && error.message.toLowerCase().includes('socket hang up')
}

// 凭据只留在主进程内存；不交给 localhost 的浏览器 Cookie jar。
class AccountSession {
  constructor() { this.cookie = ''; this.csrf = ''; this.email = ''; this.revision = 0 }
  headers() { return { ...(this.cookie ? { Cookie: this.cookie } : {}), ...(this.csrf ? { 'X-CSRF-Token': this.csrf } : {}) } }
  clear() { this.cookie = ''; this.csrf = ''; this.email = ''; this.revision++ }
  accept(headers, body) {
    const cookies = headers['set-cookie'] || []
    const session = cookies.map(value => value.split(';', 1)[0]).find(value => value.startsWith('champion_session='))
    if (!session || !session.slice('champion_session='.length) || !body.user || !body.csrf_token) throw new Error('登录会话响应无效。')
    this.cookie = session
    this.email = body.user.email || ''
    this.csrf = body.csrf_token
    this.revision++
  }
}

function proxyBackendRequest(req, res, baseUrl, { session, client = '', connectionId = () => '', onLogin = async () => {}, onLogout = () => {} }) {
  const requestPath = new URL(req.url || '/', 'http://desktop.invalid')
  const target = new URL(baseUrl)
  target.pathname = requestPath.pathname
  target.search = requestPath.search
  const revision = session.revision
  const isReadonlyFile = req.method === 'GET' && requestPath.pathname === '/file'
  const baseHeaders = { ...req.headers, host: target.host }
  delete baseHeaders['keep-alive']
  delete baseHeaders['proxy-connection']
  const isLogin = req.method === 'POST' && requestPath.pathname === '/api/account/login'
  // 主进程需要解析登录回执；其余响应仍由渲染页面协商压缩。
  if (isLogin) baseHeaders['accept-encoding'] = 'identity'
  delete baseHeaders.cookie
  delete baseHeaders.authorization
  delete baseHeaders['x-real-ip']
  delete baseHeaders['x-forwarded-for']
  delete baseHeaders['x-champion-client']
  if (client) baseHeaders['x-champion-client'] = client
  delete baseHeaders['x-champion-desktop']
  if (session.cookie) baseHeaders.cookie = session.cookie
  // 主进程代附已有会话 Cookie 时，若登录页尚未同步到 CSRF，补齐当前会话的 CSRF 以免登录死锁。
  if (isLogin && session.cookie && session.csrf && !baseHeaders['x-csrf-token']) baseHeaders['x-csrf-token'] = session.csrf
  if (!requestPath.pathname.startsWith('/api/account/') && !requestPath.pathname.startsWith('/api/admin/') && connectionId()) baseHeaders['x-champion-desktop'] = connectionId()
  if (baseHeaders.origin) baseHeaders.origin = target.origin
  delete baseHeaders['sec-fetch-site']

  let activeUpstream = null
  let aborted = false

  function fail(error) {
    if (res.headersSent || res.destroyed) { res.destroy(error); return }
    const upgrade = error?.code === 'DESKTOP_UPDATE_REQUIRED'
    if (upgrade) { session.clear(); onLogout() }
    const raw = JSON.stringify({ ok: false, error: upgrade ? error.message : '业务后端连接失败，请重试。' })
    res.writeHead(upgrade ? 426 : 502, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(raw) })
    res.end(raw)
  }

  function dispatch(attempt) {
    const useKeepAlive = isReadonlyFile && attempt === 0
    const headers = useKeepAlive
      ? { ...baseHeaders, connection: 'keep-alive' }
      : { ...baseHeaders, connection: 'close' }
    const transport = target.protocol === 'https:' ? https : http
    // 非只读图片请求禁用默认 keepAlive 连接池，避免本地代理或 Cloudflare 网关下复用已关闭的半开 TCP 连接。
    const agent = useKeepAlive ? (target.protocol === 'https:' ? fileHttpsAgent : fileHttpAgent) : false
    const upstream = transport.request(target, { method: req.method, headers, agent }, response => {
      const forwarded = { ...response.headers }
      delete forwarded['set-cookie']
      const status = response.statusCode || 502
      if (status === 401 && revision === session.revision) { session.clear(); onLogout() }
      if (req.method === 'POST' && ['/api/account/logout', '/api/account/password'].includes(requestPath.pathname) && status === 200 && revision === session.revision) {
        session.clear(); onLogout(requestPath.pathname)
      }
      if (isLogin && status === 200) {
        let raw = ''
        response.setEncoding('utf8')
        response.on('data', chunk => { raw += chunk; if (raw.length > 65536) response.destroy(new Error('登录响应超过大小上限。')) })
        response.on('error', fail)
        response.on('end', async () => {
          let acceptedRevision
          try {
            session.accept(response.headers, JSON.parse(raw))
            acceptedRevision = session.revision
            await onLogin()
            res.writeHead(status, forwarded)
            res.end(raw)
          } catch (error) {
            if (acceptedRevision === session.revision) { session.clear(); onLogout() }
            fail(error)
          }
        })
      } else {
        res.writeHead(status, forwarded)
        response.pipe(res)
        response.on('error', error => res.destroy(error))
      }
    })
    activeUpstream = upstream
    upstream.on('error', error => {
      if (aborted) return
      if (isReadonlyFile && attempt === 0 && !res.headersSent && !res.destroyed && isRetryableSocketError(error)) {
        dispatch(1)
        return
      }
      fail(error)
    })
    if (isReadonlyFile) {
      upstream.end()
    } else {
      req.pipe(upstream)
    }
  }

  req.on('aborted', () => { aborted = true; activeUpstream?.destroy() })
  res.on('close', () => { if (!res.writableEnded) { aborted = true; activeUpstream?.destroy() } })
  dispatch(0)
}

module.exports = { AccountSession, proxyBackendRequest, fileHttpAgent, fileHttpsAgent }
