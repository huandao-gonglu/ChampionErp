import { PaddleOCR } from '@paddleocr/paddleocr-js'
import wasm from 'onnxruntime-web/ort-wasm-simd-threaded.jsep.wasm?url'
import detector from './models/PP-OCRv6_tiny_det.tar?url'
import recognizer from './models/PP-OCRv6_tiny_rec.tar?url'
import type { BackendOcrLine } from '@/types/workflow.generated'

function absolute(path: string) {
  return new URL(path, document.baseURI).href
}

// 显式持有 SDK 自带的 Worker，切换账号、推理超时或加载失败都可立即释放。
const entries = import.meta.glob<string>('../../node_modules/@paddleocr/paddleocr-js/dist/assets/worker-entry-*.js', {
  eager: true, query: '?url', import: 'default',
})

export async function createReader(signal = new AbortController().signal) {
  signal.throwIfAborted()
  const urls = Object.values(entries)
  if (urls.length !== 1) throw new Error('未找到本机识别组件')
  const worker = new Worker(urls[0], { type: 'module' })
  let stopped = false

  function close() {
    stopped = true
    worker.terminate()
  }

  async function run<T>(operation: Promise<T>, milliseconds: number): Promise<T> {
    let timeout: ReturnType<typeof setTimeout> | undefined
    let abort: () => void
    const cancel = new Promise<never>((_, reject) => {
      timeout = setTimeout(() => reject(new Error('本机识别超时，请重试')), milliseconds)
      abort = () => reject(signal.reason)
      signal.addEventListener('abort', abort, { once: true })
    })
    try {
      return await Promise.race([operation, cancel])
    } catch (error) {
      close()
      throw error
    } finally {
      clearTimeout(timeout)
      signal.removeEventListener('abort', abort!)
    }
  }

  const engine = await run(PaddleOCR.create({
    worker: { createWorker: () => worker },
    textDetectionModelName: 'PP-OCRv6_tiny_det',
    textRecognitionModelName: 'PP-OCRv6_tiny_rec',
    textDetectionModelAsset: { url: absolute(detector) },
    textRecognitionModelAsset: { url: absolute(recognizer) },
    textDetectionBatchSize: 1,
    textRecognitionBatchSize: 6,
    ortOptions: {
      backend: 'wasm', numThreads: 1, proxy: false,
      // SDK 0.4.2 透传给 ORT 的对象也可指定单文件，类型声明仅覆盖目录字符串。
      wasmPaths: { wasm: absolute(wasm) } as unknown as string,
    },
  }), 120_000)
  return {
    get stopped() { return stopped },
    async read(blob: Blob): Promise<BackendOcrLine[]> {
      const image = await createImageBitmap(blob)
      try {
        if (Math.max(image.width, image.height) > 8192 || image.width * image.height > 16_000_000) {
          throw new Error('图片过大，已跳过')
        }
        signal.throwIfAborted()
        const [result] = await run(engine.predict(image, { textDetLimitSideLen: 768, textDetLimitType: 'max' }), 60_000)
        if (!result || result.items.length > 256) throw new Error('识别结果超出范围')
        return result.items.filter(item => item.text.trim()).map(({ text, score, poly }) => ({
          text: text.trim(), score, poly: poly.map(pair => pair.map(Math.round)),
        }))
      } finally {
        image.close()
      }
    },
    close,
  }
}
