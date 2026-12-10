// 桌面主进程只向发行站点读取当前系统和架构的清单，不携带账号会话。
const fs = require('node:fs/promises')
const path = require('node:path')
const { createHash } = require('node:crypto')
const { createReadStream, createWriteStream } = require('node:fs')
const { Readable, Transform } = require('node:stream')
const { pipeline } = require('node:stream/promises')
const { createNativeUpdateFeed } = require('./native-update-feed.cjs')

const SUFFIXES = { darwin: '.dmg', win32: '.exe', linux: '.AppImage' }
const PACKAGE_FILE_RE = /^ERP-((?:0|[1-9]\d{0,7})(?:\.(?:0|[1-9]\d{0,7})){2})\.(zip|dmg|exe|AppImage)(?:\.part(?:\.json)?)?$/
const CONTENT_RANGE_RE = /^bytes (\d+)-(\d+)\/(\d+)$/
const MAX_MANIFEST_BYTES = 16 * 1024
const DEFAULT_INACTIVITY_TIMEOUT_MS = 60 * 1000
const DEFAULT_DOWNLOAD_RETRY_DELAYS_MS = [1000, 3000, 8000]
const DEFAULT_MAX_DOWNLOAD_ATTEMPTS = 64
const DEFAULT_PUSH_JITTER_MS = 15 * 1000
const DEFAULT_PUSH_FAILURE_COOLDOWN_MS = 5 * 60 * 1000
const TRANSIENT_HTTP_STATUSES = new Set([408, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 525, 526])
const CONTINUATION_PATHS = new Set([
  '/api/account/logout', '/api/load-product', '/api/load-draft', '/api/draft-images/state',
  '/api/v1/ai-chat/cancel', '/api/tasks/check', '/api/publish-bus/reconcile', '/api/online-products/reconcile',
  '/api/wechat/verify', '/api/internal/newapi/session', '/api/internal/newapi/user',
])

function parts(version) {
  if (typeof version !== 'string' || !/^(0|[1-9]\d{0,7})(\.(0|[1-9]\d{0,7})){2}$/.test(version)) {
    throw new Error('桌面版本号无效。')
  }
  return version.split('.').map(Number)
}

function compare(left, right) {
  const a = parts(left), b = parts(right)
  return a[0] - b[0] || a[1] - b[1] || a[2] - b[2]
}

function validate(manifest, platform, arch) {
  const checkAsset = (asset, filename) => asset?.file === filename &&
    /^[0-9a-f]{64}$/.test(asset.sha256) && Number.isSafeInteger(asset.size) && asset.size > 0 && asset.size < 4 * 1024 ** 3
  if (!manifest || manifest.platform !== platform || manifest.arch !== arch ||
      !Object.hasOwn(SUFFIXES, platform) || !['x64', 'arm64'].includes(arch) ||
      compare(manifest.minimum, manifest.version) > 0 ||
      typeof manifest.notes !== 'string' || manifest.notes.length > 2000 ||
      !checkAsset(manifest.installer, 'installer' + SUFFIXES[platform]) ||
      (manifest.macZip && (platform !== 'darwin' || !checkAsset(manifest.macZip, 'update.zip')))) {
    throw new Error('更新清单与本机不匹配或安装包信息无效。')
  }
  return manifest
}

function parseContentRange(header) {
  if (typeof header !== 'string') return null
  const match = CONTENT_RANGE_RE.exec(header.trim())
  if (!match) return null
  const start = Number(match[1])
  const end = Number(match[2])
  const total = Number(match[3])
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || !Number.isSafeInteger(total)) return null
  if (start > end || end >= total) return null
  return { start, end, total }
}

function abortableDelay(ms, signal) {
  if (ms <= 0) return Promise.resolve()
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason || Object.assign(new Error('已取消下载。'), { name: 'AbortError' }))
      return
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    timer.unref?.()
    function onAbort() {
      clearTimeout(timer)
      reject(signal.reason || Object.assign(new Error('已取消下载。'), { name: 'AbortError' }))
    }
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

function isRetryableDownloadError(error) {
  if (!error) return false
  if (error.retryable === true) return true
  if (error.retryable === false || error.oversize) return false
  if (error.name === 'TimeoutError') return true
  if (error.name === 'AbortError' || error.code === 'ABORT_ERR') return false
  if (typeof error.status === 'number') return TRANSIENT_HTTP_STATUSES.has(error.status)
  if (typeof error.message === 'string' && /校验失败|大小与发布清单不符|已取消下载/.test(error.message)) return false
  return true
}

