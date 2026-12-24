import { DOMWrapper, enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/api/client'
import { setAccountIdentity } from '@/utils/accountTransport'
import { scanDesktopSubtitles } from '@/api/videoTasks'
import ProductVideoPanel from '../ProductVideoPanel.vue'

vi.mock('@/api/videoTasks', async importOriginal => ({ ...await importOriginal<typeof import('@/api/videoTasks')>(), scanDesktopSubtitles: vi.fn(), videoTasks: async () => ({ items: [], more: false, connected: true }) }))

const asset = {
  id: 'a'.repeat(64), filename: '冰爪.mp4', width: 810, height: 1080,
  duration: 27.7, fps: 30, size_bytes: 8090000, codec: 'h264',
}
const segment = {
  sourceText: '适合多种场合', startSec: 10.733, endSec: 15.5,
  x: 0.2, y: 0.7, w: 0.6, h: 0.1, confidence: 0.96,
}
const saved = new Map<string, string>()
const translated = { data: { translations: { sub_0: 'Подходят для разных условий' } } }

enableAutoUnmount(afterEach)
beforeEach(() => {
  saved.clear()
  setAccountIdentity('account1')
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => saved.set(key, value),
    removeItem: (key: string) => saved.delete(key),
  })
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { builtin: [], history: [], items: [] } })
  vi.mocked(scanDesktopSubtitles).mockClear().mockResolvedValue([segment])
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  setAccountIdentity('')
})

async function editor(productId = 'p1') {
  const wrapper = mount(ProductVideoPanel, {
    props: { productId, loading: false },
    attachTo: document.body,
  })
  const open = async (item = asset) => {
    wrapper.vm.openAudioEditor(item)
    await flushPromises()
    await vi.dynamicImportSettled()
  }
  await open()
  const dialog = () => new DOMWrapper(document.querySelector('dialog.video-editor-drawer[open]')!)
  const button = (name: string) => dialog().findAll('button').find(b => b.text() === name)!
  const close = async () => {
    await dialog().get('button[aria-label^="关闭编辑视频"]').trigger('click')
    await flushPromises()
  }
  const scan = async () => {
    await dialog().get('[data-testid="auto-detect-subtitles-btn"]').trigger('click')
    await flushPromises()
  }
  const seek = (time: number) => dialog().get('input[aria-label="视频预览进度"]').setValue(String(time))
  const split = async (time: number) => {
    await seek(time)
    await dialog().get('[data-testid="video-split"]').trigger('click')
  }
  const remove = async (index: number) => {
    await dialog().get(`[aria-label="选中视频片段 ${index}"]`).trigger('click')
    await dialog().get('[data-testid="video-delete-clip"]').trigger('click')
  }
  const addMask = async (start: number, end: number) => {
    const stage = dialog().get('[data-testid="video-edit-stage"]')
    vi.spyOn(stage.element, 'getBoundingClientRect').mockReturnValue({ width: 400, height: 400, top: 0, left: 0 } as DOMRect)
    await dialog().get('[data-testid="btn-manual-mask"]').trigger('click')
    await stage.trigger('pointerdown', { pointerId: 10, button: 0, clientX: 40, clientY: 300 })
    await stage.trigger('pointermove', { pointerId: 10, clientX: 360, clientY: 360 })
    await stage.trigger('pointerup', { pointerId: 10 })
    await dialog().get('[aria-label="打码区域 1 开始秒"]').setValue(String(start))
    await dialog().get('[aria-label="打码区域 1 结束秒"]').setValue(String(end))
  }
  return { wrapper, dialog, button, open, close, scan, seek, split, remove, addMask }
}

