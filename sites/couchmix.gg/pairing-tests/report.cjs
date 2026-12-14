// Two HTTPS origins on loopback inside run.sh's offline namespace. The browser
// runs the built module unmodified. Only the CSP origin and public endpoint change.
const assert = require("node:assert/strict");
const {once} = require("node:events");
const fs = require("node:fs");
const https = require("node:https");
const {chromium, webkit, devices} = require("playwright");

const origin = "https://report.example";
const site = origin + "/report/";
const ingest = "https://ingest.example";
const path = "/api/456/envelope/?sentry_key=fixture&sentry_version=7";
const id = "fedcba9876543210fedcba9876543210";
const report = site + "#id=" + id;
let enabled, status, posts, failed;

function pageFile(req, res) {
  const files = {
    "/report/": ["index.html", "text/html"],
    "/report/report.css": ["report.css", "text/css"],
    "/report/report.js": ["report.js", "text/javascript"],
    "/report/config.js": ["config.js", "text/javascript"],
  };
  const [name, mime] = files[req.url];
  let body = fs.readFileSync("../dist/report/" + name, "utf8");
  if (name === "index.html") body = body.replace(/connect-src [^;]+;/, "connect-src " + (enabled ? ingest : "'none'") + ";");
  if (name === "config.js") body = body.replace(/^export const ENVELOPE_URL = .*;/,
    "export const ENVELOPE_URL = " + JSON.stringify(enabled ? ingest + path : "") + ";");
  res.writeHead(200, {"Content-Type": mime + "; charset=utf-8", "Cache-Control": "no-store"}).end(body);
}

function parse(bytes) {
  function line() {
    const end = bytes.indexOf(10);
    assert.ok(end > 0);
    const value = JSON.parse(bytes.subarray(0, end));
    bytes = bytes.subarray(end + 1);
    return value;
  }
  const header = line();
  const items = [];
  while (bytes.length) {
    const meta = line();
    assert.equal(bytes[meta.length], 10);
    items.push({meta, data: bytes.subarray(0, meta.length)});
    bytes = bytes.subarray(meta.length + 1);
  }
  const event = JSON.parse(items[0].data);
  assert.match(header.event_id, /^[0-9a-f]{32}$/);
  assert.notEqual(header.event_id, id);
  assert.equal(header.event_id, event.event_id);
  assert.equal(items[0].meta.type, "feedback");
  assert.equal(event.type, "feedback");
  assert.equal(event.contexts.feedback.associated_event_id, id);
  assert.equal(event.tags.report_ref, "CM-73OL");
  assert.equal(event.sdk.settings.infer_ip, "never");
  return {event, feedback: event.contexts.feedback, attachments: items.slice(1)};
}

const server = https.createServer({
  key: fs.readFileSync(process.env.HOME + "/server.key"),
  cert: fs.readFileSync(process.env.HOME + "/site.pem"),
}, async (req, res) => {
  try {
    if (req.url === "/favicon.ico") return res.writeHead(204).end();
    if (req.headers.host === "report.example") return pageFile(req, res);
    assert.equal(req.headers.host, "ingest.example");
    assert.equal(req.headers.origin, origin);
    assert.equal(req.headers.cookie, undefined);
    assert.equal(req.headers.referer, undefined);
    assert.equal(req.url, path);
    assert.equal(req.method, "POST");
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    posts.push(parse(Buffer.concat(chunks)));
    res.writeHead(status, {"Access-Control-Allow-Origin": origin}).end("{}");
  } catch (error) {
    failed = error;
    res.writeHead(400).end();
  }
});

async function photoFixture(page) {
  const jpeg = await page.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width = 2048;
    canvas.height = 1024;
    canvas.getContext("2d").fillRect(0, 0, 2048, 1024);
    return canvas.toDataURL("image/jpeg").split(",")[1];
  });
  const original = Buffer.from(jpeg, "base64");
  // APP1 block with an EXIF ImageDescription containing a private sentinel.
  const exif = Buffer.concat([
    Buffer.from("45786966000049492a000800000001000e0102000b0000001a00000000000000", "hex"),
    Buffer.from("GPS-hidden\0"),
  ]);
  const app1 = Buffer.from([0xff, 0xe1, 0, exif.length + 2]);
  return {name: "secret-name.jpg", mimeType: "image/jpeg",
    buffer: Buffer.concat([original.subarray(0, 2), app1, exif, original.subarray(2)])};
}

