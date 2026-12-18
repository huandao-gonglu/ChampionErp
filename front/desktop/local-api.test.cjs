const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { LocalApi } = require('./local-api.cjs')
const { registerLocalConfig } = require('./local-config.cjs')

const config = { provider: 'omlx', base: 'http://127.0.0.1:8000/v1', key: 'fixture-api-credential', persist: true }
const storage = {
  isEncryptionAvailable: () => true, getSelectedStorageBackend: () => 'gnome_libsecret',
  encryptString: text => Buffer.from(text).reverse(), decryptString: value => value.reverse().toString(),
}

function fixture(t, fetchApi) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'model-api-test-'))
  t.after(() => fs.rmSync(dir, { force: true, recursive: true }))
  return (account = 'a', site = 'https://erp.test') => new LocalApi(dir, site, account, storage, fetchApi)
}

function call(binding, url = config.base + '/chat/completions') {
  return { params: { url, method: 'POST', data: 'e30=', provider: config.provider, base: config.base,
    reference: binding.api_connection_id, headers: { authorization: 'forged', cookie: 'bad', 'content-type': 'application/json' } } }
}

test('配置只经主页面 IPC 保存，回执不含密钥，按账号与站点隔离', async t => {
  const open = fixture(t, () => assert.fail('禁止向其他地址转发'))
  const api = open()
  const frame = { url: 'https://erp.test/' }
  const sender = { mainFrame: frame }
  const handlers = {}
  registerLocalConfig({ win: { once() {}, webContents: sender }, frontendUrl: frame.url,
    ipcMain: { handle: (name, handler) => { handlers[name] = handler } }, configureApi: args => api.configure(args) })
  const configure = handlers['desktop:configure-api']
  assert.throws(() => configure({ sender, senderFrame: { ...frame } }, config), /主页面/)
  const binding = configure({ sender, senderFrame: frame }, config)
  assert.deepEqual(Object.keys(binding), ['api_device_id', 'api_connection_id'])
  assert.equal(open().device, binding.api_device_id)
  assert.equal(open().resolve(binding.api_connection_id).key, config.key)
  const temp = api.configure({ ...config, key: 'other', persist: false })
  assert.throws(() => open().resolve(temp.api_connection_id), /未找到/)
  for (const other of [open('b'), open('a', 'https://other.test')]) {
    assert.notEqual(other.device, binding.api_device_id)
    assert.throws(() => other.resolve(binding.api_connection_id), /未找到/)
  }
  for (const url of ['https://other.test/v1/chat/completions', config.base + '/status', config.base + '/../models', config.base + '/responses?key=a']) {
    await assert.rejects(api.perform(call(binding, url)), /不匹配/)
  }
})

test('本机注入认证，返回分段数据并阻止跨块回显密钥', async t => {
  const data = ['第一段', '第二段']
  const api = fixture(t, async (url, opts) => {
    assert.equal(url, config.base + '/chat/completions')
    assert.equal(opts.redirect, 'error')
    assert.equal(opts.headers.cookie, undefined)
    assert.equal(opts.headers.authorization, 'Bearer ' + config.key)
    return new Response(new ReadableStream({
      start(controller) { for (const s of data) controller.enqueue(Buffer.from(s)); controller.close() },
    }), { headers: { 'content-type': 'text/event-stream' } })
  })()
  const binding = api.configure(config)
  const parts = []
  await api.perform(call(binding), async part => { parts.push(part) })
  assert.equal(parts[0].status, 200)
  assert.equal(Buffer.concat(parts.slice(1).map(p => Buffer.from(p.data, 'base64'))).toString(), data.join(''))
  data.splice(0, 2, '错误 fixture-api-', 'credential')
  await assert.rejects(api.perform(call(binding), async () => {}), /密钥/)
})

test('原生模型目录、生成和图片编辑请求仅使用对应的认证头和原始请求体', async t => {
  const payload = Buffer.from([0, 10, 255, 13])
  const base = 'https://models.example.test/proxy'
  for (const [provider, method, route, auth] of [
    ['anthropic', 'GET', 'v1/models?limit=20', 'x-api-key'],
    ['anthropic', 'POST', 'v1/messages?beta=true', 'x-api-key'],
    ['google', 'GET', 'v1beta/models?pageToken=next', 'x-goog-api-key'],
    ['google', 'POST', 'v1beta/models/gemini-3:streamGenerateContent?alt=sse', 'x-goog-api-key'],
    ['openai', 'POST', 'images/edits', 'authorization'],
    ['alibaba', 'POST', 'responses', 'authorization'],
    ['omlx', 'GET', 'models', ''],
  ]) {
    const key = auth ? config.key : ''
    const contentType = route === 'images/edits' ? 'multipart/form-data; boundary=m' : 'application/json'
    const url = base + '/' + route
    const api = fixture(t, async (address, opts) => {
      assert.equal(address, url)
      assert.equal(opts.credentials, 'omit')
      assert.equal(opts.method, method)
      const expected = { 'content-type': contentType }
      if (auth) expected[auth] = auth === 'authorization' ? 'Bearer ' + key : key
      assert.deepEqual(opts.headers, expected)
      assert.deepEqual(opts.body, method === 'POST' ? payload : undefined)
      return new Response('{}', { headers: { 'content-type': 'application/json; token=' + key } })
    })()
    const binding = api.configure({ provider, base, key, persist: true })
    const { params } = call(binding, url)
    Object.assign(params, { provider, base, method, data: payload.toString('base64') })
    params.headers['content-type'] = contentType
    const parts = []
    await api.perform({ params }, async part => { parts.push(part) })
    assert.deepEqual(parts[0], { seq: 0, status: 200, content_type: 'application/json' })
    assert.equal(parts[1].data, 'e30=')
  }
})
