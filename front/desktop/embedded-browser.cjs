// 浏览器仅由本机执行器通过私有管道操作，不向网页开放 IPC、调试端口或 ERP 登录凭据。
const { createHash, randomUUID } = require('node:crypto')
const fs = require('node:fs')
const path = require('node:path')

const { openLoginEntry } = require('./verification/login-entry.cjs')
const { panelExpression } = require('./verification/login-panel.cjs')

const CANVAS_IDLE_MS = 5 * 60 * 1000
const RECOVER_PROBE_COOLDOWN_MS = 2500
const RECOVER_PROBE_TIMEOUT_MS = 15000
const STALLED_BLANK_GRACE_MS = 2500
const GOOGLE_AUTH_COOKIE_NAMES = new Set(['SID', 'SAPISID', '__Secure-1PSID', '__Secure-3PSID', 'HSID', 'SSID'])
// 已有账号重新登录时 Google 常复用旧 SID，仅刷新 SIDCC/SIDTS/OSID/LSID 等会话轮换 Cookie。
const GOOGLE_SESSION_SIGNAL_COOKIE_NAMES = new Set([
  ...GOOGLE_AUTH_COOKIE_NAMES,
  'SIDCC', '__Secure-1PSIDCC', '__Secure-3PSIDCC',
  '__Secure-1PSIDTS', '__Secure-3PSIDTS',
  'APISID', '__Secure-1PAPISID', '__Secure-3PAPISID',
  'OSID', '__Secure-OSID',
  'LSID', '__Host-1PLSID', '__Host-3PLSID',
])
const PROFILE_PATTERN = /^[A-Za-z0-9._-]{1,80}$/
const GOOGLE_REGIONAL_TLDS = new Set([
  'com.hk', 'com.tw', 'com.sg', 'com.au', 'com.br', 'com.mx', 'com.ar', 'com.my', 'com.ph', 'com.vn', 'com.tr', 'com.ua',
  'co.jp', 'co.uk', 'co.kr', 'co.in', 'co.id', 'co.th', 'co.nz', 'co.za', 'co.il',
  'cn', 'de', 'fr', 'ca', 'it', 'es', 'nl', 'ru', 'pl', 'se', 'ch', 'at', 'be', 'pt', 'ie', 'dk', 'no', 'fi', 'cz', 'gr', 'hu', 'ro',
])

const domains = {
  '1688': ['1688.com', 'taobao.com', 'tmall.com', 'alibaba.com', 'alipay.com'],
  gemini: ['google.com'],
}

function isAllowedGeminiHost(hostname) {
  const host = String(hostname || '').toLowerCase()
  if (host === 'google.com' || host.endsWith('.google.com')) return true
  if (host === 'accounts.youtube.com') return true
  const match = host.match(/^(?:accounts|www|consent)\.google\.([a-z]{2}(?:\.[a-z]{2})?|[a-z]{3}\.[a-z]{2})$/)
  return Boolean(match && GOOGLE_REGIONAL_TLDS.has(match[1]))
}

function isGoogleAuthHost(hostname) {
  const host = String(hostname || '').toLowerCase()
  if (host === 'accounts.google.com' || host === 'accounts.youtube.com' || host === 'gds.google.com' || host === 'consent.google.com') return true
  const match = host.match(/^(?:accounts|consent)\.google\.([a-z]{2}(?:\.[a-z]{2})?|[a-z]{3}\.[a-z]{2})$/)
  return Boolean(match && GOOGLE_REGIONAL_TLDS.has(match[1]))
}

function isRecoverableGoogleHost(hostname) {
  const host = String(hostname || '').toLowerCase()
  return isGoogleAuthHost(host) || host === 'myaccount.google.com' || host === 'www.google.com' || host === 'google.com'
}

function isGoogleRestrictionPath(parsed) {
  if (!parsed) return false
  const host = String(parsed.hostname || '').toLowerCase()
  const pathname = String(parsed.pathname || '')
  return host === 'myaccount.google.com' && /^\/restrictions(?:\/|$)/i.test(pathname)
}

function isGooglePostLoginRedirectPath(parsed) {
  if (!parsed || isGoogleRestrictionPath(parsed)) return false
  const host = String(parsed.hostname || '').toLowerCase()
  const pathname = String(parsed.pathname || '')
  if (host === 'myaccount.google.com' || host === 'www.google.com' || host === 'google.com') return true
  if (host === 'accounts.youtube.com') return true
  if (isGoogleAuthHost(host)) {
    return /^\/(?:CheckCookie|SetSID|accounts\/SetSID|accounts\/SetOSID|RotateCookiesPage|MergeSession|InteractiveLogin)\b/i.test(pathname)
  }
  return false
}

function safeUrl(address) {
  try { return new URL(address) } catch { return null }
}

function safeOriginPath(address) {
  const parsed = safeUrl(address)
  return parsed ? `${parsed.origin}${parsed.pathname}` : String(address || '').slice(0, 120)
}

function allowedNavigation(kind, address) {
  try {
    const url = new URL(address)
    if (!['https:', ...(kind === '1688' ? ['http:'] : [])].includes(url.protocol) ||
        url.username || url.password || url.port) return false
    if (kind === 'gemini') return isAllowedGeminiHost(url.hostname)
    return domains[kind].some(host => url.hostname === host || url.hostname.endsWith('.' + host))
  } catch { return false }
}

