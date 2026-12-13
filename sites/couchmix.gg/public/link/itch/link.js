import {CLIENT_ID, REDIRECT_URI, SCOPES} from "./client.js";

const slot = "couchmix.itch.v1";
const lifetime = 300000;
const utf8 = new TextEncoder();
const button = document.querySelector("button");

function show(title, prompt, note, code = "") {
  document.querySelector("h1").textContent = title;
  document.querySelector("#prompt").textContent = prompt;
  document.querySelector("#note").textContent = note;
  document.querySelector("#code").hidden = !code;
  document.querySelector("#code").textContent = code;
  button.hidden = true;
  button.onclick = null;
}

function rescan() {
  show("Scan again", "Start a new connection on your TV and scan its QR code.",
       "Use one browser tab through sign-in and approval. A second tab or a reload loses this connection.");
}

function check(condition) {
  if (!condition) throw new Error("Invalid connection");
}

function beforeExpiry(deadline) {
  const remaining = deadline - Date.now();
  check(Number.isSafeInteger(deadline) && remaining > 0 && remaining <= lifetime);
  return remaining;
}

function action(label, deadline, proceed, retryable = false) {
  let retry, departing = false;
  const timer = setTimeout(expire, beforeExpiry(deadline));
  function expire() {
    clearTimeout(timer);
    clearTimeout(retry);
    removeEventListener("pagehide", hide);
    removeEventListener("pageshow", restore);
    rescan();
  }
  // A mobile tab can briefly disappear before the player has tapped.
  // A navigation or back/forward cache restore must never revive a code.
  function hide(event) {
    if (departing || event.persisted) expire();
  }
  function restore(event) {
    if (event.persisted) expire();
  }
  addEventListener("pagehide", hide);
  addEventListener("pageshow", restore);
  button.textContent = label;
  button.disabled = false;
  button.hidden = false;
  button.onclick = () => {
    if (button.disabled) return;
    try {
      beforeExpiry(deadline);
      departing = true;
      button.disabled = true;
      if (retryable) {
        button.textContent = "Connecting…";
        // Some browsers block the navigation without leaving this document.
        // Allow a fresh deliberate tap, never an automatic second delivery.
        retry = setTimeout(() => {
          try {
            beforeExpiry(deadline);
            button.textContent = "Try again";
            button.disabled = false;
          } catch {
            expire();
          }
        }, 2000);
      }
      proceed();
    } catch {
      expire();
    }
  };
}

function encode(bytes) {
  return btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

function decode(text, length) {
  const bytes = Uint8Array.from(atob(text.replaceAll("-", "+").replaceAll("_", "/")), c => c.charCodeAt(0));
  check(bytes.length === length && encode(bytes) === text);
  return bytes;
}

function parse(fragment) {
  const [full, sid, ip, port, challenge, key] = /^#v=1&sid=([\w-]{22})&ip=([0-9.]{7,15})&port=([1-9]\d{4})&challenge=([\w-]{43})&k=([\w-]{43})$/.exec(fragment);
  check(full === fragment && +port >= 32768 && +port <= 65535);
  const octets = ip.split(".").map(Number);
  check(octets.length === 4 && octets.join(".") === ip && octets.every(n => n >= 0 && n <= 255));
  const [a, b, , last] = octets;
  check((a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168))
        && last !== 0 && last !== 255);
  decode(sid, 16);
  decode(challenge, 32);
  return {sid, ip, port, challenge, key: decode(key, 32)};
}

async function scan(fragment) {
  const deadline = Date.now() + lifetime;
  const {challenge} = parse(fragment);
  const digest = await crypto.subtle.digest("SHA-256", utf8.encode(fragment));
  const digits = String(new DataView(digest).getUint32(0) % 1000000).padStart(6, "0");
  show("Check your TV code", "Do these six digits match the code on the TV in front of you?",
       "Never use a forwarded QR code. After signing in to itch.io, you’ll choose whether to link your account to the profile shown on this TV.", digits);
  action("Codes match", deadline, () => {
    const state = encode(crypto.getRandomValues(new Uint8Array(32)));
    sessionStorage.setItem(slot, JSON.stringify({state, fragment, deadline}));
    const url = new URL("https://itch.io/user/oauth");
    url.search = new URLSearchParams({
      response_type: "code", client_id: CLIENT_ID, redirect_uri: REDIRECT_URI,
      scope: SCOPES, state, code_challenge: challenge, code_challenge_method: "S256",
    });
    location.replace(url);
  });
}

async function callback(query, saved) {
  const {state, fragment, deadline} = JSON.parse(saved);
  beforeExpiry(deadline);
  decode(state, 32);
  const result = new URLSearchParams(query);
  // Safari versions predating URLSearchParams.size still support iteration.
  check([...result].length === 2 && result.get("state") === state);
  if (result.get("error") === "access_denied") {
    show("Connection cancelled", "Your itch.io account hasn’t been linked.",
         "Close this tab and go back on your TV. To try again, start a new connection.");
    return;
  }
  const code = result.get("code");
  check(code && !/[\u0000-\u001f\u007f-\u009f\ufffd]/u.test(code) && utf8.encode(code).length <= 1024);
  const {sid, ip, port, challenge, key} = parse(fragment);
  const c = encode(utf8.encode(code));
  const mac = await authenticate({sid, ip, port, challenge, key, c});
  finish({sid, ip, port, c, mac}, deadline);
}

export async function authenticate({sid, ip, port, challenge, key, c}) {
  const secret = await crypto.subtle.importKey("raw", key, {name: "HMAC", hash: "SHA-256"}, false, ["sign"]);
  const message = ["couchmix-itch-v1", sid, ip + ":" + port, challenge, c].join(".");
  return encode(new Uint8Array(await crypto.subtle.sign("HMAC", secret, utf8.encode(message))));
}

function finish({sid, ip, port, c, mac}, deadline) {
  show("Link this profile?", "Finish to connect your itch.io account to the profile shown on your TV.",
       "This sends a one-time code over your home network. Check the profile on the TV first. No purchase is made.");
  action("Finish on Couchmix", deadline, () => {
    location.replace("http://" + ip + ":" + port + "/link/itch?sid=" + sid + "&c=" + c + "&mac=" + mac);
  }, true);
}

async function start() {
  if (window.top !== window) return;
  const {hash, search, origin, pathname} = location;
  history.replaceState(null, "", pathname);
  const saved = sessionStorage.getItem(slot);
  sessionStorage.removeItem(slot);
  check(origin + pathname === REDIRECT_URI && isSecureContext && crypto.subtle);
  if (typeof CLIENT_ID !== "string" || !/^[!-~]{1,256}$/.test(CLIENT_ID)) {
    show("Linking is unavailable", "This version of Couchmix can’t connect to itch.io yet.", "");
    return;
  }
  if (hash && !search) return scan(hash);
  if (search && !hash && search.length <= 4096 && saved) return callback(search, saved);
  rescan();
}

start().catch(rescan);
