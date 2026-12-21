// No SDK or Node. Capture WEB_PROBE lines from the game's console log.
'use strict';

const show = (id, text) => { document.getElementById(id).textContent = text; };
let frame = 0;
function log(event, data = {}) {
    console.log('WEB_PROBE ' + JSON.stringify({
        event, frame, ms: Math.round(performance.now()), epochMs: Date.now(), ...data,
    }));
}
function failure(message) {
    log('error', {message: String(message)});
    show('error', String(message));
}

log('start', {origin: location.origin, crossOriginIsolated,
    sharedMemory: typeof SharedArrayBuffer === 'function',
    nodeGlobals: typeof process !== 'undefined' || typeof require !== 'undefined',
    hardware: window.couchmix?.hardware ?? null});
if (!crossOriginIsolated) failure('Missing cross-origin isolation');
window.addEventListener('error', e => failure(e.message));
window.addEventListener('unhandledrejection', e => failure(e.reason));
document.addEventListener('visibilitychange', () => log('visibility', {state: document.visibilityState}));

// Report only slot counts and synthetic probe tokens, never profile names.
async function probePlayers() {
    const {players, generation, storage} = window.couchmix;
    const areas = players.map(p => storage.forSlot(p.slot)).filter(Boolean);
    const key = 'web-probe';
    const oldShared = await storage.shared.get(key);
    const previous = await Promise.all(areas.map(area => area.get(key)));
    const token = String(Date.now());
    await Promise.all([storage.shared, ...areas].map(area => area.set(key, token)));
    log('players', {generation, count: players.length, oldShared, previous, token});
}
if (window.couchmix?.players) {
    window.couchmix.addEventListener('playerschange', probePlayers);
    probePlayers();
}

// Compare both previous tokens to "written" from the preceding run. A change
// of origin loses both, which would be missed by checking equality alone.
const key = 'web-probe';
const db = indexedDB.open(key, 1);
db.onupgradeneeded = () => db.result.createObjectStore('saves');
db.onerror = () => failure(db.error);
db.onsuccess = save;
function save() {
    if (db.readyState !== 'done' || !db.result) return;
    const tx = db.result.transaction('saves', 'readwrite');
    const store = tx.objectStore('saves');
    const previous = store.get(key);
    const written = String(Date.now());
    store.put(written, key);
    tx.onabort = () => failure(tx.error);
    tx.oncomplete = () => {
        const local = localStorage.getItem(key);
        const idb = previous.result ?? null;
        localStorage.setItem(key, written);
        log('saves', {local, idb, written});
        show('saves', `Previous · local ${local ?? '—'} · IDB ${idb ?? '—'}   Saved ${written}`);
        if (local !== idb) failure('Save tokens differ');
    };
}

// Listen for a fade and a clean return on Home/Resume. The clock below
// proves WebAudio advances, but a recording is needed to check the output.
const audio = new AudioContext();
const oscillator = audio.createOscillator();
const gain = audio.createGain();
gain.gain.value = 0.08;
oscillator.connect(gain).connect(audio.destination);
oscillator.start();
audio.onstatechange = () => log('audio', {state: audio.state, rate: audio.sampleRate});
audio.resume();

async function rumble(pad) {
    const result = await pad.vibrationActuator?.playEffect('dual-rumble', {
        duration: 350, strongMagnitude: 0.65, weakMagnitude: 0.45,
    }) ?? 'unavailable';
    log('rumble', {slot: pad.index, result});
    show('rumble', `P${pad.index + 1} rumble · ${result}`);
}
for (const type of ['gamepadconnected', 'gamepaddisconnected']) {
    window.addEventListener(type, ({gamepad: pad}) => {
        log(type, {slot: pad.index, id: pad.id, connected: pad.connected, mapping: pad.mapping});
    });
}
const held = [null, null, null, null];
function poll(pads) {
    let changed = false;
    for (let slot = 0; slot < 4; slot++) {
        const pad = pads[slot];
        const buttons = pad ? pad.buttons.reduce((mask, b, i) => mask | (b.pressed << i), 0) : null;
        if (buttons === held[slot]) continue;
        changed = true;
        const down = buttons & ~held[slot];
        held[slot] = buttons;
        log('pad', {slot, buttons, index: pad?.index, axes: pad?.axes, timestamp: pad?.timestamp});
        if (pad && pad.index !== slot) failure('Unexpected gamepad index');
        if (down & 1) rumble(pad);
        if (down & 2) save();
        if (down & 4) setTimeout(() => { throw new Error('Intentional probe exception'); });
    }
    if (changed || frame === 1) {
        show('pads', held.map((mask, i) =>
            `P${i + 1}  ${mask === null ? '—' : '0x' + mask.toString(16).padStart(5, '0')}`).join('\n'));
    }
}

// Render a moving bar in a full 1080p pass using GLSL ES 3.
const canvas = document.querySelector('canvas');
canvas.addEventListener('webglcontextlost', () => failure('WebGL context lost'));
const gl = canvas.getContext('webgl2', {antialias: false, alpha: false});
if (!gl) throw new Error('WebGL2 context unavailable');
const debug = gl.getExtension('WEBGL_debug_renderer_info');
const renderer = debug && gl.getParameter(debug.UNMASKED_RENDERER_WEBGL);
log('webgl', {renderer, width: gl.drawingBufferWidth, height: gl.drawingBufferHeight});
show('gpu', renderer || 'Unmasked renderer unavailable');
if (!renderer || /swiftshader|llvmpipe|softpipe/i.test(renderer)) failure('Hardware GL unconfirmed');

const program = gl.createProgram();
function attach(type, source) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, '#version 300 es\n' + source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
    gl.attachShader(program, shader);
}
attach(gl.VERTEX_SHADER, `
    void main() {
        vec2 p = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0);
        gl_Position = vec4(p, 0.0, 1.0);
    }`);
attach(gl.FRAGMENT_SHADER, `
    precision highp float;
    uniform float x;
    out vec4 color;
    void main() {
        bool bar = abs(gl_FragCoord.x - x) < 14.0;
        color = bar ? vec4(.12, .45, .47, 1.) : vec4(.047, .086, .188, 1.);
    }`);
gl.linkProgram(program);
if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
gl.useProgram(program);
const x = gl.getUniformLocation(program, 'x');

let last, start, startFrame, startAudio, worst = 0;
function draw(now) {
    ++frame;
    gl.uniform1f(x, (frame * 8) % canvas.width);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    if (frame === 1) log('first-frame');
    const pads = navigator.getGamepads();
    poll(pads);
    const gap = now - last;
    last = now;
    if (gap > 250) log('gap', {gapMs: gap, audioSeconds: audio.currentTime});
    if (frame === 1 || gap > 250 || now - start >= 2000) {
        if (frame > 1 && gap <= 250) {
            const fps = (frame - startFrame) * 1000 / (now - start);
            const sticks = Array.from(pads, pad => pad?.axes ?? null);
            log('sample', {fps, maxFrameMs: Math.max(worst, gap), sticks, audio: audio.state,
                audioDeltaMs: (audio.currentTime - startAudio) * 1000, elapsedMs: now - start});
            show('sample', `${fps.toFixed(1)} fps · WebAudio ${audio.state} · frame ${frame}`);
        }
        start = now;
        startFrame = frame;
        startAudio = audio.currentTime;
        worst = 0;
    } else {
        worst = Math.max(worst, gap);
    }
    requestAnimationFrame(draw);
}
requestAnimationFrame(draw);
