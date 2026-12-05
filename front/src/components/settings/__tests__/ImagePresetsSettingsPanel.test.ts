import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import ImagePresetsSettingsPanel from '../ImagePresetsSettingsPanel.vue'
import { providePageSaveAction } from '@/composables/usePageSaveAction'
import { fetchImagePresets, saveImagePresets, type ImagePresetsView, type ImageStylePreset } from '@/api/imagePresets'

vi.mock('@/api/imagePresets', () => ({
  fetchImagePresets: vi.fn(),
  saveImagePresets: vi.fn(),
}))

enableAutoUnmount(afterEach)

const builtinPreset: ImageStylePreset = {
  id: 'clean_white_ecom',
  name: '极简白底高转化',
  description: '纯白干净主图',
  builtin: true,
  platforms: ['mercadolibre', 'yandex', 'ozon'],
  aspect_ratio: '1:1',
  style_prompt: '纯白极简商业光',
  main_page_prompt: '纯白主图',
  secondary_page_prompt: '极简副图',
  sku_page_prompt: 'SKU主图',
  missing_sku_page_prompt: '缺图SKU合成',
  slots: [
    { key: 'main', title: '主图', role: 'main', prompt: '纯白主图' },
    { key: 'selling_point', title: '卖点', role: 'selling_point', prompt: '核心卖点' },
    { key: 'detail', title: '细节', role: 'detail', prompt: '材质细节' },
  ],
}

const sampleView: ImagePresetsView = {
  default_preset_by_platform: { mercadolibre: 'clean_white_ecom', yandex: 'clean_white_ecom', ozon: 'clean_white_ecom' },
  builtin_system_prompt: '内置商品事实红线规则',
  builtin_presets: [structuredClone(builtinPreset)],
  presets: [structuredClone(builtinPreset)],
}

describe('ImagePresetsSettingsPanel', () => {
  it('加载预设、切换分场景模板、复制新建自定义预设并接入页顶保存动作', async () => {
    vi.mocked(fetchImagePresets).mockResolvedValue(structuredClone(sampleView))
    vi.mocked(saveImagePresets).mockImplementation(async payload => ({
      default_preset_by_platform: payload.default_preset_by_platform,
      presets: [structuredClone(builtinPreset), ...payload.custom_presets],
      builtin_presets: [structuredClone(builtinPreset)],
      builtin_system_prompt: sampleView.builtin_system_prompt,
    }))

    let saveActionRef: ReturnType<typeof providePageSaveAction>['action']
    const Host = defineComponent({
      setup() {
        const { action } = providePageSaveAction()
        saveActionRef = action
        return () => h(ImagePresetsSettingsPanel)
      },
    })

    const wrapper = mount(Host)
    await flushPromises()
    expect(wrapper.text()).toContain('极简白底高转化')
    expect(saveActionRef!.value?.disabled).toBe(true)

    // 展开查看只读全局底线规则
    await wrapper.findAll('button').find(b => b.text().includes('查看全局出图底线规则'))!.trigger('click')
    expect(wrapper.text()).toContain('内置商品事实红线规则')

    // 切换分场景模板 Tab
    await wrapper.findAll('[role="tab"]').find(t => t.text().includes('缺图 SKU 合成'))!.trigger('click')
    expect((wrapper.get('textarea[aria-label="缺图 SKU 合成模板"]').element as HTMLTextAreaElement).value).toBe('缺图SKU合成')

    // 复制新建自定义预设并触发顶栏保存（仅提交自定义/改动项）
    await wrapper.findAll('button').find(b => b.text() === '+ 复制新建')!.trigger('click')
    await flushPromises()
    expect(saveActionRef!.value?.disabled).toBe(false)
    await saveActionRef!.value?.onClick?.()
    await flushPromises()

    expect(saveImagePresets).toHaveBeenCalledOnce()
    const savedArg = vi.mocked(saveImagePresets).mock.calls[0][0]
    expect(savedArg.custom_presets).toHaveLength(1)
    expect(savedArg.custom_presets[0].builtin).toBe(false)
    expect(wrapper.text()).toContain('套图风格预设已保存')
  })

  it('内置预设修改后支持一键恢复内置默认，并支持固定槽位上下排序', async () => {
    const editedBuiltin = { ...structuredClone(builtinPreset), style_prompt: '被修改过的暖色风格' }
    vi.mocked(fetchImagePresets).mockResolvedValue({
      ...structuredClone(sampleView),
      presets: [editedBuiltin],
      builtin_presets: [structuredClone(builtinPreset)],
    })

    const Host = defineComponent({
      setup() {
        providePageSaveAction()
        return () => h(ImagePresetsSettingsPanel)
      },
    })
    const wrapper = mount(Host)
    await flushPromises()

    // 检测到相对内置默认已被修改，恢复内置默认按钮可用
    expect(wrapper.text()).toContain('已修改')
    const resetBtn = wrapper.get('[data-testid="reset-builtin-preset"]')
    expect(resetBtn.attributes('disabled')).toBeUndefined()
    await resetBtn.trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('已修改')
    expect(resetBtn.attributes('disabled')).toBeDefined()

    // 将第 3 个槽位「细节」上移到第 2 位
    await wrapper.get('button[aria-label="上移槽位 细节"]').trigger('click')
    const slotInputs = wrapper.findAll('input[placeholder="槽位标题"]').map(i => (i.element as HTMLInputElement).value)
    expect(slotInputs).toEqual(['主图', '细节', '卖点'])
  })

  it('切换内置预设的允许主图增加文案开关可触发已修改并随保存提交', async () => {
    vi.mocked(fetchImagePresets).mockResolvedValue(structuredClone(sampleView))
    vi.mocked(saveImagePresets).mockReset()
    vi.mocked(saveImagePresets).mockImplementation(async payload => ({
      default_preset_by_platform: payload.default_preset_by_platform,
      presets: payload.custom_presets,
      builtin_presets: [structuredClone(builtinPreset)],
      builtin_system_prompt: sampleView.builtin_system_prompt,
    }))

    let saveActionRef: ReturnType<typeof providePageSaveAction>['action']
    const Host = defineComponent({
      setup() {
        const { action } = providePageSaveAction()
        saveActionRef = action
        return () => h(ImagePresetsSettingsPanel)
      },
    })
    const wrapper = mount(Host)
    await flushPromises()

    const toggle = wrapper.get('[data-testid="preset-allow-main-text"]')
    expect((toggle.element as HTMLInputElement).checked).toBe(false)
    await toggle.setValue(true)
    await flushPromises()

    expect(wrapper.text()).toContain('已修改')
    expect(saveActionRef!.value?.disabled).toBe(false)
    await saveActionRef!.value?.onClick?.()
    await flushPromises()

    expect(saveImagePresets).toHaveBeenCalledOnce()
    const saved = vi.mocked(saveImagePresets).mock.calls[0]![0]
    expect(saved.custom_presets).toHaveLength(1)
    expect(saved.custom_presets[0]!.allow_main_image_text).toBe(true)
  })
})
