// 命令行验证随桌面版交付的 PP-OCRv6，使用隔离的运行目录，不连接 ERP 或用户会话。
const { app, WebContentsView, session } = require('electron')
const path = require('node:path')
const fs = require('node:fs')
const os = require('node:os')
const { createVideoRecognition } = require('../front/desktop/video-ocr.cjs')

const [input, frameRate, durationSec, output, verification] = process.argv.slice(2)
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'erp-video-ocr-'))
app.setPath('userData', temp)
app.disableHardwareAcceleration()
app.dock?.hide()
app.whenReady().then(async () => {
  if (!input || !output || !(Number(frameRate) > 0) || !(Number(durationSec) > 0)) {
    throw new Error('参数依次为原片、帧率、时长、结果文件及可选的原片 OCR JSON（成片复查时提供）')
  }
  const verify = verification ? JSON.parse(fs.readFileSync(verification, 'utf8')).ocr.segments : undefined
  fs.copyFileSync(input, path.join(temp, verify ? 'movie' : 'input'))
  const scan = createVideoRecognition({ WebContentsView, session, frontend: path.resolve(__dirname, '../front/dist-desktop') })
  let last = -10
  const result = await scan({ folder: temp, signal: new AbortController().signal, verify,
    params: { options: { scan: { fps: Number(frameRate), duration: Number(durationSec) } } },
    onProgress: percent => {
      if (percent < last + 10) return
      last = percent
      console.log('识别进度', percent)
    },
  })
  fs.writeFileSync(output, JSON.stringify(result, null, 2) + '\n')
  console.log('已保存本机识别回执', output, result.ocr?.status || '成片复查')
}).catch(error => {
  process.exitCode = 1
  console.error(error)
}).finally(() => {
  fs.rmSync(temp, { recursive: true, force: true })
  app.exit(process.exitCode || 0)
})
