const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { createHash } = require('node:crypto')
const { EventEmitter } = require('node:events')
const { createDesktopUpdates, downloadInstaller, validate, compare } = require('./updates.cjs')

const bytes = Buffer.from('测试安装包')
const checksum = createHash('sha256').update(bytes).digest('hex')
const packageInfo = { file: 'installer.dmg', size: bytes.length, sha256: checksum }
const policy = { platform: 'darwin', arch: 'arm64', minimum: '1.2.0', version: '1.10.0', notes: '发布说明', installer: packageInfo }
const zipBytes = Buffer.from('测试自动更新包')
const macZip = { file: 'update.zip', size: zipBytes.length, sha256: createHash('sha256').update(zipBytes).digest('hex') }
const zipUrl = 'https://release.example/desktop-updates/darwin-arm64/1.10.0/update.zip'
const installerUrl = 'https://release.example/desktop-updates/darwin-arm64/1.10.0/installer.dmg'

async function setup(t) {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'desktop-updates-'))
  t.after(() => fs.rm(directory, { recursive: true, force: true }))
  const state = {
    version: '1.2.8', manifest: policy, answer: 1, answers: null, messages: [], opened: [], revealed: [],
    native: false, fetched: [], downloads: 0, downloadKinds: [], activeTasks: false,
    installing: [], events: [], idleResults: [],
  }
  const native = new EventEmitter()
  native.setFeedURL = ({ url }) => { state.feed = url }
  native.checkForUpdates = async () => {
    try {
      const response = await fetch(state.feed)
      state.nativeFeed = await response.json()
      state.nativeBytes = Buffer.from(await (await fetch(state.nativeFeed.url)).arrayBuffer())
      if (state.nativeError) native.emit('error', new Error(state.nativeError))
      else {
        state.events.push('staged')
        native.emit('update-downloaded')
      }
    } catch (error) { native.emit('error', error) }
  }
  native.quitAndInstall = () => { state.events.push('quitAndInstall'); state.installed = true }
  const create = (overrides = {}) => createDesktopUpdates({
    platform: 'darwin', arch: 'arm64', origin: 'https://release.example', autoUpdater: native,
    nativeSigned: async () => state.native,
    app: { getPath: () => directory, getVersion: () => state.version },
    dialog: { showMessageBox: async value => {
      state.messages.push(value)
      const next = state.answers?.length ? state.answers.shift() : state.answer
      return { response: typeof next === 'function' ? next(value) : next }
    } },
    shell: { openPath: async value => { state.opened.push(value); return '' }, showItemInFolder: value => state.revealed.push(value) },
    showProgress: (cancel, kind) => {
      state.downloads += 1
      state.downloadKinds.push(kind)
      state.cancelDownload = cancel
      return { update() {}, close() {} }
    },
    showInstalling: version => {
      const entry = { version, updates: [], closed: false }
      state.installing.push(entry)
      state.events.push('showInstalling:' + version)
      return {
        update(text) { entry.updates.push(text) },
        close() { entry.closed = true; state.events.push('closeInstalling') },
      }
    },
    beforeInstall: async () => { state.events.push('beforeInstall') },
    hasActiveTasks: () => state.activeTasks,
    onIdle: result => { state.idleResults.push(result) },
    fetcher: async (url, options) => {
      state.fetched.push(url.href)
      assert.equal(options.redirect, 'error')
      if (!state.manifest) throw new Error('离线')
      if (url.href === zipUrl) return new Response(zipBytes)
      if (url.href === installerUrl) return new Response(bytes)
      return Response.json(state.manifest)
    },
    ...overrides,
  })
  return { create, state, directory }
}

test('可选更新可推迟，强制更新跨离线重启继续生效，撤回后恢复', async t => {
  const { create, state } = await setup(t)
  const client = create()
  assert.equal(await client.startup(), true)
  state.manifest = { ...policy, minimum: policy.version }
  await client.manual()
  assert.equal(client.blocksRequest('POST', '/api/save-draft'), true)
  assert.equal(client.blocksRequest('POST', '/api/v1/ai-chat/cancel'), false)
  assert.equal(client.blocksRequest('POST', '/api/publish-bus/reconcile'), false)
  assert.equal(client.blocksRequest('GET', '/api/tasks'), false)
  state.manifest = null
  assert.equal(await create().startup(), false)
  state.manifest = policy
  await client.manual()
  assert.equal(client.blocksRequest('POST', '/api/save-draft'), false)
})

test('未签名 Mac 启动时校验并打开安装包，在业务会话中只定位已下载文件', async t => {
  const { create, state } = await setup(t)
  state.answer = 0
  assert.equal(await create().startup(), false)
  assert.deepEqual(await fs.readFile(state.opened[0]), bytes)
  await create().manual()
  assert.equal(state.opened.length, 1)
  assert.equal(state.revealed.length, 1)
  assert.equal(state.revealed[0], state.opened[0])
  assert.equal(state.fetched.filter(url => url.endsWith('.dmg')).length, 1)
  assert.deepEqual(state.downloadKinds, ['installer'])
})

