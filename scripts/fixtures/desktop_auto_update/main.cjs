// 无窗口验收程序：使用真实 Electron 更新器，不连接 ERP 业务服务或钥匙串。
const { app, autoUpdater } = require('electron')
const fs = require('node:fs')
const path = require('node:path')
const settings = require('./settings.json')
const control = JSON.parse(fs.readFileSync(path.join(settings.root, 'control.json'), 'utf8'))
const { createDesktopUpdates } = require('./updates.cjs')
const { canUseNativeUpdates } = require('./update-signature.cjs')

const report = path.join(settings.root, `${control.scenario}.jsonl`)
function record(event, extra = {}) {
  fs.appendFileSync(report, JSON.stringify({ event, version: app.getVersion(), pid: process.pid, executable: process.execPath, ...extra }) + '\n')
}
function fatal(error) {
  record('fatal', { message: error.stack })
  app.exit(3)
}
process.on('uncaughtException', fatal)
app.setPath('userData', path.join(settings.root, 'user-data', control.scenario))
let simulatedRuntimeActive = control.scenario === 'runtime-install' && app.getVersion() !== settings.targetVersion
let shutdownDone = false
app.on('before-quit', (event) => {
  record('quit', { simulatedRuntimeActive, shutdownDone })
  if (simulatedRuntimeActive && !shutdownDone) {
    event.preventDefault()
    shutdownDone = true
    simulatedRuntimeActive = false
    setTimeout(() => app.quit(), 50)
  }
})
const watchdog = setTimeout(() => { record('timeout'); app.exit(4) }, 90000)
app.whenReady().then(async () => {
  app.setActivationPolicy('prohibited')
  record('launched')
  autoUpdater.on('error', error => record('native-error', { message: error.message }))
  autoUpdater.on('update-downloaded', () => record('downloaded'))
  const prepareOnly = process.argv.includes('--prepare-update')
  const updates = createDesktopUpdates({
    app, autoUpdater, origin: settings.publicOrigin,
    nativeSigned: () => canUseNativeUpdates(path.resolve(process.resourcesPath, '../..'), { identifier: settings.identifier }),
    dialog: { showMessageBox: async options => {
      record('dialog', { message: options.message, detail: options.detail, buttons: options.buttons })
      if (prepareOnly && options.buttons?.includes('立即安装并重启')) return { response: 1 }
      return { response: 0 }
    } },
    shell: { openPath: () => { throw new Error('验收不允许改为手工安装') }, showItemInFolder: () => { throw new Error('验收不允许改为手工安装') } },
    showProgress: () => ({ update() {}, close() {} }),
    showInstalling: version => {
      record('show-installing', { targetVersion: version })
      return {
        update: text => record('installing-status', { text }),
        close: () => record('close-installing'),
      }
    },
    beforeInstall: async () => {
      record('before-install')
      await new Promise(resolve => setTimeout(resolve, 50))
      simulatedRuntimeActive = false
      shutdownDone = true
    },
    // 仅将测试的 HTTPS 发行站点映射到本机服务；下载、摘要及原生更新逻辑均为正式代码。
    fetcher: (url, options) => fetch(new URL(new URL(url).pathname, settings.feedOrigin), options),
  })
  if (app.getVersion() === settings.targetVersion) {
    await updates.startup()
    record('restarted')
    clearTimeout(watchdog)
    app.quit()
    return
  }
  if (prepareOnly) {
    await updates.manual()
    clearTimeout(watchdog)
    app.quit()
    return
  }
  const result = control.scenario === 'runtime-install' ? await updates.manual() : await updates.startup()
  record('result', { result })
  if (result !== 'installing') { clearTimeout(watchdog); app.quit() }
}).catch(fatal)
