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
    showProgress: (cancel, kind, options) => {
      state.downloads += 1
      state.downloadKinds.push(kind)
      state.downloadModes = state.downloadModes || []
      state.downloadModes.push(options?.mode)
      state.cancelDownload = cancel
      return { update(value) { (state.progressValues ||= []).push(value) }, close() { state.progressClosed = (state.progressClosed || 0) + 1 } }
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
  await fs.writeFile(path.join(cacheDirectory, 'ERP-1.9.0.zip.part'), 'superseded-part')
  await fs.writeFile(path.join(cacheDirectory, 'ERP-1.9.0.zip.part.json'), '{}')
  await fs.writeFile(path.join(cacheDirectory, 'ERP-1.10.0.zip'), zipBytes)
  await fs.writeFile(path.join(cacheDirectory, 'ERP-1.10.0.zip.part'), zipBytes.subarray(0, 4))
  await fs.writeFile(path.join(cacheDirectory, 'ERP-1.10.0.zip.part.json'), '{}')
  await fs.writeFile(path.join(cacheDirectory, 'keep-note.txt'), 'keep')

  state.manifest = { ...policy, macZip }
  state.answer = 1
  assert.equal(await create().startup(), true)
  const remaining = (await fs.readdir(cacheDirectory)).sort()
  assert.deepEqual(remaining, ['ERP-1.10.0.zip', 'ERP-1.10.0.zip.part', 'ERP-1.10.0.zip.part.json', 'keep-note.txt', 'latest.json'])

  state.version = '1.10.0'
  assert.equal(await create().startup(), true)
  const afterUpgrade = (await fs.readdir(cacheDirectory)).sort()
  assert.deepEqual(afterUpgrade, ['keep-note.txt', 'latest.json'])
})

test('常规下载关闭进度窗仅隐藏并继续后台下载，完成后主动弹出安装重启', async t => {
  const { create, state } = await setup(t)
  state.native = true
  state.answers = [0, 0]
  state.manifest = { ...policy, macZip }
  let busyDuringDownload = false
  let releaseDownload
  let aborted = false
  const readyPrompted = new Promise(resolve => {
    const orig = state.idleResults
    state.onSecondIdle = resolve
    void orig
  })
  const client = create({
    onIdle: result => {
      state.idleResults.push(result)
      if (state.idleResults.length === 2) state.onSecondIdle(result)
    },
    fetcher: async (url, options) => {
      if (url.href === zipUrl) {
        busyDuringDownload = client.isBusy()
        options.signal.addEventListener('abort', () => { aborted = true }, { once: true })
        state.cancelDownload()
        await new Promise(resolve => { releaseDownload = resolve })
        return new Response(zipBytes)
      }
      return Response.json(state.manifest)
    },
  })
  t.after(() => client.stop())
  assert.equal(await client.manual(), true)
  assert.equal(busyDuringDownload, true)
  assert.equal(client.isBusy(), false)
  assert.equal(client.isDownloading(), true)
  assert.equal(aborted, false)
  assert.deepEqual(state.downloadModes, ['hide'])
  assert.equal(state.messages.length, 1)
  assert.deepEqual(state.idleResults, [true])

  releaseDownload()
  assert.equal(await readyPrompted, 'installing')
  assert.equal(client.isDownloading(), false)
  assert.equal(state.messages[1].message, '桌面新版 1.10.0 已下载')
  assert.deepEqual(state.messages[1].buttons, ['立即安装并重启', '稍后'])
  assert.equal(state.installed, true)
})

