import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ChatPendingDesktop from '../ChatPendingDesktop.vue'
import { useAiChatStore } from '@/stores/aiChat'

describe('ChatPendingDesktop', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('展示正在启动桌面端的状态条，并支持重新打开与取消等待', async () => {
    const store = useAiChatStore()
    store.activeConversationId = 'conversation_global_chat_demo'
    store.pendingToolCalls = [
      { tool_call_id: 'prep-1', tool_name: 'draft_images_prepare', kind: 'desktop', summary: '准备草稿套图 · 草稿 a' },
      { tool_call_id: 'prep-2', tool_name: 'draft_images_prepare', kind: 'desktop', summary: '准备草稿套图 · 草稿 b' },
    ]
    const retrySpy = vi.spyOn(store, 'retryDesktopLaunchForPending').mockResolvedValue()
    const cancelSpy = vi.spyOn(store, 'cancelDesktopWait').mockResolvedValue()

    const wrapper = mount(ChatPendingDesktop)
    const banner = wrapper.get('[data-testid="chat-pending-desktop"]')
    expect(banner.text()).toContain('正在启动桌面端继续执行')
    expect(banner.text()).toContain('准备草稿套图 · 草稿 a 等 2 项')

    await wrapper.get('[data-testid="chat-pending-desktop-retry"]').trigger('click')
    expect(retrySpy).toHaveBeenCalledWith('conversation_global_chat_demo', ['prep-1', 'prep-2'])

    await wrapper.get('[data-testid="chat-pending-desktop-cancel"]').trigger('click')
    expect(cancelSpy).toHaveBeenCalledWith('conversation_global_chat_demo', ['prep-1', 'prep-2'])
  })
})
