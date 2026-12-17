'use strict'

const {test} = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const Storage = require('../storage.cjs')

async function setup(t) {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'cm-web-storage-'))
  t.after(() => fs.rm(root, {recursive: true}))
  const shared = path.join(root, 'shared')
  const profiles = path.join(root, 'saves')
  const storage = new Storage({shared, profiles})
  const call = storage.request.bind(storage)
  return {shared, profiles, storage, call, dir: path.join(shared, 'kv')}
}

test('an unused area stays absent until the first valid write', async t => {
  const {storage, call, shared, profiles} = await setup(t)
  storage.allow([{id: 'p1'}])
  for (const [scope, root] of [[null, shared], ['p1', path.join(profiles, 'p1')]]) {
    await fs.mkdir(root, {recursive: true})
    assert.equal(await call(scope, 'get', 'lap'), null)
    assert.deepEqual(await call(scope, 'keys'), [])
    await call(scope, 'delete', 'lap')
    await call(scope, 'clear')
    await assert.rejects(call(scope, 'set', 'lap', 4))
    assert.deepEqual(await fs.readdir(root), [])
    await call(scope, 'set', 'lap', '1')
    assert.equal(await call(scope, 'get', 'lap'), '1')
    assert.deepEqual(await fs.readdir(root), ['kv'])
  }
})

test('a file or dangling symlink is not an empty area', async t => {
  const {call, dir, shared} = await setup(t)
  await fs.mkdir(shared)
  await fs.writeFile(dir, 'file')
  await assert.rejects(call(null, 'get', 'key'), /Invalid storage directory/)
  await fs.unlink(dir)
  await fs.symlink('missing', dir)
  await assert.rejects(call(null, 'keys'), /Invalid storage directory/)
})

test('serialized, atomic area operations, durable relaunch and dynamic access', async t => {
  const {storage, call, shared, profiles, dir} = await setup(t)
  await assert.rejects(call('p1', 'set', 'lap', '1'))
  storage.allow([{id: 'p1'}, {id: null}])
  await Promise.all([call(null, 'set', 'lap', '1'), call(null, 'set', 'lap', '2'), call('p1', 'set', 'lap', '3')])
  assert.equal(await call(null, 'get', 'lap'), '2')
  assert.equal(await call('p1', 'get', 'lap'), '3')
  const files = await fs.readdir(dir)
  assert.equal(files.length, 1)
  assert.match(files[0], /^[a-f0-9]{64}\.json$/)
  assert.deepEqual(JSON.parse(await fs.readFile(path.join(dir, files[0]))), {k: 'lap', v: '2'})
  await assert.rejects(call('p2', 'get', 'lap'))
  storage.allow([{id: 'p1'}, {id: 'p2'}, {id: 'shared'}])
  const pending = [
    call('p2', 'set', 'lap', '4'),
    call('shared', 'set', 'lap', '5'),
    call(null, 'delete', 'lap'),
    call(null, 'set', '⏱', '6'),
    call(null, 'clear'),
    call(null, 'set', 'next', '7'),
  ]
  await storage.drain()
  await assert.rejects(call(null, 'set', 'lap', 'late'))
  const fresh = new Storage({shared, profiles})
  fresh.allow([{id: 'p2'}, {id: 'shared'}])
  assert.equal(await fresh.request('p2', 'get', 'lap'), '4')
  assert.equal(await fresh.request('shared', 'get', 'lap'), '5')
  await assert.rejects(fresh.request('p1', 'get', 'lap'))
  assert.deepEqual(await fresh.request(null, 'keys'), ['next'])
  assert.equal(await fresh.request(null, 'get', 'lap'), null)
  await Promise.all(pending)
})

test('invalid operations, scopes, traversal and byte bounds', async t => {
  const {call} = await setup(t)
  for (const key of ['', '..', '.', '../evil', '..\\evil', 'a\0b', 2, null, [], {}, 'é'.repeat(129), '\ud800']) {
    await assert.rejects(call(null, 'set', key, 'v'), /Invalid storage key/)
  }
  for (const value of ['é'.repeat((2 << 20) + 1), true, 4, null, {}]) {
    await assert.rejects(call(null, 'set', 'k', value), /value/)
  }
  for (const scope of [5, [], {}, undefined, 'p1', '../p1', 'shared', '__proto__']) {
    await assert.rejects(call(scope, 'keys'))
  }
  await assert.rejects(call(null, '__proto__', 'key'))
  const key = 'é'.repeat(128)
  const value = 'é'.repeat(2 << 20)
  await call(null, 'set', key, value)
  assert.equal(await call(null, 'get', key), value)
  await call(null, 'delete', key)
  await call(null, 'delete', key)
  assert.deepEqual(await call(null, 'keys'), [])
})

test('concurrent quota checks include previous writes and permit replacements', async t => {
  const {call} = await setup(t)
  await Promise.all(Array.from({length: 1024}, (_, i) => call(null, 'set', String(i), 'test')))
  await assert.rejects(call(null, 'set', 'one too many', ''), /quota/)
  await call(null, 'set', '0', 'replacement')
  await call(null, 'delete', '1')
  await call(null, 'set', 'new', '')
  assert.equal((await call(null, 'keys')).length, 1024)
})

test('area budget includes persisted data and recovers from interrupted writes', async t => {
  const {call, dir} = await setup(t)
  await fs.mkdir(dir, {recursive: true})
  const stale = path.join(dir, '.tmp-' + 'a'.repeat(32))
  await fs.writeFile(stale, 'partial')
  const existing = path.join(dir, 'a'.repeat(64) + '.json')
  await fs.writeFile(existing, '')
  await fs.truncate(existing, (64 << 20) - 24)
  await call(null, 'set', 'k', 'v')
  await assert.rejects(call(null, 'set', 'k', 'longer value'), /quota/)
  assert.equal(await call(null, 'get', 'k'), 'v')
  await assert.rejects(fs.stat(stale), {code: 'ENOENT'})
})

test('links left by a prior native release are never followed', async t => {
  const {call, dir, shared, profiles} = await setup(t)
  await fs.mkdir(shared)
  await fs.mkdir(profiles)
  await fs.symlink(profiles, dir)
  await assert.rejects(call(null, 'set', 'lap', '123'))
  assert.deepEqual(await fs.readdir(profiles), [])
  await fs.unlink(dir)
  await fs.mkdir(dir)
  await fs.symlink(profiles, path.join(dir, 'a'.repeat(64) + '.json'))
  await assert.rejects(call(null, 'keys'))
})