test('强制启动更新关闭进度窗时暂停下载并保留 .part 断点，下次启动续传完成安装', async t => {
  const { create, state, directory } = await setup(t)
  state.native = true
  state.answer = 0
  state.manifest = { ...policy, minimum: policy.version, macZip }
  const half = Math.floor(zipBytes.length / 2)
  const ranges = []
  let firstCall = true
  const client1 = create({
    downloadOptions: { retryDelaysMs: [5, 10] },
    fetcher: async (url, options) => {
      if (url.href === zipUrl) {
        ranges.push(options.headers?.Range || null)
        if (firstCall) {
          firstCall = false
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(zipBytes.subarray(0, half))
            },
            cancel() {},
          })
          setTimeout(() => state.cancelDownload(), 25)
          return new Response(stream, { status: 200, headers: { ETag: '"zip-v1"' } })
        }
        return new Response(zipBytes.subarray(half), {
          status: 206,
          headers: {
            ETag: '"zip-v1"',
            'Content-Range': `bytes ${half}-${zipBytes.length - 1}/${zipBytes.length}`,
          },
        })
      }
      return Response.json(state.manifest)
    },
  })
  t.after(() => client1.stop())
  assert.equal(await client1.startup(), false)
  assert.deepEqual(state.downloadModes, ['cancel'])
  assert.equal(state.messages.length, 1)

  const cacheDirectory = path.join(directory, 'updates', 'darwin-arm64')
  const partStat = await fs.stat(path.join(cacheDirectory, 'ERP-1.10.0.zip.part'))
  assert.equal(partStat.size, half)

  const client2 = create({
    downloadOptions: { retryDelaysMs: [5, 10] },
    fetcher: async (url, options) => {
      if (url.href === zipUrl) {
        ranges.push({ range: options.headers?.Range, ifRange: options.headers?.['If-Range'] })
        return new Response(zipBytes.subarray(half), {
          status: 206,
          headers: {
            ETag: '"zip-v1"',
            'Content-Range': `bytes ${half}-${zipBytes.length - 1}/${zipBytes.length}`,
          },
        })
      }
      return Response.json(state.manifest)
    },
  })
  t.after(() => client2.stop())
  assert.equal(await client2.startup(), 'installing')
  assert.deepEqual(ranges[1], { range: `bytes=${half}-`, ifRange: '"zip-v1"' })
  assert.equal(state.installed, true)
  assert.deepEqual(state.nativeBytes, zipBytes)
  assert.equal((await fs.readdir(cacheDirectory)).includes('ERP-1.10.0.zip.part'), false)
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

