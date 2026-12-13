// Offline by construction. No tracing, screenshots or raw error logging.
const {chromium, webkit, devices} = require("playwright");
const jsQR = require("jsqr");
const {spawn} = require("node:child_process");
const {createInterface} = require("node:readline");
const {createHash, randomBytes} = require("node:crypto");
const fs = require("node:fs");
const https = require("node:https");
const {once} = require("node:events");

const site = "https://couchmix.gg/link/itch/";
const scope = "profile:me profile:owned game:view:uploads";
const random = () => randomBytes(32).toString("base64url");
const cases = ["fresh", "signed in", "wrong state", "denied", "separate tab", "reload",
               "expired", "duplicate", "invalid scan", "empty client", "background", "restored"];
const servers = [];
let trial, stage;

function check(ok) {
  if (!ok) throw new Error();
}

function decode({modules, size}) {
  const width = (size + 8) * 5;
  const image = new Uint8ClampedArray(4 * width * width).fill(255);
  for (let y = 0; y < size * 5; y++) {
    for (let x = 0; x < size * 5; x++) {
      if (modules[Math.floor(y / 5) * size + Math.floor(x / 5)]) {
        const index = ((y + 20) * width + x + 20) * 4;
        image.fill(0, index, index + 3);
      }
    }
  }
  return jsQR(image, width, width).data;
}

function siteRequest(url, res) {
  const files = {
    "/link/itch/": ["index.html", "text/html"],
    "/link/itch/link.css": ["link.css", "text/css"],
    "/link/itch/link.js": ["link.js", "text/javascript"],
    "/link/itch/client.js": ["client.js", "text/javascript"],
  };
  if (!(url.pathname in files)) return res.writeHead(404).end();
  const [path, type] = files[url.pathname];
  let content = fs.readFileSync("../dist/link/itch/" + path, "utf8");
  // Only the registered public ID changes in the synthetic deployment.
  if (path === "client.js") {
    const id = trial.name === "empty client" ? "" : "offline-client";
    content = content.replace(/^export const CLIENT_ID = .*;/, "export const CLIENT_ID = " + JSON.stringify(id) + ";");
  }
  res.writeHead(200, {"Content-Type": type + "; charset=utf-8"}).end(content);
}

function login(url, req, res) {
  if (url.pathname === "/frame") {
    return res.writeHead(200, {"Content-Type": "text/html"}).end("<body>Frame test</body>");
  }
  const redirect = location => res.writeHead(302, {location}).end();
  const next = (path, label) => res.writeHead(200, {"Content-Type": "text/html"})
    .end('<meta name="viewport" content="width=device-width"><a href="' + path + '">' + label + '</a>');
  if (url.pathname === "/user/oauth") {
    const q = url.searchParams;
    check(q.size === 7 && q.get("response_type") === "code" && q.get("redirect_uri") === site &&
      q.get("client_id") === "offline-client" && q.get("scope") === scope &&
      q.get("code_challenge_method") === "S256" && q.get("code_challenge") === trial.challenge &&
      /^[\w-]{43}$/.test(q.get("state")) && !req.headers.referer);
    trial.state = q.get("state");
    if (req.headers.cookie === "session=warm") return redirect("/consent");
    return next("/2fa", "Sign in");
  }
  if (url.pathname === "/2fa") return next("/consent", "Confirm second factor");
  if (url.pathname === "/consent") return next("/allow", "Approve access");
  if (url.pathname === "/allow") return redirect(callback());
  res.writeHead(404).end();
}

function callback() {
  const url = new URL(site);
  url.searchParams.set("state", trial.name === "wrong state" ? random() : trial.state);
  if (trial.name === "denied") url.searchParams.set("error", "access_denied");
  else url.searchParams.set("code", trial.code);
  if (trial.name === "duplicate") url.searchParams.append("state", trial.state);
  return url.href;
}

async function api(url, req, res) {
  const json = value => res.writeHead(200, {"Content-Type": "application/json"}).end(JSON.stringify(value));
  if (url.pathname === "/oauth/token") {
    trial.exchanges++;
    let raw = "";
    for await (const chunk of req) raw += chunk;
    const form = new URLSearchParams(raw);
    check(trial.tapped && trial.exchanges === 1 && req.method === "POST" && !req.headers.authorization &&
          form.size === 5 && form.get("client_id") === "offline-client" && form.get("redirect_uri") === site &&
          form.get("grant_type") === "authorization_code" && form.get("code") === trial.code &&
          createHash("sha256").update(form.get("code_verifier")).digest("base64url") === trial.challenge);
    return json({token_type: "bearer", scope, access_token: trial.bearer});
  }
  check(url.pathname === "/profile" && req.headers.authorization === "Bearer " + trial.bearer);
  trial.profiles++;
  return json({user: {id: 77, username: "bob"}});
}

