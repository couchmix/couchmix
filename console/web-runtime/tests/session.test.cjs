'use strict'

const {test} = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const {EventEmitter, once} = require('node:events')
const GameSession = require('../session.cjs')

const chris = {slot: 1, kind: 'profile', id: 'p1', name: 'Chris', avatar: 'fox', avatar_index: 0}
const leo = {...chris, slot: 0, id: 'p2', name: 'Leo'}
const guest = {slot: 2, kind: 'guest', id: null, name: 'Guest', avatar: null, avatar_index: null}
const initial = {version: 1, generation: 1, primary_profile: 'p1', players: [chris]}

function setup(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'cm-web-session-'))
  const file = path.join(root, 'session.json')
  const avatars = path.join(root, 'avatars')
  fs.mkdirSync(avatars)
  fs.writeFileSync(path.join(avatars, 'fox.png'), '')
  fs.writeFileSync(path.join(avatars, 'BAD.png'), '')
  fs.symlinkSync('fox.png', path.join(avatars, 'cat.png'))
  const options = {avatars, shared: path.join(root, 'shared'), profiles: path.join(root, 'saves')}
  const replace = data => {
    fs.writeFileSync(file + '.tmp', JSON.stringify(data))
    fs.renameSync(file + '.tmp', file)
  }
  replace(initial)
  const game = new GameSession(file, options)
  t.after(async () => {
    await game.close()
    fs.rmSync(root, {recursive: true})
  })
  return {file, options, replace, game}
}

test('session snapshots only expose player fields, enforce slots and pin primary', t => {
  const {file, options, game, replace} = setup(t)
  assert.deepEqual(game.slugs, ['fox'])
  replace({...initial, generation: 2, players: [{...chris, key: 'private'}, guest, {...leo, avatar: 'star', avatar_index: 32}]})
  game.refresh()
  assert.ok(Object.isFrozen(game.current))
  assert.ok(Object.isFrozen(game.current.players))
  assert.ok(Object.isFrozen(game.current.players[0]))
  assert.deepEqual(game.current.players[0], {slot: 1, kind: 'profile', id: 'p1', name: 'Chris',
    avatar: 'fox', avatarIndex: 0, avatarUrl: '/__couchmix/avatars/fox.png'})
  assert.equal(game.current.players[1].avatarUrl, null)
  assert.deepEqual(game.current.players[2], {slot: 0, kind: 'profile', id: 'p2', name: 'Leo',
    avatar: 'star', avatarIndex: 32, avatarUrl: null})
  replace(initial)
  game.refresh()
  assert.equal(game.current.generation, 2)
  replace({...initial, generation: 3, players: [chris, leo]})
  assert.throws(() => game.refresh(), /reassigned/)
  replace({...initial, generation: 3, primary_profile: 'p2', players: [chris, guest, leo]})
  assert.throws(() => game.refresh(), /reassigned/)
  replace({...initial, primary_profile: null, players: [guest]})
  assert.equal(new GameSession(file, options).current.primaryProfile, null)
})

test('invalid snapshots are rejected before granting storage', t => {
  const {file, options, replace} = setup(t)
  for (const invalid of [
    {version: 2}, {generation: -1}, {generation: 1.5}, {primary_profile: 'unknown'}, {players: []},
    {players: [chris, {...leo, slot: 1}]}, {players: [chris, {...leo, id: 'p1'}]},
    ...[{id: '../p2'}, {id: 'p/2'}, {id: null}, {avatar: '../fox'}, {avatar_index: -1}, {avatar_index: 1.5},
      {slot: true}, {slot: 4}, {kind: 'guest'}, {name: 1}].map(fields => ({players: [chris, {...leo, ...fields}]})),
  ]) {
    replace({...initial, ...invalid})
    assert.throws(() => new GameSession(file, options))
  }
})

test('watch survives atomic replace, grants storage before notifying only the main frame', {timeout: 5000}, async t => {
  const {game, replace} = setup(t)
  const page = new EventEmitter()
  page.ipc = new EventEmitter()
  page.ipc.handle = (name, fn) => { page.invoke = fn }
  page.mainFrame = {}
  page.isDestroyed = () => false
  page.send = page.emit.bind(page)
  game.attach(page, err => page.emit('error', err))
  const main = {senderFrame: page.mainFrame}
  const child = {senderFrame: {}}
  const detached = {senderFrame: null}
  page.mainFrame = null
  page.ipc.emit('couchmix:session', detached)
  assert.equal(detached.returnValue, null)
  assert.throws(() => page.invoke(detached, 'p1', 'get', 'lap'), /main frame/)
  page.mainFrame = main.senderFrame
  page.ipc.emit('couchmix:session', child)
  assert.equal(child.returnValue, null)
  page.ipc.emit('couchmix:session', main)
  assert.equal(main.returnValue.session.generation, 1)
  assert.throws(() => page.invoke(child, 'p1', 'get', 'lap'))
  await assert.rejects(page.invoke(main, 'p2', 'get', 'lap'))
  for (const [generation, players] of [[2, [chris, leo]], [3, [chris, leo, guest]]]) {
    const event = once(page, 'couchmix:players')
    replace({...initial, generation, players})
    assert.equal((await event)[0].generation, generation)
    assert.equal(await page.invoke(main, 'p2', 'get', 'lap'), null)
  }
})
