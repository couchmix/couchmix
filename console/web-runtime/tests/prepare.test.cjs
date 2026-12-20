'use strict'

const {describe, it} = require('node:test')
const assert = require('node:assert/strict')
const {EventEmitter} = require('node:events')
const {attachPrepare, parseArgs, sanitizeReason} = require('../prepare.cjs')

function fakePage() {
  const mainFrame = {id: 1}
  const ipc = new EventEmitter()
  return {mainFrame, ipc}
}

describe('web runtime prepare helpers', () => {
  it('parses normal and --prepare argv', () => {
    assert.deepEqual(
      parseArgs(['/runtime/electron', '--ozone-platform=wayland', '/app/index.html']),
      {prepare: false, entry: '/app/index.html'},
    )
    assert.deepEqual(
      parseArgs(['/runtime/electron', '--ozone-platform=wayland', '--', '--prepare', '/app/prepare.html']),
      {prepare: true, entry: '/app/prepare.html'},
    )
    assert.throws(() => parseArgs(['/runtime/electron', '--prepare']), /Expected an entry under \/app/)
    assert.throws(() => parseArgs(['/runtime/electron', '/etc/passwd']), /Expected an entry under \/app/)
  })

  it('forwards valid main-frame progress and ignores invalid or subframe events', () => {
    const page = fakePage()
    const lines = []
    let doneCount = 0
    const fails = []
    attachPrepare(page, {
      onDone: () => { doneCount += 1 },
      onFail: reason => fails.push(reason),
      write: text => lines.push(text),
    })

    const main = {senderFrame: page.mainFrame}
    const sub = {senderFrame: {id: 2}}

    page.ipc.emit('couchmix:prepare-progress', sub, 1, 5)
    page.ipc.emit('couchmix:prepare-progress', main, -1, 5)
    page.ipc.emit('couchmix:prepare-progress', main, 1, 0)
    page.ipc.emit('couchmix:prepare-progress', main, 1.5, 5)
    page.ipc.emit('couchmix:prepare-progress', main, 0, 5)
    page.ipc.emit('couchmix:prepare-progress', main, 3, 5)
    page.ipc.emit('couchmix:prepare-progress', main, 9, 5) // clamped to total
    assert.deepEqual(lines, [
      'COUCHMIX_PROGRESS 0/5\n',
      'COUCHMIX_PROGRESS 3/5\n',
      'COUCHMIX_PROGRESS 5/5\n',
    ])

    page.ipc.emit('couchmix:prepare-done', sub)
    assert.equal(doneCount, 0)
    page.ipc.emit('couchmix:prepare-done', main)
    page.ipc.emit('couchmix:prepare-done', main)
    page.ipc.emit('couchmix:prepare-fail', main, 'late error')
    page.ipc.emit('couchmix:prepare-progress', main, 4, 5)
    assert.equal(doneCount, 1)
    assert.deepEqual(fails, [])
    assert.equal(lines.length, 3)
  })

  it('sanitizes failure reasons and is idempotent', () => {
    const page = fakePage()
    let doneCount = 0
    const fails = []
    attachPrepare(page, {
      onDone: () => { doneCount += 1 },
      onFail: reason => fails.push(reason),
      write: () => {},
    })
    const main = {senderFrame: page.mainFrame}
    page.ipc.emit('couchmix:prepare-fail', main, 'bad shader\nline2\0tail')
    page.ipc.emit('couchmix:prepare-fail', main, 'second')
    page.ipc.emit('couchmix:prepare-done', main)
    assert.equal(doneCount, 0)
    assert.deepEqual(fails, ['bad shader line2 tail'])
    assert.equal(sanitizeReason('x'.repeat(500)).length, 256)
  })
})