describe('视频编辑工作区', () => {
  it('识别前选择仅去除原字幕，剪辑后识别、重扫、恢复草稿和生成全程不请求翻译', async () => {
    const post = vi.spyOn(apiClient, 'post')
    const { dialog, button, scan, split, remove, close, open } = await editor()
    expect(button('翻译并替换').attributes('aria-pressed')).toBe('true')
    await split(5)
    await remove(1)
    await button('仅去除原字幕').trigger('click')
    expect(button('自动识别并去除字幕').attributes('disabled')).toBeUndefined()
    expect(dialog().find('[aria-label="字幕翻译目标语言"]').exists()).toBe(false)
    expect(dialog().find('[aria-label="原字幕遮挡方式"] option[value="none"]').exists()).toBe(false)
    await dialog().get('[data-testid="subtitle-erase-mode-select"]').setValue('inpaint')
    await scan()
    expect(dialog().find('[data-testid="subtitle-erase-layer"]').exists()).toBe(true)
    expect(dialog().find('[data-testid="video-subtitle-preview"]').exists()).toBe(false)
    expect(dialog().find('textarea').exists()).toBe(false)
    expect(dialog().get('[data-track="subtitle"]').text()).toContain(segment.sourceText)
    vi.mocked(scanDesktopSubtitles).mockResolvedValueOnce([{ ...segment, y: 0.65 }])
    await scan()
    expect(dialog().get('[data-testid="video-subtitle-box"]').attributes('style')).toContain('top: 65%')
    await dialog().get('[aria-label="第 1 条字幕结束秒"]').setValue('9')
    await close()
    await open()
    expect(button('仅去除原字幕').attributes('aria-pressed')).toBe('true')
    expect(button('生成新视频').attributes('disabled')).toBeUndefined()
    expect(post).not.toHaveBeenCalled()
    post.mockResolvedValueOnce({ data: { video_id: 'b', video_pool: [asset], updated_at: '2' } })
    await button('生成新视频').trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledTimes(1)
    expect(post).toHaveBeenCalledWith('/api/video-pool/reprocess', expect.objectContaining({
      masks: [expect.objectContaining({
        x: 0.2, y: 0.65, w: 0.6, h: 0.1, style: 'inpaint', start_sec: 5.733, end_sec: 9,
      })],
    }))
    expect(post.mock.calls[0]![1]).not.toHaveProperty('subtitles')
  })

  it('切换模式复用识别结果，点补译时跳过手填的同语种文案，往返保留时间和译文', async () => {
    const post = vi.spyOn(apiClient, 'post').mockResolvedValueOnce(translated)
    vi.mocked(scanDesktopSubtitles).mockResolvedValueOnce([
      { ...segment, sourceText: '冰爪', startSec: 2, endSec: 5 }, segment,
    ])
    const { dialog, button, scan } = await editor()
    await button('仅去除原字幕').trigger('click')
    await scan()
    await dialog().get('[aria-label="第 1 条字幕开始秒"]').setValue('1.5')
    await button('翻译并替换').trigger('click')
    expect(button('生成新视频').attributes('disabled')).toBeDefined()
    expect(post).not.toHaveBeenCalled()
    await dialog().get('textarea').setValue('Ледоступы')
    await button('翻译已识别字幕').trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/text-translate', {
      target_language: 'ru', content: { sub_0: segment.sourceText },
    }, expect.any(Object))
    expect(button('生成新视频').attributes('disabled')).toBeUndefined()
    await button('仅去除原字幕').trigger('click')
    expect(dialog().find('[data-testid="video-subtitle-preview"]').exists()).toBe(false)
    expect(dialog().get('[data-track="subtitle"] button').attributes('title')).not.toContain('Ледоступы')
    await button('翻译并替换').trigger('click')
    expect(dialog().findAll('textarea').map(item => item.element.value))
      .toEqual(['Ледоступы', translated.data.translations.sub_0])
    expect(dialog().get<HTMLInputElement>('[aria-label="第 1 条字幕开始秒"]').element.value).toBe('1.5')
    expect(scanDesktopSubtitles).toHaveBeenCalledTimes(1)
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('翻译失败后可直接去除原字幕，不遮挡自动改为模糊，撤销可恢复，清空保留选中模式', async () => {
    vi.spyOn(apiClient, 'post').mockRejectedValueOnce(new Error('翻译超时'))
    const { dialog, button, scan } = await editor()
    const style = () => dialog().get<HTMLSelectElement>('[data-testid="subtitle-erase-mode-select"]')
    await style().setValue('none')
    await scan()
    expect(dialog().text()).toContain('翻译超时')
    await button('仅去除原字幕').trigger('click')
    expect(style().element.value).toBe('blur')
    expect(dialog().text()).not.toContain('翻译超时')
    expect(button('生成新视频').attributes('disabled')).toBeUndefined()
    await dialog().get('[aria-label="撤销"]').trigger('click')
    expect(button('翻译并替换').attributes('aria-pressed')).toBe('true')
    expect(style().element.value).toBe('none')
    await dialog().get('[aria-label="重做"]').trigger('click')
    await button('清空区域').trigger('click')
    expect(button('仅去除原字幕').attributes('aria-pressed')).toBe('true')
    expect(button('生成新视频').attributes('disabled')).toBeDefined()
  })

  it('取消去字幕重扫后切回翻译，迟到的识别结果不会覆盖草稿或发起翻译', async () => {
    const post = vi.spyOn(apiClient, 'post').mockResolvedValueOnce(translated)
    const { dialog, button, scan } = await editor()
    await scan()
    await dialog().get('textarea').setValue('已校对的文案')
    await button('仅去除原字幕').trigger('click')
    let finish!: () => void
    vi.mocked(scanDesktopSubtitles).mockImplementationOnce(async () => {
      await new Promise<void>(resolve => { finish = resolve })
      return [{ ...segment, sourceText: '迟到的结果' }]
    })
    await scan()
    expect(button('翻译并替换').attributes('disabled')).toBeDefined()
    await button('取消').trigger('click')
    await button('翻译并替换').trigger('click')
    finish()
    await flushPromises()
    expect(dialog().get('textarea').element.value).toBe('已校对的文案')
    expect(dialog().get('[data-track="subtitle"]').text()).toContain(segment.sourceText)
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('分割不改变时长，删中段同步移动字幕与打码，撤销和重新打开后仍能准确提交', async () => {
    const post = vi.spyOn(apiClient, 'post').mockResolvedValueOnce(translated)
      .mockResolvedValueOnce({ data: { video_id: 'b', video_pool: [asset], updated_at: '2' } })
    const { dialog, open, close, button, split, remove, seek, scan, addMask } = await editor()
    const progress = () => dialog().get('input[aria-label="视频预览进度"]')
    expect(dialog().get('[data-testid="video-split"]').attributes('disabled')).toBeDefined()
    expect(dialog().get('[data-testid="video-delete-clip"]').attributes('disabled')).toBeDefined()
    await split(5)
    await split(8)
    expect(dialog().findAll('[data-track="video"] button')).toHaveLength(3)
    expect(progress().attributes('max')).toBe('27.7')
    expect(button('生成新视频').attributes('disabled')).toBeDefined()
    await scan()
    await addMask(4, 10)
    await remove(2)
    expect(progress().attributes('max')).toBe('24.7')
    expect(dialog().get('video').element.currentTime).toBeCloseTo(8)
    expect(dialog().text()).toContain('00:07.733')
    await seek(6)
    expect(dialog().get('video').element.currentTime).toBeCloseTo(9)
    await dialog().get('[aria-label="撤销"]').trigger('click')
    expect(dialog().text()).toContain('00:10.733')
    expect(progress().attributes('max')).toBe('27.7')
    await dialog().get('[aria-label="重做"]').trigger('click')
    await close()
    await open()
    expect(progress().attributes('max')).toBe('24.7')
    await button('生成新视频').trigger('click')
    await flushPromises()
    expect(post.mock.calls.at(-1)![1]).toMatchObject({
      segments: [{ start_frame: 0, end_frame: 150 }, { start_frame: 240, end_frame: 831 }],
      masks: [{ start_sec: 4, end_sec: 7 }], subtitles: [{ start_sec: 7.733, end_sec: 12.5 }],
    })
  })

  it('删除首尾后只保留中间画面，定位与重识别均使用剪辑时间轴，可单独导出剪辑', async () => {
    const post = vi.spyOn(apiClient, 'post').mockResolvedValueOnce(translated)
      .mockResolvedValueOnce({ data: { video_id: 'b', video_pool: [asset], updated_at: '2' } })
    const { dialog, split, remove, button, scan, close, open } = await editor()
    await split(5)
    await remove(1)
    expect(dialog().get('video').element.currentTime).toBeCloseTo(5)
    await split(7)
    await remove(2)
    await close()
    await open()
    await dialog().get('video').trigger('loadedmetadata')
    expect(dialog().get('video').element.currentTime).toBeCloseTo(5)
    expect(dialog().get('[data-testid="video-delete-clip"]').attributes('disabled')).toBeDefined()
    vi.mocked(scanDesktopSubtitles).mockResolvedValueOnce([
      { ...segment, startSec: 1, endSec: 4 }, segment, { ...segment, startSec: 17, endSec: 18 },
    ])
    await scan()
    expect(dialog().findAll('textarea')).toHaveLength(1)
    expect(dialog().text()).toContain('00:05.733 – 00:07.000')
    await button('清空字幕').trigger('click')
    await button('生成新视频').trigger('click')
    await flushPromises()
    expect(post.mock.calls.at(-1)![1]).toEqual({
      product_id: 'p1', video_id: asset.id, audio_mode: 'keep', segments: [{ start_frame: 150, end_frame: 360 }],
    })
  })

  it('预览跨越切口后跳到下一段，播放头与前后逐帧都按成片定位', async () => {
    const { dialog, split, remove, seek } = await editor()
    await split(5)
    await split(8)
    await remove(2)
    const video = dialog().get('video')
    const el = video.element
    await seek(4.98)
    await dialog().get('[aria-label="下一帧"]').trigger('click')
    expect(el.currentTime).toBeCloseTo(8 + 0.5 / 30)
    await dialog().get('[aria-label="上一帧"]').trigger('click')
    expect(el.currentTime).toBeCloseTo(5 - 0.5 / 30)
    let frame!: VideoFrameRequestCallback
    el.requestVideoFrameCallback = cb => { frame = cb; return 1 }
    el.cancelVideoFrameCallback = vi.fn()
    await video.trigger('play')
    el.currentTime = 5
    frame(0, { mediaTime: 5 } as VideoFrameCallbackMetadata)
    expect(el.currentTime).toBeCloseTo(8)
    el.currentTime = 9
    frame(0, { mediaTime: 9 } as VideoFrameCallbackMetadata)
    await video.trigger('pause')
    expect(dialog().text()).toContain('00:06.000')
  })

  it('拖打码条中间等长平移，松手记一次，取消和越界均不丢失原始时长', async () => {
    const { dialog, addMask } = await editor()
    await addMask(3, 5)
    const track = dialog().get('[data-track="mask"]')
    vi.spyOn(track.element, 'getBoundingClientRect').mockReturnValue({ width: 831, left: 0 } as DOMRect)
    const drag = async (dx: number, cancel = false) => {
      const body = track.get('button')
      await body.trigger('pointerdown', { pointerId: 4, button: 0, clientX: 100 })
      await body.trigger('pointermove', { pointerId: 4, clientX: 100 + dx })
      await body.trigger(cancel ? 'pointercancel' : 'pointerup', { pointerId: 4 })
    }
    const times = () => ['开始', '结束'].map(label =>
      Number((dialog().get(`[aria-label="打码区域 1 ${label}秒"]`).element as HTMLInputElement).value))
    await drag(60, true)
    expect(times()).toEqual([3, 5])
    await drag(60)
    expect(times()).toEqual([5, 7])
    await dialog().get('[aria-label="撤销"]').trigger('click')
    expect(times()).toEqual([3, 5])
    await drag(-300)
    expect(times()).toEqual([0, 2])
    await drag(1000)
    expect(times()).toEqual([25.7, 27.7])
  })

  it('桌面马赛克按源像素缩小后放大，切回原片清除叠层', async () => {
    vi.stubGlobal('championDesktop', { localOperations: true })
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce(translated)
    const ctx = { clearRect: vi.fn(), save: vi.fn(), restore: vi.fn(), drawImage: vi.fn(), imageSmoothingEnabled: true }
    vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue(ctx as unknown as CanvasRenderingContext2D)
    const { dialog, scan } = await editor()
    const video = dialog().get('video').element
    Object.defineProperties(video, {
      readyState: { value: 2 }, videoWidth: { value: asset.width }, videoHeight: { value: asset.height },
    })
    await scan()
    await dialog().get('[data-testid="subtitle-erase-mode-select"]').setValue('mosaic')
    await flushPromises()
    expect(ctx.drawImage).toHaveBeenCalledWith(video, 162, 756, 486, 108, 0, 0, 24, 5)
    expect(ctx.drawImage).toHaveBeenCalledWith(expect.any(HTMLCanvasElement), 0, 0, 24, 5, 63, 294, 189, 42)
    expect(ctx.imageSmoothingEnabled).toBe(false)
    ctx.drawImage.mockClear()
    ctx.clearRect.mockClear()
    await dialog().get('[data-testid="preview-original"]').trigger('click')
    await flushPromises()
    expect(ctx.clearRect).toHaveBeenCalledWith(0, 0, 315, 420)
    expect(ctx.drawImage).not.toHaveBeenCalled()
  })

  it('识别无结果时仍可手动添加字幕，越界和倒置时间在生成前提示', async () => {
    vi.mocked(scanDesktopSubtitles).mockResolvedValueOnce([])
    const { dialog, scan, button } = await editor()
    await scan()
    await button('手动添加字幕').trigger('click')
    await dialog().get('textarea').setValue('Ледоступы')
    const end = dialog().get('input[aria-label="第 1 条字幕结束秒"]')
    await end.setValue('30')
    expect(dialog().text()).toContain('时间超出视频时长')
    expect(button('生成新视频').attributes('disabled')).toBeDefined()
    await end.setValue('0')
    expect(dialog().text()).toContain('结束时间必须大于开始时间')
    await end.setValue('3')
    expect(button('生成新视频').attributes('disabled')).toBeUndefined()
  })

  it('编辑与原片、纯净预览可在暂停时切换，逐帧定位不改变草稿', async () => {
    const { dialog } = await editor()
    const el = dialog().get('video').element
    await dialog().get('[data-testid="btn-toggle-orig-audio"]').trigger('click')
    expect(el.muted).toBe(true)
    const draft = [...saved.values()]
    await dialog().get('[data-testid="preview-original"]').trigger('click')
    expect(el.muted).toBe(false)
    expect(dialog().find('[data-testid="video-crop-box"]').exists()).toBe(false)
    await dialog().get('[data-testid="preview-clean"]').trigger('click')
    expect(el.muted).toBe(true)
    expect(dialog().find('[data-testid="video-crop-box"]').exists()).toBe(false)
    await dialog().get('button[aria-label="下一帧"]').trigger('click')
    expect(Math.floor(el.currentTime * asset.fps)).toBe(1)
    await dialog().trigger('keydown', { key: 'ArrowLeft' })
    expect(Math.floor(el.currentTime * asset.fps)).toBe(0)
    await dialog().get('[data-testid="preview-edit"]').trigger('click')
    expect(dialog().find('[data-testid="video-crop-box"]').exists()).toBe(true)
    expect([...saved.values()]).toEqual(draft)
  })

  it('草稿按账号、商品、原视频隔离，生成失败后可恢复并重试，成功后清除', async () => {
    const post = vi.spyOn(apiClient, 'post')
      .mockRejectedValueOnce(new Error('转码失败'))
      .mockResolvedValueOnce({ data: { video_id: 'b', video_pool: [asset], updated_at: '2' } })
    const { dialog, open, close, button } = await editor()
    await dialog().get('[data-testid="btn-toggle-orig-audio"]').trigger('click')
    expect(saved.size).toBe(1)
    await close()
    await open({ ...asset, id: 'c'.repeat(64) })
    expect(button('生成新视频').attributes('disabled')).toBeDefined()
    await close()
    const other = await editor('p2')
    expect(other.button('生成新视频').attributes('disabled')).toBeDefined()
    await other.close()
    setAccountIdentity('account2')
    await open()
    expect(button('生成新视频').attributes('disabled')).toBeDefined()
    await close()
    setAccountIdentity('account1')
    await open()
    expect(dialog().text()).toContain('已恢复本机草稿')
    await button('生成新视频').trigger('click')
    await flushPromises()
    expect(saved.size).toBe(1)
    await open()
    expect(dialog().get('[data-testid="btn-toggle-orig-audio"]').attributes('aria-pressed')).toBe('false')
    await button('生成新视频').trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledTimes(2)
    expect(post.mock.calls[1]![1]).toEqual(post.mock.calls[0]![1])
    expect(saved.size).toBe(0)
  })

  it('生成期间另一窗口更新了草稿，旧回执不删除新编辑', async () => {
    let finish!: () => void
    vi.spyOn(apiClient, 'post').mockImplementationOnce(async () => {
      await new Promise<void>(resolve => { finish = resolve })
      return { data: { video_id: 'b', video_pool: [asset], updated_at: '2' } }
    })
    const { dialog, button } = await editor()
    await dialog().get('[data-testid="btn-toggle-orig-audio"]').trigger('click')
    await button('生成新视频').trigger('click')
    await flushPromises()
    const other = await editor()
    await other.button('手动添加字幕').trigger('click')
    await other.dialog().get('textarea').setValue('Ледоступы')
    await other.close()
    finish()
    await flushPromises()
    await other.open()
    expect(other.dialog().get('textarea').element.value).toBe('Ледоступы')
  })

  it('识别后翻译失败不回填中文，重翻、切语言及清空后的撤销均可用', async () => {
    const post = vi.spyOn(apiClient, 'post').mockRejectedValueOnce(new Error('翻译超时'))
    const { dialog, button, scan } = await editor()
    await scan()
    expect(dialog().get('textarea').element.value).toBe('')
    expect(button('生成新视频').attributes('disabled')).toBeDefined()
    post.mockResolvedValueOnce(translated)
    await button('重翻').trigger('click')
    await flushPromises()
    expect(button('生成新视频').attributes('disabled')).toBeUndefined()
    await dialog().get('select[aria-label="字幕翻译目标语言"]').setValue('en')
    expect(button('生成新视频').attributes('disabled')).toBeDefined()
    post.mockResolvedValueOnce({ data: { translations: { sub_0: 'For different conditions' } } })
    await button('翻译为英语').trigger('click')
    await flushPromises()
    await dialog().get('textarea').setValue('For any occasion')
    post.mockRejectedValueOnce(new Error('重新识别后翻译超时'))
    await scan()
    expect(dialog().get('textarea').element.value).toBe('For any occasion')
    await button('清空字幕').trigger('click')
    expect(dialog().find('textarea').exists()).toBe(false)
    await dialog().get('[aria-label="撤销"]').trigger('click')
    expect(dialog().get('textarea').element.value).toBe('For any occasion')
    await dialog().get('[aria-label="重做"]').trigger('click')
    expect(dialog().find('textarea').exists()).toBe(false)
  })

  it('分开拖动译文与原字遮罩，连续移动合并为一步，并提交同一时段的两个独立区域', async () => {
    const post = vi.spyOn(apiClient, 'post').mockResolvedValueOnce(translated)
      .mockResolvedValueOnce({ data: { video_id: 'b', video_pool: [asset], updated_at: '2' } })
    const { dialog, scan, button } = await editor()
    await scan()
    await dialog().get('[data-testid="toggle-subtitle-link"]').trigger('click')
    const stage = dialog().get('[data-testid="video-edit-stage"]')
    vi.spyOn(stage.element, 'getBoundingClientRect').mockReturnValue({ width: 400, height: 400, top: 0, left: 0 } as DOMRect)
    const box = () => dialog().get('[data-testid="video-subtitle-box"]')
    const drag = async (delta: number) => {
      await box().trigger('pointerdown', { pointerId: 5, button: 0, clientX: 100, clientY: 280 })
      for (const step of [delta / 2, delta]) {
        await stage.trigger('pointermove', { pointerId: 5, clientX: 100, clientY: 280 + step })
      }
      await stage.trigger('pointerup', { pointerId: 5 })
    }
    await drag(-80)
    expect(box().attributes('style')).toContain('top: 50%')
    expect(dialog().get('[data-testid="subtitle-erase-layer"]').attributes('style')).toContain('top: 70%')
    await dialog().get('[aria-label="撤销"]').trigger('click')
    expect(box().attributes('style')).toContain('top: 70%')
    await dialog().get('[aria-label="重做"]').trigger('click')
    await button('移动原字遮罩').trigger('click')
    await drag(40)
    await button('生成新视频').trigger('click')
    await flushPromises()
    expect(post.mock.calls.at(-1)![1]).toMatchObject({
      masks: [{ style: 'blur', y: 0.8, start_sec: 10.733, end_sec: 15.5 }],
      subtitles: [{ erase_mode: 'none', y: 0.5, start_sec: 10.733, end_sec: 15.5 }],
    })
  })

  it('时间轴点击跳转，拖动边缘吸附至帧，取消拖动不改时间', async () => {
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce(translated)
    const { dialog, scan } = await editor()
    await scan()
    const track = dialog().get('[data-track="subtitle"]')
    vi.spyOn(track.element, 'getBoundingClientRect').mockReturnValue({ width: 831, left: 0 } as DOMRect)
    await track.get('button').trigger('click')
    expect(dialog().get('video').element.currentTime).toBeGreaterThan(10.733)
    for (const action of ['pointercancel', 'pointerup']) {
      const handle = track.get('[data-trim="end_sec"]')
      await handle.trigger('pointerdown', { pointerId: 10, button: 0, clientX: 465 })
      await handle.trigger('pointermove', { pointerId: 10, clientX: 466 })
      await handle.trigger(action, { pointerId: 10 })
      const end = dialog().get('input[aria-label="第 1 条字幕结束秒"]').element as HTMLInputElement
      expect(Number(end.value)).toBe(action === 'pointercancel' ? 15.5 : 15.533)
    }
  })
})

it('继续编辑按工程原片恢复遮罩并只改一段，普通原片的本机草稿保持独立', async () => {
  const { wrapper, close, dialog, open, addMask, button } = await editor()
  await addMask(2, 4)
  await close()
  const projectId = 'c'.repeat(64)
  const masks = [1, 4].map(start => ({
    x: 0.15, y: 0.72, w: 0.68, h: 0.1, style: 'inpaint', start_sec: start, end_sec: start + 2,
  }))
  vi.mocked(apiClient.get).mockResolvedValueOnce({ data: {
    project_id: projectId, source: asset, missing_images: [], missing_music: false,
    project: { options: { audio_mode: 'mute', masks }, preset: 'clean', corrections: [], target_language: '',
      images: [], quality: { passed: true }, ocr: { segments: [segment, segment], trusted: [0, 1] } },
  } })
  await wrapper.vm.openAudioEditor({ ...asset, id: 'b'.repeat(64), project_id: projectId })
  await flushPromises()
  await vi.dynamicImportSettled()
  expect(dialog().get('h3').text()).toContain('编辑视频')
  expect(button('仅去除原字幕').attributes('aria-pressed')).toBe('true')
  await dialog().get('[aria-label="第 1 条字幕结束秒"]').setValue('2.5')
  const post = vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ data: { video_id: 'd', video_pool: [asset] } })
  await button('生成新视频').trigger('click')
  await flushPromises()
  expect(post).toHaveBeenCalledWith('/api/video-pool/reprocess', expect.objectContaining({
    parent_id: projectId, video_id: asset.id, masks: [
      expect.objectContaining({ ...masks[0], end_sec: 2.5 }), expect.objectContaining(masks[1]!),
    ],
  }))
  await open()
  expect((dialog().get('[aria-label="打码区域 1 开始秒"]').element as HTMLInputElement).value).toBe('2')
})

