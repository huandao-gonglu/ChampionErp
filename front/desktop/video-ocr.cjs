// 独立、不可见的本机识别页面。每个任务只能读取绑定的 MP4 和随包的模型、脚本资源。
const fs = require('node:fs')
const path = require('node:path')
const { Readable } = require('node:stream')
const { randomUUID } = require('node:crypto')

const origin = 'http://127.0.0.1'
const types = { '.js': 'text/javascript', '.mjs': 'text/javascript', '.html': 'text/html', '.wasm': 'application/wasm' }

function movieResponse(filename, range) {
  const { size } = fs.statSync(filename)
  const match = range && /^bytes=(\d+)-(\d*)$/.exec(range)
  const start = match ? Number(match[1]) : 0
  const end = match && match[2] ? Math.min(Number(match[2]), size - 1) : size - 1
  if (start > end || (range && !match)) return new Response(null, { status: 416 })
  const stream = fs.createReadStream(filename, { start, end })
  return new Response(Readable.toWeb(stream), {
    status: match ? 206 : 200,
    headers: { 'Content-Type': 'video/mp4', 'Content-Length': String(end - start + 1),
      'Accept-Ranges': 'bytes', 'Cache-Control': 'no-store',
      ...(match ? { 'Content-Range': 'bytes ' + start + '-' + end + '/' + size } : {}) },
  })
}

function createVideoRecognition({ WebContentsView, session, frontend, development }) {
  let tail = Promise.resolve()
  async function scan({ folder, params, signal, onProgress, verify }) {
    signal.throwIfAborted()
    const isolated = session.fromPartition('video-' + randomUUID(), { cache: false })
    isolated.setPermissionRequestHandler((_contents, _permission, respond) => respond(false))
    isolated.protocol.handle('http', async request => {
      const { pathname, origin: requestOrigin, search } = new URL(request.url)
      if (requestOrigin !== origin || request.method !== 'GET') return new Response(null, { status: 403 })
      if (pathname === '/input.mp4') return movieResponse(path.join(folder, verify ? 'movie' : 'input'), request.headers.get('range'))
      if (development && !pathname.startsWith('/api/') && !pathname.startsWith('/file')) {
        return fetch(development + pathname + search, { redirect: 'error' })
      }
      if (pathname !== '/video-ocr.html' && !/^\/assets\/[\w.-]+$/.test(pathname)) return new Response(null, { status: 403 })
      return new Response(await fs.promises.readFile(path.join(frontend, pathname)),
        { headers: { 'Content-Type': types[path.extname(pathname)] || 'application/octet-stream' } })
    })
    const view = new WebContentsView({ webPreferences: {
      session: isolated, contextIsolation: true, sandbox: true, nodeIntegration: false, backgroundThrottling: false,
      preload: path.join(__dirname, 'video-ocr-preload.cjs'),
    } })
    const page = view.webContents
    page.setWindowOpenHandler(() => ({ action: 'deny' }))
    page.on('will-navigate', event => event.preventDefault())
    let timer, abort
    try {
      return await new Promise((resolve, reject) => {
        abort = () => reject(new Error('本机字幕识别已取消'))
        signal.addEventListener('abort', abort, { once: true })
        timer = setTimeout(() => reject(new Error('本机字幕识别超时')), 1800000)
        page.once('render-process-gone', () => reject(new Error('本机字幕识别进程退出')))
        page.ipc.on('video:progress', (_event, value) => onProgress?.(value))
        page.ipc.once('video:finish', (_event, response) => {
          if (response.error) reject(new Error(response.error))
          else resolve(verify ? response.result : { files: [], ocr: response.result })
        })
        page.loadURL(origin + '/video-ocr.html').then(() => {
          page.send('video:scan', { ...params.options.scan, verify })
        }).catch(reject)
      })
    } finally {
      clearTimeout(timer)
      signal.removeEventListener('abort', abort)
      if (!page.isDestroyed()) page.close()
      isolated.protocol.unhandle('http')
    }
  }
  return options => {
    const run = tail.then(() => scan(options))
    tail = run.catch(() => {})
    return run
  }
}

module.exports = { createVideoRecognition, movieResponse }
