'use strict'
const {test} = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const http = require('node:http')
const os = require('node:os')
const path = require('node:path')
const {once} = require('node:events')
const {handler, origin, sameOrigin} = require('../server.cjs')

test('redirects stay on the local game server', () => {
  assert.ok(sameOrigin(origin + '/game.html?level=1'))
  for (const url of ['not a URL', 'https://other.invalid/', 'file:///app/index.html',
    'http://127.0.0.1:1/', 'blob:' + origin + '/id']) {
    assert.equal(sameOrigin(url), false)
  }
})

async function setup(t, session = false) {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'cm-web-'))
  const root = path.join(dir, 'app')
  await fs.mkdir(root)
  await fs.writeFile(path.join(root, 'index.html'), 'hello')
  await fs.writeFile(path.join(root, 'an asset.wasm'), '012345')
  await fs.writeFile(path.join(dir, 'private'), 'do not serve')
  await fs.symlink('index.html', path.join(root, 'link'))
  await fs.symlink('..', path.join(root, 'escape'))
  const avatars = path.join(dir, 'avatars')
  await fs.mkdir(avatars)
  await fs.writeFile(path.join(avatars, 'fox.png'), 'image')
  await fs.symlink('../private', path.join(avatars, 'cat.png'))
  await fs.mkdir(path.join(root, '__couchmix', 'avatars'), {recursive: true})
  await fs.writeFile(path.join(root, '__couchmix', 'avatars', 'fox.png'), 'legacy')
  const server = http.createServer(handler(root, session ? avatars : undefined)).listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(async () => {
    server.close()
    await fs.rm(dir, {recursive: true})
  })
  return (path, headers = {}, method = 'GET') => new Promise((resolve, reject) => {
    const request = http.request({host: '127.0.0.1', port: server.address().port, path, headers, method}, res => {
      let data = ''
      res.setEncoding('utf8')
      res.on('data', chunk => { data += chunk })
      res.on('end', () => resolve({status: res.statusCode, headers: res.headers, data}))
    })
    request.on('error', reject)
    request.end()
  })
}

test('same-origin avatar route is opt-in, read-only and restricted to PNG slugs', async t => {
  const route = '/__couchmix/avatars/'
  const legacy = await setup(t)
  assert.equal((await legacy(route + 'fox.png')).data, 'legacy')
  const get = await setup(t, true)
  const {headers, data} = await get(route + 'fox.png')
  assert.equal(data, 'image')
  assert.equal(headers['content-type'], 'image/png')
  assert.equal(headers['cross-origin-opener-policy'], 'same-origin')
  assert.equal(headers['cross-origin-resource-policy'], 'same-origin')
  assert.equal(headers['cross-origin-embedder-policy'], 'require-corp')
  assert.equal(headers['x-content-type-options'], 'nosniff')
  assert.equal((await get(route + 'fox.png', {}, 'HEAD')).data, '')
  assert.equal((await get(route + 'fox.png', {}, 'POST')).status, 405)
  for (const name of ['cat.png', 'owl.png', 'FOX.png', 'fox.jpg', 'fox%2f.png', '%2e%2e/private']) {
    assert.ok([403, 404].includes((await get(route + name)).status))
  }
})

test('isolated origin, WASM and media streaming', async t => {
  const get = await setup(t)
  const index = await get('/?v=123')
  assert.equal(index.status, 200)
  assert.equal(index.data, 'hello')
  assert.equal(index.headers['cross-origin-opener-policy'], 'same-origin')
  assert.equal(index.headers['cross-origin-embedder-policy'], 'require-corp')
  const asset = '/an%20asset.wasm?file=anything'
  const head = await get(asset, {}, 'HEAD')
  assert.equal(head.headers['content-type'], 'application/wasm')
  assert.equal(head.headers['content-length'], '6')
  assert.equal(head.data, '')
  const range = await get(asset, {range: 'bytes=2-3'})
  assert.equal(range.status, 206)
  assert.equal(range.data, '23')
  assert.equal(range.headers['content-range'], 'bytes 2-3/6')
  assert.equal((await get(asset, {range: 'bytes=-2'})).data, '45')
  assert.equal((await get(asset, {range: 'bytes=4-'})).data, '45')
  assert.equal((await get(asset, {range: 'bytes=7-'})).status, 416)
})

test('invalid paths, symlinks, nonlocal hosts and writes are refused', async t => {
  const get = await setup(t)
  for (const name of ['/link', '/escape/private', '/../private', '/%2e%2e%2fprivate',
    '/%5cprivate', '/%', '/%00', '//index.html', '/missing']) {
    const response = await get(name)
    assert.ok([400, 403, 404].includes(response.status), name)
    assert.equal(response.data, '')
  }
  assert.equal((await get('/', {Host: 'example.org'})).status, 403)
  assert.equal((await get('/', {}, 'POST')).status, 405)
})