test('downloadInstaller 支持 206 续传、忽略 Range 回退 200、416、ETag 变化、校验失败清理和空闲超时重试', async t => {
  const { directory } = await setup(t)
  const payload = Buffer.from('0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ')
  const asset = { file: 'update.zip', size: payload.length, sha256: createHash('sha256').update(payload).digest('hex') }

  // 1) 中途截断流自动 206 断点续传（带 Range 与 If-Range）
  const dest1 = path.join(directory, 'resume-206.zip')
  const requests1 = []
  let attempt1 = 0
  const progresses = []
  await downloadInstaller('https://release.example/pkg', asset, dest1, new AbortController().signal, p => progresses.push(p), async (_url, options) => {
    attempt1 += 1
    requests1.push(options.headers || null)
    if (attempt1 === 1) {
      return new Response(payload.subarray(0, 20), { status: 200, headers: { ETag: '"e1"' } })
    }
    return new Response(payload.subarray(20), {
      status: 206,
      headers: { ETag: '"e1"', 'Content-Range': `bytes 20-${payload.length - 1}/${payload.length}` },
    })
  }, { retryDelaysMs: [5, 10] })
  assert.deepEqual(await fs.readFile(dest1), payload)
  assert.equal(requests1.length, 2)
  assert.equal(requests1[0], null)
  assert.deepEqual(requests1[1], { Range: 'bytes=20-', 'If-Range': '"e1"' })
  assert.equal(progresses.at(-1), 1)
  assert.equal((await fs.readdir(directory)).some(name => name.startsWith('resume-206.zip.part')), false)

  // 2) 服务端忽略 Range 返回 200 完整文件：覆盖旧 .part 从头写完
  const dest2 = path.join(directory, 'fallback-200.zip')
  await fs.writeFile(dest2 + '.part', payload.subarray(0, 15))
  await fs.writeFile(dest2 + '.part.json', JSON.stringify({ sha256: asset.sha256, size: asset.size, etag: '"old"', lastModified: null }))
  let sawRange = ''
  await downloadInstaller('https://release.example/pkg', asset, dest2, new AbortController().signal, () => {}, async (_url, options) => {
    sawRange = options.headers?.Range || ''
    return new Response(payload, { status: 200, headers: { ETag: '"new"' } })
  }, { retryDelaysMs: [5] })
  assert.equal(sawRange, 'bytes=15-')
  assert.deepEqual(await fs.readFile(dest2), payload)

  // 3) 服务端返回 416：未满长时清空重下；满长且有效时直接校验落盘
  const dest3 = path.join(directory, 'range-416.zip')
  await fs.writeFile(dest3 + '.part', payload.subarray(0, 10))
  await fs.writeFile(dest3 + '.part.json', JSON.stringify({ sha256: asset.sha256, size: asset.size, etag: '"e416"', lastModified: null }))
  let calls3 = 0
  await downloadInstaller('https://release.example/pkg', asset, dest3, new AbortController().signal, () => {}, async (_url, options) => {
    calls3 += 1
    if (calls3 === 1) {
      assert.equal(options.headers?.Range, 'bytes=10-')
      return new Response(null, { status: 416 })
    }
    assert.equal(options.headers, undefined)
    return new Response(payload, { status: 200 })
  }, { retryDelaysMs: [5] })
  assert.equal(calls3, 2)
  assert.deepEqual(await fs.readFile(dest3), payload)

  const dest3Full = path.join(directory, 'range-416-full.zip')
  await fs.writeFile(dest3Full + '.part', payload)
  await fs.writeFile(dest3Full + '.part.json', JSON.stringify({ sha256: asset.sha256, size: asset.size, etag: null, lastModified: null }))
  let fetchedFull = 0
  await downloadInstaller('https://release.example/pkg', asset, dest3Full, new AbortController().signal, () => {}, async () => {
    fetchedFull += 1
    return new Response(payload)
  })
  assert.equal(fetchedFull, 0)
  assert.deepEqual(await fs.readFile(dest3Full), payload)

  // 4) 206 返回的 ETag 变化时丢弃旧 .part 重新完整下载
  const dest4 = path.join(directory, 'etag-changed.zip')
  await fs.writeFile(dest4 + '.part', Buffer.alloc(12, 0x41))
  await fs.writeFile(dest4 + '.part.json', JSON.stringify({ sha256: asset.sha256, size: asset.size, etag: '"v1"', lastModified: null }))
  let calls4 = 0
  await downloadInstaller('https://release.example/pkg', asset, dest4, new AbortController().signal, () => {}, async (_url, options) => {
    calls4 += 1
    if (calls4 === 1) {
      return new Response(payload.subarray(12), {
        status: 206,
        headers: { ETag: '"v2"', 'Content-Range': `bytes 12-${payload.length - 1}/${payload.length}` },
      })
    }
    assert.equal(options.headers, undefined)
    return new Response(payload, { status: 200, headers: { ETag: '"v2"' } })
  }, { retryDelaysMs: [5] })
  assert.equal(calls4, 2)
  assert.deepEqual(await fs.readFile(dest4), payload)

  // 5) 续传拼接后摘要不符：报错并删除 .part 与 .part.json
  const dest5 = path.join(directory, 'bad-resume.zip')
  await fs.writeFile(dest5 + '.part', Buffer.alloc(10, 0xff))
  await fs.writeFile(dest5 + '.part.json', JSON.stringify({ sha256: asset.sha256, size: asset.size, etag: '"e5"', lastModified: null }))
  await assert.rejects(downloadInstaller('https://release.example/pkg', asset, dest5, new AbortController().signal, () => {}, async () => new Response(payload.subarray(10), {
    status: 206,
    headers: { ETag: '"e5"', 'Content-Range': `bytes 10-${payload.length - 1}/${payload.length}` },
  }), { retryDelaysMs: [5] }), /校验失败/)
  assert.equal((await fs.readdir(directory)).some(name => name.startsWith('bad-resume.zip.part')), false)

  // 6) 空闲超时后自动续传完成
  const dest6 = path.join(directory, 'idle-timeout.zip')
  let calls6 = 0
  await downloadInstaller('https://release.example/pkg', asset, dest6, new AbortController().signal, () => {}, async (_url, options) => {
    calls6 += 1
    if (calls6 === 1) {
      const stalled = new ReadableStream({
        start(controller) { controller.enqueue(payload.subarray(0, 16)) },
      })
      return new Response(stalled, { status: 200, headers: { ETag: '"e6"' } })
    }
    assert.equal(options.headers?.Range, 'bytes=16-')
    return new Response(payload.subarray(16), {
      status: 206,
      headers: { ETag: '"e6"', 'Content-Range': `bytes 16-${payload.length - 1}/${payload.length}` },
    })
  }, { inactivityTimeoutMs: 40, retryDelaysMs: [5, 10] })
  assert.equal(calls6, 2)
  assert.deepEqual(await fs.readFile(dest6), payload)
})

