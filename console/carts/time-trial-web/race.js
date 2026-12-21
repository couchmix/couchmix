'use strict'

const cm = window.couchmix
const colors = ['#ff806b', '#6ce3ff', '#a4ef86', '#f4bcff', '#ffd95b']
const lanes = new Map()
const records = new Map()
const notice = document.querySelector('#notice')
const seconds = ms => (ms / 1000).toFixed(2) + ' s'

function unavailable() {
  notice.textContent = 'Save unavailable · Racing offline'
}

function avatar(img, url) {
  if (!url) img.hidden = true
  else {
    img.onerror = () => { img.hidden = true }
    img.src = url
  }
}

function leaderboard() {
  const list = document.querySelector('ol')
  list.replaceChildren()
  for (const {name, slug, ms} of [...records.values()].sort((a, b) => a.ms - b.ms).slice(0, 8)) {
    const row = document.createElement('li')
    const img = new Image()
    avatar(img, cm?.avatarUrl?.(slug))
    const label = document.createElement('span')
    label.className = 'name'
    label.textContent = name
    const time = document.createElement('time')
    time.textContent = seconds(ms)
    row.append(img, label, time)
    list.append(row)
  }
  if (!records.size) list.textContent = 'No times yet'
}

function paint(lane, index) {
  lane.paint = index
  lane.el.style.setProperty('--paint', colors[index])
}

function join(player) {
  const slot = player.slot
  if (lanes.has(slot)) return
  const el = document.querySelector('template').content.firstElementChild.cloneNode(true)
  const prefs = cm?.storage?.forSlot(slot) // Guests have no personal storage.
  const lane = {el, prefs, player, taps: 0, time: 0, changed: false}
  lanes.set(slot, lane)
  el.style.order = slot
  el.querySelector('.slot').textContent = 'P' + (slot + 1)
  el.querySelector('.name').textContent = player.name
  avatar(el.querySelector('img'), player.avatarUrl)
  lane.clock = el.querySelector('time')
  lane.car = el.querySelector('.car')
  document.querySelector('#lanes').append(el)
  paint(lane, slot)
  prefs?.get('paint').then(value => {
    if (!lane.changed && value !== null && colors[Number(value)]) paint(lane, Number(value))
  }).catch(unavailable)
}

function action(lane, button) {
  if (!lane) return
  if (button === 1) {
    lane.taps = lane.time = 0
  } else if (button === 14 || button === 15) {
    lane.changed = true
    paint(lane, (lane.paint + (button === 14 ? -1 : 1) + colors.length) % colors.length)
    lane.prefs?.set('paint', String(lane.paint)).catch(unavailable)
  } else if (button === 0 && lane.taps < 24 && ++lane.taps === 24) {
    const {id, name, avatar: slug} = lane.player
    if (id && lane.time < (records.get(id)?.ms ?? Infinity)) {
      records.set(id, {id, name, slug, ms: lane.time})
      leaderboard()
      cm.storage.shared.set('records', JSON.stringify([...records.values()])).catch(unavailable)
    }
  }
}

let last = 0
function frame(now) {
  // The console can freeze this process while another player joins.
  const delta = Math.min(now - last, 100)
  last = now
  const pads = navigator.getGamepads()
  for (const [slot, lane] of lanes) {
    if (lane.taps > 0 && lane.taps < 24) lane.time += delta
    const held = pads[slot]?.buttons.map(b => b.pressed)
    if (held && lane.held) {
      for (const button of [0, 1, 14, 15]) {
        if (held[button] && !lane.held[button]) action(lane, button)
      }
    }
    lane.held = held
    lane.clock.textContent = !lane.taps ? 'Ready' : (lane.taps === 24 ? 'Finish · ' : '') + seconds(lane.time)
    lane.car.style.left = (100 * lane.taps / 24) + '%'
  }
  requestAnimationFrame(frame)
}

async function start() {
  if (cm?.players) {
    try {
      const saved = JSON.parse(await cm.storage.shared.get('records')) || []
      for (const entry of saved) records.set(entry.id, entry)
    } catch { unavailable() }
    const update = () => cm.players.forEach(join)
    cm.addEventListener('playerschange', update)
    update()
  } else {
    notice.textContent = 'Guest practice · Space to sprint · R to reset'
    const guest = slot => join({slot, name: 'Guest'})
    guest(0)
    for (const pad of navigator.getGamepads()) if (pad && pad.index < 4) guest(pad.index)
    addEventListener('gamepadconnected', ({gamepad}) => { if (gamepad.index < 4) guest(gamepad.index) })
  }
  addEventListener('keydown', event => {
    if (event.repeat) return
    const first = [...lanes.entries()].sort((a, b) => a[0] - b[0])[0]?.[1]
    action(first, {Space: 0, KeyR: 1, ArrowLeft: 14, ArrowRight: 15}[event.code])
  })
  leaderboard()
  requestAnimationFrame(frame)
}

start()
