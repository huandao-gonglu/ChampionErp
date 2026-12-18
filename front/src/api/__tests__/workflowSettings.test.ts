import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/api/client'
import { loginCanvasAccount, saveAiConfig, testAiModel } from '@/api/workflow/settings'

vi.mock('@/api/client', () => ({
  API_REQUEST_TIMEOUT_MS: 30_000,
  apiClient: {
    post: vi.fn(),
    get: vi.fn(),
  },
}))

it('本机密钥只交给主进程，探测、保存与网页调用均仅向 ERP 发送设备引用', async () => {
  const binding = { api_device_id: 'device', api_connection_id: 'reference' }
  const configureApi = vi.fn().mockResolvedValue(binding)
  vi.stubGlobal('championDesktop', { localOperations: true, configureApi })
  vi.mocked(apiClient.post).mockResolvedValue({ data: { ok: true, config: {} } })
  const model = { id: 'a', connection_type: 'api', api_location: 'desktop', provider_id: 'openai', base_url: 'https://model.test/v1' }
  const input = { ...model, api_key: 'only-on-device' }
  try {
    await testAiModel(input)
    await saveAiConfig({ ai_models: [input] })
    expect(configureApi.mock.calls.map(([args]) => [args.key, args.persist])).toEqual([['only-on-device', false], ['only-on-device', true]])
    expect(apiClient.post).toHaveBeenCalledWith('/api/ai-config/save', { config: { ai_models: [{ ...model, ...binding }] } })
  } finally { vi.unstubAllGlobals() }
  await testAiModel({ ...model, ...binding })
  expect(apiClient.post).toHaveBeenLastCalledWith('/api/test-ai-model', { model: { ...model, ...binding } }, expect.anything())
  await expect(testAiModel(input)).rejects.toThrow('桌面端')
  expect(JSON.stringify(vi.mocked(apiClient.post).mock.calls)).not.toContain('only-on-device')
})

describe('workflow settings API', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('使用 transport header 关联模型能力测试与 AI Work presentation', async () => {
    vi.mocked(apiClient.post).mockResolvedValueOnce({
      data: {
        ok: true,
        message: '测试通过',
        channel: 'ai_model',
        model_id: 'model-a',
      },
      status: 200,
    })
    const model = { id: 'model-a', probe_only_capability: 'chat' }

    const result = await testAiModel(model, 'presentation-a')

    expect(apiClient.post).toHaveBeenCalledWith(
      '/api/test-ai-model',
      { model },
      { aiConversationId: 'presentation-a' },
    )
    expect(result.ok).toBe(true)
  })

  it('浏览器模型测试允许用户完成交互登录后继续原测试', async () => {
    vi.mocked(apiClient.post).mockResolvedValueOnce({ data: { ok: true }, status: 200 })
    const model = { id: 'canvas', connection_type: 'browser' }
    await testAiModel(model, 'canvas-login')
    expect(apiClient.post).toHaveBeenCalledWith('/api/test-ai-model', { model }, {
      aiConversationId: 'canvas-login', timeout: 600_000,
    })
  })

  it('Canvas 登录遇到 Cloudflare 524 HTML 时不伪造空账号状态并标记网关超时', async () => {
    vi.mocked(apiClient.post).mockResolvedValueOnce({
      data: '<!DOCTYPE html><title>524 A Timeout Occurred</title>',
      status: 524,
    })
    const result = await loginCanvasAccount({ model: { id: 'gemini_canvas_fixed', connection_type: 'browser' }, forceLogin: true })
    expect(result.ok).toBe(false)
    expect(result.gatewayError).toBe(true)
    expect(result.canvasStatus).toBeUndefined()
    expect(result.error).toContain('HTTP 524')
  })
})

it('桌面先保存本机连接，业务请求只发送引用和指纹，且按连接类型隔离字段', async () => {
  const configureModels = vi.fn().mockResolvedValue({ fingerprints: { canvas: 'actual-config', codex: 'cli-config' }, models: {} })
  vi.stubGlobal('championDesktop', { localOperations: true, configureModels })
  vi.mocked(apiClient.post).mockResolvedValue({ data: { ok: true }, status: 200 })
  await testAiModel({
    id: 'canvas',
    connection_type: 'browser',
    browser_profile: 'personal',
    browser_proxy: 'http://127.0.0.1:7890',
    command: '',
    profile: '',
    sandbox: 'read-only',
  })
  // browser 模型绝不将 CLI 表单默认字段（command/profile/sandbox）写入 desktop-connections.json。
  expect(configureModels).toHaveBeenCalledWith({ canvas: { browser_profile: 'personal', browser_proxy: 'http://127.0.0.1:7890' } })
  expect(apiClient.post).toHaveBeenLastCalledWith('/api/test-ai-model', {
    model: { id: 'canvas', connection_type: 'browser', local_connection_id: 'canvas', local_config_fingerprint: 'actual-config' },
  }, { aiConversationId: undefined, timeout: 600_000 })

  await testAiModel({
    id: 'codex',
    connection_type: 'cli',
    command: 'codex',
    sandbox: 'read-only',
    browser_profile: 'canvas',
    browser_url: 'https://gemini.google.com/share/a3adc37e7008',
  })
  expect(configureModels).toHaveBeenLastCalledWith({ codex: { command: 'codex', sandbox: 'read-only' } })
  vi.unstubAllGlobals()
})