async function hashFile(file) {
  const hash = createHash('sha256')
  for await (const chunk of createReadStream(file)) hash.update(chunk)
  return hash.digest('hex')
}

async function readManifest(url, fetcher) {
  const response = await fetcher(url, { signal: AbortSignal.timeout(6000), redirect: 'error', cache: 'no-store', credentials: 'omit' })
  if (response.status === 404) return null
  if (!response.ok) throw new Error('版本服务暂时不可用。')
  const chunks = []
  let size = 0
  for await (const chunk of response.body) {
    size += chunk.length
    if (size > MAX_MANIFEST_BYTES) throw new Error('更新清单过大。')
    chunks.push(chunk)
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}

// 固定落盘 .part 与 .part.json，按 Range/If-Range 断点续传；仅在校验失败或清单变更时清理，中断保留供下次续传。
async function downloadInstaller(url, asset, destination, signal, onProgress, fetcher, {
  inactivityTimeoutMs = DEFAULT_INACTIVITY_TIMEOUT_MS,
  retryDelaysMs = DEFAULT_DOWNLOAD_RETRY_DELAYS_MS,
  maxAttempts = DEFAULT_MAX_DOWNLOAD_ATTEMPTS,
} = {}) {
  const partFile = destination + '.part'
  const metaFile = destination + '.part.json'

  async function clearPart() {
    await fs.rm(partFile, { force: true }).catch(() => {})
    await fs.rm(metaFile, { force: true }).catch(() => {})
  }

  async function readPart() {
    let stat
    try {
      stat = await fs.lstat(partFile)
    } catch {
      await fs.rm(metaFile, { force: true }).catch(() => {})
      return { offset: 0, etag: null, lastModified: null }
    }
    if (!stat.isFile() || stat.size <= 0 || stat.size > asset.size) {
      await clearPart()
      return { offset: 0, etag: null, lastModified: null }
    }
    try {
      const meta = JSON.parse(await fs.readFile(metaFile, 'utf8'))
      if (meta?.sha256 === asset.sha256 && meta?.size === asset.size) {
        return {
          offset: stat.size,
          etag: typeof meta.etag === 'string' && meta.etag ? meta.etag : null,
          lastModified: typeof meta.lastModified === 'string' && meta.lastModified ? meta.lastModified : null,
        }
      }
    } catch { /* 元数据缺失或损坏时清理并从头下载。 */ }
    await clearPart()
    return { offset: 0, etag: null, lastModified: null }
  }

  async function writeMeta(etag, lastModified) {
    await fs.writeFile(metaFile, JSON.stringify({
      sha256: asset.sha256,
      size: asset.size,
      etag: etag || null,
      lastModified: lastModified || null,
    }), { mode: 0o600 })
  }

  async function verifyAndCommit(precomputedDigest) {
    const stat = await fs.lstat(partFile)
    if (!stat.isFile() || stat.size !== asset.size) {
      await clearPart()
      throw Object.assign(new Error('安装包校验失败，请重新下载。'), { retryable: false })
    }
    const digest = precomputedDigest ?? await hashFile(partFile)
    if (digest !== asset.sha256) {
      await clearPart()
      throw Object.assign(new Error('安装包校验失败，请重新下载。'), { retryable: false })
    }
    await fs.rename(partFile, destination)
    await fs.rm(metaFile, { force: true }).catch(() => {})
  }

  let stalledAttempts = 0
  let totalAttempts = 0
  let resetFor416 = false

  while (true) {
    if (signal?.aborted) throw signal.reason || Object.assign(new Error('已取消下载。'), { name: 'AbortError' })
    let part = await readPart()
    if (part.offset === asset.size) {
      try {
        await verifyAndCommit(null)
        onProgress(1)
        return
      } catch (error) {
        if (totalAttempts === 0) {
          part = { offset: 0, etag: null, lastModified: null }
        } else {
          throw error
        }
      }
    }

    totalAttempts += 1
    const startOffset = part.offset
    if (startOffset > 0) onProgress(startOffset / asset.size)

    const headers = {}
    if (startOffset > 0) {
      headers.Range = `bytes=${startOffset}-`
      if (part.etag) headers['If-Range'] = part.etag
      else if (part.lastModified) headers['If-Range'] = part.lastModified
    }

    const attemptAbort = new AbortController()
    const attemptSignal = signal ? AbortSignal.any([signal, attemptAbort.signal]) : attemptAbort.signal
    let idleTimer
    const resetIdle = () => {
      clearTimeout(idleTimer)
      idleTimer = setTimeout(() => {
        attemptAbort.abort(Object.assign(new Error('下载超时，请稍后重试。'), { name: 'TimeoutError', retryable: true }))
      }, inactivityTimeoutMs)
      idleTimer.unref?.()
    }
    resetIdle()

    try {
      const fetchOptions = { redirect: 'error', credentials: 'omit', signal: attemptSignal }
      if (Object.keys(headers).length) fetchOptions.headers = headers
      const response = await fetcher(url, fetchOptions)
      resetIdle()

      if (response.status === 416 && startOffset > 0 && !resetFor416) {
        resetFor416 = true
        await response.body?.cancel?.().catch(() => {})
        const latestPart = await readPart()
        if (latestPart.offset === asset.size) {
          try {
            await verifyAndCommit(null)
            onProgress(1)
            return
          } catch { /* verifyAndCommit 已清理损坏的半截文件，继续从头重下。 */ }
        } else {
          await clearPart()
        }
        continue
      }

      let append = false
      let written = 0
      if (response.status === 206) {
        const range = parseContentRange(response.headers?.get?.('content-range') || '')
        if (!range || range.total !== asset.size || range.start !== startOffset) {
          await response.body?.cancel?.().catch(() => {})
          if (startOffset > 0 && totalAttempts < maxAttempts) {
            await clearPart()
            continue
          }
          throw Object.assign(new Error('安装包下载失败。'), { retryable: false })
        }
        append = startOffset > 0
        written = startOffset
      } else if (response.status === 200) {
        const declaredHeader = response.headers?.get?.('content-length')
        if (declaredHeader !== null && declaredHeader !== undefined && declaredHeader !== '') {
          const declared = Number(declaredHeader)
          if (Number.isSafeInteger(declared) && declared > asset.size) {
            await response.body?.cancel?.().catch(() => {})
            await clearPart()
            throw Object.assign(new Error('安装包大小与发布清单不符。'), { oversize: true, retryable: false })
          }
        }
        append = false
        written = 0
      } else {
        await response.body?.cancel?.().catch(() => {})
        throw Object.assign(new Error('安装包下载失败。'), {
          status: response.status,
          retryable: TRANSIENT_HTTP_STATUSES.has(response.status),
        })
      }

      if (!response.body) {
        throw Object.assign(new Error('安装包下载失败。'), { retryable: true })
      }

      const rawEtag = response.headers?.get?.('etag') || null
      const rawLastModified = response.headers?.get?.('last-modified') || null
      if (append) {
        const etagChanged = Boolean(part.etag && rawEtag && rawEtag !== part.etag)
        const modifiedChanged = Boolean(!part.etag && part.lastModified && rawLastModified && rawLastModified !== part.lastModified)
        if (etagChanged || modifiedChanged) {
          await response.body?.cancel?.().catch(() => {})
          await clearPart()
          continue
        }
      } else if (startOffset > 0) {
        // 服务端忽略 Range 或 If-Range 失配返回 200 时先清理旧半截文件，避免新元数据与旧文件混存。
        await clearPart()
      }

      const responseEtag = rawEtag || (append ? part.etag : null)
      const responseLastModified = rawLastModified || (append ? part.lastModified : null)
      await writeMeta(responseEtag, responseLastModified)

      const hash = append ? null : createHash('sha256')
      const counter = new Transform({
        transform(chunk, _, callback) {
          resetIdle()
          written += chunk.length
          if (written > asset.size) {
            return callback(Object.assign(new Error('安装包大小与发布清单不符。'), { oversize: true, retryable: false }))
          }
          if (hash) hash.update(chunk)
          onProgress(written / asset.size)
          callback(null, chunk)
        },
      })
      await pipeline(
        Readable.fromWeb(response.body),
        counter,
        createWriteStream(partFile, { flags: append ? 'a' : 'w', mode: 0o600 }),
        { signal: attemptSignal },
      )
      if (written < asset.size) {
        throw Object.assign(new Error('安装包下载中断，请稍后重试。'), { retryable: true })
      }
      await verifyAndCommit(hash ? hash.digest('hex') : null)
      return
    } catch (error) {
      clearTimeout(idleTimer)
      if (error?.oversize) {
        await clearPart()
        throw error
      }
      if (signal?.aborted) {
        throw signal.reason || error
      }
      const finalError = attemptAbort.signal.aborted ? attemptAbort.signal.reason : error
      if (!isRetryableDownloadError(finalError) || totalAttempts >= maxAttempts) {
        throw finalError
      }
      const afterPart = await readPart()
      if (afterPart.offset > startOffset) {
        stalledAttempts = 0
      } else {
        stalledAttempts += 1
        if (stalledAttempts > retryDelaysMs.length) {
          throw finalError
        }
      }
      const delayMs = afterPart.offset > startOffset
        ? Math.min(retryDelaysMs[0] ?? 500, 500)
        : (retryDelaysMs[stalledAttempts - 1] ?? 1000)
      await abortableDelay(delayMs, signal)
    } finally {
      clearTimeout(idleTimer)
    }
  }
}

async function hasValidPackage(file, asset) {
  try {
    const stat = await fs.lstat(file)
    if (!stat.isFile() || stat.size !== asset.size) return false
    return (await hashFile(file)) === asset.sha256
  } catch {
    return false
  }
}

function createDesktopUpdates({ app, dialog, shell, autoUpdater, origin, nativeSigned, platform = process.platform,
  arch = process.arch, fetcher = fetch, showProgress,
  showInstalling = () => ({ update() {}, close() {} }),
  beforeInstall = async () => {},
  hasActiveTasks = () => false,
  onIdle = () => {},
  parentWindow = () => null,
  pushJitterMs = DEFAULT_PUSH_JITTER_MS,
  pushFailureCooldownMs = DEFAULT_PUSH_FAILURE_COOLDOWN_MS,
  downloadOptions = {} }) {
  const url = new URL(origin)
  if (url.protocol !== 'https:' || url.origin !== origin) throw new Error('桌面更新地址必须是 HTTPS 站点。')
  const base = new URL('/desktop-updates/' + platform + '-' + arch + '/', url)
  const directory = path.join(app.getPath('userData'), 'updates', platform + '-' + arch)
  const cache = path.join(directory, 'latest.json')
  const current = app.getVersion()
  const shutdownController = new AbortController()
  const activeDownloads = new Map()
  let busy, announced = '', timer, pushTimer, pushTargetKey = '', belowMinimum = false, stopped = false, installing = false
  let prefetchPromise = null
  let lastPushFailure = null

  function message(options) {
    const parent = parentWindow()
    const config = { type: 'info', title: '桌面更新', noLink: true, ...options }
    return parent && !parent.isDestroyed() ? dialog.showMessageBox(parent, config) : dialog.showMessageBox(config)
  }

  async function policy(manual) {
    let previous
    try { previous = validate(JSON.parse(await fs.readFile(cache, 'utf8')), platform, arch) }
    catch { /* 首次安装或缓存不可用时向发行服务获取策略。 */ }
    try {
      const raw = await readManifest(new URL('latest.json', base), fetcher)
      if (!raw) return previous
      const manifest = validate(raw, platform, arch)
      try {
        await fs.mkdir(directory, { recursive: true, mode: 0o700 })
        await fs.writeFile(cache + '.tmp', JSON.stringify(manifest), { mode: 0o600 })
        await fs.rename(cache + '.tmp', cache)
      } catch (error) {
        // 磁盘暂不可写时，当前会话仍执行刚取得的最低版本。
        process.emitWarning('桌面版本策略缓存写入失败：' + error.code)
      }
      return manifest
    } catch (error) {
      if (manual && !previous) throw error
      if (manual) await message({ message: '未能刷新版本信息，将显示上次取得的版本。' })
      return previous
    }
  }

  async function cleanupOldPackages(latestVersion) {
    let entries
    try { entries = await fs.readdir(directory) } catch { return }
    for (const name of entries) {
      if (name.startsWith('.download-')) {
        await fs.rm(path.join(directory, name), { recursive: true, force: true }).catch(() => {})
        continue
      }
      const match = PACKAGE_FILE_RE.exec(name)
      if (!match) continue
      const version = match[1]
      if (compare(version, current) <= 0 || (latestVersion && compare(version, latestVersion) < 0)) {
        await fs.rm(path.join(directory, name), { force: true }).catch(() => {})
      }
    }
  }

  async function installNative(manifest, archive) {
    installing = true
    const status = showInstalling(manifest.version)
    let staged = false
    try {
      const feed = await createNativeUpdateFeed(archive, manifest.macZip, manifest.version)
      try {
        await new Promise((resolve, reject) => {
          function cleanup() {
            autoUpdater.removeListener('error', failed)
            autoUpdater.removeListener('update-not-available', unavailable)
            autoUpdater.removeListener('update-downloaded', done)
          }
          function failed(error) { cleanup(); reject(error) }
          function done() { cleanup(); resolve() }
          function unavailable() { failed(new Error('签名更新包尚不可用。')) }
          autoUpdater.once('error', failed)
          autoUpdater.once('update-not-available', unavailable)
          autoUpdater.once('update-downloaded', done)
          try { autoUpdater.setFeedURL({ url: feed.url }); autoUpdater.checkForUpdates() } catch (error) { failed(error) }
        })
      } finally { await feed.close() }
      staged = true
      status.update('正在关闭本机服务并重启更新…')
      await beforeInstall()
    } catch (error) {
      installing = false
      throw error
    } finally {
      status.close()
    }
    if (staged) autoUpdater.quitAndInstall()
  }

  function packagePath(version, suffix) {
    return path.join(directory, 'ERP-' + version + suffix)
  }

  function runExclusive(task, onError) {
    if (!busy) {
      busy = Promise.resolve().then(task)
        .catch(error => {
          if (onError) return onError(error)
          throw error
        })
        .then(
          result => { busy = undefined; onIdle(result); return result },
          error => { busy = undefined; onIdle(undefined); throw error },
        )
    }
    return busy
  }

  async function confirmActiveTaskInterrupt() {
    const response = await message({
      type: 'warning',
      message: '当前有进行中的本机任务',
      detail: '立即安装并重启将会中断正在执行的本机任务，确定继续吗？',
      buttons: ['仍要安装并重启', '稍后'],
      cancelId: 1,
      defaultId: 1,
    })
    return response.response === 0
  }

  async function promptReadyUpdate(manifest, { native, destination, forcePrompt = false }) {
    if (stopped || installing) return true
    const key = manifest.version + '/' + manifest.minimum
    if (!forcePrompt && announced === key) return true
    const asset = native ? manifest.macZip : manifest.installer
    if (!await hasValidPackage(destination, asset)) return true
    const required = compare(current, manifest.minimum) < 0
    belowMinimum = required
    announced = key
    try {
      if (native) {
        const activeAfterDownload = Boolean(hasActiveTasks())
        const installReply = await message({
          message: '桌面新版 ' + manifest.version + ' 已下载',
          detail: [
            required ? '最低可用版本为 ' + manifest.minimum + '，新的业务提交已暂停。重启安装后即可继续使用。' : null,
            activeAfterDownload
              ? '注意：当前有进行中的本机任务，立即重启将会中断这些任务。建议等待完成后再安装。'
              : '点击「立即安装并重启」将关闭当前窗口、完成更新并自动重新打开；选择「稍后」可在下次启动或菜单中安装。',
            manifest.notes,
          ].filter(Boolean).join('\n'),
          buttons: ['立即安装并重启', '稍后'],
          cancelId: 1,
          defaultId: activeAfterDownload ? 1 : 0,
        })
        if (installReply.response !== 0) return true
        if (!activeAfterDownload && hasActiveTasks() && !await confirmActiveTaskInterrupt()) return true
        await installNative(manifest, destination)
        return 'installing'
      }
      if (platform === 'linux') await fs.chmod(destination, 0o700)
      const readyReply = await message({
        message: '桌面新版 ' + manifest.version + ' 已下载',
        detail: [
          required ? '最低可用版本为 ' + manifest.minimum + '，新的业务提交已暂停。请等当前工作结束后安装。' : '安装包已在后台下载并校验完成。',
          manifest.notes,
        ].filter(Boolean).join('\n'),
        buttons: ['查看安装包', '稍后'],
        cancelId: 1,
        defaultId: 0,
      })
      if (readyReply.response === 0) shell.showItemInFolder(destination)
      return true
    } catch (error) {
      if (!error?.cancelled) {
        await message({ type: 'warning', message: '本次更新未完成。', detail: error.message })
      }
      return true
    }
  }

  async function scheduleReadyPrompt(manifest, { native, destination, forcePrompt = false }) {
    const key = manifest.version + '/' + manifest.minimum
    while (busy) {
      await busy.catch(() => {})
    }
    if (stopped || installing) return
    if (!forcePrompt && announced === key) return
    await runExclusive(() => promptReadyUpdate(manifest, { native, destination, forcePrompt })).catch(() => {})
  }

  function consumeJobNotification(job) {
    if (stopped || installing || job.foregroundWaiters > 0 || !job.notifyOnComplete) return null
    const pending = job.notifyOnComplete
    job.notifyOnComplete = null
    return scheduleReadyPrompt(pending.manifest, pending)
  }

  async function ensureDownload(versionUrl, asset, destination, kind = 'installer') {
    const existing = activeDownloads.get(destination)
    if (existing) {
      if (existing.sha256 === asset.sha256) return existing
      existing.controller.abort(new Error('版本已更新，重新下载。'))
      await existing.promise.catch(() => {})
    }
    await fs.mkdir(directory, { recursive: true, mode: 0o700 })
    const controller = new AbortController()
    const job = {
      destination,
      sha256: asset.sha256,
      kind,
      progress: 0,
      controller,
      listeners: new Set(),
      foregroundWaiters: 0,
      notifyOnComplete: null,
      promise: null,
      settled: null,
    }
    const combinedSignal = AbortSignal.any([controller.signal, shutdownController.signal])
    job.promise = downloadInstaller(
      new URL(asset.file, versionUrl),
      asset,
      destination,
      combinedSignal,
      (value) => {
        job.progress = value
        for (const listener of job.listeners) listener(value)
      },
      fetcher,
      downloadOptions,
    ).finally(() => {
      if (activeDownloads.get(destination) === job) activeDownloads.delete(destination)
    })
    job.settled = job.promise.then(
      () => consumeJobNotification(job),
      () => {},
    )
    activeDownloads.set(destination, job)
    return job
  }

  async function downloadPackage(versionUrl, asset, destination, kind = 'installer', { cancelOnClose = false, manifest, native = false } = {}) {
    const job = await ensureDownload(versionUrl, asset, destination, kind)
    job.foregroundWaiters += 1
    let detached = false
    let resolveHidden
    let progress
    const hiddenPromise = new Promise(resolve => { resolveHidden = resolve })
    const onUpdate = value => progress?.update(value)
    const onProgressDismiss = () => {
      if (cancelOnClose) {
        job.controller.abort(Object.assign(new Error('已取消下载。'), { cancelled: true }))
        return
      }
      if (detached) return
      detached = true
      job.foregroundWaiters = Math.max(0, job.foregroundWaiters - 1)
      if (manifest) job.notifyOnComplete = { manifest, native, destination, forcePrompt: true }
      job.listeners.delete(onUpdate)
      progress?.close()
      resolveHidden({ hidden: true })
    }
    progress = showProgress(onProgressDismiss, kind, { mode: cancelOnClose ? 'cancel' : 'hide' })
    job.listeners.add(onUpdate)
    if (job.progress > 0) onUpdate(job.progress)
    try {
      const outcome = await Promise.race([
        job.promise.then(() => ({ hidden: false })),
        hiddenPromise,
      ])
      if (outcome.hidden) return outcome
      job.notifyOnComplete = null
      return outcome
    } catch (error) {
      if (job.controller.signal.aborted || shutdownController.signal.aborted) {
        throw Object.assign(new Error('已取消下载。'), { cancelled: true })
      }
      if (error?.name === 'TimeoutError') throw new Error('下载超时，请稍后重试。')
      throw error
    } finally {
      job.listeners.delete(onUpdate)
      if (!detached) {
        job.foregroundWaiters = Math.max(0, job.foregroundWaiters - 1)
        progress.close()
      }
    }
  }

  async function backgroundPrefetch() {
    if (stopped || installing) return false
    if (prefetchPromise) return prefetchPromise
    let readyToPrompt = null
    const downloadTask = (async () => {
      const manifest = await policy(false)
      await cleanupOldPackages(manifest?.version)
      belowMinimum = !!manifest && compare(current, manifest.minimum) < 0
      if (!manifest || compare(manifest.version, current) <= 0) return false
      const key = manifest.version + '/' + manifest.minimum
      if (announced === key) return false
      const versionUrl = new URL(manifest.version + '/', base)
      const native = Boolean(manifest.macZip && await nativeSigned())
      const asset = native ? manifest.macZip : manifest.installer
      const destination = packagePath(manifest.version, native ? '.zip' : SUFFIXES[platform])
      if (await hasValidPackage(destination, asset)) {
        readyToPrompt = { manifest, native, destination }
        return true
      }
      const job = await ensureDownload(versionUrl, asset, destination, native ? 'update' : 'installer')
      if (!job.notifyOnComplete) job.notifyOnComplete = { manifest, native, destination, forcePrompt: false }
      try {
        await job.promise
      } catch {
        // 静默下载失败保留 .part，不打扰用户，冷却期后由下次触发继续续传。
        if (!stopped && pushFailureCooldownMs > 0) {
          lastPushFailure = { key, until: Date.now() + pushFailureCooldownMs }
        }
        return false
      }
      lastPushFailure = null
      readyToPrompt = { job }
      return true
    })().finally(() => {
      if (prefetchPromise === downloadTask) prefetchPromise = null
    })
    prefetchPromise = downloadTask
    const ok = await downloadTask
    if (!ok || !readyToPrompt) return false
    if (readyToPrompt.job) {
      await readyToPrompt.job.settled
    } else {
      await scheduleReadyPrompt(readyToPrompt.manifest, {
        native: readyToPrompt.native,
        destination: readyToPrompt.destination,
        forcePrompt: false,
      })
    }
    return true
  }

  function notifyAvailable(info) {
    if (stopped || installing || !info || typeof info.version !== 'string') return
    let newer = false
    try { newer = compare(info.version, current) > 0 } catch { return }
    if (!newer) return
    const minimum = typeof info.minimum === 'string' ? info.minimum : ''
    const key = info.version + '/' + minimum
    if (announced === key) return
    if (lastPushFailure && lastPushFailure.key === key && Date.now() < lastPushFailure.until) return
    if (pushTargetKey === key && (pushTimer || prefetchPromise)) return
    clearTimeout(pushTimer)
    pushTargetKey = key
    const maxDelay = info.required ? Math.min(pushJitterMs, 3000) : pushJitterMs
    const delayMs = maxDelay > 0 ? Math.floor(Math.random() * maxDelay) : 0
    pushTimer = setTimeout(() => {
      pushTimer = undefined
      pushTargetKey = ''
      void backgroundPrefetch().catch(() => {})
    }, delayMs)
    pushTimer.unref?.()
  }

  async function check({ startup = false, manual = false } = {}) {
    const manifest = await policy(manual)
    await cleanupOldPackages(manifest?.version)
    belowMinimum = !!manifest && compare(current, manifest.minimum) < 0
    if (!manifest || compare(manifest.version, current) <= 0) {
      if (manual) await message({ message: '当前没有可用的桌面更新。', detail: '当前版本 ' + current })
      return true
    }
    const required = compare(current, manifest.minimum) < 0
    const key = manifest.version + '/' + manifest.minimum
    if (!startup && !manual && announced === key) return true
    announced = key
    const versionUrl = new URL(manifest.version + '/', base)
    const native = Boolean(manifest.macZip && await nativeSigned())
    const asset = native ? manifest.macZip : manifest.installer
    const destination = packagePath(manifest.version, native ? '.zip' : SUFFIXES[platform])
    const prepared = await hasValidPackage(destination, asset)
    const activeJob = !prepared && activeDownloads.get(destination)?.sha256 === asset.sha256
      ? activeDownloads.get(destination)
      : undefined
    const runtimePrepared = !startup && native && prepared
    const activeTasks = runtimePrepared && Boolean(hasActiveTasks())
    const dismiss = required && startup ? '退出应用' : '稍后'
    let buttons
    if (native) {
      const primary = prepared
        ? (startup ? '安装并重启' : '立即安装并重启')
        : (activeJob ? (startup ? '查看进度并安装' : '查看下载进度') : (startup ? '下载并安装' : '下载更新'))
      buttons = [primary, dismiss]
    } else {
      const primary = prepared
        ? (startup && platform !== 'linux' ? '打开安装包' : '查看安装包')
        : (activeJob ? (startup ? '查看进度并安装' : '查看下载进度') : (startup ? '下载并安装' : '下载安装包'))
      buttons = [primary, dismiss]
    }
    const cancelId = buttons.length - 1
    const runtimeNotice = runtimePrepared
      ? [
          required ? '新的业务提交已暂停，重启安装后即可继续使用。' : '点击「立即安装并重启」将关闭当前窗口、完成更新并自动重新打开。',
          activeTasks ? '注意：当前有进行中的本机任务，立即重启将会中断这些任务。建议等待完成后再安装。' : null,
        ]
      : activeJob
        ? [
            `已在后台下载 ${Math.floor(activeJob.progress * 100)}%，完成后会自动提示安装。`,
          ]
        : [
            required
              ? (native ? '新的业务提交已暂停。下载完成后可立即重启安装。' : '新的业务提交已暂停。请等当前工作结束后安装。')
              : (native ? '下载期间当前工作可继续，完成后可选择立即安装并重启或稍后再装。' : '当前工作可继续。'),
          ]
    const titleMessage = prepared
      ? '桌面新版 ' + manifest.version + ' 已下载'
      : (activeJob ? '桌面新版 ' + manifest.version + ' 正在后台下载' : '发现桌面新版 ' + manifest.version)
    const response = await message({
      message: titleMessage,
      detail: [
        required ? '最低可用版本为 ' + manifest.minimum + '。' : '本次为可选更新。',
        ...(!startup ? runtimeNotice : []),
        manifest.notes,
      ].filter(Boolean).join('\n'),
      buttons,
      cancelId,
      defaultId: activeTasks ? cancelId : 0,
    })
    if (response.response < 0 || response.response === cancelId) return !(startup && required)
    const cancelOnClose = Boolean(startup && required)
    try {
      if (native) {
        if (!prepared) {
          const { hidden } = await downloadPackage(versionUrl, manifest.macZip, destination, 'update', { cancelOnClose, manifest, native: true })
          if (hidden) return true
        }
        if (startup) {
          await installNative(manifest, destination)
          return 'installing'
        }
        if (runtimePrepared) {
          if (!activeTasks && hasActiveTasks() && !await confirmActiveTaskInterrupt()) return true
          await installNative(manifest, destination)
          return 'installing'
        }
        const activeAfterDownload = Boolean(hasActiveTasks())
        const installReply = await message({
          message: '桌面新版 ' + manifest.version + ' 已下载',
          detail: [
            required ? '最低可用版本为 ' + manifest.minimum + '，新的业务提交已暂停。重启安装后即可继续使用。' : null,
            activeAfterDownload
              ? '注意：当前有进行中的本机任务，立即重启将会中断这些任务。建议等待完成后再安装。'
              : '点击「立即安装并重启」将关闭当前窗口、完成更新并自动重新打开；选择「稍后」可在下次启动或菜单中安装。',
          ].filter(Boolean).join('\n'),
          buttons: ['立即安装并重启', '稍后'],
          cancelId: 1,
          defaultId: activeAfterDownload ? 1 : 0,
        })
        if (installReply.response !== 0) return true
        if (!activeAfterDownload && hasActiveTasks() && !await confirmActiveTaskInterrupt()) return true
        await installNative(manifest, destination)
        return 'installing'
      }
      if (!prepared) {
        const { hidden } = await downloadPackage(versionUrl, manifest.installer, destination, 'installer', { cancelOnClose, manifest, native: false })
        if (hidden) return true
      }
      if (platform === 'linux') await fs.chmod(destination, 0o700)
      if (startup && platform !== 'linux') {
        const error = await shell.openPath(destination)
        if (error) throw new Error('无法打开安装包，请从更新目录手动安装。')
        return false
      }
      shell.showItemInFolder(destination)
      return !(startup && required)
    } catch (error) {
      if (!error?.cancelled) {
        await message({ type: 'warning', message: '本次更新未完成。', detail: error.message })
      }
      return !(startup && required)
    }
  }

  return {
    blocksRequest(method, pathname) {
      if (!belowMinimum || method !== 'POST' || !pathname.startsWith('/api/')) return false
      return !CONTINUATION_PATHS.has(pathname)
    },
    isBusy: () => Boolean(busy),
    isDownloading: () => activeDownloads.size > 0,
    startup: () => runExclusive(() => check({ startup: true })),
    manual: () => runExclusive(() => check({ manual: true }), error => message({ type: 'warning', message: '检查更新失败', detail: error.message })),
    prefetch: () => backgroundPrefetch(),
    notifyAvailable,
    watch() {
      timer = setInterval(() => { void backgroundPrefetch().catch(() => {}) }, 30 * 60 * 1000)
      timer.unref()
    },
    stop() {
      stopped = true
      clearInterval(timer)
      clearTimeout(pushTimer)
      shutdownController.abort(Object.assign(new Error('应用正在退出。'), { cancelled: true }))
    },
  }
}

module.exports = { createDesktopUpdates, validate, compare, downloadInstaller }
