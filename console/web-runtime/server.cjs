// Each game has a private network namespace and save directory. Keep the port
// stable across runs because it is part of the IndexedDB/localStorage origin.
const http = require('node:http')
const path = require('node:path')
const fs = require('node:fs')
const { pipeline } = require('node:stream')

const host = '127.0.0.1'
const port = 8765
const origin = `http://${host}:${port}`
function sameOrigin(value) {
  if (!URL.canParse(value)) return false
  const url = new URL(value)
  return url.protocol === 'http:' && url.origin === origin
}

const types = {
  __proto__: null,
  html: 'text/html; charset=utf-8', css: 'text/css', js: 'text/javascript',
  mjs: 'text/javascript', json: 'application/json', wasm: 'application/wasm',
  txt: 'text/plain', xml: 'application/xml', svg: 'image/svg+xml',
  jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png', webp: 'image/webp',
  gif: 'image/gif', avif: 'image/avif', ico: 'image/x-icon', ogg: 'audio/ogg',
  oga: 'audio/ogg', opus: 'audio/ogg', wav: 'audio/wav', mp3: 'audio/mpeg',
  flac: 'audio/flac', webm: 'video/webm', ogv: 'video/ogg', woff: 'font/woff',
  woff2: 'font/woff2', ttf: 'font/ttf', otf: 'font/otf', gltf: 'model/gltf+json',
  glb: 'model/gltf-binary',
}

function byteRange(header, size) {
  const match = /^bytes=(\d*)-(\d*)$/.exec(header)
  if (!match || !(match[1] || match[2])) return null
  const start = match[1] ? Number(match[1]) : Math.max(size - Number(match[2]), 0)
  const end = match[1] && match[2] ? Math.min(Number(match[2]), size - 1) : size - 1
  return start <= end ? {start, end} : null
}

function handler(root, avatars) {
  return async (req, res) => {
    const refuse = code => res.writeHead(code).end()
    if (req.headers.host !== req.socket.localAddress + ':' + req.socket.localPort) return refuse(403)
    if (!['GET', 'HEAD'].includes(req.method)) return refuse(405)
    let file
    try {
      let name = decodeURIComponent(req.url.split('?')[0])
      if (name.endsWith('/')) name += 'index.html'
      if (!name.startsWith('/') || name.includes('\\') || name.includes('\0')) return refuse(400)
      const parts = name.slice(1).split('/')
      if (parts.some(p => !p || p === '..' || p === '.')) return refuse(403)
      // /app is a read-only tree. Reject symlinks even within that tree.
      let filename = path.join(root, name)
      if (avatars && parts[0] === '__couchmix') {
        if (parts.length !== 3 || parts[1] !== 'avatars' || !/^[a-z0-9_-]{1,32}\.png$/.test(parts[2])) {
          return refuse(404)
        }
        filename = path.join(avatars, parts[2])
      }
      if (await fs.promises.realpath(filename) !== filename) return refuse(403)
      file = await fs.promises.open(filename, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK)
      const stat = await file.stat()
      if (!stat.isFile()) return refuse(404)
      const headers = {
        'Content-Type': types[path.extname(name).slice(1).toLowerCase()] || 'application/octet-stream',
        'Cross-Origin-Opener-Policy': 'same-origin',
        'Cross-Origin-Embedder-Policy': 'require-corp',
        'Cross-Origin-Resource-Policy': 'same-origin',
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
        'Accept-Ranges': 'bytes',
        'Content-Length': stat.size,
      }
      let range
      if (req.headers.range) {
        range = byteRange(req.headers.range, stat.size)
        if (!range) return res.writeHead(416, {'Content-Range': `bytes */${stat.size}`}).end()
        headers['Content-Range'] = `bytes ${range.start}-${range.end}/${stat.size}`
        headers['Content-Length'] = range.end - range.start + 1
      }
      res.writeHead(range ? 206 : 200, headers)
      if (req.method === 'HEAD') return res.end()
      pipeline(file.createReadStream(range), res, () => {})
      file = null // the stream owns it
    } catch (error) {
      if (res.headersSent) res.destroy()
      else refuse(error instanceof URIError ? 400 : 404)
    } finally {
      await file?.close()
    }
  }
}

function serve(root, avatars) {
  const server = http.createServer(handler(root, avatars))
  return new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(port, host, () => resolve(server))
  })
}

module.exports = {origin, serve, handler, sameOrigin}
