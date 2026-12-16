import type { Plugin } from 'vite'

/**
 * PaddleOCR.js 0.4.2 的主模块会立即初始化 OpenCV，即使 SDK 的 Worker 已自带一份。
 * 将主线程的导入延至调用 getOpenCv 时。保留 SDK 自身的 Worker 和初始化流程。
 */
export function lazyPaddleOpenCv(): Plugin {
  return {
    name: 'paddle-lazy-opencv',
    enforce: 'pre',
    transform(code, id) {
      if (!id.endsWith('/@paddleocr/paddleocr-js/dist/index.mjs')) return
      const eager = 'import cvModule from "@techstark/opencv-js";'
      const getter = 'async function getOpenCv() {'
      if (!code.includes(eager) || !code.includes(getter)) {
        this.error('PaddleOCR.js 的 OpenCV 加载方式已变化，请复核是否仍需按需加载。')
      }
      return {
        code: code.replace(eager, '').replace(getter, getter + '\n  const { default: cvModule } = await import("@techstark/opencv-js");'),
        map: null,
      }
    },
  }
}