it('图集工程缺图保留原始位置，不能用商品池默认图补齐', async () => {
  const projectId = 'c'.repeat(64)
  const images = ['first', 'middle', 'last'].map(id => ({ id, sha256: 'a'.repeat(64) }))
  const pool = ['first', 'last', 'more'].map(id => ({ id, path: id, url: id, previewUrl: id,
    origin: 'source', usage: 'product', platforms: [], isMain: false, selected: false, status: 'ready',
    width: 1080, height: 1080, targetLanguage: 'ru' }))
  vi.mocked(apiClient.get).mockResolvedValueOnce({ data: {
    project_id: projectId, missing_images: [2], missing_music: false,
    project: { options: { audio_mode: 'mute', seconds_per_image: 4, aspect_ratio: '9:16' }, preset: 'slideshow',
      images, quality: { passed: true } },
  } })
  const wrapper = mount(ProductVideoPanel, { props: { productId: 'p', loading: false, images: pool },
    attachTo: document.body })
  await wrapper.vm.openProject(projectId)
  await flushPromises()
  await vi.dynamicImportSettled()
  const dialog = new DOMWrapper(document.body.querySelector('[data-testid="video-compose-dialog"]')!)
  expect(dialog.findAll('[data-testid="compose-selected-item"]')).toHaveLength(3)
  expect(dialog.text()).toContain('第 2 张图片缺失')
  expect(dialog.text()).toContain('9:16')
  expect(dialog.text()).toContain('4s')
  await dialog.get('[aria-label="移出第 2 张图片"]').trigger('click')
  expect(dialog.findAll('[data-testid="compose-selected-item"]')).toHaveLength(2)
  expect(dialog.text()).not.toContain('第 2 张图片缺失')
})