test('已签名 Mac 启动前校验 ZIP，再由本机来源交给 Electron 安装，不并排暴露 DMG 下载', async t => {
  const { create, state } = await setup(t)
  state.native = true
  state.answer = 0
  state.manifest = { ...policy, macZip }
  assert.equal(await create().startup(), 'installing')
  assert.deepEqual(state.messages[0].buttons, ['下载并安装', '稍后'])
  assert.deepEqual(state.downloadKinds, ['update'])
  assert.match(state.feed, /^http:\/\/127\.0\.0\.1:\d+\/[a-f0-9]{48}\/feed$/)
  assert.deepEqual(state.nativeBytes, zipBytes)
  assert.equal(state.nativeFeed.sha256, macZip.sha256)
  assert.equal(state.fetched.at(-1), zipUrl)
  assert.equal(state.installed, true)
  assert.equal(state.opened.length, 0)
  await assert.rejects(fetch(state.feed))
})

test('业务运行中下载 ZIP 后可直接立即安装并重启，按验签→清理→重启顺序执行', async t => {
  const { create, state } = await setup(t)
  state.native = true
  state.answers = [0, 0]
  state.manifest = { ...policy, macZip }
  const client = create()
  assert.equal(await client.manual(), 'installing')
  assert.deepEqual(state.messages[0].buttons, ['下载更新', '稍后'])
  assert.equal(state.messages[1].message, '桌面新版 1.10.0 已下载')
  assert.deepEqual(state.messages[1].buttons, ['立即安装并重启', '稍后'])
  assert.equal(state.messages[1].defaultId, 0)
  assert.deepEqual(state.downloadKinds, ['update'])
  assert.equal(state.downloads, 1)
  assert.deepEqual(state.nativeBytes, zipBytes)
  assert.equal(state.installed, true)
  assert.deepEqual(state.revealed, [])
  assert.deepEqual(state.events, ['showInstalling:1.10.0', 'staged', 'beforeInstall', 'closeInstalling', 'quitAndInstall'])
  assert.equal(state.installing[0].closed, true)
  assert.deepEqual(state.idleResults, ['installing'])
})

test('业务运行中下载 ZIP 选稍后，再检查可直接重启，或新进程离线启动复用缓存', async t => {
  const { create, state } = await setup(t)
  state.native = true
  state.answers = [0, 1]
  state.manifest = { ...policy, macZip }
  assert.equal(await create().manual(), true)
  assert.deepEqual(state.messages[0].buttons, ['下载更新', '稍后'])
  assert.deepEqual(state.downloadKinds, ['update'])
  assert.equal(state.messages[1].message, '桌面新版 1.10.0 已下载')
  assert.deepEqual(state.messages[1].buttons, ['立即安装并重启', '稍后'])
  assert.equal(state.feed, undefined)
  assert.deepEqual(state.revealed, [])

  state.answers = [1]
  assert.equal(await create().manual(), true)
  assert.equal(state.messages.at(-1).message, '桌面新版 1.10.0 已下载')
  assert.deepEqual(state.messages.at(-1).buttons, ['立即安装并重启', '稍后'])
  assert.equal(state.messages.at(-1).defaultId, 0)
  assert.equal(state.messages.at(-1).cancelId, 1)
  assert.deepEqual(state.revealed, [])
  assert.equal(state.fetched.filter(url => url.endsWith('.dmg')).length, 0)

  state.answers = [0]
  state.manifest = null
  assert.equal(await create().startup(), 'installing')
  assert.deepEqual(state.messages.at(-1).buttons, ['安装并重启', '稍后'])
  assert.deepEqual(state.fetched.filter(url => /\.(zip|dmg)$/.test(url)), [zipUrl])
  assert.equal(state.downloads, 1)
  assert.deepEqual(state.nativeBytes, zipBytes)
  assert.equal(state.installed, true)
  assert.equal(state.installing.at(-1).closed, true)
})

test('有进行中本机任务时提醒确认，验签失败时不关闭本机服务也不滞留安装窗口', async t => {
  const { create, state } = await setup(t)
  state.native = true
  state.activeTasks = true
  state.manifest = { ...policy, macZip }
  state.answers = [0, 1]
  assert.equal(await create().manual(), true)
  assert.equal(state.messages[1].defaultId, 1)
  assert.match(state.messages[1].detail, /进行中的本机任务/)

  state.activeTasks = false
  state.answers = [() => { state.activeTasks = true; return 0 }, 1]
  assert.equal(await create().manual(), true)
  assert.equal(state.messages.at(-1).message, '当前有进行中的本机任务')
  assert.equal(state.installed, undefined)

  state.activeTasks = false
  state.nativeError = '签名不匹配'
  state.answers = [0]
  assert.equal(await create().manual(), true)
  assert.match(state.messages.at(-1).detail, /签名不匹配/)
  assert.equal(state.installed, undefined)
  assert.equal(state.events.includes('beforeInstall'), false)
  assert.equal(state.installing.at(-1).closed, true)
})