function createEmbeddedBrowser({ BaseWindow, WebContentsView, session, parent, account, layoutVerificationWindow, development = false, accountsFile = '', canvasIdleMs = CANVAS_IDLE_MS, log = () => {} }) {
  let generation = 0
  const pages = new Map()
  const stores = new Set()
  const memoryRegistry = new Map()
  const pendingPartitionClears = new Set()
  const clearingPartitions = new Map()
  const openingKeys = new Map()
  let registryQueue = Promise.resolve()
  const commands = new Set(['Runtime.enable', 'Page.enable', 'Runtime.evaluate', 'Page.getFrameTree',
    'Target.setAutoAttach'])

  function withRegistryLock(task) {
    const run = registryQueue.then(task, task)
    registryQueue = run.catch(() => {})
    return run
  }

  function ownerHash(owner) {
    return createHash('sha256').update(String(owner)).digest('hex')
  }

  function partitionKey(owner, kind, profile = '') {
    return createHash('sha256').update(JSON.stringify([owner, kind, profile])).digest('hex')
  }

  function readRegistryState() {
    if (!accountsFile) return { ok: true, data: Object.fromEntries(memoryRegistry) }
    try {
      if (!fs.existsSync(accountsFile)) return { ok: true, data: {} }
      const parsed = JSON.parse(fs.readFileSync(accountsFile, 'utf8'))
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        log('gemini accounts registry invalid format; preserving existing file')
        return { ok: false, data: {}, error: new Error('Google 账号配置文件格式损坏。') }
      }
      return { ok: true, data: parsed }
    } catch (error) {
      log(`gemini accounts registry read failed: ${error?.code || error?.message || 'unknown'}`)
      return { ok: false, data: {}, error }
    }
  }

  function readAllRegistriesStrict() {
    const state = readRegistryState()
    if (!state.ok) {
      throw new Error('无法读取 Google 账号配置文件，已保留原文件未覆盖，请稍后重试或检查文件完整性。')
    }
    return state.data
  }

  function writeAllRegistries(all) {
    if (!accountsFile) {
      memoryRegistry.clear()
      for (const [k, v] of Object.entries(all)) memoryRegistry.set(k, v)
      return
    }
    fs.mkdirSync(path.dirname(accountsFile), { recursive: true, mode: 0o700 })
    const temporary = `${accountsFile}.${randomUUID()}.tmp`
    try {
      fs.writeFileSync(temporary, JSON.stringify(all, null, 2), { mode: 0o600 })
      fs.renameSync(temporary, accountsFile)
    } catch (error) {
      try { fs.rmSync(temporary, { force: true }) } catch { /* 清理失败时仍应上报原始写入错误。 */ }
      throw error
    }
  }

  function safeNormalizeRows(rawRows) {
    if (!Array.isArray(rawRows)) return []
    const rows = []
    for (const raw of rawRows) {
      try { rows.push(normalizeAccountRow(raw)) } catch { continue }
    }
    return rows
  }

  function normalizeAccountRow(raw) {
    const profile = String(raw?.profile || raw?.id || '').trim()
    if (!PROFILE_PATTERN.test(profile)) throw new Error('Google 账号会话标识无效。')
    const status = ['signed_in', 'login_required', 'restricted', 'rate_limited', 'signed_out', 'unknown'].includes(raw?.status)
      ? raw.status : 'unknown'
    return {
      id: profile,
      profile,
      email: String(raw?.email || '').trim().slice(0, 200),
      name: String(raw?.name || '').trim().slice(0, 120),
      enabled: raw?.enabled !== false,
      status,
      last_checked_at: String(raw?.last_checked_at || '').trim().slice(0, 64),
      last_error: String(raw?.last_error || '').trim().slice(0, 500),
    }
  }

  async function hasGoogleAuthCookies(store) {
    if (!store?.cookies?.get) return null
    try {
      const cookies = await store.cookies.get({ domain: 'google.com' })
      if (!Array.isArray(cookies)) return null
      return cookies.some(cookie => GOOGLE_AUTH_COOKIE_NAMES.has(cookie.name) && Boolean(cookie.value))
    } catch { return null }
  }

  async function googleAuthCookieSignature(store) {
    if (!store?.cookies?.get) return null
    try {
      const cookies = await store.cookies.get({ domain: 'google.com' })
      if (!Array.isArray(cookies)) return null
      const pairs = cookies
        .filter(cookie => GOOGLE_SESSION_SIGNAL_COOKIE_NAMES.has(cookie.name) && Boolean(cookie.value))
        .map(cookie => `${cookie.domain || ''}|${cookie.name}=${cookie.value}`)
        .sort()
      if (!pairs.length) return ''
      return createHash('sha256').update(pairs.join('\n')).digest('hex')
    } catch { return null }
  }

  function detachDebugger(page) {
    const control = page.contents?.debugger
    if (control?.isAttached?.()) {
      if (page.debuggerListener) control.removeListener('message', page.debuggerListener)
      control.detach()
    }
  }

  function isProfileBusy(owner, profile) {
    const key = partitionKey(owner, 'gemini', profile)
    if ((openingKeys.get(key) || 0) > 0) return true
    return [...pages.values()].some(page =>
      page.owner === owner && page.kind === 'gemini' && page.key === key &&
      page.callIds && page.callIds.size > 0 && !page.idleTimer
    )
  }

  function clearPartitionByKey(key) {
    const existing = clearingPartitions.get(key)
    if (existing) return existing
    pendingPartitionClears.delete(key)
    let settled = false
    const task = (async () => {
      try {
        const store = session.fromPartition('persist:erp-browser-' + key)
        if (store?.clearStorageData) await store.clearStorageData()
        if (store?.clearCache) await store.clearCache()
        if (store?.clearAuthCache) await store.clearAuthCache()
        if (store) await persist(store)
      } finally {
        settled = true
        clearingPartitions.delete(key)
      }
    })()
    if (!settled) clearingPartitions.set(key, task)
    return task
  }

  function markProfileForClearWhenIdle(owner, profile) {
    const key = partitionKey(owner, 'gemini', profile)
    let hasActive = (openingKeys.get(key) || 0) > 0
    for (const page of [...pages.values()]) {
      if (page.owner === owner && page.kind === 'gemini' && page.key === key) {
        if (page.callIds && page.callIds.size > 0 && !page.idleTimer) {
          page.retiring = true
          hasActive = true
        } else {
          close(page)
        }
      }
    }
    if (hasActive) {
      pendingPartitionClears.add(key)
      return false
    }
    return true
  }

  async function clearProfilePartition(owner, profile) {
    const key = partitionKey(owner, 'gemini', profile)
    if (clearingPartitions.has(key)) throw new Error('该 Google 账号正在清理登录态，请稍后重试。')
    for (const page of [...pages.values()]) {
      if (page.owner === owner && page.kind === 'gemini' && page.key === key) close(page)
    }
    await clearPartitionByKey(key)
  }

  async function listCanvasAccounts(owner) {
    const hash = ownerHash(owner)
    const initial = readRegistryState()
    if (!initial.ok) {
      return { owner_hash: hash, accounts: [] }
    }
    let entry = initial.data[hash]
    if (!entry || !Array.isArray(entry.accounts)) {
      // 自动承接旧版本已登录的默认 canvas 分区，老用户升级后不丢登录态；写回前加锁重读避免覆盖并发写入。
      const legacyStore = session.fromPartition('persist:erp-browser-' + partitionKey(owner, 'gemini', 'canvas'))
      const hasLegacy = await hasGoogleAuthCookies(legacyStore)
      entry = await withRegistryLock(() => {
        const latest = readRegistryState()
        if (!latest.ok) return { accounts: [] }
        const existing = latest.data[hash]
        if (existing && Array.isArray(existing.accounts)) return existing
        const seeded = hasLegacy === true
          ? [normalizeAccountRow({ id: 'canvas', profile: 'canvas', status: 'unknown', enabled: true })]
          : []
        const nextEntry = { accounts: seeded }
        if (seeded.length) {
          latest.data[hash] = nextEntry
          writeAllRegistries(latest.data)
        }
        return nextEntry
      })
    }
    const result = []
    for (const row of safeNormalizeRows(entry.accounts)) {
      const key = partitionKey(owner, 'gemini', row.profile)
      const store = session.fromPartition('persist:erp-browser-' + key)
      const hasCookies = await hasGoogleAuthCookies(store)
      const status = hasCookies === false && (row.status === 'signed_in' || row.status === 'rate_limited')
        ? 'signed_out'
        : row.status
      // 只报告当前仍可复用的预览。定时释放后自动回到待启动，不写入账号档案。
      const cached = [...pages.values()].some(page =>
        page.owner === owner && page.key === key && page.idleTimer && !page.retiring && !page.contents.isDestroyed()
      )
      result.push({ ...row, status, busy: isProfileBusy(owner, row.profile), preview_cached: cached })
    }
    return { owner_hash: hash, accounts: result }
  }

  async function upsertCanvasAccount(owner, data) {
    const hash = ownerHash(owner)
    const mutation = await withRegistryLock(() => {
      const all = readAllRegistriesStrict()
      const current = safeNormalizeRows(all[hash]?.accounts)
      const targetProfile = String(data?.profile || data?.id || '').trim()
      if (!PROFILE_PATTERN.test(targetProfile)) throw new Error('Google 账号会话标识无效。')
      const existing = current.find(item => item.profile === targetProfile)
      if (data?.only_if_exists && !existing) {
        return { skipped: true, next: null, duplicateProfiles: [] }
      }
      const nextEmail = String(data?.email || '').trim()
      const emailChanged = Boolean(
        existing?.email && nextEmail && existing.email.toLowerCase() !== nextEmail.toLowerCase()
      )
      const next = normalizeAccountRow({
        ...existing,
        ...data,
        ...(emailChanged && !String(data?.name || '').trim() ? { name: '' } : {}),
        enabled: data.enabled !== undefined ? Boolean(data.enabled) : (existing ? existing.enabled : true),
      })
      const duplicateProfiles = []
      const updated = []
      let inserted = false
      for (const item of current) {
        if (item.profile === next.profile) {
          updated.push(next)
          inserted = true
        } else if (next.email && item.email && item.email.toLowerCase() === next.email.toLowerCase()) {
          // 同一 Google 邮箱在新建会话中重新登录时，合并旧重复槽位并清理旧分区。
          next.enabled = item.enabled
          duplicateProfiles.push(item.profile)
        } else {
          updated.push(item)
        }
      }
      if (!inserted) updated.push(next)
      all[hash] = { accounts: updated }
      writeAllRegistries(all)
      return { skipped: false, next, duplicateProfiles }
    })
    if (mutation.skipped) {
      return { account: null, removed_profiles: [], ...(await listCanvasAccounts(owner)) }
    }
    for (const duplicate of mutation.duplicateProfiles) {
      if (markProfileForClearWhenIdle(owner, duplicate)) {
        await clearPartitionByKey(partitionKey(owner, 'gemini', duplicate)).catch(() => {})
      }
    }
    return { account: mutation.next, removed_profiles: mutation.duplicateProfiles, ...(await listCanvasAccounts(owner)) }
  }

  async function logoutCanvasAccount(owner, data) {
    const profile = String(data?.profile || '').trim()
    if (!PROFILE_PATTERN.test(profile)) throw new Error('Google 账号会话标识无效。')
    readAllRegistriesStrict()
    if (isProfileBusy(owner, profile)) throw new Error('该 Google 账号正在执行修图任务，请等待完成后再取消登录。')
    await clearProfilePartition(owner, profile)
    const hash = ownerHash(owner)
    await withRegistryLock(() => {
      const all = readAllRegistriesStrict()
      const current = Array.isArray(all[hash]?.accounts) ? all[hash].accounts : []
      all[hash] = { accounts: current.filter(item => String(item?.profile || item?.id || '') !== profile) }
      writeAllRegistries(all)
    })
    return listCanvasAccounts(owner)
  }

  async function setCanvasAccountEnabled(owner, data) {
    const profile = String(data?.profile || '').trim()
    if (!PROFILE_PATTERN.test(profile)) throw new Error('Google 账号会话标识无效。')
    const hash = ownerHash(owner)
    await withRegistryLock(() => {
      const all = readAllRegistriesStrict()
      const current = safeNormalizeRows(all[hash]?.accounts)
      const target = current.find(item => item.profile === profile)
      if (!target) throw new Error('未找到对应的 Google 账号。')
      target.enabled = Boolean(data?.enabled)
      all[hash] = { accounts: current }
      writeAllRegistries(all)
    })
    return listCanvasAccounts(owner)
  }
  function close(page) {
    if (!pages.delete(page.id)) return
    page.closing = true
    clearTimeout(page.idleTimer)
    detachDebugger(page)
    for (const popup of page.popups) if (!popup.isDestroyed()) popup.destroy()
    if (page.window && !page.window.isDestroyed()) page.window.destroy()
    if (!page.contents.isDestroyed()) page.contents.close()
    if (page.kind === 'gemini' && pendingPartitionClears.has(page.key)) {
      const stillOpen = (openingKeys.get(page.key) || 0) > 0 ||
        [...pages.values()].some(other => other.kind === 'gemini' && other.key === page.key)
      if (!stillOpen) void clearPartitionByKey(page.key).catch(() => {})
    }
  }

  function protect(contents, page) {
    function check(event) {
      const targetUrl = event.url || ''
      if (!allowedNavigation(page.kind, targetUrl)) {
        event.preventDefault()
        if (page.kind === 'gemini' && contents === page.contents) {
          page.loginNavigationInterrupted = true
          log(`gemini blocked navigation: ${safeOriginPath(targetUrl)}`)
        }
        return
      }
      if (page.kind === 'gemini' && contents === page.contents) {
        const parsed = safeUrl(targetUrl)
        if (parsed && isRecoverableGoogleHost(parsed.hostname)) detachDebugger(page)
      }
    }
    let visitedLogin = false
    contents.on('did-navigate', (_event, address) => {
      const parsed = safeUrl(address)
      if (page.kind === '1688' && parsed && /^(login|passport)\./.test(parsed.hostname)) {
        visitedLogin = true
        page.visitedLogin = true
      }
      if (page.kind === 'gemini' && contents === page.contents) {
        page.lastNavigationAt = Date.now()
        page.lastFinishLoadAt = 0
        page.lastStalledProbeUrl = ''
        if (parsed && isRecoverableGoogleHost(parsed.hostname)) detachDebugger(page)
        if (page.windowReason === 'LOGIN' || (parsed && isRecoverableGoogleHost(parsed.hostname))) {
          log(`gemini[${page.profile || 'canvas'}] did-navigate: ${safeOriginPath(address)}`)
        }
      }
    })
    if (page.kind === 'gemini' && contents === page.contents) {
      contents.on('did-navigate-in-page', (_event, address, isMainFrame) => {
        if (isMainFrame === false) return
        const now = Date.now()
        page.lastNavigationAt = now
        page.lastFinishLoadAt = now
        page.lastStalledProbeUrl = ''
        if (page.windowReason === 'LOGIN') {
          log(`gemini[${page.profile || 'canvas'}] did-navigate-in-page: ${safeOriginPath(address)}`)
        }
      })
      contents.on('did-finish-load', () => {
        page.lastFinishLoadAt = Date.now()
      })
      contents.on('did-fail-load', (_event, errorCode, errorDescription, validatedURL, isMainFrame) => {
        if (isMainFrame === false) return
        if (errorCode === -3 && page.programmaticNavigation) return
        page.loginNavigationInterrupted = true
        log(`gemini[${page.profile || 'canvas'}] did-fail-load (${errorCode} ${errorDescription || 'unknown'}): ${safeOriginPath(validatedURL)}`)
      })
      contents.on('render-process-gone', (_event, details) => {
        page.loginNavigationInterrupted = true
        log(`gemini render-process-gone: ${details?.reason || 'unknown'}`)
      })
    }
    contents.on('will-navigate', check)
    contents.on('will-redirect', event => {
      if (event.isMainFrame) check(event)
    })
    if (page.kind === '1688' && contents !== page.contents)
      contents.once('destroyed', () => { if (visitedLogin) page.loginPopupClosed = true })
    contents.setWindowOpenHandler(({ url }) => {
      if (!page.window?.isVisible() || !allowedNavigation(page.kind, url)) return { action: 'deny' }
      return { action: 'allow', overrideBrowserWindowOptions: { parent: page.window,
        webPreferences: { session: page.store, sandbox: true, nodeIntegration: false, contextIsolation: true } } }
    })
    contents.on('did-create-window', popup => {
      page.popups.add(popup)
      protect(popup.webContents, page)
      popup.once('closed', () => page.popups.delete(popup))
    })
  }

  async function navigate(page, url) {
    const contents = page.contents
    const parsedTarget = safeUrl(url)
    if (page.kind === 'gemini' && parsedTarget && isGoogleAuthHost(parsedTarget.hostname)) {
      detachDebugger(page)
      page.loginNavigationInterrupted = false
      const sig = await googleAuthCookieSignature(page.store)
      if (sig !== null) page.loginCookieBaseline = sig
    }
    page.programmaticNavigation = true
    let domReady
    const interactive = new Promise(resolve => { domReady = resolve })
    contents.once('dom-ready', domReady)
    let loadPromise
    try {
      // 人工验证出现时，页面内的资源仍可能在等待，业务层继续检查原文档。
      loadPromise = Promise.resolve(contents.loadURL(url))
      await Promise.race([interactive, loadPromise])
    } catch (error) {
      const redirected = (error.code === 'ERR_ABORTED' || error.errno === -3) &&
        pages.has(page.id) && (contents.isLoadingMainFrame?.() || allowedNavigation(page.kind, contents.getURL()))
      if (!redirected) throw error
    } finally {
      loadPromise?.catch(() => {})
      page.programmaticNavigation = false
      contents.removeListener('dom-ready', domReady)
    }
  }

  async function open(data, owner, call) {
    const { kind, url, initial_url: initialUrl = '', show: showImmediately = false, profile = '', proxy = '' } = data
    const targetUrl = initialUrl || url
    const fresh = Boolean(showImmediately || initialUrl || data.fresh)
    if (!domains[kind] || !allowedNavigation(kind, url) || !allowedNavigation(kind, targetUrl)) {
      throw new Error('此网址不属于指定的内置浏览服务。')
    }
    const key = partitionKey(owner, kind, profile)
    if (kind === 'gemini' && (clearingPartitions.has(key) || pendingPartitionClears.has(key))) {
      throw new Error('该 Google 账号正在清理登录态，请稍后重试。')
    }
    for (const previous of pages.values()) {
      if (previous.inspecting && previous.key === key) close(previous)
    }
    if (kind === 'gemini') {
      const allowShared = data.share !== false && !fresh
      const matching = [...pages.values()].filter(
        page => page.kind === 'gemini' && !page.inspecting && !page.retiring && page.key === key
      )
      const reusable = matching.find(page =>
        !fresh && page.url === url && page.proxy === proxy &&
        (Boolean(page.idleTimer) || (allowShared && page.callIds && page.callIds.size > 0))
      )
      if (reusable && pages.has(reusable.id) && call.active() && account() === owner) {
        if (reusable.idleTimer) {
          clearTimeout(reusable.idleTimer)
          reusable.idleTimer = null
        }
        reusable.callIds.add(call.id)
        return reusable.id
      }
      for (const existing of matching) {
        if (fresh || existing.url !== url || existing.proxy !== proxy) {
          if (existing.idleTimer) close(existing)
          else existing.retiring = true
        }
      }
    }
    const trackedOpening = kind === 'gemini'
    if (trackedOpening) openingKeys.set(key, (openingKeys.get(key) || 0) + 1)
    let page
    let contents
    try {
      const store = session.fromPartition('persist:erp-browser-' + key)
      if (kind === 'gemini' && !stores.has(store)) {
        store.webRequest.onErrorOccurred(details => {
          if (details.resourceType !== 'mainFrame') return
          const currentPage = [...pages.values()].find(item => item.contents.id === details.webContentsId)
          if (currentPage?.kind !== 'gemini') return
          if (details.error === 'net::ERR_ABORTED') {
            if (!currentPage.programmaticNavigation) {
              currentPage.loginNavigationInterrupted = true
              log(`gemini[${currentPage.profile || 'canvas'}] mainFrame ERR_ABORTED: ${safeOriginPath(details.url)}`)
            }
          } else if (details.error) {
            log(`gemini[${currentPage.profile || 'canvas'}] mainFrame error ${details.error}: ${safeOriginPath(details.url)}`)
          }
        })
      }
      stores.add(store)
      const allowGeminiPermission = (permission, origin) =>
        kind === 'gemini' &&
        (permission === 'storage-access' || permission === 'top-level-storage-access') &&
        Boolean(origin) && allowedNavigation('gemini', origin)
      store.setPermissionRequestHandler((requestContents, permission, callback, details) => {
        const origin = details?.requestingUrl || requestContents?.getURL?.() || ''
        callback(allowGeminiPermission(permission, origin))
      })
      store.setPermissionCheckHandler((_contents, permission, requestingOrigin) =>
        allowGeminiPermission(permission, requestingOrigin))
      await store.setProxy(proxy ? { mode: 'fixed_servers', proxyRules: proxy } : { mode: 'system' })
      if (!call.active() || account() !== owner) throw new Error('ERP 登录会话已切换。')
      if (kind === 'gemini' && (clearingPartitions.has(key) || pendingPartitionClears.has(key))) {
        throw new Error('该 Google 账号正在清理登录态，请稍后重试。')
      }
      const view = new WebContentsView({ webPreferences: { session: store, sandbox: true,
        contextIsolation: true, nodeIntegration: false, backgroundThrottling: false } })
      view.setBounds({ x: 0, y: 0, width: 1100, height: 800 })
      contents = view.webContents
      const loginCookieBaseline = kind === 'gemini' ? await googleAuthCookieSignature(store) : null
      if (!call.active() || account() !== owner) {
        if (!contents.isDestroyed()) contents.close()
        throw new Error('ERP 登录会话已切换。')
      }
      if (kind === 'gemini' && (clearingPartitions.has(key) || pendingPartitionClears.has(key))) {
        if (!contents.isDestroyed()) contents.close()
        throw new Error('该 Google 账号正在清理登录态，请稍后重试。')
      }
      page = {
        owner, kind, key, profile, proxy, url,
        callId: kind === 'gemini' ? null : call.id,
        callIds: kind === 'gemini' ? new Set([call.id]) : null,
        retiring: false,
        closing: false,
        windowReason: '',
        id: randomUUID(), contents, store, view,
        events: [], popups: new Set(), loginCookieBaseline, lastRecoverProbeAt: 0,
        openedAt: Date.now(), lastNavigationAt: Date.now(), lastFinishLoadAt: 0,
        lastStalledProbeUrl: '', lastBlankCheckFinishAt: 0,
      }
      pages.set(page.id, page)
    } finally {
      if (trackedOpening) {
        const remaining = (openingKeys.get(key) || 1) - 1
        if (remaining > 0) openingKeys.set(key, remaining)
        else {
          openingKeys.delete(key)
          if (pendingPartitionClears.has(key) && ![...pages.values()].some(other => other.kind === 'gemini' && other.key === key)) {
            void clearPartitionByKey(key).catch(() => {})
          }
        }
      }
    }
    contents.once('destroyed', () => close(page))
    protect(contents, page)
    try {
      if (development || showImmediately) show(page, showImmediately ? 'LOGIN' : 'BROWSING')
      // 恢复时让预览在完整窗口布局下加载，窗口保持隐藏，不抢占用户焦点。
      else if (kind === 'gemini' && fresh) attachWindow(page, 'BROWSING')
      try {
        await navigate(page, targetUrl)
      } catch (firstError) {
        if (!showImmediately || !pages.has(page.id) || !call.active() || account() !== owner) throw firstError
        await new Promise(resolve => setTimeout(resolve, 600))
        await navigate(page, targetUrl)
      }
      return page.id
    } catch (error) {
      if (!development) close(page)
      if (kind === 'gemini' && showImmediately) {
        const detail = String(error?.message || error || '').trim()
        throw new Error(`无法打开 Google 登录页（${detail || '网络连接中断'}），请检查本机浏览器代理设置与网络连接。`)
      }
      throw error
    }
  }

  async function readAsset(page, data) {
    const url = new URL(data.url)
    const limit = data.limit
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
        !Number.isSafeInteger(limit) || limit <= 0 || limit > 20 * 1024 * 1024)
      throw new Error('采集资源地址或大小无效。')
    const response = await page.store.fetch(url.href, {
      referrer: page.contents.getURL(), credentials: 'include',
      signal: AbortSignal.timeout(30000),
    })
    if (!response.ok || !response.body) throw new Error(`采集资源请求失败（HTTP ${response.status}）。`)
    let size = 0
    const chunks = []
    for await (const chunk of response.body) {
      size += chunk.length
      if (size > limit) throw new Error('采集资源超过大小上限。')
      chunks.push(chunk)
    }
    return { data: Buffer.concat(chunks).toString('base64'), mime: response.headers.get('content-type')?.split(';')[0] || '' }
  }

  function attachWindow(page, reason) {
    const labels = { BROWSING: page.kind === 'gemini' ? 'Gemini' : '1688', CANVAS_PREVIEW: '请打开 Canvas 应用预览', CANVAS_CONNECTION: '正在等待 Canvas 修图通道' }
    page.windowReason = reason || 'LOGIN'
    page.windowLabel = labels[reason] || '登录与验证'
    if (!page.window) {
      const win = new BaseWindow({ parent: parent(), width: 1100, height: 800, show: false,
        title: page.kind === 'gemini' ? 'Gemini 登录与验证' : '1688 登录与验证' })
      page.window = win
      win.contentView.addChildView(page.view)
      function resize() {
        const [width, height] = win.getContentSize()
        page.view.setBounds({ x: 0, y: 0, width, height })
      }
      if (layoutVerificationWindow && page.kind === '1688') layoutVerificationWindow(win, page.view)
      else {
        resize()
        win.on('resize', resize)
      }
      win.on('close', event => {
        if (page.closing) return
        const currentParsed = safeUrl(page.contents.getURL() || '')
        const onGoogleAuth = Boolean(currentParsed && isGoogleAuthHost(currentParsed.hostname))
        const interactiveLogin = page.windowReason === 'LOGIN' || onGoogleAuth
        // 后台 Canvas 窗口手动点关闭时改为安全隐藏，不中断在飞生图或销毁热页面；登录态窗口仍正常关闭。
        if (page.kind === 'gemini' && !interactiveLogin && !page.inspecting) {
          event.preventDefault()
          win.hide()
        }
      })
      win.on('closed', () => {
        if (page.kind === 'gemini' && !page.closing && page.windowReason === 'LOGIN') {
          log(`gemini login window closed at: ${safeOriginPath(page.contents.getURL())}`)
        }
        page.window = null
        close(page)
      })
      page.contents.on('did-navigate', (_event, url) => {
        const parsed = safeUrl(url)
        if (!win.isDestroyed() && parsed) win.setTitle(page.windowLabel + ' · ' + parsed.origin)
      })
    }
    const currentParsed = safeUrl(page.contents.getURL() || page.url)
    if (currentParsed) page.window.setTitle(page.windowLabel + ' · ' + currentParsed.origin)
  }

  function show(page, reason) {
    attachWindow(page, reason)
    if (!page.window.isVisible()) {
      if (page.kind === 'gemini' && reason === 'BROWSING' && typeof page.window.showInactive === 'function') {
        page.window.showInactive()
      } else {
        page.window.show()
        page.view.webContents.focus()
      }
    }
  }

  async function evaluateProbeSignedIn(probe, expression, deadline) {
    try {
      await probe.loadURL('https://gemini.google.com/app')
    } catch (error) {
      const redirected = (error?.code === 'ERR_ABORTED' || error?.errno === -3) &&
        !probe.isDestroyed() && (probe.isLoadingMainFrame?.() || allowedNavigation('gemini', probe.getURL()))
      if (!redirected) throw error
    }
    while (!probe.isDestroyed() && Date.now() < deadline) {
      let state
      try {
        state = await probe.executeJavaScript(expression)
      } catch {
        state = null
      }
      if (state?.signedIn) return state
      // 明确返回 loginRequired，或测试替身直接返回非加载态时不再等待 SPA 水合。
      if (state?.loginRequired === true) return state
      if (state && typeof state === 'object' && state.signedIn === false && state.loginRequired === undefined) return state
      await new Promise(resolve => setTimeout(resolve, 350))
    }
    return null
  }

  async function isBlankDocument(contents) {
    if (typeof contents?.executeJavaScript !== 'function') return false
    try {
      return await contents.executeJavaScript(`(() => {
        if (document.readyState !== 'complete') return false;
        if ((document.body?.innerText || '').trim()) return false;
        return ![...document.querySelectorAll('input:not([type="hidden"]),button,[role="button"],a[href],iframe,canvas,svg')].some(el => {
          const rect = el.getBoundingClientRect();
          return rect.width >= 16 && rect.height >= 16;
        });
      })()`) === true
    } catch {
      return false
    }
  }

  async function recoverLogin(page, expression, call) {
    const currentUrl = page.contents.getURL() || ''
    const currentParsed = safeUrl(currentUrl)
    const currentHost = currentParsed?.hostname?.toLowerCase() || ''
    const onBlankUrl = !currentUrl || currentUrl === 'about:blank'
    const onRecoverableHost = isRecoverableGoogleHost(currentHost) || onBlankUrl
    if (page.recoveringLogin || !onRecoverableHost) return false
    const interrupted = Boolean(page.loginNavigationInterrupted)
    let triggerReason = interrupted ? 'interrupted' : ''
    let currentSig = null
    let blankCheckFinishAt = 0
    if (!interrupted && Date.now() - (page.lastRecoverProbeAt || 0) >= RECOVER_PROBE_COOLDOWN_MS) {
      currentSig = await googleAuthCookieSignature(page.store)
      const cookiesChanged = Boolean(currentSig) &&
        page.loginCookieBaseline !== null &&
        page.loginCookieBaseline !== undefined &&
        currentSig !== page.loginCookieBaseline
      if (cookiesChanged) {
        triggerReason = 'cookies'
      } else if (!page.contents.isLoadingMainFrame?.()) {
        const now = Date.now()
        const authCookiesPresent = await hasGoogleAuthCookies(page.store) === true
        if (authCookiesPresent) {
          const settledSince = page.lastNavigationAt || page.openedAt || 0
          const stalledRedirect = (onBlankUrl || isGooglePostLoginRedirectPath(currentParsed)) &&
            page.lastStalledProbeUrl !== currentUrl &&
            now - settledSince >= STALLED_BLANK_GRACE_MS
          if (stalledRedirect) {
            triggerReason = 'stalled'
          } else if (
            isGoogleAuthHost(currentHost) &&
            page.lastFinishLoadAt > 0 &&
            page.lastBlankCheckFinishAt !== page.lastFinishLoadAt &&
            now - page.lastFinishLoadAt >= STALLED_BLANK_GRACE_MS
          ) {
            blankCheckFinishAt = page.lastFinishLoadAt
            page.lastBlankCheckFinishAt = blankCheckFinishAt
            if (await isBlankDocument(page.contents)) {
              triggerReason = 'blank'
            }
          }
        }
      }
    }
    if (!triggerReason || page.recoveringLogin || !pages.has(page.id) || page.contents.isDestroyed()) return false
    page.loginNavigationInterrupted = false
    page.recoveringLogin = true
    page.lastRecoverProbeAt = Date.now()
    // 提交可能已生效；用同一会话读取 Gemini，避免重发验证码表单。
    const probeView = new WebContentsView({ webPreferences: { session: page.store, sandbox: true,
      contextIsolation: true, nodeIntegration: false, backgroundThrottling: false } })
    const probe = probeView.webContents
    const check = event => { if (!allowedNavigation('gemini', event.url)) event.preventDefault() }
    probe.on('will-navigate', check)
    probe.on('will-redirect', event => { if (event.isMainFrame) check(event) })
    probe.setWindowOpenHandler(() => ({ action: 'deny' }))
    let timer, probeWindow
    try {
      if (development) {
        probeWindow = new BaseWindow({ parent: page.window, width: 850, height: 600, show: false, title: 'Gemini 登录状态检查' })
        probeWindow.contentView.addChildView(probeView)
        const fit = () => {
          const [width, height] = probeWindow.getContentSize()
          probeView.setBounds({ x: 0, y: 0, width, height })
        }
        fit()
        probeWindow.on('resize', fit)
        probeWindow.once('closed', () => { if (!probe.isDestroyed()) probe.close() })
        probeWindow.showInactive()
      }
      const deadline = Date.now() + RECOVER_PROBE_TIMEOUT_MS
      const state = await Promise.race([
        evaluateProbeSignedIn(probe, expression, deadline),
        new Promise(resolve => { timer = setTimeout(() => resolve(null), RECOVER_PROBE_TIMEOUT_MS) }),
      ])
      if (!state?.signedIn || !call.active() || account() !== page.owner || !pages.has(page.id)) {
        if (state && !state.signedIn) {
          if (triggerReason === 'cookies' && currentSig !== null) page.loginCookieBaseline = currentSig
          if (triggerReason === 'stalled') page.lastStalledProbeUrl = currentUrl
        } else if (!state && blankCheckFinishAt) {
          // 探测超时时允许冷却后重试空白页核验。
          page.lastBlankCheckFinishAt = 0
        }
        return false
      }
      log(`gemini recover_login succeeded (${triggerReason}, from ${safeOriginPath(currentUrl)})`)
      page.lastStalledProbeUrl = ''
      page.lastBlankCheckFinishAt = 0
      await navigate(page, page.url)
      return true
    } catch {
      if (blankCheckFinishAt) page.lastBlankCheckFinishAt = 0
      return false
    } finally {
      clearTimeout(timer)
      if (probeWindow && !probeWindow.isDestroyed()) probeWindow.destroy()
      if (!probe.isDestroyed()) probe.close()
      page.recoveringLogin = false
    }
  }

  async function handle(action, data, owner, call) {
    if (!owner || account() !== owner) throw new Error('ERP 登录会话已失效。')
    if (action === 'open') return open(data, owner, call)
    if (action === 'canvas_accounts_list') return listCanvasAccounts(owner)
    if (action === 'canvas_account_upsert') return upsertCanvasAccount(owner, data)
    if (action === 'canvas_account_logout') return logoutCanvasAccount(owner, data)
    if (action === 'canvas_account_set_enabled') return setCanvasAccountEnabled(owner, data)
    if (action === 'list') return [...pages.values()].filter(p => p.owner === owner && p.kind === '1688' && !p.inspecting)
      .map(p => ({ id: p.id, source_url: p.url, type: 'page', url: p.contents.getURL(), title: p.contents.getTitle(),
        login_popup_closed: !!p.loginPopupClosed, visited_login: !!p.visitedLogin && !p.returnedFromHome }))
    const page = pages.get(data.page)
    if (!page || page.inspecting || page.owner !== owner || page.contents.isDestroyed()) throw new Error('原验证页面已关闭，请重新开始。')
    if (page.kind === 'gemini' && (!page.callIds || !page.callIds.has(call.id))) throw new Error('此 Canvas 页面属于其他操作。')
    if (action === 'release_canvas' && page.kind === 'gemini') {
      // 保留已打开的预览，让预检与后续/并发图片共用；仍有在飞租约时保持运行，全部释放后再进入空闲计时。
      page.callIds.delete(call.id)
      if (page.callIds.size > 0) return
      if (page.retiring) {
        close(page)
        return
      }
      if (!development) {
        page.window?.hide()
        for (const popup of page.popups) if (!popup.isDestroyed()) popup.destroy()
      }
      page.events.length = 0
      page.idleTimer = setTimeout(() => close(page), canvasIdleMs)
      page.idleTimer.unref()
      return
    }
    if (action === 'detach_debugger' && page.kind === 'gemini') {
      if (page.callIds.size > 1) return false
      detachDebugger(page)
      page.events.length = 0
      return true
    }
    if (action === 'recover_login' && page.kind === 'gemini') return recoverLogin(page, data.expression, call)
    if (action === 'resume' && page.kind === '1688') {
      page.callId = call.id
      return
    }
    if (action === 'show') {
      show(page, data.reason)
      if (page.kind === '1688' && data.reason === 'LOGIN' && !page.loginEntryHandled && !page.popups.size) {
        const product = new URL(page.url)
        if (product.origin === 'https://detail.1688.com' && /^\/offer\/\d+\.html$/.test(product.pathname)) {
          // 并发轮询共用一次点击；异步加载的入口留到下次检查，手动关闭后不再弹出。
          page.loginEntryHandled = true
          const expression = `(${openLoginEntry})(${JSON.stringify(product.origin + product.pathname)}, ${panelExpression}.box)`
          const result = await page.contents.executeJavaScript(expression, true).catch(() => 'interrupted')
          if (result === 'waiting') page.loginEntryHandled = false
        }
      }
      return
    }
    if (action === 'hide') {
      if (!development) {
        for (const popup of page.popups) popup.hide()
        page.window?.hide()
      }
      await persist(page.store)
      return
    }
    if (action === 'return_to_product' && page.kind === '1688') {
      const current = new URL(page.contents.getURL())
      const product = new URL(page.url)
      const landing = ['www.1688.com', '1688.com', 'm.1688.com'].includes(current.hostname) && current.pathname === '/'
      const staleProduct = data.reason === 'LOGIN' && page.loginPopupClosed &&
        product.origin === current.origin && product.pathname === current.pathname
      if (!staleProduct && !(landing && page.visitedLogin && !page.returnedFromHome)) return false
      if (landing) page.returnedFromHome = true
      page.loginPopupClosed = false
      await navigate(page, page.url)
      return true
    }
    if (action === 'asset' && page.kind === '1688') return readAsset(page, data)
    if (action === 'close') {
      if (page.kind === 'gemini') {
        page.callIds.delete(call.id)
        page.retiring = true
        if (page.callIds.size === 0) close(page)
        return
      }
      close(page)
      return
    }
    if (action === 'navigate' && allowedNavigation(page.kind, data.url)) return navigate(page, data.url)
    if (action !== 'command' || !commands.has(data.method)) throw new Error('不支持的内置网页操作。')
    if (page.kind === 'gemini' && data.method === 'Runtime.evaluate' && !data.session_id && !data.collect_events) {
      const currentUrl = page.contents.getURL() || ''
      const currentParsed = safeUrl(currentUrl)
      const currentHost = currentParsed?.hostname?.toLowerCase() || ''
      const onGoogleAuth = Boolean(currentParsed && isGoogleAuthHost(currentHost))
      const onGoogleNonGemini = Boolean(currentParsed && isRecoverableGoogleHost(currentHost) && !onGoogleAuth)
      const onBlankUrl = !currentUrl || currentUrl === 'about:blank'
      if (onGoogleAuth || onGoogleNonGemini || onBlankUrl) {
        const expr = String(data.params?.expression || '')
        if (onGoogleAuth || onGoogleNonGemini) {
          // 登录页及 Google 过渡页期间不挂载 CDP 调试器也不反复注入脚本，避免干扰提交与跳转。
          detachDebugger(page)
          if (expr.trim() === 'location.href') {
            return { result: { result: { value: currentUrl } }, events: [] }
          }
          if (expr.includes('SignOutOptions') && expr.includes('loginRequired')) {
            const restricted = isGoogleRestrictionPath(currentParsed)
            const interstitial = currentHost === 'myaccount.google.com' && currentParsed.pathname.startsWith('/interstitials/')
            const redirecting = !restricted && !interstitial && (isGooglePostLoginRedirectPath(currentParsed) || page.contents.isLoadingMainFrame?.())
            const value = { signedIn: false, loginRequired: (onGoogleAuth || interstitial) && !redirecting, email: '', name: '' }
            if (restricted) value.restricted = true
            if (redirecting) value.redirecting = true
            return { result: { result: { value } }, events: [] }
          }
          if (typeof page.contents.executeJavaScript === 'function') {
            const value = await page.contents.executeJavaScript(expr)
            return { result: { result: { value } }, events: [] }
          }
        } else if (expr.includes('SignOutOptions') && expr.includes('loginRequired')) {
          detachDebugger(page)
          return { result: { result: { value: { signedIn: false, loginRequired: false, email: '', name: '' } } }, events: [] }
        }
      }
    }
    const control = page.contents.debugger
    if (!control.isAttached()) {
      control.attach('1.3')
      page.debuggerListener = (_event, method, params, sessionId) => {
        if (page.kind === 'gemini' && ['Target.attachedToTarget', 'Runtime.executionContextCreated'].includes(method))
          page.events.push({ method, params, sessionId })
      }
      control.on('message', page.debuggerListener)
    }
    const result = await control.sendCommand(data.method, data.params, data.session_id || undefined)
    return { result, events: data.collect_events ? page.events.splice(0) : [] }
  }

  function reset() {
    generation++
    for (const page of pages.values()) close(page)
  }
  function persist(store) {
    store.flushStorageData()
    return store.cookies.flushStore()
  }

  async function flush() {
    const deferred = [...pendingPartitionClears]
    reset()
    const clearTasks = deferred.map(key => clearPartitionByKey(key).catch(() => {}))
    if (clearingPartitions.size) clearTasks.push(...clearingPartitions.values())
    if (clearTasks.length) await Promise.allSettled(clearTasks)
    await Promise.all([...stores].map(persist))
  }
  function finish(callId, keepId, failed = false) {
    for (const page of [...pages.values()]) {
      if (page.kind === 'gemini') {
        if (!page.callIds || !page.callIds.has(callId)) continue
        page.callIds.delete(callId)
        if (page.callIds.size > 0) {
          // 仍有同页并发请求在飞，只标记退场不强杀页面，避免误伤其他图片。
          if (failed) page.retiring = true
          continue
        }
        if (development && failed && page.window && !page.window.isDestroyed()) {
          page.inspecting = true
        } else {
          close(page)
        }
        continue
      }
      if (page.callId !== callId) continue
      if (page.id === keepId && page.kind === '1688' && page.window && !page.window.isDestroyed()) page.callId = null
      else if (development && failed && page.window && !page.window.isDestroyed()) {
        // 留下失败现场供人工查看，后续任务不得接管这个页面。
        page.callId = null
        page.inspecting = true
      } else close(page)
    }
  }
  return { handle, finish, reset, flush, get generation() { return generation } }
}

module.exports = { createEmbeddedBrowser, allowedNavigation, CANVAS_IDLE_MS }
