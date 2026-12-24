// 隔离验收客户端。直接加载安装包内的连接、识别器和执行器，只连接回环地址上的临时 ERP。
const { app, WebContentsView, session } = require('electron')
const path = require('node:path')
const fs = require('node:fs')
const readline = require('node:readline')
const { once } = require('node:events')

const [resources, directory] = process.argv.slice(2)
const source = path.join(resources, 'app.asar')
const workspace = path.join(directory, 'electron')
fs.mkdirSync(workspace, { recursive: true, mode: 0o700 })
app.setPath('userData', workspace)
app.disableHardwareAcceleration()
app.dock?.hide()

async function run() {
  const { startRuntime, runtimeExecutable } = require(path.join(source, 'desktop/runtime.cjs'))
  const { connectDesktop } = require(path.join(source, 'desktop/connection.cjs'))
  const { createVideoRecognition } = require(path.join(source, 'desktop/video-ocr.cjs'))
  const lines = readline.createInterface({ input: process.stdin })
  const [input] = await once(lines, 'line')
  const { baseUrl, headers, token } = JSON.parse(input)
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(baseUrl)) throw new Error('仅允许本机临时 ERP')
  await app.whenReady()
  const ocr = createVideoRecognition({ WebContentsView, session, frontend: path.join(source, 'dist-desktop') })
  const root = path.join(directory, 'backend')
  const runtime = startRuntime(runtimeExecutable(resources), root)
  let connection
  try {
    await runtime.started
    async function measure(operation, params, run) {
      const start = performance.now()
      try {
        return await run()
      } finally {
        console.log(JSON.stringify({ operation, task_id: params.task_id, elapsed_ms: Math.round(performance.now() - start) }))
      }
    }
    const instrumented = {
      ...runtime,
      perform: task => measure(task.operation, task.params, () => runtime.perform(task)),
    }
    connection = await connectDesktop(baseUrl, instrumented, {
      session: { headers: () => headers }, localApi: { token },
      video: {
        root: path.join(root, 'video'), idleMs: 150,
        ocr: options => measure(options.verify ? 'verify' : 'ocr', options.params, () => ocr(options)),
      },
    })
    console.log('ready')
    await Promise.race([once(lines, 'line'), once(lines, 'close')])
  } finally {
    lines.close()
    await connection?.stop()
    await runtime.stop()
  }
}

run().then(() => app.exit(0), error => { console.error(error.message); app.exit(1) })
