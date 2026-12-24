const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('videoRecognition', {
  listen: callback => ipcRenderer.once('video:scan', (_, input) => callback(input)),
  progress: value => ipcRenderer.send('video:progress', value),
  finish: result => ipcRenderer.send('video:finish', result),
})