test('升级或发布新版后自动清理过期安装包缓存与残留下载目录，保留目标版本及其他文件', async t => {
  const { create, state, directory } = await setup(t)
  const cacheDirectory = path.join(directory, 'updates', 'darwin-arm64')
  await fs.mkdir(path.join(cacheDirectory, '.download-abandoned'), { recursive: true })
  await fs.writeFile(path.join(cacheDirectory, 'ERP-1.2.7.zip'), 'old-zip')
  await fs.writeFile(path.join(cacheDirectory, 'ERP-1.2.8.dmg'), 'current-dmg')
  await fs.writeFile(path.join(cacheDirectory, 'ERP-1.9.0.zip'), 'superseded-zip')
  await fs.writeFile(path.join(cacheDirectory, 'ERP-1.10.0.zip'), zipBytes)
  await fs.writeFile(path.join(cacheDirectory, 'keep-note.txt'), 'keep')

  state.manifest = { ...policy, macZip }
  state.answer = 1
  assert.equal(await create().startup(), true)
  const remaining = (await fs.readdir(cacheDirectory)).sort()
  assert.deepEqual(remaining, ['ERP-1.10.0.zip', 'keep-note.txt', 'latest.json'])

  state.version = '1.10.0'
  assert.equal(await create().startup(), true)
  const afterUpgrade = (await fs.readdir(cacheDirectory)).sort()
  assert.deepEqual(afterUpgrade, ['keep-note.txt', 'latest.json'])
})

test('取消下载不弹错误提示，检查期间 isBusy 为真并在结束后通知 onIdle', async t => {
  const { create, state } = await setup(t)
  state.native = true
  state.answer = 0
  state.manifest = { ...policy, macZip }
  let busyDuringDownload = false
  const client = create({
    fetcher: async (url, options) => {
      if (url.href === zipUrl) {
        busyDuringDownload = client.isBusy()
        state.cancelDownload()
        await new Promise((_resolve, reject) => {
          options.signal.addEventListener('abort', () => reject(options.signal.reason), { once: true })
          if (options.signal.aborted) reject(options.signal.reason)
        })
      }
      return Response.json(state.manifest)
    },
  })
  assert.equal(await client.manual(), true)
  assert.equal(busyDuringDownload, true)
  assert.equal(client.isBusy(), false)
  assert.equal(state.messages.length, 1)
  assert.deepEqual(state.idleResults, [true])
})

test('缓存 ZIP 大小正确但摘要不符时，启动提示下载并安装', async t => {
  const { create, state, directory } = await setup(t)
  state.native = true
  state.answer = 0
  state.manifest = { ...policy, macZip }
  const cacheDirectory = path.join(directory, 'updates', 'darwin-arm64')
  await fs.mkdir(cacheDirectory, { recursive: true })
  const archive = path.join(cacheDirectory, 'ERP-1.10.0.zip')
  await fs.writeFile(archive, Buffer.alloc(macZip.size))
  assert.equal(await create().startup(), 'installing')
  assert.equal(state.messages[0].buttons[0], '下载并安装')
  assert.equal(state.downloads, 1)
  assert.deepEqual(await fs.readFile(archive), zipBytes)
  assert.deepEqual(state.nativeBytes, zipBytes)
})

test('自动更新拒绝摘要错误或原生签名拒绝，不退出或静默改为安装其他包', async t => {
  const { create, state } = await setup(t)
  state.native = true
  state.answer = 0
  state.manifest = { ...policy, macZip: { ...macZip, sha256: '0'.repeat(64) } }
  assert.equal(await create().startup(), true)
  assert.match(state.messages.at(-1).detail, /校验失败/)
  assert.equal(state.feed, undefined)
  state.manifest.macZip.sha256 = macZip.sha256
  state.nativeError = '更新包签名不匹配'
  assert.equal(await create().startup(), true)
  assert.match(state.messages.at(-1).detail, /签名不匹配/)
  assert.equal(state.installed, undefined)
  assert.equal(state.opened.length, 0)
  await assert.rejects(fetch(state.feed))
})

test('拒绝错误架构、任意下载地址和包内容损坏；保留原有文件', async t => {
  const { directory } = await setup(t)
  assert.ok(compare('1.10.0', '1.2.9') > 0)
  assert.throws(() => validate(policy, 'darwin', 'x64'))
  assert.throws(() => validate({ ...policy, installer: { ...packageInfo, file: 'https://unsafe.test/app' } }, 'darwin', 'arm64'))
  const destination = path.join(directory, 'old.dmg')
  await fs.writeFile(destination, 'old')
  await assert.rejects(downloadInstaller('https://release.example/a', { ...packageInfo, sha256: '0'.repeat(64) },
    destination, new AbortController().signal, () => {}, async () => new Response(bytes)), /校验失败/)
  assert.equal(await fs.readFile(destination, 'utf8'), 'old')
  assert.deepEqual(await fs.readdir(directory), ['old.dmg'])
})
