import { describe, expect, it, vi } from 'vitest'
import {
  CHAT_COMMANDS,
  filterCommandsByQuery,
  matchChatCommand,
  parseCommandArgumentQuery,
} from '../chatCommands'

describe('会话快捷命令', () => {
  it('命令覆盖会话与模型/思考深度切换，审批通过原生工具卡提交', () => {
    expect(CHAT_COMMANDS.map(command => command.name)).toEqual([
      'new', 'resume', 'model', 'effort', 'cancel', 'refresh',
    ])
    expect(matchChatCommand('/approve')).toBeNull()
    expect(matchChatCommand('普通消息')).toBeNull()
    expect(filterCommandsByQuery('re').map(command => command.name)).toEqual(['resume', 'refresh'])
    expect(filterCommandsByQuery('mo').map(command => command.name)).toEqual(['model'])
    expect(filterCommandsByQuery('ef').map(command => command.name)).toEqual(['effort'])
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

  it('/model 与 /effort 支持忽略大小写命令名、参数提取与单行参数补全解析', () => {
    expect(matchChatCommand('/model')).toMatchObject({ command: { name: 'model' }, arg: '' })
    expect(matchChatCommand('/model   GPT 5.4  ')).toMatchObject({ command: { name: 'model' }, arg: 'GPT 5.4' })
    expect(matchChatCommand('/MODEL deepseek-flash')).toMatchObject({ command: { name: 'model' }, arg: 'deepseek-flash' })
    expect(matchChatCommand('/models')).toBeNull()
    expect(matchChatCommand('/effort')).toMatchObject({ command: { name: 'effort' }, arg: '' })
    expect(matchChatCommand('/effort high')).toMatchObject({ command: { name: 'effort' }, arg: 'high' })
    expect(matchChatCommand('/EFFORT 关闭')).toMatchObject({ command: { name: 'effort' }, arg: '关闭' })
    expect(matchChatCommand('/efforts')).toBeNull()

    expect(parseCommandArgumentQuery('/model ')).toMatchObject({ command: { name: 'model' }, query: '' })
    expect(parseCommandArgumentQuery('/model deep')).toMatchObject({ command: { name: 'model' }, query: 'deep' })
    expect(parseCommandArgumentQuery('/effort hi')).toMatchObject({ command: { name: 'effort' }, query: 'hi' })
    expect(parseCommandArgumentQuery('/new 帮我查订单')).toBeNull()
    expect(parseCommandArgumentQuery('/model a\nb')).toBeNull()
    expect(parseCommandArgumentQuery('/model')).toBeNull()
  })

  it('/new 带正文或带图片时走新对话直接发送，/model 与 /effort 在附带图片时仍可用', () => {
    const startConversation = vi.fn()
    const sendInNewConversation = vi.fn(() => true)
    const switchModel = vi.fn(() => true)
    const switchEffort = vi.fn(() => true)
    const base = {
      isBusy: false,
      openResume: vi.fn(),
      startConversation,
      sendInNewConversation,
      stopStreaming: vi.fn(),
      refreshHistory: vi.fn(),
      switchModel,
      switchEffort,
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
    expect(matchChatCommand('/model')!.command.available({ ...base, hasAttachments: true })).toBe(true)
    expect(matchChatCommand('/effort')!.command.available({ ...base, hasAttachments: true })).toBe(true)
    expect(matchChatCommand('/resume')!.command.available({ ...base, hasAttachments: true })).toBe(false)
    expect(matchChatCommand('/cancel')!.command.available({ ...base, hasAttachments: true })).toBe(false)
    expect(matchChatCommand('/refresh')!.command.available({ ...base, hasAttachments: true })).toBe(false)

    const modelCmd = matchChatCommand('/model dsflash')!
    expect(modelCmd.command.execute(base, modelCmd.arg)).toBe(true)
    expect(switchModel).toHaveBeenCalledWith('dsflash')

    const effortCmd = matchChatCommand('/effort high')!
    expect(effortCmd.command.execute(base, effortCmd.arg)).toBe(true)
    expect(switchEffort).toHaveBeenCalledWith('high')
  })

  it('运行期间可以提交取消要求', () => {
    const context = { isBusy: true, openResume: vi.fn(), startConversation: vi.fn(), stopStreaming: vi.fn(), refreshHistory: vi.fn() }
    const match = matchChatCommand('/cancel')!
    expect(match.command.available(context)).toBe(true)
    match.command.execute(context, '')
    expect(context.stopStreaming).toHaveBeenCalledOnce()
  })
})
