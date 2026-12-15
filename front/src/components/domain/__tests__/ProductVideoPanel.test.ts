import { mount, flushPromises } from '@vue/test-utils'
import { reactive } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import { createEmptyDraftDetail } from '@/constants/initialState'
import { normalizeDraftDetail, toBackendDraftDetail } from '@/api/workflow/normalizers/product'
import { apiClient } from '@/api/client'
import ProductVideoPanel from '../ProductVideoPanel.vue'

function fixture() {
  const draft = reactive(createEmptyDraftDetail('yandex'))
  draft.skuItems = ['red', 'blue'].map(sku => ({ sku_id: sku, sku, selected: true, stock: '1',
    overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} }))
  const pool = ['a', 'b'].map(id => ({ id, filename: id + '.mp4', width: 1080, height: 1920,
    duration: 25, fps: 25, size_bytes: 600000, codec: 'h264' }))
  const wrapper = mount(ProductVideoPanel, { props: { draft, productId: 'p', pool, loading: false } })
  const press = (name: string) => wrapper.findAll('button').find(btn => btn.text() === name)!.trigger('click')
  return { wrapper, draft, pool, press }
}

describe('草稿商品视频', () => {
  it('共用、专属和停用分别保存，恢复共用后继续跟随排序', async () => {
    const { wrapper, draft, press } = fixture()
    await press('选用')
    await press('选用')
    await wrapper.get('select').setValue('red')
    await press('已选 1')
    await wrapper.get('select').setValue('blue')
    await press('不使用视频')
    await wrapper.get('select').setValue('')
    await press('后移')
    const saved = normalizeDraftDetail(toBackendDraftDetail(draft))
    expect(saved.videoAssetIds).toEqual(['b', 'a'])
    expect(saved.skuItems.map(row => row.overrides.video_asset_ids)).toEqual([['b'], []])
    await wrapper.get('select').setValue('blue')
    await press('恢复共用')
    expect(draft.skuItems[1]!.overrides).not.toHaveProperty('video_asset_ids')
    expect(wrapper.findAll('article')[0]!.text()).toContain('b.mp4')
    expect(wrapper.text()).toContain('已选 2 / 6')
  })

  it('已有共用视频时，为单个 SKU 选择新视频会独立替换，不会追加共用视频', async () => {
    const { wrapper, draft, press } = fixture()
    await press('选用')
    await wrapper.get('select').setValue('blue')
    await press('选用')
    expect(draft.videoAssetIds).toEqual(['a'])
    expect(draft.skuItems[1]!.overrides.video_asset_ids).toEqual(['b'])
    await press('恢复共用')
    expect(wrapper.findAll('article')[0]!.text()).toContain('a.mp4')
  })

  it('文件格式错误时提示重新选择，不发请求也不提供继续上传', async () => {
    const { wrapper } = fixture()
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

  it('网络中断后从未确认的分片继续，保留原上传标识和 SKU', async () => {
    const { wrapper, draft, pool, press } = fixture()
    const post = vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ data: { offset: 5 * 1024 * 1024 } })
      .mockRejectedValueOnce(new Error('网络中断'))
      .mockResolvedValueOnce({ data: { video_id: 'b', video_pool: pool, updated_at: '3' } })
    try {
      await wrapper.get('select').setValue('red')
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
      expect(draft.skuItems[0]!.overrides.video_asset_ids).toEqual(['b'])
      expect(wrapper.emitted('poolChange')).toHaveLength(1)
    } finally { post.mockRestore() }
  })

  it('分片上传回执只选入指定 SKU，不重复加入共用区', async () => {
    const { wrapper, draft, pool } = fixture()
    const post = vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ data: { offset: 5 * 1024 * 1024 } })
      .mockResolvedValueOnce({ data: { video_id: 'a', video_pool: pool, updated_at: '2' } })
    try {
      await wrapper.get('select').setValue('blue')
      const input = wrapper.get('input[type=file]')
      const file = new File([new Uint8Array(5 * 1024 * 1024 + 4)], '蓝色.mp4')
      Object.defineProperty(input.element, 'files', { value: [file] })
      await input.trigger('change')
      await flushPromises()
      expect(post).toHaveBeenCalledTimes(2)
      expect(post.mock.calls[1]![2]?.headers?.['X-Video-Offset']).toBe('5242880')
      expect(wrapper.emitted('poolChange')).toHaveLength(1)
      expect(draft.skuItems.map(row => row.overrides.video_asset_ids)).toEqual([undefined, ['a']])
      expect(draft.videoAssetIds || []).toEqual([])
    } finally { post.mockRestore() }
  })

  it('源视频支持先预览播放，再分别以保留原声与静音重复导入视频池', async () => {
    const draft = reactive(createEmptyDraftDetail('yandex'))
    draft.skuItems = [{ sku_id: 'red', sku: 'red', selected: true, stock: '1',
      overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} }]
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
        props: { draft, productId: 'p1', pool: [], sourceVideos, loading: false },
      })
      expect(wrapper.get('[data-testid="source-videos-section"]').text()).toContain('主图实拍')
      // 点击封面切换为 video 播放器预览
      await wrapper.get('button[aria-label^="播放预览"]').trigger('click')
      expect(wrapper.get('[data-testid="source-video-card"] video').attributes('src')).toBe(sourceVideos[0]!.url)
      // 默认保留原声导入
      const importBtn = () => wrapper.findAll('button').find(btn => btn.text().includes('导入视频池'))!
      await importBtn().trigger('click')
      await flushPromises()
      expect(post).toHaveBeenNthCalledWith(1, '/api/video-pool/import-source', {
        product_id: 'p1',
        source_url: sourceVideos[0]!.url,
        audio_mode: 'keep',
      })
      expect(draft.videoAssetIds).toEqual([assetKeep.id])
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
      expect(draft.videoAssetIds).toEqual([assetKeep.id, assetMute.id])
      expect(wrapper.emitted('poolChange')).toHaveLength(2)
    } finally { post.mockRestore() }
  })

  it('手动上传选择静音时通过请求头传递音频处理模式', async () => {
    const { wrapper, pool } = fixture()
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
    const draft = reactive(createEmptyDraftDetail('yandex'))
    draft.skuItems = [{ sku_id: 'red', sku: 'red', selected: true, stock: '1',
      overrides: {}, attributes_by_target: {}, pricing: {}, publications: {} }]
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
        props: { draft, productId: 'p1', pool, sourceVideos, loading: false },
        global: { stubs: { teleport: true } },
      })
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
      const dialog = wrapper.findAll('dialog')[0]!
      await dialog.get('[data-testid="video-bgm-picker"]').trigger('pointerdown', { button: 0, pointerId: 1, isPrimary: true })
      await dialog.trigger('pointerup', { button: 0, pointerId: 1, isPrimary: true })
      expect(wrapper.find('[data-testid="video-bgm-picker"]').exists()).toBe(true)
      await dialog.trigger('pointerdown', { button: 0, pointerId: 2, isPrimary: true })
      await dialog.trigger('pointerup', { button: 0, pointerId: 2, isPrimary: true })
      await flushPromises()
      expect(wrapper.find('[data-testid="video-bgm-picker"]').exists()).toBe(false)

      // 源视频以刚上传并自动选中的历史音频导入
      await wrapper.findAll('button').find(btn => btn.text().includes('导入视频池'))!.trigger('click')
      await flushPromises()
      expect(post).toHaveBeenNthCalledWith(2, '/api/video-pool/import-source', {
        product_id: 'p1',
        source_url: sourceVideos[0]!.url,
        audio_mode: 'replace_bgm',
        bgm_id: uploadedBgm.id,
      })

      // 在视频池卡片上点「处理音频」：删除历史项末尾 × 后自动回退内置曲目并生成新视频
      await wrapper.findAll('button').find(btn => btn.text().includes('处理音频'))!.trigger('click')
      await flushPromises()
      await wrapper.get('button[aria-label="删除历史音源 我的轻音乐"]').trigger('click')
      await flushPromises()
      expect(post).toHaveBeenNthCalledWith(3, '/api/video-bgm/remove', { bgm_id: uploadedBgm.id })
      expect(wrapper.get('[data-testid="bgm-group-history"]').text()).toContain('上传过的音频会自动记录在这里')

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
        props: { productId: 'p1', pool: [], loading: false },
        global: { stubs: { teleport: true } },
      })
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
})
