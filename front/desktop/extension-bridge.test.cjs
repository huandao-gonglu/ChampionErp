const assert = require('node:assert/strict')
const fs = require('node:fs')
const http = require('node:http')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')

const { AccountSession } = require('./account-session.cjs')
const { createExtensionBridge } = require('./extension-bridge.cjs')

const EXT_A = 'chrome-extension://' + 'a'.repeat(32)
const EXT_B = 'chrome-extension://' + 'b'.repeat(32)

async function listen(server) {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  return `http://127.0.0.1:${server.address().port}`
}

test('桌面扩展桥接拒绝非扩展来源、未配对访问、跨扩展冒用密钥与任意非白名单路径', async t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'gonglu-bridge-sec-'))
  const storageFile = path.join(dir, 'clients.json')
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))

  const session = new AccountSession()
  session.cookie = 'champion_session=secret-cookie'
  session.csrf = 'secret-csrf'
  session.email = 'ops@example.com'

  let approveNext = false
  let confirmCalls = 0
  const bridge = createExtensionBridge({
    backendBaseUrl: 'http://127.0.0.1:5050',
    session,
    appName: 'gongluErp',
    isPackaged: true,
    port: 0,
    storageFile,
    confirmPairing: async () => {
      confirmCalls += 1
      await new Promise(r => setTimeout(r, 20))
      return approveNext
    },
  })
  const { port } = await bridge.start()
  t.after(() => bridge.stop())
  const base = `http://127.0.0.1:${port}`

  // 1. 拒绝缺少 Origin、网页 Origin 与非法扩展 ID
  for (const origin of [undefined, 'https://evil.example', 'chrome-extension://short']) {
    const res = await fetch(`${base}/bridge/health`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(origin ? { Origin: origin } : {}) },
      body: '{}',
    })
    assert.equal(res.status, 403)
    assert.equal((await res.json()).error_code, 'UNTRUSTED_ORIGIN')
  }

  // 2. 合法扩展健康检查返回未配对，且不泄露邮箱
  const health = await fetch(`${base}/bridge/health`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: EXT_A },
    body: '{}',
  })
  assert.equal(health.status, 200)
  const healthBody = await health.json()
  assert.equal(healthBody.bridge, 'gonglu-desktop')
  assert.equal(healthBody.paired, false)
  assert.equal(healthBody.userEmail, '')

  // 3. 未配对时受保护接口全部返回 401
  const unauthCtx = await fetch(`${base}/bridge/context`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: EXT_A },
    body: '{}',
  })
  assert.equal(unauthCtx.status, 401)
  assert.equal((await unauthCtx.json()).error_code, 'BRIDGE_PAIRING_REQUIRED')

  // 4. 用户拒绝配对返回 403
  approveNext = false
  const denied = await fetch(`${base}/bridge/pair`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: EXT_A },
    body: JSON.stringify({ name: 'Ozon 选品助手' }),
  })
  assert.equal(denied.status, 403)
  assert.equal((await denied.json()).error_code, 'PAIRING_DENIED')

  // 5. 并发配对合并为一次弹窗确认；落盘只存 SHA-256 不存明文 token
  approveNext = true
  confirmCalls = 0
  const [p1, p2] = await Promise.all([
    fetch(`${base}/bridge/pair`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Origin: EXT_A },
      body: JSON.stringify({ name: 'Ozon 选品助手' }),
    }),
    fetch(`${base}/bridge/pair`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Origin: EXT_A },
      body: JSON.stringify({ name: 'Ozon 选品助手' }),
    }),
  ])
  assert.equal(confirmCalls, 1)
  const pairBody = await p2.json()
  assert.equal(p1.status, 200)
  assert.equal(p2.status, 200)
  assert.ok(pairBody.token && pairBody.token.length === 64)
  const persisted = fs.readFileSync(storageFile, 'utf8')
  assert.ok(!persisted.includes(pairBody.token), '磁盘不得保存明文配对密钥')

  // 6. 扩展 A 的密钥不能被扩展 B 冒用
  const crossExt = await fetch(`${base}/bridge/open-library`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Origin: EXT_B,
      'X-Extension-Bridge-Token': pairBody.token,
    },
    body: '{}',
  })
  assert.equal(crossExt.status, 401)

  // 7. 任意非白名单路径（含后端路径）必须 404，不充当通用代理
  const notAllowed = await fetch(`${base}/api/account/password`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Origin: EXT_A,
      'X-Extension-Bridge-Token': pairBody.token,
    },
    body: '{}',
  })
  assert.equal(notAllowed.status, 404)
})

