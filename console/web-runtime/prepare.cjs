'use strict'

const MAX_TOTAL = 10_000_000
const MAX_REASON = 256

function parseArgs(argv) {
  const entry = argv.at(-1)
  if (typeof entry !== 'string' || !entry.startsWith('/app/')) {
    throw new Error('Expected an entry under /app')
  }
  const prepare = argv.slice(1, -1).includes('--prepare')
  return {prepare, entry}
}

function sanitizeReason(reason) {
  if (typeof reason !== 'string') return ''
  return reason.replace(/[\r\n\0]+/g, ' ').trim().slice(0, MAX_REASON)
}

function attachPrepare(page, {onDone, onFail, write = text => process.stdout.write(text)}) {
  let finished = false
  const isMain = ({senderFrame}) => senderFrame != null && senderFrame === page.mainFrame

  page.ipc.on('couchmix:prepare-progress', (event, done, total) => {
    if (finished || !isMain(event)) return
    if (!Number.isInteger(done) || !Number.isInteger(total) || total < 1 || total > MAX_TOTAL || done < 0) {
      return
    }
    write(`COUCHMIX_PROGRESS ${Math.min(done, total)}/${total}\n`)
  })

  page.ipc.on('couchmix:prepare-done', event => {
    if (finished || !isMain(event)) return
    finished = true
    onDone()
  })

  page.ipc.on('couchmix:prepare-fail', (event, reason) => {
    if (finished || !isMain(event)) return
    finished = true
    onFail(sanitizeReason(reason) || 'Shader preparation failed')
  })
}

module.exports = {attachPrepare, parseArgs, sanitizeReason}
