'use strict'

const {createHash, randomBytes} = require('node:crypto')
const {constants, promises: fs} = require('node:fs')
const path = require('node:path')

const MAX_VALUE = 4 << 20
const MAX_AREA = 64 << 20
const MAX_KEYS = 1024
const filename = key => createHash('sha256').update(key).digest('hex') + '.json'

function checkKey(key) {
  if (typeof key !== 'string' || !key || /[/\\\0]/.test(key) || key === '.' || key === '..' ||
      Buffer.byteLength(key) > 256 || Buffer.from(key).toString() !== key) {
    throw new Error('Invalid storage key')
  }
}
function checkValue(value) {
  if (typeof value !== 'string' || Buffer.byteLength(value) > MAX_VALUE) {
    throw new Error('Invalid or oversized storage value')
  }
}

// Only this process writes kv/. Queue the whole area so clear, key counts
// and byte quotas are ordered even across concurrent writes to different keys.
class Area {
  constructor(root) {
    this.dir = path.join(root, 'kv')
    this.tail = Promise.resolve()
  }

  async load() {
    // A previous native version of this game could have left files or links.
    // Missing areas read as empty. Even mkdir can trigger the disk reserve.
    let dir
    try {
      dir = await fs.lstat(this.dir)
    } catch (error) {
      if (error.code !== 'ENOENT') throw error
      this.sizes = new Map()
      this.total = 0
      return
    }
    if (!dir.isDirectory() || await fs.realpath(this.dir) !== this.dir) throw new Error('Invalid storage directory')
    const sizes = new Map()
    let total = 0
    for (const name of await fs.readdir(this.dir)) {
      const target = path.join(this.dir, name)
      if (/^\.tmp-[0-9a-f]{32}$/.test(name)) await fs.unlink(target)
      if (!/^[0-9a-f]{64}\.json$/.test(name)) continue
      const stat = await fs.lstat(target)
      if (!stat.isFile()) throw new Error('Invalid storage entry')
      sizes.set(name, stat.size)
      total += stat.size
    }
    this.sizes = sizes
    this.total = total
    this.present = true
  }

  async read(name) {
    const file = await fs.open(path.join(this.dir, name), constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
    try {
      const stat = await file.stat()
      // JSON control characters can expand one byte to six.
      if (!stat.isFile() || stat.size > MAX_VALUE * 6 + 2048) throw new Error('Invalid storage entry')
      const {k, v} = JSON.parse(await file.readFile('utf8'))
      checkKey(k)
      checkValue(v)
      if (filename(k) !== name) throw new Error('Corrupt storage key')
      return {k, v}
    } finally {
      await file.close()
    }
  }

  async remove(name) {
    if (!this.sizes.has(name)) return
    await fs.unlink(path.join(this.dir, name))
    this.total -= this.sizes.get(name)
    this.sizes.delete(name)
  }

  async run(op, key, value) {
    if (!this.sizes) await this.load()
    if (op === 'clear') {
      for (const name of this.sizes.keys()) await this.remove(name)
      return
    }
    if (op === 'keys') {
      const keys = []
      for (const name of this.sizes.keys()) keys.push((await this.read(name)).k)
      return keys.sort()
    }
    const name = filename(key)
    if (op === 'get') return this.sizes.has(name) ? (await this.read(name)).v : null
    if (op === 'delete') return this.remove(name)
    const data = Buffer.from(JSON.stringify({k: key, v: value}))
    const total = this.total - (this.sizes.get(name) || 0) + data.length
    if (total > MAX_AREA || (!this.sizes.has(name) && this.sizes.size >= MAX_KEYS)) {
      throw new Error('Storage quota exceeded')
    }
    if (!this.present) {
      await fs.mkdir(this.dir, {recursive: true, mode: 0o700})
      if (await fs.realpath(this.dir) !== this.dir) throw new Error('Invalid storage directory')
      this.present = true
    }
    const temp = path.join(this.dir, '.tmp-' + randomBytes(16).toString('hex'))
    try {
      await fs.writeFile(temp, data, {flag: 'wx', mode: 0o600})
      await fs.rename(temp, path.join(this.dir, name))
    } catch (error) {
      await fs.unlink(temp).catch(() => {})
      throw error
    }
    this.total = total
    this.sizes.set(name, data.length)
  }
}

class Storage {
  constructor({shared = '/shared', profiles = '/saves'} = {}) {
    this.profiles = profiles
    // null denotes shared on the wire. Even a legacy profile named "shared"
    // must have an independent area.
    this.areas = new Map([[null, new Area(shared)]])
    this.closed = false
  }

  allow(players) {
    // A validated launch roster can only grow.
    for (const {id} of players) {
      if (id !== null && !this.areas.has(id)) this.areas.set(id, new Area(path.join(this.profiles, id)))
    }
  }

  async request(scope, op, key, value) {
    const area = this.areas.get(scope)
    if (this.closed || !area) throw new Error('Storage unavailable')
    if (!['get', 'set', 'delete', 'keys', 'clear'].includes(op)) throw new Error('Invalid operation')
    if (op !== 'keys' && op !== 'clear') checkKey(key)
    if (op === 'set') checkValue(value)
    const task = area.tail.then(() => area.run(op, key, value))
    area.tail = task.catch(() => {}) // errors go to the caller, not the next request
    return task
  }

  drain() {
    this.closed = true
    return Promise.all(Array.from(this.areas.values(), area => area.tail))
  }
}

module.exports = Storage
