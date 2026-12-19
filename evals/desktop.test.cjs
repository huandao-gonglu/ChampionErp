const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { LocalApi } = require('../front/desktop/local-api.cjs')
const { checkRequest } = require('./desktop.cjs')

test('预检只打开原设备，账号错误时不创建新身份', t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'eval-desktop-test-'))
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))
  const open = (account, create = false) => new LocalApi(dir, 'http://127.0.0.1:5050', account, null, null, { create })
  const original = open('owner', true)
  assert.equal(open('owner').device, original.device)
  assert.throws(() => open('other'), { code: 'ENOENT' })
  assert.equal(fs.readdirSync(path.join(dir, 'model-api')).length, 1)
})

test('桌面评估只转发绑定的对话模型，禁止换模型或请求图片服务', () => {
  const model = { api_connection_id: 'a'.repeat(64), provider_id: 'openai', base_url: 'https://example.invalid/v1', model: 'chosen' }
  const encode = name => Buffer.from(JSON.stringify({ model: name })).toString('base64')
  const params = {
    reference: model.api_connection_id, provider: model.provider_id, base: model.base_url, method: 'POST',
    url: model.base_url + '/chat/completions', data: encode(model.model),
  }
  const check = (overrides, operation = 'api.request') =>
    checkRequest({ operation, params: { ...params, ...overrides } }, model)
  check({})
  check({ url: model.base_url + '/responses' })
  assert.throws(() => check({ data: encode('other') }))
  assert.throws(() => check({ reference: 'b'.repeat(64) }))
  assert.throws(() => check({ url: model.base_url + '/images/generations' }))
  assert.throws(() => check({}, 'canvas.edit'))
})