test('配对后桌面桥接自动携带主进程会话读取 1688 查重并推送 1688 HTML 快照，拒绝 Ozon 快照，重启后保持配对', async t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'gonglu-bridge-e2e-'))
  const storageFile = path.join(dir, 'clients.json')
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))

  const upstreamRequests = []
  const backend = http.createServer((req, res) => {
    const chunks = []
    req.on('data', c => chunks.push(c))
    req.on('end', () => {
      const bodyText = Buffer.concat(chunks).toString('utf8')
      upstreamRequests.push({ method: req.method, url: req.url, headers: req.headers, body: bodyText })
      res.setHeader('Content-Type', 'application/json; charset=utf-8')
      if (req.url === '/api/account/session') {
        res.end(JSON.stringify({ ok: true, user: { id: 'u1', email: 'seller@gonglu.test', display_name: '选品员' } }))
        return
      }
      if (req.url === '/api/products-index?view=list') {
        res.end(JSON.stringify({
          ok: true,
          items: [
            { product_id: 'p1', source_url: 'https://www.ozon.ru/product/item-12345678/' },
            { product_id: 'p2', source_url: 'https://detail.1688.com/offer/999123456.html?spm=a1' },
          ],
        }))
        return
      }
      if (req.url === '/api/collect-snapshot' && req.method === 'POST') {
        assert.equal(req.headers.cookie, 'champion_session=live-desktop-cookie')
        assert.equal(req.headers['x-csrf-token'], 'live-desktop-csrf')
        const parsed = JSON.parse(bodyText)
        assert.equal(parsed.platform, '1688')
        assert.ok(parsed.html && parsed.html.includes('buyerModel'))
        res.end(JSON.stringify({
          ok: true,
          product_id: 'prod_1688_1',
          offer_id: '8899001122',
          already_existed: false,
          title: parsed.title || '1688 示例商品',
          image_count: 2,
          downloaded_image_count: 2,
        }))
        return
      }
      res.statusCode = 404
      res.end(JSON.stringify({ ok: false }))
    })
  })
  const backendBaseUrl = await listen(backend)
  t.after(() => { backend.closeAllConnections(); backend.close() })

  const session = new AccountSession()
  session.cookie = 'champion_session=live-desktop-cookie'
  session.csrf = 'live-desktop-csrf'
  session.email = 'seller@gonglu.test'

  let libraryOpened = 0
  const bridge = createExtensionBridge({
    backendBaseUrl,
    session,
    appName: 'gongluErp 开发版',
    isPackaged: false,
    client: 'darwin-arm64/1.2.300',
    port: 0,
    storageFile,
    confirmPairing: async () => true,
    onOpenLibrary: () => { libraryOpened += 1 },
  })
  const { port } = await bridge.start()
  const base = `http://127.0.0.1:${port}`

  const pairRes = await fetch(`${base}/bridge/pair`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: EXT_A },
    body: '{}',
  })
  const { token } = await pairRes.json()
  assert.ok(token)

  // 读取上下文：免登录返回用户与采集箱 1688 Offer ID 去重列表，不泄露凭据
  const ctxRes = await fetch(`${base}/bridge/context`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: EXT_A, 'X-Extension-Bridge-Token': token },
    body: JSON.stringify({ refresh: true }),
  })
  assert.equal(ctxRes.status, 200)
  const ctx = await ctxRes.json()
  assert.equal(ctx.authenticated, true)
  assert.equal(ctx.user.display_name, '选品员')
  assert.equal(ctx.imported.total, 2)
  assert.equal(ctx.imported.alibabaCount, 1)
  assert.deepEqual(ctx.imported.offerIds, ['999123456'])
  assert.equal(JSON.stringify(ctx).includes('live-desktop-cookie'), false)
  assert.equal(JSON.stringify(ctx).includes('live-desktop-csrf'), false)

  // 拒绝 Ozon 快照和缺少 HTML 的 1688 快照，不向后端发写请求
  const beforeRejectCount = upstreamRequests.length
  const rejectOzon = await fetch(`${base}/bridge/collect-snapshot`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: EXT_A, 'X-Extension-Bridge-Token': token },
    body: JSON.stringify({
      source_url: 'https://www.ozon.ru/product/watch-88990011/',
      platform: 'ozon',
      title: 'Умные часы',
      html: '<html></html>',
    }),
  })
  assert.equal(rejectOzon.status, 400)
  assert.equal((await rejectOzon.json()).error_code, 'INVALID_EXTENSION_SNAPSHOT')

  const rejectNoHtml = await fetch(`${base}/bridge/collect-snapshot`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: EXT_A, 'X-Extension-Bridge-Token': token },
    body: JSON.stringify({
      source_url: 'https://detail.1688.com/offer/8899001122.html',
      platform: '1688',
      title: '测试商品',
    }),
  })
  assert.equal(rejectNoHtml.status, 400)
  assert.equal((await rejectNoHtml.json()).error_code, 'INVALID_EXTENSION_SNAPSHOT')
  assert.equal(upstreamRequests.length, beforeRejectCount)

  // 手动推送 1688 商品页 HTML 快照入采集箱
  const pushRes = await fetch(`${base}/bridge/collect-snapshot`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: EXT_A, 'X-Extension-Bridge-Token': token },
    body: JSON.stringify({
      source_url: 'https://detail.1688.com/offer/8899001122.html',
      platform: '1688',
      title: '不锈钢厨房剪刀',
      html: '<html><script>{"buyerModel":{"userId":42}}</script></html>',
    }),
  })
  assert.equal(pushRes.status, 200)
  assert.equal((await pushRes.json()).product_id, 'prod_1688_1')

  // 唤起桌面采集箱
  const openRes = await fetch(`${base}/bridge/open-library`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: EXT_A, 'X-Extension-Bridge-Token': token },
    body: '{}',
  })
  assert.equal(openRes.status, 200)
  assert.equal(libraryOpened, 1)

  // 桌面端未登录时应明确提示未登录而不向后端发写请求
  session.clear()
  const beforeCount = upstreamRequests.length
  const unloggedPush = await fetch(`${base}/bridge/collect-snapshot`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: EXT_A, 'X-Extension-Bridge-Token': token },
    body: JSON.stringify({
      source_url: 'https://detail.1688.com/offer/8899001122.html',
      platform: '1688',
      html: '<html></html>',
    }),
  })
  assert.equal(unloggedPush.status, 401)
  assert.equal((await unloggedPush.json()).error_code, 'DESKTOP_UNAUTHENTICATED')
  assert.equal(upstreamRequests.length, beforeCount)

  // 重启桌面桥接实例后，已保存配对密钥继续有效
  bridge.stop()
  const restarted = createExtensionBridge({
    backendBaseUrl,
    session,
    port: 0,
    storageFile,
    confirmPairing: async () => { throw new Error('不应再次弹窗') },
  })
  const { port: port2 } = await restarted.start()
  t.after(() => restarted.stop())
  const health2 = await fetch(`http://127.0.0.1:${port2}/bridge/health`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: EXT_A, 'X-Extension-Bridge-Token': token },
    body: '{}',
  })
  assert.equal(health2.status, 200)
  assert.equal((await health2.json()).paired, true)
})