it('图集重开按原图恢复取景，调序、恢复全图和移除后仅提交仍有效的裁剪', async () => {
  const projectId = 'a'.repeat(64)
  const ids = ['first', 'second', 'last']
  const pool = ids.map(id => ({ id, path: id, url: id, previewUrl: id, origin: 'source', usage: 'product',
    platforms: [], isMain: false, selected: false, status: 'ready', width: 1080, height: 1080 }))
  const crops = ids.map(image_id => ({ image_id, x: 0, y: 0.2, w: 1, h: 0.8 }))
  vi.mocked(apiClient.get).mockResolvedValueOnce({ data: {
    project_id: projectId, missing_images: [], missing_music: false,
    project: { options: { audio_mode: 'mute', image_crops: crops }, preset: 'slideshow',
      images: ids.map(id => ({ id, sha256: 'b'.repeat(64) })), quality: { passed: true } },
  } })
  const post = vi.spyOn(apiClient, 'post').mockResolvedValue({ data: { video_id: 'a', video_pool: [] } })
  const wrapper = mount(ProductVideoPanel, { props: { productId: 'p', loading: false, images: pool },
    attachTo: document.body })
  await wrapper.vm.openProject(projectId)
  await flushPromises()
  await vi.dynamicImportSettled()
  const dialog = new DOMWrapper(document.body.querySelector('[data-testid="video-compose-dialog"]')!)
  const preview = dialog.get('[data-testid="compose-preview-stage"]')
  const layers = preview.findAll('img')
  expect(layers).toHaveLength(2)
  expect(layers.every(img => img.element.style.transform === 'translate(0%, -20%)')).toBe(true)
  await dialog.get('[aria-label="后移第 1 张"]').trigger('click')
  await dialog.get('[aria-label="恢复第 1 张全图"]').trigger('click')
  expect(preview.findAll('img').every(img => !img.element.style.transform)).toBe(true)
  await dialog.get('[aria-label="移出第 3 张图片"]').trigger('click')
  const drawer = new DOMWrapper(dialog.element.closest('dialog')!)
  await drawer.findAll('button').find(btn => btn.text().includes('开始合成视频'))!.trigger('click')
  await flushPromises()
  expect(post).toHaveBeenCalledWith('/api/video-pool/compose-images', expect.objectContaining({
    image_ids: ['second', 'first'], image_crops: [crops[0]], parent_id: projectId,
  }))
})

