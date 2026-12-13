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
})