async function serve(ip, origin) {
  const server = https.createServer({
    key: fs.readFileSync(process.env.HOME + "/server.key"),
    cert: fs.readFileSync(process.env.HOME + "/site.pem"),
  }, async (req, res) => {
    try {
      check(req.headers.host === origin);
      const url = new URL(req.url, "https://" + origin);
      if (url.pathname === "/favicon.ico") return res.writeHead(204).end();
      if (origin === "couchmix.gg") return siteRequest(url, res);
      if (origin === "itch.io") return login(url, req, res);
      await api(url, req, res);
    } catch {
      trial.failed = true;
      res.writeHead(400).end();
    }
  });
  servers.push(server);
  server.listen(443, ip);
  await once(server, "listening");
}

async function invalidScans(page, target) {
  const fields = [
    target.replace("v=1", "v=2"),
    target.replace(/port=\d+/, "port=80"),
    target.replace(/port=\d+/, "port=65536"),
    target.replace(/sid=./, "sid="),
    target.replace(/challenge=./, "challenge=%20"),
    target.replace(/k=./, "k=%"),
    target + "&client_id=other",
    ...["example.com", "127.0.0.1", "192.168.01.10", "192.168.1.255", "224.1.2.3", "8.8.8.8"]
      .map(ip => target.replace("192.168.1.10", ip)),
  ];
  for (const bad of fields) {
    stage = "scan variant " + fields.indexOf(bad);
    await page.goto("about:blank");
    await page.goto(bad);
    await page.getByText("Scan again", {exact: true}).waitFor();
    check(page.url() === site);
  }
  stage = "frame navigation";
  await page.goto("https://itch.io/frame");
  await page.evaluate(url => new Promise((resolve, reject) => {
    const frame = document.createElement("iframe");
    const timer = setTimeout(() => reject(new Error()), 5000);
    frame.onload = () => {
      clearTimeout(timer);
      resolve();
    };
    frame.onerror = () => reject(new Error());
    frame.src = url;
    document.body.append(frame);
  }), target);
  stage = "frame inspection";
  const frame = page.frameLocator("iframe");
  await frame.locator("h1").waitFor();
  check(await frame.locator("button").evaluate((button, target) => location.href === target && button.hidden, target));
}