it('图集预览按成片帧数同时移动前后景，重叠区间内两张图各自继续运镜', async () => {
  const ids = ['first', 'second', 'third', 'last']
  const pool = ids.map(id => ({ id, path: id, url: id, previewUrl: id, origin: 'source', usage: 'product',
    platforms: [], isMain: false, selected: false, status: 'ready', width: 1080, height: 1080 }))
  const wrapper = mount(ProductVideoPanel, { props: { productId: 'p', loading: false, images: pool },
    attachTo: document.body })
  wrapper.vm.openComposeImages(ids)
  await flushPromises()
  await vi.dynamicImportSettled()
  const dialog = new DOMWrapper(document.body.querySelector('[data-testid="video-compose-dialog"]')!)
  const bar = dialog.get('[aria-label="合成视频预览进度"]')
  const layers = () => dialog.findAll<HTMLElement>('[data-testid="compose-motion"]')
  const transforms = () => layers().map(layer => layer.element.style.transform)
  expect(bar.attributes('max')).toBe('10.56')
  expect(layers()[0]!.findAll('img')).toHaveLength(2)
  await bar.setValue('2.76')
  expect(transforms()).toEqual(['scale(1.0466)', 'scale(1.0459)'])
  expect(layers()[1]!.element.parentElement!.style.opacity).toBe('0.5')
  await dialog.get('[aria-label="合成转场方式"]').setValue('slideleft')
  expect(layers().map(layer => layer.element.parentElement!.style.transform))
    .toEqual(['translateX(-50.00%)', 'translateX(50.00%)'])
  await bar.setValue('5.52')
  expect(transforms()).toEqual(['translateX(0.946%) scale(1.028)'])
  await bar.setValue('7.2')
  expect(transforms()).toEqual(['translateX(-0.643%) scale(1.028)'])
  await bar.setValue('10.56')
  expect(transforms()).toEqual(['translateY(-1.400%) scale(1.028)'])
  await dialog.get('[aria-label="合成运镜效果"]').setValue('static')
  await dialog.get('[aria-label="合成转场方式"]').setValue('none')
  expect(bar.attributes('max')).toBe('12')
  expect(transforms()).toEqual(['scale(1)'])
})