test('服务端推送触发后台静默预下载，不打扰且不阻塞退出，完成后主动弹出重启更新并去重', async t => {
  const { create, state } = await setup(t)
  state.native = true
  state.answers = [1, 0]
  state.manifest = { ...policy, macZip }
  let busyWhileDownloading = null
  const prompted = new Promise(resolve => { state.onPrompt = resolve })
  const secondPrompt = new Promise(resolve => { state.onSecond = resolve })
  const client = create({
    pushJitterMs: 0,
    onIdle: result => {
      state.idleResults.push(result)
      if (state.idleResults.length === 1) state.onPrompt(result)
      if (state.idleResults.length === 2) state.onSecond(result)
    },
    fetcher: async (url, options) => {
      state.fetched.push(url.href)
      assert.equal(options.redirect, 'error')
      if (url.href === zipUrl) {
        busyWhileDownloading = client.isBusy()
        return new Response(zipBytes)
      }
      return Response.json(state.manifest)
    },
  })
  t.after(() => client.stop())

  client.notifyAvailable({ version: '1.10.0', minimum: '1.2.0', required: false })
  assert.equal(await prompted, true)
  assert.equal(busyWhileDownloading, false)
  assert.equal(state.downloads, 0)
  assert.equal(state.messages.length, 1)
  assert.equal(state.messages[0].message, '桌面新版 1.10.0 已下载')
  assert.deepEqual(state.messages[0].buttons, ['立即安装并重启', '稍后'])
  assert.equal(state.installed, undefined)

  // 同版本同最低版本策略再次推送或定时预下载：不重复弹窗。
  client.notifyAvailable({ version: '1.10.0', minimum: '1.2.0', required: false })
  assert.equal(await client.prefetch(), false)
  assert.equal(state.messages.length, 1)

  // 管理员升级为强制版本策略后，同一客户端重新提醒并直接复用本地已校验缓存一键安装。
  state.manifest = { ...policy, minimum: '1.10.0', macZip }
  client.notifyAvailable({ version: '1.10.0', minimum: '1.10.0', required: true })
  assert.equal(await secondPrompt, 'installing')
  assert.equal(state.fetched.filter(u => u === zipUrl).length, 1)
  assert.equal(state.installed, true)
  assert.equal(client.blocksRequest('POST', '/api/save-draft'), true)
})

test('后台静默下载进行中手动检查会复用同一任务并挂载进度窗，完成后只弹一次安装提示', async t => {
  const { create, state } = await setup(t)
  state.native = true
  state.answers = [0, 0]
  state.manifest = { ...policy, macZip }
  let downloadCalls = 0
  let releaseDownload
  let downloadStarted
  const startedPromise = new Promise(resolve => { downloadStarted = resolve })
  const client = create({
    pushJitterMs: 0,
    fetcher: async (url) => {
      if (url.href === zipUrl) {
        downloadCalls += 1
        downloadStarted()
        await new Promise(resolve => { releaseDownload = resolve })
        return new Response(zipBytes)
      }
      return Response.json(state.manifest)
    },
  })
  t.after(() => client.stop())

  const bg = client.prefetch()
  await startedPromise
  assert.equal(client.isDownloading(), true)
  assert.equal(client.isBusy(), false)

  const fg = client.manual()
  // 等 manual 弹出“正在后台下载”并挂载到同一任务后再放行下载流
  while (state.downloads < 1) await new Promise(resolve => setTimeout(resolve, 5))
  assert.equal(state.messages[0].message, '桌面新版 1.10.0 正在后台下载')
  assert.deepEqual(state.messages[0].buttons, ['查看下载进度', '稍后'])
  releaseDownload()

  assert.equal(await fg, 'installing')
  await bg
  assert.equal(downloadCalls, 1)
  assert.equal(state.messages.length, 2)
  assert.equal(state.messages[1].message, '桌面新版 1.10.0 已下载')
  assert.equal(state.installed, true)
})

test('未签名版后台静默预下载安装包完成后直接弹窗定位，免等待重新下载', async t => {
  const { create, state } = await setup(t)
  state.native = false
  state.answer = 0
  const client = create({ pushJitterMs: 0 })
  t.after(() => client.stop())

  assert.equal(await client.prefetch(), true)
  assert.equal(state.downloads, 0)
  assert.equal(state.messages.length, 1)
  assert.equal(state.messages[0].message, '桌面新版 1.10.0 已下载')
  assert.deepEqual(state.messages[0].buttons, ['查看安装包', '稍后'])
  assert.equal(state.revealed.length, 1)
  assert.deepEqual(await fs.readFile(state.revealed[0]), bytes)
})
