import { describe, expect, it, vi } from 'vitest'
import { CHAT_COMMANDS, filterCommandsByQuery, matchChatCommand } from '../chatCommands'

describe('会话快捷命令', () => {
  it('命令只覆盖会话操作，审批通过原生工具卡提交', () => {
    expect(CHAT_COMMANDS.map(command => command.name)).toEqual(['new', 'resume', 'cancel', 'refresh'])
    expect(matchChatCommand('/approve')).toBeNull()
    expect(matchChatCommand('普通消息')).toBeNull()
    expect(filterCommandsByQuery('re').map(command => command.name)).toEqual(['resume', 'refresh'])
  })
  it('/new 支持可选空白分隔正文与换行，非空白拼接不误触发，进入参数段后关闭补全过滤', () => {
    expect(matchChatCommand('/new')).toMatchObject({ command: { name: 'new' }, arg: '' })
    expect(matchChatCommand('  /new   帮我查今天订单  ')).toMatchObject({ command: { name: 'new' }, arg: '帮我查今天订单' })
    expect(matchChatCommand('/new\n第一行\n第二行')).toMatchObject({ command: { name: 'new' }, arg: '第一行\n第二行' })
    expect(matchChatCommand('/news')).toBeNull()
    expect(matchChatCommand('/new订单')).toBeNull()
    expect(matchChatCommand('/resume 历史')).toBeNull()
    expect(filterCommandsByQuery('new ')).toEqual([])
    expect(filterCommandsByQuery('new\n')).toEqual([])
  })
  it('/new 带正文或带图片时走新对话直接发送，其余命令在附带图片时不可用', () => {
    const startConversation = vi.fn()
    const sendInNewConversation = vi.fn(() => true)
    const base = {
      isBusy: false,
      openResume: vi.fn(),
      startConversation,
      sendInNewConversation,
      stopStreaming: vi.fn(),
      refreshHistory: vi.fn(),
    }
    const bare = matchChatCommand('/new')!
    expect(bare.command.execute({ ...base, hasAttachments: false }, bare.arg)).toBe(true)
    expect(startConversation).toHaveBeenCalledOnce()
    expect(sendInNewConversation).not.toHaveBeenCalled()

    const withArg = matchChatCommand('/new 查一下异常单')!
    expect(withArg.command.execute({ ...base, hasAttachments: false }, withArg.arg)).toBe(true)
    expect(sendInNewConversation).toHaveBeenCalledWith('查一下异常单')

    expect(bare.command.execute({ ...base, hasAttachments: true }, '')).toBe(true)
    expect(sendInNewConversation).toHaveBeenLastCalledWith('')
    expect(matchChatCommand('/resume')!.command.available({ ...base, hasAttachments: true })).toBe(false)
    expect(matchChatCommand('/cancel')!.command.available({ ...base, hasAttachments: true })).toBe(false)
    expect(matchChatCommand('/refresh')!.command.available({ ...base, hasAttachments: true })).toBe(false)
  })
  it('运行期间可以提交取消要求', () => {
    const context = { isBusy: true, openResume: vi.fn(), startConversation: vi.fn(), stopStreaming: vi.fn(), refreshHistory: vi.fn() }
    const match = matchChatCommand('/cancel')!
    expect(match.command.available(context)).toBe(true)
    match.command.execute(context, '')
    expect(context.stopStreaming).toHaveBeenCalledOnce()
  })
})