async function run(browser, device, name) {
  stage = "receiver";
  trial = {name, code: "fixture/códe+one=" + random(), bearer: random(), exchanges: 0, profiles: 0};
  const child = spawn("python3", ["-B", "receiver.py"], {stdio: ["pipe", "pipe", "inherit"]});
  const finished = once(child, "exit");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  const read = async command => {
    if (command) child.stdin.write(command + "\n");
    return JSON.parse((await lines.next()).value);
  };
  const context = await browser.newContext(devices[device]);
  try {
    const {qr, comparison, largest, checkout} = await read();
    stage = "QR decode";
    const target = decode(qr);
    check(target.startsWith(site + "#") && target.length <= 458);
    check(decode(largest) === target.replace("192.168.1.10", "192.168.255.254"));
    check(decode(checkout) === "https://" + "a".repeat(63) + ".itch.io/" + "b".repeat(128));
    const fields = new URLSearchParams(target.split("#")[1]);
    trial.challenge = fields.get("challenge");
    const dest = "http://192.168.1.10:" + fields.get("port");
    if (name !== "fresh") await context.addCookies([
      {name: "session", value: "warm", url: "https://itch.io", secure: true, httpOnly: true},
    ]);
    // Older Safari supports URLSearchParams iteration without the size getter.
    if (name === "signed in") await context.addInitScript(() => { delete URLSearchParams.prototype.size; });
    const page = await context.newPage();
    if (name === "expired") await page.clock.install();
    page.setDefaultTimeout(8000);
    context.on("weberror", () => { trial.failed = true; });
    context.on("request", req => {
      if (req.url().startsWith(dest + "/") && !trial.tapped) trial.failed = true;
    });
    context.on("response", res => {
      if (res.status() >= 400) trial.failed = true;
    });
    context.on("requestfailed", req => {
      // WebKit sometimes reports an interrupted /allow while following its 302.
      // This is tolerable only when the callback and downstream checks all pass.
      if (req.isNavigationRequest() && device === "iPhone 14" && req.url() === "https://itch.io/allow" &&
          req.failure().errorText.includes("Frame load interrupted")) return;
      trial.failed = true;
      console.error("Unexpected " + req.resourceType() + " failure at " + stage);
    });
    const press = (text, role = "link") => page.getByRole(role, {name: text, exact: true}).tap();
    if (name === "invalid scan" || name === "empty client") {
      stage = name;
      if (name === "invalid scan") {
        await invalidScans(page, target);
      } else {
        await page.goto(target);
        await page.getByText("Linking is unavailable", {exact: true}).waitFor();
        check(page.url() === site && await page.locator("button").isHidden());
      }
      stage = "scan side effects";
      check((await read("done")).ok && (await finished)[0] === 0);
      check(!trial.failed && !trial.state && !trial.exchanges && !trial.profiles);
      console.log(device + " / " + name + " passed");
      return;
    }
    stage = "trusted HTTPS site";
    const response = await page.goto(target);
    check(response.status() === 200 && (await response.serverAddr()).ipAddress === "93.184.216.34");
    stage = "comparison";
    await page.getByText(comparison, {exact: true}).waitFor();
    check(page.url() === site && await page.evaluate(() => isSecureContext && !!crypto.subtle));
    if (name === "fresh") {
      stage = "Web Crypto vector";
      check(await page.evaluate(async () => {
        const {authenticate} = await import("./link.js");
        return await authenticate({
          sid: "ICEiIyQlJicoKSorLC0uLw", ip: "192.168.1.10", port: 49152,
          challenge: "f83nC9hdXQsHEZE_8X6ONhcwXB2CfSt9S1XjhVCHGFo",
          key: Uint8Array.from({length: 32}, (_, i) => i), c: "Zml4dHVyZS9jb2RlK29uZT0",
        }) === "Dpj8DTVFc0nezzYM8JMBPrsSQPCWfxQAGgpTcTtD3pU";
      }));
    }
    stage = "authorization";
    await press("Codes match", "button");
    if (name === "fresh") {
      await press("Sign in");
      await press("Confirm second factor");
    }
    await page.getByRole("link", {name: "Approve access"}).waitFor();
    stage = "callback";
    if (name === "separate tab") {
      const other = await context.newPage();
      await other.goto(callback());
      await other.getByText("Scan again", {exact: true}).waitFor({timeout: 5000});
      check(other.url() === site);
    } else {
      await press("Approve access");
      if (name === "denied") {
        await page.getByText("Connection cancelled", {exact: true}).waitFor();
        check(await page.locator("button").isHidden());
      } else if (name === "wrong state" || name === "duplicate") {
        await page.getByText("Scan again", {exact: true}).waitFor();
      } else {
        await page.getByRole("button", {name: "Finish on Couchmix"}).waitFor();
      }
      check(page.url() === site && await page.evaluate(() => sessionStorage.length === 0));
      if (name === "reload") {
        await page.reload();
        await page.getByText("Scan again", {exact: true}).waitFor();
      }
      if (name === "expired") {
        await page.clock.fastForward(301000);
        await page.getByText("Scan again", {exact: true}).waitFor();
      }
      if (name === "background" || name === "restored") {
        await page.evaluate(persisted => {
          dispatchEvent(new PageTransitionEvent("pagehide", {persisted}));
          dispatchEvent(new PageTransitionEvent("pageshow", {persisted}));
        }, name === "restored");
        if (name === "restored") await page.getByText("Scan again", {exact: true}).waitFor();
      }
    }
    const success = name === "fresh" || name === "signed in" || name === "background";
    if (success) {
      stage = "before finish";
      // Observe the real click after the page handles it. A second tap must
      // already be disabled, even when top-level navigation takes a while.
      await page.exposeFunction("recordGuard", disabled => { trial.guarded = disabled; });
      await page.locator("button").evaluate(button => {
        button.addEventListener("click", () => window.recordGuard(button.disabled), {once: true});
      });
      check((await read("tap")).quiet);
      trial.tapped = true;
      stage = "local navigation";
      const [received] = await Promise.all([
        page.waitForResponse(res => res.url().startsWith(dest + "/link/itch?")),
        press("Finish on Couchmix", "button"),
      ]);
      check(received.status() === 200 && (await received.serverAddr()).ipAddress === "192.168.1.10");
      check(received.frame() === page.mainFrame() && context.pages().length === 1);
      await page.getByText("Check your TV", {exact: true}).waitFor();
      check(trial.guarded);
    }
    stage = "account binding";
    const result = await read("done");
    if (!result.ok || trial.failed) console.error("receiver", result, trial.failed, trial.exchanges, trial.profiles);
    check(result.ok && (await finished)[0] === 0);
    check(!trial.failed && trial.exchanges === Number(success) && trial.profiles === Number(success));
    console.log(device + " / " + name + " passed");
  } finally {
    child.kill();
    await context.close();
  }
}

async function main() {
  check(fs.readlinkSync("/proc/self/ns/net") !== process.env.OUTSIDE_NS);
  await serve("93.184.216.34", "couchmix.gg");
  await serve("93.184.216.35", "itch.io");
  await serve("93.184.216.36", "api.itch.io");
  for (const [engine, device] of [[chromium, "Pixel 7"], [webkit, "iPhone 14"]]) {
    stage = engine.name() + " launch";
    const browser = await engine.launch(engine === chromium ? {
      channel: "chromium", ignoreDefaultArgs: true,
      args: ["--headless=new", "--remote-debugging-pipe", "--disable-dev-shm-usage", "--no-sandbox",
             "--no-first-run", "--no-default-browser-check", "--user-data-dir=" + process.env.HOME + "/chrome"],
    } : {});
    try {
      console.log(engine.name(), browser.version());
      for (const name of cases) await run(browser, device, name);
    } finally {
      await browser.close();
    }
  }
}

main().catch(() => {
  console.error("Pairing test failed at " + (stage || "setup"));
  process.exitCode = 1;
}).finally(() => {
  for (const server of servers) {
    server.close();
    server.closeAllConnections();
  }
});
