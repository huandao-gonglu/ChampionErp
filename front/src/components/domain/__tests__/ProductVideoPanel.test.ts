import { nextTick } from 'vue'
import { DOMWrapper, enableAutoUnmount, mount, flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/api/client'
import * as videoSubtitleOcr from '@/api/videoTasks'
import ProductVideoPanel from '../ProductVideoPanel.vue'

beforeEach(() => {
  vi.spyOn(videoSubtitleOcr, 'videoTasks').mockResolvedValue({ items: [], more: false, connected: true })
  // jsdom 不提供媒体解码和画布上下文。实际取样参数由编辑器专项用例验证。
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {})
})
afterEach(() => vi.restoreAllMocks())
enableAutoUnmount(afterEach)

async function fixture() {
  const pool = ['a', 'b'].map(id => ({ id, filename: id + '.mp4', width: 1080, height: 1920,
    duration: 25, fps: 25, size_bytes: 600000, codec: 'h264' }))
  const wrapper = mount(ProductVideoPanel, { props: { productId: 'p', loading: false }, global: { stubs: { teleport: true } } })
  wrapper.vm.openAdd()
  await flushPromises()
  const press = (name: string) => wrapper.findAll('button').find(btn => btn.text() === name)!.trigger('click')
  return { wrapper, pool, press }
}