async function test(browser, device) {
  enabled = false;
  status = 200;
  posts = [];
  const page = await browser.newPage(devices[device]);
  page.setDefaultTimeout(6000);
  const form = page.locator("form");
  const send = page.locator("button[type=submit]");
  const contact = page.locator("#contact");
  const message = page.locator("#message");
  const photo = page.locator("#photo");
  await page.context().addCookies([{name: "tracking", value: "unwanted", url: ingest}]);
  await page.goto(report);
  await page.getByText(/unavailable/).waitFor();
  assert.equal(page.url(), site);
  assert.equal(await form.isVisible(), false);

  enabled = true;
  for (const bad of ["", "#id=1234", "#id=" + id.toUpperCase(), "#id=" + id + "&extra=1"]) {
    await page.goto("about:blank");
    await page.goto(site + bad);
    assert.equal(page.url(), site);
    assert.equal(await form.isVisible(), false);
    await page.getByText(/Scan the QR/).waitFor();
  }

  async function scan() {
    await page.goto("about:blank");
    await page.goto(report);
    await form.waitFor();
    assert.equal(page.url(), site);
    assert.equal(await page.locator("#reference").textContent(), "CM-73OL");
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }

  await scan();
  await message.fill("   ");
  await send.click();
  await page.getByText(/Describe what happened/).waitFor();
  const note = "Frozen 🎮\n右";
  await message.fill(note);
  await contact.fill("not an address");
  await send.click();
  await page.getByText(/Enter an email/).waitFor();
  assert.equal(posts.length, 0);
  await contact.fill(" @game-fan ");
  await photo.setInputFiles({name: "broken.jpg", mimeType: "image/jpeg", buffer: Buffer.from("invalid")});
  await page.getByText(/different one/).waitFor();
  await photo.setInputFiles(await photoFixture(page));
  await page.locator("img").waitFor();
  assert.deepEqual(await page.locator("img").evaluate(async image => {
    await image.decode();
    return [image.naturalWidth, image.naturalHeight];
  }), [1280, 640]);
  await send.dblclick();
  await page.getByText(/Thanks for your help/).waitFor();
  assert.equal(posts.length, 1);
  const {event, feedback, attachments} = posts[0];
  assert.equal(feedback.name, "@game-fan");
  assert.equal(feedback.message, note);
  assert.equal(feedback.contact_email, undefined);
  assert.equal(event.tags.github, "game-fan");
  assert.equal(attachments.length, 1);
  const [{meta, data}] = attachments;
  assert.equal(meta.type, "attachment");
  assert.equal(meta.filename, "photo.jpg");
  assert.equal(meta.content_type, "image/jpeg");
  assert.ok(data.length > 2 && data.length <= 300000 && data.readUInt16BE() === 0xffd8);
  assert.ok(!data.includes("Exif") && !data.includes("GPS-hidden"));

  await scan();
  await message.fill("Sound stopped");
  await contact.fill("player@example.com");
  status = 503;
  await send.click();
  await page.getByText(/confirm delivery/).waitFor();
  assert.equal(await message.inputValue(), "Sound stopped");
  status = 200;
  await send.click();
  await page.getByText(/Thanks for your help/).waitFor();
  assert.equal(posts.length, 3);
  assert.equal(posts[1].event.event_id, posts[2].event.event_id);
  assert.equal(posts[2].feedback.contact_email, "player@example.com");
  assert.equal(posts[2].feedback.name, undefined);
  assert.equal(posts[2].event.tags.github, undefined);
  assert.equal(posts[2].attachments.length, 0);

  await scan();
  await message.fill("No contact details");
  await photo.setInputFiles(await photoFixture(page));
  await page.getByRole("button", {name: "Remove"}).click();
  await send.click();
  await page.getByText(/Thanks for your help/).waitFor();
  assert.equal(posts[3].attachments.length, 0);
  assert.equal(posts[3].feedback.contact_email, undefined);
  assert.equal(posts[3].feedback.name, undefined);
  assert.equal(posts[3].event.tags.github, undefined);
  assert.ifError(failed);
  console.log(device + " / report passed");
}

async function main() {
  assert.notEqual(fs.readlinkSync("/proc/self/ns/net"), process.env.OUTSIDE_NS);
  assert.ok(process.env.OUTSIDE_NS);
  server.listen(443, "127.0.0.1");
  await once(server, "listening");
  for (const [engine, device] of [[chromium, "Pixel 7"], [webkit, "iPhone 14"]]) {
    const browser = await engine.launch();
    try {
      await test(browser, device);
    } finally {
      await browser.close();
    }
  }
}

main().catch(error => {
  console.error(failed || error);
  process.exitCode = 1;
}).finally(() => {
  server.close();
  server.closeAllConnections();
});
