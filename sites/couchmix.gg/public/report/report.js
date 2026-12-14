import {ENVELOPE_URL} from "./config.js";

const form = document.querySelector("form");
const fields = form.querySelector("fieldset");
const submit = form.querySelector("[type=submit]");
const message = document.querySelector("#message");
const contact = document.querySelector("#contact");
const file = document.querySelector("#photo");
const preview = form.querySelector("img");
const remove = form.querySelector("[type=button]");
const notice = document.querySelector("#notice");
const error = document.querySelector("#error");

// Same first 20 bits and RFC 4648 alphabet as the console.
function reportRef(id) {
  const prefix = parseInt(id.slice(0, 5), 16);
  return "CM-" + [15, 10, 5, 0].map(shift => "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"[(prefix >> shift) & 31]).join("");
}

async function resize(file) {
  // Only the pixels make it into the new JPEG. Never send the original on error.
  const image = new Image();
  image.src = URL.createObjectURL(file);
  try {
    await image.decode();
    if (!image.naturalWidth || !image.naturalHeight) throw new Error();
    const canvas = document.createElement("canvas");
    for (const [edge, quality] of [[1280, 0.86], [1280, 0.72], [1024, 0.65], [800, 0.55], [640, 0.4]]) {
      const scale = Math.min(1, edge / Math.max(image.naturalWidth, image.naturalHeight));
      canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
      canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
      const jpeg = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", quality));
      if (jpeg?.type === "image/jpeg" && jpeg.size > 0 && jpeg.size <= 300000) return jpeg;
    }
    throw new Error();
  } finally {
    URL.revokeObjectURL(image.src);
  }
}

let photo = null;
function setPhoto(jpeg) {
  photo = jpeg;
  file.value = "";
  if (preview.src) URL.revokeObjectURL(preview.src);
  if (jpeg) preview.src = URL.createObjectURL(jpeg);
  else preview.removeAttribute("src");
  preview.hidden = remove.hidden = !jpeg;
  document.querySelector("#optional").hidden = !!jpeg;
  document.querySelector(".add span").textContent = jpeg ? "Change photo" : "Add a photo";
  file.setAttribute("aria-label", jpeg ? "Change photo" : "Add a photo (optional)");
}

remove.addEventListener("click", () => {
  setPhoto(null);
  file.focus();
});
file.addEventListener("change", async () => {
  const selected = file.files[0];
  if (!selected) return;
  fields.disabled = true;
  error.textContent = "";
  submit.textContent = "Preparing photo…";
  try {
    setPhoto(await resize(selected));
  } catch {
    setPhoto(null);
    error.textContent = "We couldn’t prepare that photo. Choose a different one or send without it.";
  } finally {
    fields.disabled = false;
    submit.textContent = "Send details";
  }
});

function envelope(id, feedback, tags, jpeg) {
  const sent_at = new Date().toISOString();
  const event = new Blob([JSON.stringify({
    event_id: id, timestamp: sent_at, platform: "javascript", level: "info",
    type: "feedback", tags, contexts: {feedback},
    sdk: {name: "couchmix.report", version: "1", settings: {infer_ip: "never"}},
  })]);
  const parts = [
    JSON.stringify({event_id: id, sent_at}), "\n",
    JSON.stringify({type: "feedback", content_type: "application/json", length: event.size}), "\n", event, "\n",
  ];
  if (jpeg) {
    parts.push(JSON.stringify({
      type: "attachment", filename: "photo.jpg", content_type: "image/jpeg",
      attachment_type: "event.attachment", length: jpeg.size,
    }), "\n", jpeg, "\n");
  }
  // A binary body without custom headers avoids a cross-origin preflight.
  return new Blob(parts);
}

async function send(payload) {
  const abort = new AbortController();
  const timeout = setTimeout(() => abort.abort(), 20000);
  try {
    const response = await fetch(ENVELOPE_URL, {
      method: "POST", body: payload, credentials: "omit", redirect: "error",
      referrerPolicy: "no-referrer", signal: abort.signal,
    });
    if (!response.ok) throw new Error();
  } finally {
    clearTimeout(timeout);
  }
}

function start() {
  const match = /^#id=([0-9a-f]{32})$/.exec(location.hash);
  history.replaceState(null, "", location.pathname);
  if (!match || window !== window.top) return;
  if (!ENVELOPE_URL) {
    notice.textContent = "Adding details is unavailable on this site. You can close this page.";
    return;
  }

  const eventId = match[1];
  const ref = reportRef(eventId);
  const reference = document.querySelector("#reference");
  reference.textContent = ref;
  reference.hidden = false;
  notice.textContent = "Help us reproduce the problem. Keep personal details out of your note and photo.";
  form.hidden = false;
  const feedbackId = crypto.randomUUID().replaceAll("-", "");
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (fields.disabled || form.hidden) return;
    const feedback = {message: message.value.trim(), associated_event_id: eventId, source: "couchmix-report-qr"};
    const tags = {report_ref: ref};
    if (!feedback.message || message.value.length > 4000) {
      error.textContent = "Describe what happened in 4,000 characters or fewer.";
      message.focus();
      return;
    }
    const address = contact.value.trim();
    if (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) {
      feedback.contact_email = address;
    } else if (/^@?[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$/.test(address)) {
      tags.github = address.replace(/^@/, "");
      feedback.name = "@" + tags.github;
    } else if (address) {
      error.textContent = "Enter an email address or a GitHub @username.";
      contact.focus();
      return;
    }

    fields.disabled = true;
    submit.textContent = "Sending…";
    error.textContent = "";
    try {
      await send(envelope(feedbackId, feedback, tags, photo));
    } catch {
      fields.disabled = false;
      submit.textContent = "Try again";
      error.textContent = "We couldn’t confirm delivery. Check your connection and try again.";
      return;
    }
    form.hidden = true;
    form.reset();
    setPhoto(null);
    const title = document.querySelector("h1");
    title.textContent = "Thanks for your help";
    notice.textContent = "Your details were sent. You can close this page.";
    title.focus();
  });
}

// A second scan opened in the same tab must never submit against the first ID.
window.addEventListener("hashchange", () => location.reload());
start();