describe('视频素材管理', () => {
  it('文件格式错误时提示重新选择，不发请求也不提供继续上传', async () => {
    const { wrapper } = await fixture()
    const post = vi.spyOn(apiClient, 'post')
    try {
      const input = wrapper.get('input[type=file]')
      Object.defineProperty(input.element, 'files', { value: [new File(['内容'], '演示.mov')] })
      await input.trigger('change')
      expect(wrapper.get('[role="alert"]').text()).toContain('MP4')
      expect(wrapper.text()).not.toContain('继续上传')
      expect(wrapper.get('select').attributes('disabled')).toBeUndefined()
      expect(post).not.toHaveBeenCalled()
    } finally { post.mockRestore() }
  })

  it('网络中断后从未确认的分片继续，保留原上传标识', async () => {
    const { wrapper, pool, press } = await fixture()
    const post = vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ data: { offset: 5 * 1024 * 1024 } })
      .mockRejectedValueOnce(new Error('网络中断'))
      .mockResolvedValueOnce({ data: { video_id: 'b', video_pool: pool, updated_at: '3' } })
    try {
      const input = wrapper.get('input[type=file]')
      const file = new File([new Uint8Array(5 * 1024 * 1024 + 4)], '红色.mp4')
      Object.defineProperty(input.element, 'files', { value: [file] })
      await input.trigger('change')
      await flushPromises()
      expect(wrapper.get('select').attributes('disabled')).toBeDefined()
      expect(wrapper.emitted('poolChange')).toBeUndefined()
      await press('继续上传')
      await flushPromises()
      const headers = post.mock.calls.map(call => call[2]?.headers)
      expect(headers.map(h => h?.['X-Video-Offset'])).toEqual(['0', '5242880', '5242880'])
      expect(new Set(headers.map(h => h?.['X-Video-Upload-Id'])).size).toBe(1)
      expect(wrapper.get('[role=status]').text()).toContain('b.mp4')
      expect(wrapper.emitted('poolChange')).toHaveLength(1)
    } finally { post.mockRestore() }
  })

  it('分片上传完成只返回素材池回执', async () => {
    const { wrapper, pool } = await fixture()
    const post = vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ data: { offset: 5 * 1024 * 1024 } })
      .mockResolvedValueOnce({ data: { video_id: 'a', video_pool: pool, updated_at: '2' } })
    try {
      const input = wrapper.get('input[type=file]')
      const file = new File([new Uint8Array(5 * 1024 * 1024 + 4)], '蓝色.mp4')
      Object.defineProperty(input.element, 'files', { value: [file] })
      await input.trigger('change')
      await flushPromises()
      expect(post).toHaveBeenCalledTimes(2)
      expect(post.mock.calls[1]![2]?.headers?.['X-Video-Offset']).toBe('5242880')
      expect(wrapper.emitted('poolChange')).toHaveLength(1)
      expect(wrapper.emitted('poolChange')![0]![0]).toMatchObject({ video_id: 'a', video_pool: pool })
    } finally { post.mockRestore() }
  })

  it('源视频支持先预览播放，再分别以保留原声与静音重复导入素材池', async () => {
    const sourceVideos = [
      { url: 'https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/1001.mp4', cover_url: 'https://img.alicdn.com/c.jpg', title: '主图实拍', position: 'main' },
    ]
    const assetKeep = { id: 'k'.repeat(64), filename: '主图实拍.mp4', width: 1080, height: 1080, duration: 15, fps: 25, size_bytes: 500000, codec: 'h264' }
    const assetMute = { id: 'm'.repeat(64), filename: '主图实拍（静音）.mp4', width: 1080, height: 1080, duration: 15, fps: 25, size_bytes: 480000, codec: 'h264' }
    const post = vi.spyOn(apiClient, 'post')
      .mockResolvedValueOnce({ data: { video_id: assetKeep.id, video_pool: [assetKeep], updated_at: '10' } })
      .mockResolvedValueOnce({ data: { video_id: assetMute.id, video_pool: [assetKeep, assetMute], updated_at: '11' } })
    try {
      const wrapper = mount(ProductVideoPanel, {
        props: { productId: 'p1', sourceVideos, loading: false },
        global: { stubs: { teleport: true } },
      })
      wrapper.vm.openAdd()
      await flushPromises()
      expect(wrapper.get('[data-testid="source-videos-section"]').text()).toContain('主图实拍')
      // 点击封面切换为 video 播放器预览
      await wrapper.get('button[aria-label^="播放预览"]').trigger('click')
      expect(wrapper.get('[data-testid="source-video-card"] video').attributes('src')).toBe(sourceVideos[0]!.url)
      // 默认保留原声导入
      const importBtn = () => wrapper.findAll('button').find(btn => btn.text().includes('导入素材池'))!
      await importBtn().trigger('click')
      await flushPromises()
      expect(post).toHaveBeenNthCalledWith(1, '/api/video-pool/import-source', {
        product_id: 'p1',
        source_url: sourceVideos[0]!.url,
        audio_mode: 'keep',
      })
      expect(wrapper.get('[role=status]').text()).toContain(assetKeep.filename)
      // 不锁死按钮，切换为静音再次导入
      const audioSelect = wrapper.get('select[aria-label="源视频音频处理 1"]')
      await audioSelect.setValue('mute')
      await importBtn().trigger('click')
      await flushPromises()
      expect(post).toHaveBeenNthCalledWith(2, '/api/video-pool/import-source', {
        product_id: 'p1',
        source_url: sourceVideos[0]!.url,
        audio_mode: 'mute',
      })
      expect(wrapper.get('[role=status]').text()).toContain(assetMute.filename)
      expect(wrapper.emitted('poolChange')).toHaveLength(2)
    } finally { post.mockRestore() }
  })

  it('手动上传选择静音时通过请求头传递音频处理模式', async () => {
    const { wrapper, pool } = await fixture()
    const post = vi.spyOn(apiClient, 'post')
      .mockResolvedValueOnce({ data: { video_id: 'a', video_pool: pool, updated_at: '2' } })
    try {
      await wrapper.get('select[aria-label="上传视频音频处理"]').setValue('mute')
      const input = wrapper.get('input[type=file]')
      const file = new File([new Uint8Array(64)], '实拍.mp4')
      Object.defineProperty(input.element, 'files', { value: [file] })
      await input.trigger('change')
      await flushPromises()
      expect(post.mock.calls[0]![2]?.headers?.['X-Video-Audio-Mode']).toBe('mute')
    } finally { post.mockRestore() }
  })

  it('切换配乐模式展示内置与历史两分组，支持上传自动记入历史、删除历史与二次处理视频音频', async () => {
    const pool = [{ id: 'a'.repeat(64), filename: '原声.mp4', width: 1080, height: 1080, duration: 10, fps: 25, size_bytes: 500000, codec: 'h264' }]
    const sourceVideos = [
      { url: 'https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/2001.mp4', title: '货源视频', position: 'main' },
    ]
    const builtin = [
      { id: 'builtin:warm_epiano', name: '温暖电钢琴', source: 'builtin' as const, removable: false, duration: 24, size_bytes: 380000, created_at: '' },
    ]
    const uploadedBgm = { id: 'user:' + 'c'.repeat(64), name: '我的轻音乐', source: 'history' as const, removable: true, duration: 18, size_bytes: 290000, created_at: '2026-12-15T00:00:00Z' }
    const bgmVideo = { id: 'b'.repeat(64), filename: '货源视频（配乐-我的轻音乐）.mp4', width: 1080, height: 1080, duration: 10, fps: 25, size_bytes: 490000, codec: 'h264' }
    const reprocessed = { id: 'd'.repeat(64), filename: '原声（配乐-温暖电钢琴）.mp4', width: 1080, height: 1080, duration: 10, fps: 25, size_bytes: 495000, codec: 'h264' }

    const get = vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { builtin, history: [], items: builtin } })
    const post = vi.spyOn(apiClient, 'post')
      .mockResolvedValueOnce({ data: { bgm_id: uploadedBgm.id, item: uploadedBgm, builtin, history: [uploadedBgm], items: [...builtin, uploadedBgm] } })
      .mockResolvedValueOnce({ data: { video_id: bgmVideo.id, video_pool: [...pool, bgmVideo], updated_at: '20' } })
      .mockResolvedValueOnce({ data: { builtin, history: [], items: builtin } })
      .mockResolvedValueOnce({ data: { video_id: reprocessed.id, video_pool: [...pool, bgmVideo, reprocessed], updated_at: '21' } })

    try {
      const wrapper = mount(ProductVideoPanel, {
        props: { productId: 'p1', sourceVideos, loading: false },
        global: { stubs: { teleport: true } },
      })
      wrapper.vm.openAdd()
      await flushPromises()
      await wrapper.get('select[aria-label="源视频音频处理 1"]').setValue('replace_bgm')
      await flushPromises()
      expect(get).toHaveBeenCalledWith('/api/business-queries/video.bgm_library')

      // 打开音源选择弹窗：验证内置分组无删除叉号，上传后自动进入历史分组并显示末尾叉号
      await wrapper.get('button[aria-label="选择源视频背景音乐 1"]').trigger('click')
      await flushPromises()
      expect(wrapper.get('[data-testid="bgm-group-builtin"]').text()).toContain('温暖电钢琴')
      expect(wrapper.get('[data-testid="bgm-group-builtin"]').findAll('button[aria-label^="删除"]')).toHaveLength(0)

      const bgmInput = wrapper.get('[data-testid="video-bgm-picker"] input[type=file]')
      Object.defineProperty(bgmInput.element, 'files', { value: [new File([new Uint8Array(64)], '我的轻音乐.mp3', { type: 'audio/mpeg' })] })
      await bgmInput.trigger('change')
      await flushPromises()
      expect(wrapper.get('[data-testid="bgm-group-history"]').text()).toContain('我的轻音乐')
      expect(wrapper.find('button[aria-label="删除历史音源 我的轻音乐"]').exists()).toBe(true)

      // 测试遮罩手势：内部按下、外部松开不关闭；正常遮罩点击关闭
      const dialog = wrapper.findAll('dialog').find(item => item.find('[data-testid=video-bgm-picker]').exists())!
      await dialog.get('[data-testid="video-bgm-picker"]').trigger('pointerdown', { button: 0, pointerId: 1, isPrimary: true })
      await dialog.trigger('pointerup', { button: 0, pointerId: 1, isPrimary: true })
      expect(wrapper.find('[data-testid="video-bgm-picker"]').exists()).toBe(true)
      await dialog.trigger('pointerdown', { button: 0, pointerId: 2, isPrimary: true })
      await dialog.trigger('pointerup', { button: 0, pointerId: 2, isPrimary: true })
      await flushPromises()
      expect(wrapper.find('[data-testid="video-bgm-picker"]').exists()).toBe(false)

      // 源视频以刚上传并自动选中的历史音频导入
      await wrapper.findAll('button').find(btn => btn.text().includes('导入素材池'))!.trigger('click')
      await flushPromises()
      expect(post).toHaveBeenNthCalledWith(2, '/api/video-pool/import-source', {
        product_id: 'p1',
        source_url: sourceVideos[0]!.url,
        audio_mode: 'replace_bgm',
        bgm_id: uploadedBgm.id,
      })

      // 在视频池卡片上点「编辑视频」：在背景音乐轨展开选曲器，删除历史曲目后需明确重选音乐才能生成新视频
      await wrapper.get('button[aria-label="关闭添加视频"]').trigger('click')
      wrapper.vm.openAudioEditor(pool[0]!)
      await flushPromises()
      await vi.dynamicImportSettled()
      await wrapper.get('[data-testid="btn-open-bgm-picker"]').trigger('click')
      await flushPromises()
      await wrapper.get('[data-testid="bgm-group-history"] button[aria-pressed]').trigger('click')
      await flushPromises()
      await wrapper.get('button[aria-label="删除历史音源 我的轻音乐"]').trigger('click')
      await flushPromises()
      expect(post).toHaveBeenNthCalledWith(3, '/api/video-bgm/remove', { bgm_id: uploadedBgm.id })
      expect(wrapper.get('[data-testid="bgm-group-history"]').text()).toContain('上传过的音频会自动记录在这里')
      expect(wrapper.findAll('button').find(btn => btn.text() === '生成新视频')!.attributes('disabled')).toBeDefined()
      await wrapper.get('[data-testid="bgm-group-builtin"] button[aria-pressed]').trigger('click')
      await flushPromises()

      await wrapper.findAll('button').find(btn => btn.text() === '生成新视频')!.trigger('click')
      await flushPromises()
      expect(post).toHaveBeenNthCalledWith(4, '/api/video-pool/reprocess', {
        product_id: 'p1',
        video_id: pool[0]!.id,
        audio_mode: 'replace_bgm',
        bgm_id: 'builtin:warm_epiano',
      })
    } finally {
      get.mockRestore()
      post.mockRestore()
    }
  })

  it('视频编辑音源选择器支持一次多选批量上传音频并选中最后一首成功曲目', async () => {
    const builtin = [
      { id: 'builtin:warm_epiano', name: '温暖电钢琴', source: 'builtin' as const, removable: false, duration: 24, size_bytes: 1000, created_at: '' },
    ]
    const h1 = { id: 'user:' + '1'.repeat(64), name: '自选1', source: 'history' as const, removable: true, duration: 15, size_bytes: 500, created_at: '2026-12-15T00:00:00Z' }
    const h2 = { id: 'user:' + '2'.repeat(64), name: '自选2', source: 'history' as const, removable: true, duration: 18, size_bytes: 600, created_at: '2026-12-15T00:00:01Z' }
    const get = vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { builtin, history: [], items: builtin } })
    const post = vi.spyOn(apiClient, 'post')
      .mockResolvedValueOnce({ data: { bgm_id: h1.id, item: h1, builtin, history: [h1], items: [...builtin, h1] } })
      .mockResolvedValueOnce({ data: { bgm_id: h2.id, item: h2, builtin, history: [h2, h1], items: [...builtin, h2, h1] } })
    try {
      const wrapper = mount(ProductVideoPanel, {
        props: { productId: 'p1', loading: false },
        global: { stubs: { teleport: true } },
      })
      wrapper.vm.openAdd()
      await flushPromises()
      await wrapper.get('select[aria-label="上传视频音频处理"]').setValue('replace_bgm')
      await flushPromises()
      await wrapper.findAll('button').find(btn => btn.text().includes('温暖电钢琴'))!.trigger('click')
      await flushPromises()

      const bgmInput = wrapper.get('[data-testid="video-bgm-picker"] input[type=file]')
      expect(bgmInput.attributes('multiple')).toBeDefined()
      const f1 = new File([new Uint8Array(64)], '自选1.mp3', { type: 'audio/mpeg' })
      const f2 = new File([new Uint8Array(64)], '自选2.mp3', { type: 'audio/mpeg' })
      Object.defineProperty(bgmInput.element, 'files', { value: [f1, f2] })
      await bgmInput.trigger('change')
      await flushPromises()

      expect(post).toHaveBeenCalledTimes(2)
      expect(wrapper.get('[data-testid="bgm-group-history"]').text()).toContain('自选1')
      expect(wrapper.get('[data-testid="bgm-group-history"]').text()).toContain('自选2')
      expect(wrapper.get('[data-testid="bgm-group-history"] button[aria-pressed="true"]').text()).toContain('自选2')
    } finally {
      get.mockRestore()
      post.mockRestore()
    }
  })

  it('源视频独立预览与音频设置导入弹窗遵守遮罩手势，导入后自动关闭弹窗', async () => {
    const sourceVideo = {
      url: 'https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/3001.mp4',
      cover_url: 'https://img.alicdn.com/cover3001.jpg',
      title: '雪地实拍',
      position: 'main',
    }
    const asset = {
      id: 'e'.repeat(64), filename: '雪地实拍（静音）.mp4', width: 1080, height: 1080,
      duration: 12, fps: 25, size_bytes: 450000, codec: 'h264', source_url: sourceVideo.url,
    }
    const get = vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { builtin: [], history: [], items: [] } })
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue({
      data: { video_id: asset.id, video_pool: [asset], updated_at: '30' },
    })
    try {
      const wrapper = mount(ProductVideoPanel, {
        props: { productId: 'p1', sourceVideos: [sourceVideo], loading: false },
        global: { stubs: { teleport: true } },
      })
      wrapper.vm.playSource(sourceVideo)
      await flushPromises()
      const previewDialog = wrapper.findAll('dialog').find(d => d.find('video').exists())!
      expect(previewDialog.get('video').attributes('src')).toBe(sourceVideo.url)
      // 遮罩手势：内部按下、外部松开不关闭；点击遮罩关闭
      await previewDialog.get('video').trigger('pointerdown', { button: 0, pointerId: 1, isPrimary: true })
      await previewDialog.trigger('pointerup', { button: 0, pointerId: 1, isPrimary: true })
      expect(wrapper.findAll('dialog').some(d => d.find('video').exists())).toBe(true)
      await previewDialog.trigger('pointerdown', { button: 0, pointerId: 2, isPrimary: true })
      await previewDialog.trigger('pointerup', { button: 0, pointerId: 2, isPrimary: true })
      await flushPromises()
      expect(wrapper.findAll('dialog').some(d => d.find('video').exists())).toBe(false)

      // 打开音频设置导入弹窗：选择静音点导入后立即关闭弹窗（不等待请求完成阻挡页面），同时启动卡片任务进度
      let resolveImport!: (value: unknown) => void
      post.mockImplementationOnce(() => new Promise(resolve => { resolveImport = resolve }))
      wrapper.vm.openSourceImporter(sourceVideo)
      await flushPromises()
      const optionDialog = wrapper.findAll('dialog[open]').find(d => d.text().includes('导入采集视频'))!
      expect(optionDialog).toBeDefined()
      await optionDialog.get('input[value="mute"]').setValue()
      await optionDialog.findAll('button').find(btn => btn.text().includes('导入素材池'))!.trigger('click')
      await flushPromises()
      expect(wrapper.findAll('dialog[open]').some(d => d.text().includes('导入采集视频'))).toBe(false)
      expect(wrapper.vm.sourceImportTask(sourceVideo.url)).toMatchObject({ progress: 0, label: '正在登记视频任务' })
      resolveImport({ data: { video_id: asset.id, video_pool: [asset], updated_at: '30' } })
      await flushPromises()
      expect(post).toHaveBeenCalledWith('/api/video-pool/import-source', {
        product_id: 'p1',
        source_url: sourceVideo.url,
        audio_mode: 'mute',
      })
      expect(wrapper.vm.sourceImportTask(sourceVideo.url)).toBeUndefined()
      expect(wrapper.emitted('poolChange')).toHaveLength(1)
    } finally {
      get.mockRestore()
      post.mockRestore()
    }
  })

  it('视频编辑采用无 Tab 单画布直操多轨抽屉：常驻四边裁剪、双音轨独立叠加、折叠操作泡泡单项删除与纯去字幕切换', async () => {
    const orig = {
      id: 'f'.repeat(64), filename: '1688原视频.mp4', width: 1080, height: 1080,
      duration: 15, fps: 25, size_bytes: 600000, codec: 'h264',
    }
    const edited = {
      id: '9'.repeat(64), filename: '1688原视频（打码-裁剪-字幕）.mp4', width: 972, height: 1080,
      duration: 15, fps: 25, size_bytes: 580000, codec: 'h264',
    }
    const builtin = [
      { id: 'builtin:warm_epiano', name: '温暖电钢琴', source: 'builtin' as const, removable: false, duration: 24, size_bytes: 380000, created_at: '' },
    ]
    const get = vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { builtin, history: [], items: builtin } })
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue({
      data: { video_id: edited.id, video_pool: [orig, edited], updated_at: '41' },
    })
    try {
      const wrapper = mount(ProductVideoPanel, {
        props: { productId: 'p1', loading: false },
        attachTo: document.body,
      })
      wrapper.vm.openAudioEditor(orig)
      await flushPromises()
      await vi.dynamicImportSettled()
      await nextTick()
      const findOpenDrawer = (testId: string) => {
        const el = Array.from(document.body.querySelectorAll('dialog[open][data-variant="drawer"]'))
          .find(node => node.querySelector(`[data-testid="${testId}"]`))
        return el ? new DOMWrapper(el) : undefined
      }
      const editDrawer = findOpenDrawer('video-edit-dialog')!
      expect(editDrawer).toBeDefined()
      expect(editDrawer.attributes('aria-modal')).toBe('false')
      // 已去除三态互斥 Tab 栏和独立裁剪按钮，视频外周直接常驻干净裁剪框（框内无干扰文案）
      expect(editDrawer.find('[data-testid="video-tool-mask"]').exists()).toBe(false)
      expect(editDrawer.find('[data-testid="video-tool-crop"]').exists()).toBe(false)
      expect(editDrawer.find('[data-testid="video-tool-subtitle"]').exists()).toBe(false)
      expect(editDrawer.find('[data-testid="video-crop-box"]').exists()).toBe(true)
      expect(editDrawer.get('[data-testid="video-crop-box"]').text().trim()).toBe('')
      expect(editDrawer.text()).not.toContain('底部字幕区')
      expect(editDrawer.text()).not.toContain('裁掉底部 14%')

      // 初始态无任何操作：提交按钮禁用，折叠「操作」区为收起且计数为 0
      const submitBtn = () => editDrawer.findAll('button').find(btn => btn.text() === '生成新视频')!
      expect(submitBtn().attributes('disabled')).toBeDefined()
      expect(editDrawer.get('[data-testid="ops-count-badge"]').text()).toBe('0')
      expect(editDrawer.get('[data-testid="btn-ops-toggle"]').attributes('aria-expanded')).toBe('false')

      // 模拟画布尺寸 400x400
      const stage = editDrawer.get('[data-testid="video-edit-stage"]')
      vi.spyOn(stage.element, 'getBoundingClientRect').mockReturnValue({
        x: 0, y: 0, left: 0, top: 0, right: 400, bottom: 400, width: 400, height: 400, toJSON: () => ({}),
      } as DOMRect)

      // 1) 无需切换模式，直接拖动常驻外边裁剪手柄：下边上裁 15%、左边右裁 10%
      await editDrawer.get('[data-testid="crop-handle-s"]').trigger('pointerdown', { button: 0, pointerId: 11, clientX: 200, clientY: 400 })
      await stage.trigger('pointermove', { button: 0, pointerId: 11, clientX: 200, clientY: 340 })
      await stage.trigger('pointerup', { button: 0, pointerId: 11, clientX: 200, clientY: 340 })
      await editDrawer.get('[data-testid="crop-handle-w"]').trigger('pointerdown', { button: 0, pointerId: 12, clientX: 0, clientY: 200 })
      await stage.trigger('pointermove', { button: 0, pointerId: 12, clientX: 40, clientY: 200 })
      await stage.trigger('pointerup', { button: 0, pointerId: 12, clientX: 40, clientY: 200 })
      await nextTick()
      // 首次操作后「操作」折叠区自动展开，出现带右上角 × 的裁剪泡泡
      expect(editDrawer.get('[data-testid="btn-ops-toggle"]').attributes('aria-expanded')).toBe('true')
      expect(editDrawer.find('[data-testid="remove-op-crop"]').exists()).toBe(true)

      // 2) 点击「手动打码」在画布拖框 (40,300)->(360,360)，切换打码方式实时更新预览
      await editDrawer.get('[data-testid="btn-manual-mask"]').trigger('click')
      await stage.trigger('pointerdown', { button: 0, pointerId: 10, clientX: 40, clientY: 300 })
      await stage.trigger('pointermove', { button: 0, pointerId: 10, clientX: 360, clientY: 360 })
      await stage.trigger('pointerup', { button: 0, pointerId: 10, clientX: 360, clientY: 360 })
      expect(editDrawer.findAll('[data-testid="video-mask-box"]')).toHaveLength(1)
      expect(editDrawer.get('[data-testid="video-mask-box"]').attributes('data-mask-style')).toBe('inpaint')
      await editDrawer.get('[data-testid="toolbar-mask-style"]').setValue('mosaic')
      expect(editDrawer.get('[data-testid="video-mask-box"]').attributes('data-mask-style')).toBe('mosaic')
      expect(editDrawer.get('[data-testid="video-mask-box"]').attributes('style')).not.toContain('repeating-conic-gradient')
      await editDrawer.get('[data-testid="toolbar-mask-style"]').setValue('blur')
      expect(editDrawer.get('[data-testid="video-mask-box"]').attributes('data-mask-style')).toBe('blur')
      expect(editDrawer.find('[data-testid="remove-op-mask"]').exists()).toBe(true)

      // 3) 音轨：先点小喇叭静音，再点击「操作」中关闭原声泡泡右上角 × 还原原声
      await editDrawer.get('[data-testid="btn-toggle-orig-audio"]').trigger('click')
      await nextTick()
      expect(editDrawer.find('[data-testid="remove-op-mute"]').exists()).toBe(true)
      await editDrawer.get('[data-testid="remove-op-mute"]').trigger('click')
      await nextTick()
      expect(editDrawer.find('[data-testid="remove-op-mute"]').exists()).toBe(false)
      expect(editDrawer.get('[data-testid="btn-toggle-orig-audio"]').attributes('aria-pressed')).toBe('true')

      // 4) 折叠与再次展开「操作」区
      await editDrawer.get('[data-testid="btn-ops-toggle"]').trigger('click')
      expect(editDrawer.get('[data-testid="btn-ops-toggle"]').attributes('aria-expanded')).toBe('false')
      await editDrawer.get('[data-testid="btn-ops-toggle"]').trigger('click')
      expect(editDrawer.get('[data-testid="btn-ops-toggle"]').attributes('aria-expanded')).toBe('true')

      // 5) 字幕直达：点「限定区」划定识别范围，再点「提取并翻译字幕」
      const scanSpy = vi.spyOn(videoSubtitleOcr, 'scanDesktopSubtitles').mockResolvedValueOnce([
        { sourceText: '极速发货', startSec: 0.5, endSec: 3.0, x: 0.15, y: 0.65, w: 0.7, h: 0.15, confidence: 0.95 },
        { sourceText: '防滑耐磨', startSec: 3.0, endSec: 6.0, x: 0.1, y: 0.65, w: 0.8, h: 0.15, confidence: 0.94 },
      ])
      post.mockResolvedValueOnce({
        data: { ok: true, translations: { sub_0: 'Быстрая доставка', sub_1: 'Не скользит' }, source: 'ai' },
      })
      post.mockResolvedValueOnce({
        data: { video_id: edited.id, video_pool: [orig, edited], updated_at: '41' },
      })
      try {
        const eraseModeSel = editDrawer.get('[data-testid="subtitle-erase-mode-select"]')
        expect((eraseModeSel.element as HTMLSelectElement).value).toBe('blur')
        await editDrawer.get('[data-testid="btn-scan-roi"]').trigger('click')
        await stage.trigger('pointerdown', { button: 0, pointerId: 13, clientX: 40, clientY: 240 })
        await stage.trigger('pointermove', { button: 0, pointerId: 13, clientX: 360, clientY: 360 })
        await stage.trigger('pointerup', { button: 0, pointerId: 13, clientX: 360, clientY: 360 })
        expect(editDrawer.find('[data-testid="video-scan-roi-box"]').exists()).toBe(true)

        await editDrawer.get('[data-testid="auto-detect-subtitles-btn"]').trigger('click')
        await flushPromises()
        expect(scanSpy).toHaveBeenCalledWith(
          'p1', orig.id,
          expect.objectContaining({ roi: { x: 0.1, y: 0.6, w: 0.8, h: 0.3 } }),
        )
        expect(post).toHaveBeenCalledWith('/api/text-translate', expect.objectContaining({
          target_language: 'ru',
          content: { sub_0: '极速发货', sub_1: '防滑耐磨' },
        }), expect.any(Object))
        // 暂停态只显示当前帧生效的字幕框，非当前帧的字幕标签必须彻底隐藏
        const subBoxes = editDrawer.findAll('[data-testid="video-subtitle-box"]')
        expect(subBoxes).toHaveLength(2)
        expect((subBoxes[0]!.element as HTMLElement).style.display).not.toBe('none')
        expect((subBoxes[1]!.element as HTMLElement).style.display).toBe('none')
        expect(editDrawer.get('[data-testid="video-subtitle-preview"]').text()).toContain('Быстрая доставка')

        // 预览按 [开始, 结束) 切换，不能在边界前几毫秒就套用下一句的遮罩。
        const video = stage.get('video')
        video.element.currentTime = 2.999
        await video.trigger('timeupdate')
        expect((subBoxes[0]!.element as HTMLElement).style.display).not.toBe('none')
        expect((subBoxes[1]!.element as HTMLElement).style.display).toBe('none')
        video.element.currentTime = 3
        await video.trigger('timeupdate')
        expect((subBoxes[0]!.element as HTMLElement).style.display).toBe('none')
        expect((subBoxes[1]!.element as HTMLElement).style.display).not.toBe('none')

        await eraseModeSel.setValue('mosaic')
        await nextTick()

        const subItems = editDrawer.findAll('[data-testid="video-subtitle-item"]')
        expect(subItems[0]!.text()).toContain('原文：极速发货')
        await subItems[1]!.trigger('click')
        await nextTick()
        expect((subBoxes[0]!.element as HTMLElement).style.display).toBe('none')
        expect((subBoxes[1]!.element as HTMLElement).style.display).not.toBe('none')
        expect(editDrawer.find('[data-testid="remove-op-subtitles"]').exists()).toBe(true)
        expect(submitBtn().attributes('disabled')).toBeUndefined()
      } finally {
        scanSpy.mockRestore()
      }

      // 非模态右侧抽屉遮罩手势：内容区按下、遮罩松开不关闭
      const backdrop = () => new DOMWrapper(document.body.querySelector('[data-testid="workspace-dialog-backdrop"]')!)
      await editDrawer.get('[data-testid="video-edit-dialog"]').trigger('pointerdown', { button: 0, pointerId: 1, isPrimary: true })
      await backdrop().trigger('pointerup', { button: 0, pointerId: 1, isPrimary: true })
      expect(findOpenDrawer('video-edit-dialog')).toBeDefined()

      await submitBtn().trigger('click')
      await flushPromises()
      expect(post).toHaveBeenCalledWith('/api/video-pool/reprocess', expect.objectContaining({
        product_id: 'p1',
        video_id: orig.id,
        audio_mode: 'keep',
        crop: { top: 0, bottom: 0.15, left: 0.1, right: 0 },
        masks: [expect.objectContaining({ x: 0.1, y: 0.75, w: 0.8, h: 0.15, style: 'blur' })],
        subtitles: [
          expect.objectContaining({
            text: 'Быстрая доставка',
            x: 0.15,
            y: 0.65,
            w: 0.7,
            h: 0.15,
            bg_style: 'outline',
            erase_mode: 'mosaic',
            start_sec: 0.5,
            end_sec: 3.0,
          }),
          expect.objectContaining({
            text: 'Не скользит',
            x: 0.1,
            y: 0.65,
            w: 0.8,
            h: 0.15,
            bg_style: 'outline',
            erase_mode: 'mosaic',
            start_sec: 3.0,
            end_sec: 6.0,
          }),
        ],
      }))
      expect(wrapper.emitted('poolChange')).toHaveLength(1)

      // 6) 已有译文时切换到仅去除原字幕，无痕补齐并叠加背景音乐和原声。
      const scanEraseSpy = vi.spyOn(videoSubtitleOcr, 'scanDesktopSubtitles').mockResolvedValueOnce([
        { sourceText: '测试去字幕', startSec: 1.0, endSec: 2.5, x: 0.1, y: 0.8, w: 0.8, h: 0.12, confidence: 0.93 },
      ])
      post.mockResolvedValueOnce({
        data: { ok: true, translations: { sub_0: 'Тест' }, source: 'ai' },
      })
      post.mockResolvedValueOnce({
        data: { video_id: edited.id, video_pool: [orig, edited], updated_at: '42' },
      })
      try {
        wrapper.vm.openAudioEditor(orig)
        await flushPromises()
        await vi.dynamicImportSettled()
        await nextTick()
        const reopen = findOpenDrawer('video-edit-dialog')!
        expect(reopen).toBeDefined()
        await reopen.get('[data-testid="subtitle-erase-mode-select"]').setValue('inpaint')
        await reopen.get('[data-testid="auto-detect-subtitles-btn"]').trigger('click')
        await flushPromises()
        await reopen.findAll('button').find(btn => btn.text() === '仅去除原字幕')!.trigger('click')
        await nextTick()
        expect(reopen.find('[data-testid="video-subtitle-preview"]').exists()).toBe(false)
        expect(reopen.get('[data-testid="video-op-pill"][data-op-key="subtitles"]').text()).toContain('仅去除原字幕(1)')

        // 点选背景音乐后再把小喇叭打开 -> 原声+配乐真混音 (mix_bgm)
        await reopen.get('[data-testid="btn-open-bgm-picker"]').trigger('click')
        await flushPromises()
        await reopen.findAll('button').find(b => b.text().includes('温暖电钢琴'))!.trigger('click')
        await flushPromises()
        expect(reopen.get('[data-testid="audio-status-hint"]').text()).toContain('仅保留背景音乐')
        await reopen.get('[data-testid="btn-toggle-orig-audio"]').trigger('click')
        await nextTick()
        expect(reopen.get('[data-testid="audio-status-hint"]').text()).toContain('混音')

        await reopen.findAll('button').find(btn => btn.text() === '生成新视频')!.trigger('click')
        await flushPromises()
        expect(post).toHaveBeenLastCalledWith('/api/video-pool/reprocess', expect.objectContaining({
          product_id: 'p1',
          video_id: orig.id,
          audio_mode: 'mix_bgm',
          bgm_id: 'builtin:warm_epiano',
          masks: [expect.objectContaining({ x: 0.1, y: 0.8, w: 0.8, h: 0.12, style: 'inpaint', start_sec: 1.0, end_sec: 2.5 })],
        }))
        expect(post.mock.calls.at(-1)![1]).not.toHaveProperty('subtitles')

        // 再次打开测试「操作」区点裁剪泡泡右上角 × 撤回裁剪 + 正常遮罩点击关闭
        wrapper.vm.openAudioEditor(orig)
        await flushPromises()
        await vi.dynamicImportSettled()
        await nextTick()
        const reopen2 = findOpenDrawer('video-edit-dialog')!
        const stage2 = reopen2.get('[data-testid="video-edit-stage"]')
        vi.spyOn(stage2.element, 'getBoundingClientRect').mockReturnValue({
          x: 0, y: 0, left: 0, top: 0, right: 400, bottom: 400, width: 400, height: 400, toJSON: () => ({}),
        } as DOMRect)
        await reopen2.get('[data-testid="crop-handle-s"]').trigger('pointerdown', { button: 0, pointerId: 30, clientX: 200, clientY: 400 })
        await stage2.trigger('pointermove', { button: 0, pointerId: 30, clientX: 200, clientY: 320 })
        await stage2.trigger('pointerup', { button: 0, pointerId: 30, clientX: 200, clientY: 320 })
        await nextTick()
        expect(reopen2.find('[data-testid="remove-op-crop"]').exists()).toBe(true)
        await reopen2.get('[data-testid="remove-op-crop"]').trigger('click')
        await nextTick()
        expect(reopen2.find('[data-testid="remove-op-crop"]').exists()).toBe(false)
        expect(reopen2.get('[data-testid="ops-count-badge"]').text()).toBe('0')

        await backdrop().trigger('pointerdown', { button: 0, pointerId: 2, isPrimary: true })
        await backdrop().trigger('pointerup', { button: 0, pointerId: 2, isPrimary: true })
        await flushPromises()
        expect(findOpenDrawer('video-edit-dialog')).toBeUndefined()
      } finally {
        scanEraseSpy.mockRestore()
      }
    } finally {
      get.mockRestore()
      post.mockRestore()
    }
  })

  it('图集合成动态展示视频采用右侧抽屉，默认优先带入已翻译图片，支持调序、提交、进度展示与遮罩手势', async () => {
    const makeImage = (id: string, path: string, extra: { origin: string; isMain?: boolean; targetLanguage?: string }) => ({
      id,
      url: `/file?path=${path}`,
      path,
      previewUrl: `/file?path=${path}`,
      origin: extra.origin,
      usage: 'product',
      platforms: [],
      isMain: Boolean(extra.isMain),
      selected: false,
      status: 'ready',
      width: 1080,
      height: 1080,
      targetLanguage: extra.targetLanguage,
    })
    const images = [
      makeImage('img-orig', 'a.jpg', { origin: 'source', isMain: true }),
      makeImage('img-ru-1', 'b.jpg', { origin: 'ai_translated', targetLanguage: 'ru' }),
      makeImage('img-ru-2', 'c.jpg', { origin: 'ai_translated', targetLanguage: 'ru' }),
    ]
    const builtin = [
      { id: 'builtin:fresh_showcase', name: '轻快展示', source: 'builtin' as const, removable: false, duration: 20, size_bytes: 300000, created_at: '' },
    ]
    const composed = {
      id: '8'.repeat(64), filename: '便携风扇-图集展示（配乐-轻快展示）.mp4', width: 1080, height: 1920,
      duration: 6, fps: 25, size_bytes: 420000, codec: 'h264',
    }
    const get = vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { builtin, history: [], items: builtin } })
    let resolveCompose!: (value: unknown) => void
    const post = vi.spyOn(apiClient, 'post').mockImplementation(() => new Promise(resolve => { resolveCompose = resolve }))
    try {
      const wrapper = mount(ProductVideoPanel, {
        props: { productId: 'p1', productTitle: '便携风扇', images, loading: false },
        attachTo: document.body,
      })
      const findOpenDrawer = (testId: string) => {
        const el = Array.from(document.body.querySelectorAll('dialog[open][data-variant="drawer"]'))
          .find(node => node.querySelector(`[data-testid="${testId}"]`))
        return el ? new DOMWrapper(el) : undefined
      }
      const backdrop = () => new DOMWrapper(document.body.querySelector('[data-testid="workspace-dialog-backdrop"]')!)
      wrapper.vm.openComposeImages()
      await flushPromises()
      await vi.dynamicImportSettled()
      await nextTick()
      const composeDrawer = findOpenDrawer('video-compose-dialog')!
      expect(composeDrawer).toBeDefined()
      expect(composeDrawer.attributes('aria-modal')).toBe('false')
      // 默认优先带入 2 张俄语翻译图
      expect(composeDrawer.findAll('[data-testid="compose-selected-item"]')).toHaveLength(2)

      // 后移第 1 张实现调序
      await composeDrawer.get('button[aria-label="后移第 1 张"]').trigger('click')
      await composeDrawer.get('select[aria-label="合成视频画幅"]').setValue('9:16')
      await composeDrawer.get('select[aria-label="合成画面适配"]').setValue('white_pad')
      await composeDrawer.get('input[aria-label="合成卖点字幕"]').setValue('Гарантия качества')

      // 遮罩手势：内部按下、遮罩松开不关闭
      await composeDrawer.get('[data-testid="video-compose-dialog"]').trigger('pointerdown', { button: 0, pointerId: 1, isPrimary: true })
      await backdrop().trigger('pointerup', { button: 0, pointerId: 1, isPrimary: true })
      expect(findOpenDrawer('video-compose-dialog')).toBeDefined()

      // 点击开始合成：立即关闭抽屉，顶部出现合成进度条
      await composeDrawer.findAll('button').find(btn => btn.text().includes('开始合成视频'))!.trigger('click')
      await flushPromises()
      expect(findOpenDrawer('video-compose-dialog')).toBeUndefined()
      expect(wrapper.find('[data-testid="video-compose-progress"]').exists()).toBe(true)

      resolveCompose({ data: { video_id: composed.id, video_pool: [composed], updated_at: '50' } })
      await flushPromises()
      expect(wrapper.find('[data-testid="video-compose-progress"]').exists()).toBe(false)
      expect(post).toHaveBeenCalledWith('/api/video-pool/compose-images', expect.objectContaining({
        product_id: 'p1',
        image_ids: ['img-ru-2', 'img-ru-1'],
        aspect_ratio: '9:16',
        fit_mode: 'white_pad',
        audio_mode: 'replace_bgm',
        bgm_id: 'builtin:fresh_showcase',
        subtitles: [{ text: 'Гарантия качества', bg_style: 'bar' }],
      }))
      expect(wrapper.emitted('poolChange')).toHaveLength(1)

      // 再次打开测试正常遮罩点击关闭
      wrapper.vm.openComposeImages(['img-orig'])
      await flushPromises()
      await vi.dynamicImportSettled()
      await nextTick()
      const reopen = findOpenDrawer('video-compose-dialog')!
      expect(reopen).toBeDefined()
      expect(reopen.findAll('[data-testid="compose-selected-item"]')).toHaveLength(1)
      await backdrop().trigger('pointerdown', { button: 0, pointerId: 2, isPrimary: true })
      await backdrop().trigger('pointerup', { button: 0, pointerId: 2, isPrimary: true })
      await flushPromises()
      expect(findOpenDrawer('video-compose-dialog')).toBeUndefined()
    } finally {
      get.mockRestore()
      post.mockRestore()
    }
  })

  it('添加视频弹窗中源视频导入失败时，错误原位显示在对应源视频卡片内并支持关闭', async () => {
    const sourceVideos = [
      { url: 'https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/6001.mp4', title: '失败源视频', position: 'main' },
    ]
    const post = vi.spyOn(apiClient, 'post').mockRejectedValueOnce(new Error('视频域名解析到 198.18.0.0/15 保留地址'))
    try {
      const wrapper = mount(ProductVideoPanel, {
        props: { productId: 'p1', sourceVideos, loading: false },
        global: { stubs: { teleport: true } },
      })
      wrapper.vm.openAdd()
      await flushPromises()
      const card = () => wrapper.get('[data-testid="source-video-card"]')
      await card().findAll('button').find(btn => btn.text().includes('导入素材池'))!.trigger('click')
      await flushPromises()
      expect(post).toHaveBeenCalledTimes(1)
      expect(card().get('[data-testid="source-dialog-card-error"]').text()).toContain('198.18.0.0/15')
      expect(card().text()).toContain('重试导入')
      expect(wrapper.findAll('[role="alert"]')).toHaveLength(1)

      await card().get('button[aria-label="关闭导入错误提示"]').trigger('click')
      await flushPromises()
      expect(card().find('[data-testid="source-dialog-card-error"]').exists()).toBe(false)
    } finally {
      post.mockRestore()
    }
  })

  it('视频编辑与图集合成支持所见即所得音画同步预览、切歌无缝切换、试听互斥与成片视角', async () => {
    const orig = {
      id: 'c'.repeat(64), filename: '1688原声.mp4', width: 1080, height: 1080,
      duration: 12, fps: 25, size_bytes: 500000, codec: 'h264',
    }
    const builtin = [
      { id: 'builtin:warm_epiano', name: '温暖电钢琴', source: 'builtin' as const, removable: false, duration: 24, size_bytes: 380000, created_at: '' },
      { id: 'builtin:fresh_showcase', name: '轻快展示', source: 'builtin' as const, removable: false, duration: 20, size_bytes: 300000, created_at: '' },
    ]
    const images = [
      {
        id: 'img-1', url: '/file?path=1.jpg', path: '1.jpg', previewUrl: '/file?path=1.jpg',
        origin: 'ai_translated', usage: 'product', platforms: [], isMain: true,
        selected: false, status: 'ready', width: 1080, height: 1080, targetLanguage: 'ru',
      },
    ]

    interface FakeAudioInstance {
      src: string
      loop: boolean
      preload: string
      duration: number
      currentTime: number
      volume: number
      paused: boolean
      play: ReturnType<typeof vi.fn>
      pause: ReturnType<typeof vi.fn>
      load: ReturnType<typeof vi.fn>
      addEventListener: ReturnType<typeof vi.fn>
    }
    const createdAudios: FakeAudioInstance[] = []
    const origAudio = globalThis.Audio
    globalThis.Audio = vi.fn().mockImplementation((initialSrc?: string) => {
      const inst: FakeAudioInstance = {
        src: initialSrc || '',
        loop: false,
        preload: '',
        duration: 20,
        currentTime: 0,
        volume: 1,
        paused: true,
        play: vi.fn(function (this: FakeAudioInstance) {
          this.paused = false
          return Promise.resolve()
        }),
        pause: vi.fn(function (this: FakeAudioInstance) {
          this.paused = true
        }),
        load: vi.fn(),
        addEventListener: vi.fn(),
      }
      createdAudios.push(inst)
      return inst
    }) as unknown as typeof Audio

    const origVideoPlay = HTMLMediaElement.prototype.play
    const origVideoPause = HTMLMediaElement.prototype.pause
    const videoPlaySpy = vi.fn(function (this: HTMLVideoElement) {
      Object.defineProperty(this, 'paused', { configurable: true, value: false })
      this.dispatchEvent(new Event('play'))
      return Promise.resolve()
    })
    const videoPauseSpy = vi.fn(function (this: HTMLVideoElement) {
      Object.defineProperty(this, 'paused', { configurable: true, value: true })
      this.dispatchEvent(new Event('pause'))
    })
    HTMLMediaElement.prototype.play = videoPlaySpy as unknown as typeof HTMLMediaElement.prototype.play
    HTMLMediaElement.prototype.pause = videoPauseSpy

    const get = vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { builtin, history: [], items: builtin } })
    try {
      const wrapper = mount(ProductVideoPanel, {
        props: { productId: 'p1', productTitle: '便携风扇', images, loading: false },
        attachTo: document.body,
      })
      const findOpenDrawer = (testId: string) => {
        const el = Array.from(document.body.querySelectorAll('dialog[open][data-variant="drawer"]'))
          .find(node => node.querySelector(`[data-testid="${testId}"]`))
        return el ? new DOMWrapper(el) : undefined
      }

      // 1. 视频编辑抽屉：初始保留原声且未选配乐；在背景音乐轨点选曲目后自动静音原声并支持实时同步试听
      wrapper.vm.openAudioEditor(orig)
      await flushPromises()
      await vi.dynamicImportSettled()
      await nextTick()
      const editDrawer = findOpenDrawer('video-edit-dialog')!
      const videoEl = editDrawer.get('video').element as HTMLVideoElement
      Object.defineProperty(videoEl, 'paused', { configurable: true, value: true })
      expect(videoEl.muted).toBe(false)

      await editDrawer.get('[data-testid="btn-open-bgm-picker"]').trigger('click')
      await flushPromises()
      await editDrawer.findAll('button').find(b => b.text().includes('温暖电钢琴'))!.trigger('click')
      await flushPromises()
      expect(videoEl.muted).toBe(true)
      expect(editDrawer.get('[data-testid="bgm-active-slot"]').text()).toContain('温暖电钢琴')

      await editDrawer.get('button[aria-label="播放预览"]').trigger('click')
      await flushPromises()
      expect(videoPlaySpy).toHaveBeenCalled()
      const syncBgm = createdAudios[0]!
      expect(syncBgm).toBeDefined()
      expect(syncBgm.loop).toBe(true)
      expect(syncBgm.src).toContain('warm_epiano')
      expect(syncBgm.volume).toBe(1)
      expect(syncBgm.play).toHaveBeenCalled()

      // 播放中切换曲目：无缝切歌并继续播放
      await editDrawer.findAll('button').find(b => b.text().includes('轻快展示'))!.trigger('click')
      await flushPromises()
      expect(syncBgm.src).toContain('fresh_showcase')
      expect(syncBgm.paused).toBe(false)

      // 播放中点击原声小喇叭重新开启原声 -> 混音预览（原视频取消静音，背景音乐自动压低至 0.25）
      await editDrawer.get('[data-testid="btn-toggle-orig-audio"]').trigger('click')
      await flushPromises()
      expect(videoEl.muted).toBe(false)
      expect(syncBgm.volume).toBeCloseTo(0.25, 2)
      expect(syncBgm.paused).toBe(false)

      // 拖动进度条：同步定位背景音乐
      const seekInput = editDrawer.get('input[aria-label="视频预览进度"]')
      await seekInput.setValue('4.5')
      expect(syncBgm.currentTime).toBeCloseTo(4.5, 1)

      // 在音源列表点单曲试听：自动暂停视频与同步配乐，互不串音
      await editDrawer.get('button[aria-label="试听 温暖电钢琴"]').trigger('click')
      await flushPromises()
      expect(videoEl.paused).toBe(true)
      expect(syncBgm.paused).toBe(true)

      // 移除背景音乐并静音原声 -> 纯静音
      await editDrawer.get('[data-testid="btn-clear-bgm"]').trigger('click')
      await editDrawer.get('[data-testid="btn-toggle-orig-audio"]').trigger('click')
      await nextTick()
      expect(videoEl.muted).toBe(true)
      expect(syncBgm.paused).toBe(true)

      // 播放时自动隐藏常驻裁剪框与打码手柄，暂停恢复编辑态
      expect(editDrawer.get('[data-testid="preview-clean"]').attributes('aria-pressed')).toBe('false')
      const stage = editDrawer.get('[data-testid="video-edit-stage"]')
      vi.spyOn(stage.element, 'getBoundingClientRect').mockReturnValue({
        x: 0, y: 0, left: 0, top: 0, right: 400, bottom: 400, width: 400, height: 400, toJSON: () => ({}),
      } as DOMRect)
      await editDrawer.get('[data-testid="btn-manual-mask"]').trigger('click')
      await stage.trigger('pointerdown', { button: 0, pointerId: 20, clientX: 40, clientY: 300 })
      await stage.trigger('pointermove', { button: 0, pointerId: 20, clientX: 360, clientY: 360 })
      await stage.trigger('pointerup', { button: 0, pointerId: 20, clientX: 360, clientY: 360 })
      expect(editDrawer.find('[data-testid="video-crop-box"]').exists()).toBe(true)
      expect(editDrawer.find('[data-testid="mask-handle-se"]').exists()).toBe(true)
      await editDrawer.get('button[aria-label="播放预览"]').trigger('click')
      await flushPromises()
      expect(editDrawer.find('[data-testid="video-crop-box"]').exists()).toBe(false)
      expect(editDrawer.find('[data-testid="mask-handle-se"]').exists()).toBe(false)
      await editDrawer.get('button[aria-label="暂停预览"]').trigger('click')
      await flushPromises()
      expect(editDrawer.find('[data-testid="video-crop-box"]').exists()).toBe(true)
      expect(editDrawer.find('[data-testid="mask-handle-se"]').exists()).toBe(true)

      // 关闭抽屉自动停止音频
      await editDrawer.get('button[aria-label^="关闭编辑视频"]').trigger('click')
      await flushPromises()

      // 2. 图集合成抽屉：实时动态画布预览 + 字幕实时显现 + 同步播放/静音背景音乐
      wrapper.vm.openComposeImages()
      await flushPromises()
      await vi.dynamicImportSettled()
      await nextTick()
      const composeDrawer = findOpenDrawer('video-compose-dialog')!
      expect(composeDrawer.find('[data-testid="compose-preview-stage"]').exists()).toBe(true)
      await composeDrawer.get('input[aria-label="合成卖点字幕"]').setValue('Супер цена')
      expect(composeDrawer.get('[data-testid="compose-subtitle-preview"]').text()).toContain('Супер цена')

      const audioCountBefore = createdAudios.length
      await composeDrawer.get('button[aria-label="播放合成预览"]').trigger('click')
      await flushPromises()
      const composeBgm = createdAudios[audioCountBefore]!
      expect(composeBgm).toBeDefined()
      expect(composeBgm.src).toContain('warm_epiano')
      expect(composeBgm.play).toHaveBeenCalled()

      // 切换静音立即停止预览音乐
      await composeDrawer.get('input[value="mute"]').setValue()
      await nextTick()
      expect(composeBgm.paused).toBe(true)
    } finally {
      globalThis.Audio = origAudio
      HTMLMediaElement.prototype.play = origVideoPlay
      HTMLMediaElement.prototype.pause = origVideoPause
      get.mockRestore()
    }
  })
})
