'use strict'

const fs = require('node:fs')
const path = require('node:path')
const Storage = require('./storage.cjs')

const profileId = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/
const avatar = /^[a-z0-9_-]{1,32}$/
const assetUrl = slug => '/__couchmix/avatars/' + slug + '.png'

function artwork(dir) {
  try {
    return fs.readdirSync(dir, {withFileTypes: true})
      .filter(entry => entry.isFile() && /^[a-z0-9_-]{1,32}\.png$/.test(entry.name))
      .map(entry => entry.name.slice(0, -4))
  } catch {
    return [] // the launcher artwork is optional
  }
}

function snapshot(data, slugs) {
  const {version, generation, primary_profile: primaryProfile} = data
  if (version !== 1 || !Number.isSafeInteger(generation) || generation < 1 ||
      !Array.isArray(data.players) || !data.players.length || data.players.length > 4) {
    throw new Error('Invalid session')
  }
  const slots = new Set()
  const ids = new Set()
  const players = data.players.map(({slot, kind, id, name, avatar: slug, avatar_index: avatarIndex}) => {
    if (!Number.isInteger(slot) || slot < 0 || slot > 3 || slots.has(slot)) throw new Error('Invalid slot')
    slots.add(slot)
    if (kind === 'guest') {
      if (id !== null || slug !== null || avatarIndex !== null) throw new Error('Invalid guest')
      name = 'Guest'
    } else {
      if (kind !== 'profile' || typeof id !== 'string' || !profileId.test(id) || ids.has(id) ||
          typeof name !== 'string' || typeof slug !== 'string' || !avatar.test(slug) ||
          !Number.isInteger(avatarIndex) || avatarIndex < 0 || avatarIndex >= 32) throw new Error('Invalid player')
      ids.add(id)
    }
    // Never forward native paths, pad keys or arbitrary fields to the renderer.
    return Object.freeze({slot, kind, id, name, avatar: slug, avatarIndex,
      avatarUrl: slugs.includes(slug) ? assetUrl(slug) : null})
  })
  if (primaryProfile !== null && !ids.has(primaryProfile)) throw new Error('Invalid primary profile')
  return Object.freeze({version, generation, primaryProfile, players: Object.freeze(players)})
}

class GameSession {
  constructor(file, {avatars = '/run/couchmix/avatars', ...roots} = {}) {
    this.file = file
    this.avatars = avatars
    this.slugs = artwork(avatars)
    this.storage = new Storage(roots)
    this.refresh()
  }

  refresh() {
    const next = snapshot(JSON.parse(fs.readFileSync(this.file, 'utf8')), this.slugs)
    const old = this.current
    if (old && next.generation <= old.generation) return
    if (old && (next.primaryProfile !== old.primaryProfile ||
        old.players.some(p => !next.players.some(n => n.slot === p.slot && n.id === p.id)))) {
      throw new Error('Session players cannot be reassigned')
    }
    this.storage.allow(next.players)
    this.current = next
    if (this.page && !this.page.isDestroyed()) this.page.send('couchmix:players', next)
  }

  attach(page, fail) {
    this.page = page
    const isMain = ({senderFrame}) => senderFrame != null && senderFrame === page.mainFrame
    page.ipc.on('couchmix:session', event => {
      event.returnValue = isMain(event) ? {session: this.current, slugs: this.slugs} : null
    })
    page.ipc.handle('couchmix:storage', (event, ...args) => {
      if (!isMain(event)) throw new Error('Storage needs the main frame')
      return this.storage.request(...args)
    })
    // The supervisor atomically replaces the file. Watch the parent so the
    // watch survives inode changes, then cover any gap since construction.
    this.watch = fs.watch(path.dirname(this.file), (_, name) => {
      if (!name || name === path.basename(this.file)) {
        try { this.refresh() } catch (error) { fail(error) }
      }
    })
    this.watch.on('error', fail)
    this.refresh()
  }

  close() {
    this.watch?.close()
    return this.storage.drain()
  }
}

module.exports = GameSession
