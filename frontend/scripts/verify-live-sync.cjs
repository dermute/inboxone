/* Production-build browser regression with a fake API; no real accounts are used.
 * npm run build, then PLAYWRIGHT_MODULE=/path/to/playwright node scripts/verify-live-sync.cjs
 */
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright-core");
const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

const root = path.resolve(__dirname, "../dist");
const streams = new Set();
const calls = [];
const queryRequests = [];
const queries = new Map();
const holds = [];
let sequence = 0;
let authenticated = true;
let submission = { sent: true, warning: null, rejected_recipients: [] };
let health = "green";
let acceptStream = true;
let notifications = [];
let items = [];
let activities = [];
let pagination = false;
let failedQuery = false;
let expireSearchOnce = false;
let refreshSeconds = 900;
const failures = new Set();
const batchFailures = new Set();
const flagFailuresOnce = new Set();
const removedMessages = new Set();
const markAllFailures = new Set();
const batchCalls = [];
const batchHolds = new Map();
let capturedAccounts;
function holdAccountsResponse() {
  let release;
  capturedAccounts = { ready: new Promise((resolve) => { release = resolve; }) };
  return { captured: () => capturedAccounts === undefined, release };
}
function holdBatch(accountId) {
  let release;
  batchHolds.set(accountId, new Promise((resolve) => { release = resolve; }));
  return () => { batchHolds.delete(accountId); release(); };
}
async function waitForFixture(condition, message) {
  const deadline = Date.now() + 45000;
  while (!condition()) {
    assert(Date.now() < deadline, message);
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}
function hold(method, pattern) {
  let release;
  const item = { method, pattern, promise: new Promise((resolve) => { release = resolve; }) };
  holds.push(item);
  return () => { holds.splice(holds.indexOf(item), 1); release(); };
}
const account = { id: 1, name: "Test mail", color: "#4F46E5", protocol: "imap_basic",
  is_active: true, imap_host: "mail.example.test", folders: [
    { id: 1, imap_path: "INBOX", display_name: "Inbox", is_inbox: true, unread_count: 0 },
    { id: 2, imap_path: "Archive", display_name: "Archive", is_inbox: false, unread_count: 0 },
    { id: 4, imap_path: "History", display_name: "History", is_inbox: false, unread_count: 0 },
  ] };
const secondAccount = { ...account, id: 2, name: "Other mail", color: "#0f766e", folders: [
  { id: 3, imap_path: "INBOX", display_name: "Other Inbox", is_inbox: true, unread_count: 0 },
] };
const accounts = [account, secondAccount];
let extraConnections = [];
const snapshot = () => ({ health, refresh_seconds: refreshSeconds, accounts: [{
  account_id: 1, name: account.name, color: account.color, health, folders: [{
    folder_id: 1, name: "Inbox", is_inbox: true, mode: "idle",
    state: health === "green" ? "connected" : health === "red" ? "error" : "polling",
  }],
}, ...extraConnections] });
function event(type, extra = {}) {
  for (const stream of streams) stream.write("data: " + JSON.stringify({
    type, account_id: 1, folder_id: 1, ...extra,
  }) + "\n\n");
}
function activity(value) { activities = value; event("activity", { items: value }); }
function summary(id, subject, folder_id = 1, accountId = 1) {
  const owner = accounts.find(({ id }) => id === accountId);
  return { id, subject, folder_id, account_id: owner.id, account_name: owner.name,
    account_color: owner.color, from_addr: "sender@example.test", to_addrs: [], cc_addrs: [],
    date_sent: new Date().toISOString(), is_seen: false, is_flagged: false, is_answered: false,
    has_attachments: false, snippet: "Test" };
}
const ancient = summary(20, "Ancient invoice", 4);
const cachedOnly = summary(21, "Ancient cached copy", 2);
const crossAccount = summary(22, "Ancient second account", 3, 2);
const older = summary(99, "Older mail", 2);
function includesFolder(spec, owner, folder) {
  if (!owner.is_active || (spec.account_id && owner.id !== Number(spec.account_id))) return false;
  if (spec.folder_id) return folder.id === Number(spec.folder_id);
  return spec.all_folders || folder.is_inbox;
}
function matching(spec, values) {
  const term = (spec.search || "").toLowerCase();
  return values.filter((item) => {
    const owner = accounts.find(({ id }) => id === item.account_id);
    const folder = owner.folders.find(({ id }) => id === item.folder_id);
    return includesFolder(spec, owner, folder) && (!term || item.subject.toLowerCase().includes(term)) &&
      (!spec.unread_only || !item.is_seen);
  });
}
function updateUnreadCounts() {
  for (const owner of accounts) {
    for (const folder of owner.folders) {
      folder.unread_count = items.filter((item) => item.folder_id === folder.id && !item.is_seen).length;
    }
  }
}
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://localhost");
  calls.push(req.method + " " + req.url);
  const held = holds.find((item) => item.method === req.method &&
    (typeof item.pattern === "string" ? item.pattern === req.url : item.pattern.test(req.url)));
  if (held) await held.promise;
  if (url.pathname === "/api/sync/events") {
    if (!acceptStream) { res.writeHead(503); res.end(); return; }
    res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" });
    res.write("data: " + JSON.stringify({ type: "snapshot", status: snapshot(), items: activities }) + "\n\n");
    streams.add(res);
    req.on("close", () => streams.delete(res));
    return;
  }
  if (!url.pathname.startsWith("/api/")) {
    const file = path.join(root, url.pathname === "/" || !path.extname(url.pathname) ? "index.html" : url.pathname);
    res.writeHead(200, { "Content-Type": file.endsWith(".js") ? "text/javascript" : file.endsWith(".css") ? "text/css" : "text/html" });
    res.end(fs.readFileSync(file)); return;
  }
  if (failures.has(req.method + " " + req.url)) {
    res.writeHead(502, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ detail: "Mail server unavailable" })); return;
  }
  let payload = {};
  if (req.method === "POST" || req.method === "PATCH") {
    let raw = "";
    for await (const chunk of req) raw += chunk;
    if (raw) payload = JSON.parse(raw);
  }
  let body = {};
  if (url.pathname === "/api/auth/login") authenticated = true;
  if (url.pathname === "/api/auth/logout") authenticated = false;
  if (url.pathname.startsWith("/api/auth/")) body = { authenticated };
  else if (url.pathname === "/api/settings") {
    if (req.method === "PATCH") { refreshSeconds = payload.sync_interval_seconds; event("settings"); }
    body = { sync_interval_seconds: refreshSeconds };
  } else if (url.pathname === "/api/accounts") {
    body = structuredClone(accounts);
    if (capturedAccounts) {
      const gate = capturedAccounts;
      capturedAccounts = undefined;
      await gate.ready;
    }
  }
  else if (url.pathname.endsWith("/folders")) body = account.folders;
  else if (url.pathname === "/api/sync/activity") body = { items: activities };
  else if (url.pathname === "/api/sync/connections") body = snapshot();
  else if (url.pathname === "/api/sync/trigger") body = { triggered: [1] };
  else if (url.pathname === "/api/mailbox-queries" && req.method === "POST") {
    const id = String(++sequence);
    const values = payload.all_folders ? [...items, ancient] : [...items];
    queries.set(id, { spec: payload, ids: matching(payload, values).map((item) => item.id), paginate: pagination });
    queryRequests.push({ id, ...payload });
    body = { id };
  } else if (url.pathname.startsWith("/api/mailbox-queries/")) {
    const id = url.pathname.split("/").pop();
    if (req.method === "DELETE") { queries.delete(id); body = { cancelled: true }; }
    else {
      const job = queries.get(id);
      if (job?.spec.search === "Ancient" && job.spec.all_folders && expireSearchOnce) {
        expireSearchOnce = false;
        queries.delete(id);
      }
      if (!queries.has(id)) { res.writeHead(410, { "Content-Type": "application/json" }); res.end(JSON.stringify({ detail: "Expired" })); return; }
      const page = Number(url.searchParams.get("page") || 0);
      const values = [...items, ancient, older];
      const pending = job.spec.search === "Slow";
      const folders = accounts.flatMap((owner) =>
        owner.folders.filter((folder) => includesFolder(job.spec, owner, folder)));
      const mixed = job.spec.search === "Ancient" && job.spec.all_folders;
      const errors = failedQuery ? folders : mixed ? folders.filter(({ id }) => id === 2) : [];
      const results = matching(job.spec, [ancient, cachedOnly, crossAccount]);
      body = {
        items: mixed && !failedQuery ? results.slice(page, page + 1) : pending || failedQuery ? [] : page === 1 ? matching(job.spec, [older]).filter(({ id }) => !removedMessages.has(id)) : job.ids.map((id) => values.find((item) => item.id === id)).filter(Boolean),
        next_cursor: mixed && !failedQuery && page + 1 < results.length ? String(page + 1) : !pending && page === 0 && job.paginate ? "1" : null,
        query_status: pending ? "pending" : errors.length ? "partial" : "complete",
        folders_checked: pending ? 0 : folders.length, folders_total: folders.length,
        errors: errors.map((folder) => ({ folder_id: folder.id, name: folder.display_name })),
      };
    }
  } else if (url.pathname === "/api/messages/batch") {
    batchCalls.push(payload);
    await batchHolds.get(payload.account_id);
    const succeeded = [];
    const failed = [];
    const changedFolders = new Set();
    for (const action of payload.actions) {
      const item = [...items, ancient, older].find((message) => message.id === action.id);
      if (!item || item.account_id !== payload.account_id || batchFailures.has(action.id) ||
          (action.seen !== undefined && flagFailuresOnce.delete(action.id))) {
        failed.push({ id: action.id, error: "Mail server unavailable" });
        continue;
      }
      if (action.delete) {
        removedMessages.add(item.id);
        items = items.filter((message) => message.id !== item.id);
      } else item.is_seen = action.seen;
      succeeded.push(action.id);
      changedFolders.add(item.folder_id);
    }
    updateUnreadCounts();
    for (const folder_id of changedFolders) event("folder", {
      folder_id,
      account_id: payload.account_id,
      flags_only: payload.actions.every((action) => !action.delete),
      removed_only: payload.actions.every((action) => action.delete),
    });
    body = { succeeded, failed };
  } else if (url.pathname === "/api/messages/mark-all-read") {
    const accountId = Number(url.searchParams.get("account_id"));
    const folderId = Number(url.searchParams.get("folder_id"));
    const targets = accounts.filter((owner) => !accountId || owner.id === accountId).flatMap((owner) =>
      owner.folders.filter((folder) => folderId ? folder.id === folderId : folder.is_inbox));
    const failed_folders = targets.filter((folder) => markAllFailures.has(folder.id)).map((folder) => folder.id);
    let updated = 0;
    for (const item of items) {
      if (!item.is_seen && targets.some((folder) => folder.id === item.folder_id) &&
          !failed_folders.includes(item.folder_id)) {
        item.is_seen = true;
        updated++;
      }
    }
    updateUnreadCounts();
    body = { updated, failed_folders };
  } else if (/^\/api\/messages\/\d+$/.test(url.pathname)) {
    const id = Number(url.pathname.split("/").pop());
    const item = [...items, ancient, older].find((message) => message.id === id);
    if (url.searchParams.get("mark_seen") !== "false") item.is_seen = true;
    body = { ...item, text_body: "Message body", html_body: null,
      attachments: [{ part_index: "1", filename: "test.txt" }], references: null, ...item };
    if (id === 80 || id === 81) Object.assign(body, {
      reply_to: id === 80 ? ["reply@example.test"] : [],
      from_name: '<img src="https://tracker.invalid/name">',
      html_body: `<html><head><style>@import "https://tracker.invalid/css";
          .cta { display: inline-block; background: #123456; border-radius: 6px; }
          @media (min-width: 1px) { .cta { color: white; } }
        </style></head><body style="margin: 0">
        <p style="background:url(https://tracker.invalid/background)">Readable content</p>
        <table cellpadding="8" cellspacing="0"><tr><td colspan="2" bgcolor="#abcdef">
          <a class="cta" style="padding: 10px 20px" href="https://example.test/">Website</a>
        </td></tr></table><a href="javascript:void(0)">Bad</a>
        <img src="https://tracker.invalid/${id}" srcset="https://tracker.invalid/set">
        <iframe src="https://tracker.invalid/frame"></iframe></body></html>`,
    });
  } else if (url.pathname.endsWith("/attachments/1")) { res.end("attachment"); return; }
  else if (/\/(reply|forward)$/.test(url.pathname)) body = submission;
  else if (url.pathname === "/api/messages") body = {
    items: url.searchParams.has("notifications_only") ? notifications : matching({
      account_id: url.searchParams.get("account_id"), folder_id: url.searchParams.get("folder_id"),
      search: url.searchParams.get("search"), unread_only: url.searchParams.has("unread_only"),
      all_folders: url.searchParams.get("all_folders") === "true",
    }, [...items, cachedOnly]), next_cursor: null,
  };
  res.writeHead(200, { "Content-Type": "application/json" });
  res.end(JSON.stringify(body));
});

async function checkMailPrivacy(page) {
  items = [summary(80, "Private newsletter"), summary(81, "Second newsletter")];
  updateUnreadCounts();
  const external = [];
  const origin = "http://127.0.0.1:" + server.address().port;
  await page.context().route("**/*", (route) => {
    if (new URL(route.request().url()).origin === origin) return route.continue();
    external.push(route.request().url());
    return route.abort();
  });
  const button = (name) => page.getByRole("button", { name, exact: true });
  const login = async () => {
    await page.getByLabel("App password").fill("synthetic");
    await button("Sign in").click();
    await button("Sign out").waitFor();
  };
  const open = async (name) => {
    await page.getByRole("button", { name: new RegExp(name) }).click();
    await page.getByRole("heading", { name, exact: true }).waitFor();
  };
  authenticated = false;
  await page.goto(origin + "/inbox");
  await login();
  await open("Private newsletter");
  const frame = page.frameLocator('iframe[title="message-body"]');
  await frame.getByText("Readable content").waitFor();
  assert.equal(await frame.locator("a").first().getAttribute("rel"), "noopener noreferrer");
  assert.equal(await frame.locator("a[href]").count(), 1);
  assert.equal(await frame.locator("body").evaluate(body => getComputedStyle(body).marginTop), "0px");
  assert.equal(await frame.locator("td").getAttribute("colspan"), "2");
  assert.deepEqual(await frame.locator("td").evaluate(cell => {
    const link = getComputedStyle(cell.querySelector("a"));
    return [getComputedStyle(cell).paddingTop, getComputedStyle(cell).backgroundColor,
      link.display, link.backgroundColor, link.borderRadius, link.paddingLeft, link.color];
  }), ["8px", "rgb(171, 205, 239)", "inline-block", "rgb(18, 52, 86)", "6px", "20px", "rgb(255, 255, 255)"]);
  await button("Reply").click();
  await button("Remove reply@example.test").waitFor();
  assert.match(await page.locator(".ProseMirror").innerText(), /<img src/);
  await button("Cancel").click();
  await button("Forward").click();
  await button("Forward without attachments").click();
  const to = page.locator("#compose-to");
  await to.fill("blocked@example.test");
  submission = { sent: false, warning: null, rejected_recipients: ["blocked@example.test"] };
  await button("Send").click();
  await page.getByText(/rejected every recipient/).waitFor();
  await to.fill("good@example.test");
  submission = { ...submission, sent: true, warning: "Sent copy failed" };
  await button("Send").click();
  await page.getByText("Sent copy failed").waitFor();
  await page.getByText("blocked@example.test", { exact: true }).waitFor();
  assert.equal(await button("Send").count(), 0);
  await button("Close").last().click();
  assert.deepEqual(external, [], "reading, replying and forwarding must not contact external hosts");
  await button("Load external images").click();
  await waitForFixture(() => external.length, "image opt-in loads a remote image");
  await open("Second newsletter");
  await button("Load external images").waitFor();
  await button("Reply").click();
  await button("Remove sender@example.test").waitFor();
  assert.deepEqual(external, ["https://tracker.invalid/80"]);
  authenticated = false;
  for (const stream of streams) stream.write("event: session-ended\ndata: {}\n\n");
  await page.getByLabel("App password").waitFor();
  items = [summary(82, "New session")];
  await login();
  await page.getByText("New session", { exact: true }).waitFor();
  assert.equal(await page.locator("iframe, .ProseMirror").count(), 0);
  assert.equal(await page.getByText("Second newsletter", { exact: true }).count(), 0);
  await page.setViewportSize({ width: 390, height: 844 });
  await button("Sign out").click();
  await page.getByLabel("App password").waitFor();
  await page.setViewportSize({ width: 1440, height: 1000 });
  await login();
  await button("Sign out").click();
  await page.getByLabel("App password").waitFor();
  // A page restored from the browser back/forward cache must recheck the session.
  await login();
  await open("New session");
  authenticated = false;
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
  await page.getByLabel("App password").waitFor();
  await page.context().unrouteAll();
  items = [];
  updateUnreadCounts();
  authenticated = true;
  submission = { sent: true, warning: null, rejected_recipients: [] };
  console.log("Browser checks passed for privacy, reply, forward, refusals, session expiry and logout.");
}

async function checkReading({ browser, base, setItems, makeMessage }) {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true });
  const page = await context.newPage();
  const subject = "Quarterly report " + "LongReference".repeat(12);
  const address = "long-address".repeat(12) + "@example.test";
  const filename = "Finance-Reconciliation".repeat(9) + ".csv";
  const featured = {
    ...makeMessage(4910, subject, 3, 2), from_addr: address,
    to_addrs: ["operations@example.test"], cc_addrs: ["finance@example.test"],
    snippet: "   ", attachments: [{ part_index: "1", filename, size: 1536 }], has_attachments: true,
  };
  const many = Array.from({ length: 110 }, (_, index) => ({
    ...makeMessage(4800 + index, `Mailbox message ${index + 1}`),
    date_sent: new Date(Date.UTC(2025, 0, index + 1)).toISOString(),
  })).reverse();
  try {
    setItems([]);
    await page.goto(base + "/inbox");
    await page.getByText("No messages in this mailbox.", { exact: true }).waitFor();
    setItems([featured, ...many]);
    event("folder", { folder_id: 3, account_id: 2 });
    event("folder");
    const list = page.getByRole("list", { name: "Messages" });
    const row = list.getByRole("button", { name: /Quarterly report/ });
    await row.waitFor();
    assert.match(await row.innerText(), /Other mail/);
    assert.equal(await row.locator(".message-snippet").count(), 0);

    const target = list.locator("[data-msg-row='4850']");
    await target.scrollIntoViewIfNeeded();
    await target.focus();
    await page.keyboard.press("ArrowDown");
    assert.equal(await page.locator(":focus").getAttribute("data-msg-row"), "4849");
    await page.keyboard.press("ArrowRight");
    assert.equal(await page.locator(":focus").getAttribute("aria-label"), "Delete message");
    await page.keyboard.press("ArrowLeft");
    const position = await list.evaluate((element) => element.scrollTop);
    assert(position > 0);
    const refresh = page.waitForResponse((response) =>
      /\/api\/mailbox-queries\/\d+\?page=0$/.test(response.url()) && response.request().method() === "GET");
    event("folder");
    await refresh;
    assert(Math.abs(await list.evaluate((element) => element.scrollTop) - position) < 10, "refresh preserves list scroll");
    await page.keyboard.press("Enter");
    await page.getByRole("heading", { name: "Mailbox message 50", exact: true }).waitFor();
    await page.getByRole("button", { name: "Back to message list" }).tap();
    await list.waitFor();
    assert(Math.abs(await list.evaluate((element) => element.scrollTop) - position) < 10, "mobile Back preserves list scroll");

    await page.getByRole("button", { name: "Open accounts and folders" }).tap();
    await page.getByRole("button", { name: "Other mail", exact: true }).tap();
    await row.waitFor();
    await page.getByRole("button", { name: "Open accounts and folders" }).tap();
    await page.getByRole("button", { name: /^All inboxes/ }).tap();
    await target.waitFor();
    assert(Math.abs(await list.evaluate((element) => element.scrollTop) - position) < 10, "mailbox switch restores list scroll");

    await row.tap();
    await page.getByRole("heading", { name: subject, exact: true }).waitFor();
    const details = page.locator("summary").filter({ hasText: "Message details" });
    assert.equal(await page.getByText("finance@example.test", { exact: true }).isVisible(), false);
    await details.tap();
    await page.getByText("finance@example.test", { exact: true }).waitFor();
    await page.getByText("operations@example.test", { exact: true }).waitFor();
    await details.tap();
    await page.getByText("Attachments (1)", { exact: true }).tap();
    await page.getByRole("link", { name: new RegExp(filename) }).getByText("1.5 KiB").waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "long headers stay in the mobile viewport");
    await page.getByRole("button", { name: "Back to message list" }).tap();

    failedQuery = true;
    event("folder");
    await page.getByRole("alert").filter({ hasText: "Results are incomplete" }).waitFor();
    await row.waitFor();
    failedQuery = false;
    await context.setOffline(true);
    await page.getByText("Offline. Showing cached messages.", { exact: true }).waitFor();
    await row.tap();
    await page.getByRole("heading", { name: subject, exact: true }).waitFor();
    await page.frameLocator('iframe[title="message-body"]').getByText("Message body").waitFor();
  } finally {
    failedQuery = false;
    await context.close();
  }
  console.log("Browser checks passed for empty and large mailboxes, scroll restoration, touch, keyboard, long headers, provider errors and offline reading.");
}

async function checkPhaseThree(browser) {
  const fixture = {
    browser,
    base: "http://127.0.0.1:" + server.address().port,
    setItems: (messages) => { items = messages; updateUnreadCounts(); },
    makeMessage: summary,
  };
  await checkReading(fixture);
  await require("./verify-layout.cjs")(fixture);
  await require("./verify-composer.cjs")(fixture);
}

async function checkDeferredFeatures(browser) {
  authenticated = true;
  items = [summary(8201, "Synthetic feature loading")];
  updateUnreadCounts();
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  try {
    const page = await context.newPage();
    const chunks = [];
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route(/\/assets\/(ComposeModal|SettingsAccountsPage)-[^/]+\.js$/, (route) => {
      chunks.push(new URL(route.request().url()).pathname);
      return route.abort();
    });
    await page.goto("http://127.0.0.1:" + server.address().port + "/inbox");
    const row = page.getByRole("button", { name: /Synthetic feature loading/ });
    await row.click();
    const message = page.getByRole("heading", { name: "Synthetic feature loading" });
    await message.waitFor();
    assert.deepEqual(chunks, [], "the inbox loads without settings and composer chunks");

    await page.getByRole("button", { name: "Reply", exact: true }).click();
    await page.getByRole("dialog", { name: "Could not load the composer" }).getByRole("button", { name: "Close" }).click();
    await message.waitFor();
    assert.match(chunks[0], /ComposeModal-/);

    await page.getByRole("link", { name: "Settings", exact: true }).click();
    await page.getByRole("alert").filter({ hasText: "Could not load settings" }).waitFor();
    await page.getByRole("link", { name: "Back to inbox" }).click();
    await row.waitFor();
    assert.match(chunks[1], /SettingsAccountsPage-/);
    assert.deepEqual(errors, []);
  } finally {
    await context.close();
  }
  console.log("Browser checks passed for on-demand feature chunks and localized download errors.");
}

(async () => {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH,
    headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => {
    if (window.top !== window) return;
    localStorage.setItem("notifications-enabled", "true");
    window.notificationTitles = [];
    window.Notification = class {
      static permission = "granted";
      constructor(title) { window.notificationTitles.push(title); }
      close() {}
    };
  });
  const count = (value) => calls.filter((call) => call === value).length;
  try {
    if (process.argv.includes("--phase4")) {
      await checkDeferredFeatures(browser);
      return;
    }
    if (process.argv.includes("--phase3")) {
      await checkPhaseThree(browser);
      return;
    }
    await checkMailPrivacy(page);
    assert.deepEqual(errors, []);
    if (process.argv.includes("--phase1")) return;
    queryRequests.length = calls.length = batchCalls.length = 0;
    await page.goto("http://127.0.0.1:" + server.address().port + "/inbox");
    const footer = page.getByRole("contentinfo", { name: "Application status" });
    const connected = () => footer.getByRole("button", { name: "Connection status: Connected" });
    await connected().waitFor();
    await page.waitForFunction(() => document.querySelector('[role="status"]') !== null);
    await page.waitForTimeout(750);
    assert(queryRequests.length > 0, "the selected view loads on demand");
    assert.equal(count("POST /api/sync/trigger"), 0, "opening the app does not sync every account");
    const beforeFocus = queryRequests.length;
    await page.evaluate(() => {
      window.dispatchEvent(new Event("focus"));
      window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: false }));
    });
    await page.waitForTimeout(350);
    assert.equal(queryRequests.length, beforeFocus, "focus does not restart mailbox searches");

    items = [summary(1, "Historical import")];
    event("folder");
    await page.getByText("Historical import", { exact: true }).waitFor();
    await page.waitForTimeout(100);
    assert.deepEqual(await page.evaluate(() => window.notificationTitles), []);
    const arrival = summary(2, "Live arrival");
    items.unshift(arrival);
    notifications = [arrival];
    account.folders[0].unread_count = 2;
    event("folder");
    await page.getByText("Live arrival", { exact: true }).waitFor();
    await page.waitForFunction(() => window.notificationTitles.includes("Live arrival"));
    await page.getByLabel("2 unread").first().waitFor();

    for (const item of items) item.folder_id = 2;
    notifications = [];
    updateUnreadCounts();
    event("folders");
    await page.getByRole("button", { name: "Expand folders for Test mail" }).click();
    const archive = page.getByRole("button", { name: /^Archive/ });
    const releaseNav = hold("POST", "/api/sync/trigger?folder_id=2&navigation=true");
    await archive.click();
    await footer.getByText("Test mail · Refreshing Archive…", { exact: true }).waitFor();
    await page.getByText("Live arrival", { exact: true }).waitFor();
    releaseNav();
    await connected().waitFor();
    assert(calls.includes("POST /api/sync/trigger?folder_id=2&navigation=true"));

    activity([{ id: "background", label: "Syncing another account…", kind: "sync", account_id: 9 }]);
    let release = hold("GET", "/api/messages/1?mark_seen=false");
    await page.getByRole("button", { name: /Historical import/ }).click();
    await footer.getByText("Opening message…", { exact: true }).waitFor();
    await footer.getByText("+1 more", { exact: true }).waitFor();
    release();
    await page.getByRole("button", { name: "Reply", exact: true }).waitFor();
    activity([]);
    await connected().waitFor();

    await waitForFixture(() => items.find(({ id }) => id === 1).is_seen,
      "opening Historical import committed its read flag");
    // Let the earlier Archive event finish its 250 ms coalescing window.
    await page.waitForTimeout(500);
    const bodyFetches = count("GET /api/messages/1?mark_seen=false");
    const listFetches = count("GET /api/messages?account_id=1&folder_id=2");
    for (let i = 0; i < 50; i++) event("folder", { folder_id: 1 });
    await page.waitForTimeout(600);
    assert.equal(count("GET /api/messages/1?mark_seen=false"), bodyFetches, "other-folder batches never refetch the body");
    assert.equal(count("GET /api/messages?account_id=1&folder_id=2"), listFetches, "other-folder batches do not refresh this list");
    await page.getByRole("button", { name: /Live arrival/ }).click();
    await page.getByRole("heading", { name: "Live arrival", exact: true }).waitFor();
    const historic = page.getByRole("listitem").filter({ hasText: "Historical import" });
    await historic.getByRole("button", { name: "Mark as unread" }).click();
    const reopenedRead = page.waitForRequest((request) => request.url().endsWith("/api/messages/batch") &&
      request.postDataJSON().actions.some(({ id, seen }) => id === 1 && seen));
    await page.getByRole("button", { name: /Historical import/ }).click();
    await reopenedRead;
    await page.getByRole("heading", { name: "Historical import", exact: true }).waitFor();
    await connected().waitFor();
    assert.equal(count("GET /api/messages/1?mark_seen=false"), bodyFetches, "reopening uses the cached body");

    release = hold("GET", "/api/messages/1/attachments/1");
    await page.getByText("Attachments (1)", { exact: true }).click();
    await page.getByRole("link", { name: "test.txt" }).click();
    await footer.getByText("Downloading attachment…", { exact: true }).waitFor();
    release();
    await connected().waitFor();
    await page.getByRole("button", { name: "Reply", exact: true }).click();
    await page.getByRole("button", { name: "Send", exact: true }).click();
    await page.getByRole("dialog").waitFor({ state: "hidden" });
    await connected().waitFor();

    const search = page.getByRole("searchbox", { name: "Search messages" });
    await search.fill("Slow");
    await page.getByRole("status").filter({ hasText: "Searching mail…" }).waitFor();
    const slow = queryRequests.findLast((request) => request.search === "Slow");
    await search.fill("Ancient");
    await waitForFixture(() => queryRequests.some((request) => request.search === "Ancient"), "Archive search starts");
    assert.equal(queryRequests.findLast((request) => request.search === "Ancient").folder_id, 2);
    assert.equal(await page.getByRole("checkbox", { name: "Search all folders" }).count(), 0);
    await page.getByRole("button", { name: "Mark all as read" }).isDisabled()
      .then((disabled) => assert(disabled));

    await page.getByRole("button", { name: /^All inboxes/ }).click();
    await page.getByText("Ancient second account", { exact: true }).waitFor({ state: "hidden" });
    expireSearchOnce = true;
    await page.getByRole("checkbox", { name: "Search all folders" }).check();
    await page.getByText("Ancient invoice", { exact: true }).waitFor();
    await page.getByText("Ancient cached copy", { exact: true }).waitFor();
    await page.getByText("Ancient second account", { exact: true }).waitFor();
    await page.getByRole("alert").filter({ hasText: "Archive could not be checked" }).waitFor();
    const allFolderJobs = queryRequests.filter((request) => request.search === "Ancient" && request.all_folders);
    assert.equal(allFolderJobs.length, 2, "expired search starts a fresh job");
    assert(calls.includes("GET /api/mailbox-queries/" + allFolderJobs[1].id + "?page=2"));
    assert(calls.includes("DELETE /api/mailbox-queries/" + slow.id), "superseded searches are cancelled");

    failedQuery = true;
    event("folder", { folder_id: 2 });
    await page.getByText("Ancient invoice", { exact: true }).waitFor({ state: "hidden" });
    await page.getByRole("alert").filter({ hasText: "Inbox, Archive, History, Other Inbox" }).waitFor();
    await page.getByText("Ancient cached copy", { exact: true }).waitFor();
    assert(calls.some((call) => call.startsWith("GET /api/messages?") &&
      call.includes("search=Ancient&all_folders=true")));
    failedQuery = false;
    await search.fill("");
    await archive.click();
    await page.getByText("Historical import", { exact: true }).waitFor();
    await connected().waitFor();

    failedQuery = true;
    event("folder", { folder_id: 2 });
    await page.getByRole("alert").filter({ hasText: "Results are incomplete" }).waitFor();
    await page.getByText("Historical import", { exact: true }).waitFor();
    failedQuery = false;
    event("folder", { folder_id: 2 });
    await page.getByRole("alert").filter({ hasText: "Results are incomplete" }).waitFor({ state: "hidden" });

    pagination = true;
    release = hold("GET", /^\/api\/mailbox-queries\/\d+\?page=1$/);
    event("folder", { folder_id: 2 });
    await footer.getByText("Test mail · Loading more messages…", { exact: true }).waitFor();
    pagination = false;
    release();
    await page.getByText("Older mail", { exact: true }).waitFor();
    await connected().waitFor();
    release = holdBatch(1);
    const deleteJobCount = queryRequests.length;
    await page.getByRole("listitem").filter({ hasText: "Older mail" }).getByRole("button", { name: "Delete message" }).click();
    await page.waitForRequest((request) => request.url().endsWith("/api/messages/batch") &&
      request.postDataJSON().actions.some(({ id }) => id === 99));
    const deleteRefresh = page.waitForResponse((response) => response.url().includes("/api/mailbox-queries/") &&
      response.request().method() === "GET");
    release();
    await deleteRefresh;
    await connected().waitFor();
    assert.equal(queryRequests.length, deleteJobCount, "a delete from the source folder keeps its mailbox job");

    const refresh = footer.getByRole("button", { name: "Refresh all", exact: true });
    const beforeManual = count("POST /api/sync/trigger");
    await refresh.click();
    await connected().waitFor();
    assert.equal(count("POST /api/sync/trigger"), beforeManual + 1);
    for (const [color, label] of [["yellow", "Connecting or polling"], ["red", "Connection error"], ["green", "Connected"]]) {
      health = color;
      event("connection");
      await page.getByRole("button", { name: "Connection status: " + label }).waitFor();
    }

    acceptStream = false;
    for (const stream of streams) stream.end();
    await page.getByRole("button", { name: "Connection status: Connecting or polling" }).waitFor();
    activity([{ id: "offline", label: "Server work while disconnected…", kind: "sync", account_id: 1 }]);
    await footer.getByText("Test mail · Server work while disconnected…", { exact: true }).waitFor();
    activities = [];
    items.unshift(summary(3, "Reconnect catch-up", 2));
    acceptStream = true;
    await page.getByText("Reconnect catch-up", { exact: true }).waitFor();
    await connected().waitFor();

    await page.getByRole("link", { name: "Settings", exact: true }).click();
    const interval = page.getByRole("spinbutton", { name: "Automatic refresh interval in minutes" });
    await interval.fill("30");
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await page.getByText("Refresh interval saved.", { exact: true }).waitFor();
    await page.reload();
    await page.waitForFunction(() => document.querySelector('input[type="number"]')?.value === "30");
    await page.getByRole("link", { name: /Back to inbox/ }).click();
    await page.getByRole("button", { name: "Expand folders for Test mail" }).click();
    await page.getByRole("button", { name: /^Archive/ }).click();
    failures.add("GET /api/messages/3?mark_seen=false");
    await page.getByRole("button", { name: /Reconnect catch-up/ }).click();
    await page.getByRole("alert").filter({ hasText: "Mail server unavailable" }).waitFor();
    const reconnectRow = page.getByRole("listitem").filter({ hasText: "Reconnect catch-up" });
    await reconnectRow.getByRole("button", { name: "Mark as read" }).waitFor();
    assert(!batchCalls.some(({ actions }) => actions.some(({ id }) => id === 3)),
      "a failed detail fetch does not enqueue a read flag");
    failures.delete("GET /api/messages/3?mark_seen=false");
    await page.getByRole("button", { name: "Retry", exact: true }).click();
    await page.getByRole("heading", { name: "Reconnect catch-up", exact: true }).waitFor();
    await reconnectRow.getByRole("button", { name: "Mark as unread" }).waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole("button", { name: "Back to message list", exact: true }).waitFor();
    const bounds = await footer.boundingBox();
    assert(bounds && bounds.y + bounds.height <= 844 && bounds.y > 750);
    const sampleConnection = snapshot().accounts[0];
    extraConnections = ["yellow", "red", "green", "green"].map((status, i) => ({
      ...sampleConnection, account_id: i + 2, name: "Mailbox " + (i + 2), health: status,
      error: status === "red" ? "Sync failed" : undefined,
    }));
    health = "red";
    event("connection");
    const statusButton = footer.getByRole("button", { name: "Connection status: Connection error" });
    await statusButton.click();
    const dialog = page.getByRole("dialog", { name: "Connection status" });
    const summaries = dialog.locator("summary");
    const expanded = dialog.locator("details[open]");
    await summaries.nth(4).waitFor();
    assert.equal(await expanded.count(), 0);
    assert(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight));
    for (const [i, label] of ["Error", "Warning", "Error", "OK", "OK"].entries()) {
      await summaries.nth(i).getByText(label, { exact: true }).waitFor();
    }
    await summaries.nth(2).press("Enter");
    await dialog.getByText(/Sync failed/).waitFor();
    await dialog.getByRole("button", { name: "Retry" }).click();
    await waitForFixture(() => count("POST /api/sync/retry?account_id=3") === 1, "retry selected account");
    await summaries.first().click();
    await dialog.getByText(/Last successful sync/).first().waitFor();
    extraConnections = extraConnections.map(entry => ({ ...entry, health: "green", error: undefined }));
    health = "green";
    event("connection");
    await summaries.first().getByText("OK", { exact: true }).waitFor();
    assert.equal(await expanded.count(), 2);
    await dialog.getByRole("button", { name: "Close" }).click();
    await page.setViewportSize({ width: 1440, height: 1000 });
    await connected().click();
    await summaries.nth(4).waitFor();
    assert.equal(await expanded.count(), 0);
    await dialog.getByRole("button", { name: "Close" }).click();
    extraConnections = [];
    event("connection");
    page.setDefaultTimeout(45000);
    const row = (subject) => page.getByRole("listitem").filter({ hasText: subject });
    const deleteRow = (subject) => row(subject).getByRole("button", { name: "Delete message" }).click();
    const expectTitle = (unread) => page.waitForFunction((count) =>
      document.title === (count ? `(${count}) inboxone` : "inboxone"), unread);
    items = [summary(31, "Delete successful"), summary(32, "Undo this delete"),
      summary(33, "Delete other account", 3, 2), summary(34, "Delete failed"),
      summary(35, "Keep other account unread", 3, 2), summary(36, "Delete from pane"),
      summary(37, "Follow-up one"), summary(38, "Follow-up two")];
    updateUnreadCounts();
    event("folders");
    await page.getByRole("button", { name: /^All inboxes/ }).click();
    await row("Delete from pane").waitFor();
    await expectTitle(8);

    const stale = holdAccountsResponse();
    event("counts");
    await waitForFixture(stale.captured, "the live event captured an account snapshot");
    const releaseFirst = holdBatch(1);
    batchFailures.add(34);
    await deleteRow("Undo this delete");
    await page.getByRole("button", { name: "Undo", exact: true }).click();
    await row("Undo this delete").waitFor();
    await expectTitle(8);
    await deleteRow("Delete successful");
    await deleteRow("Delete other account");
    await deleteRow("Delete failed");
    await expectTitle(5);
    await page.getByRole("link", { name: "Settings", exact: true }).click();
    await expectTitle(5);
    await page.getByRole("link", { name: /Back to inbox/ }).click();
    await row("Delete successful").waitFor({ state: "hidden" });
    await row("Delete other account").waitFor({ state: "hidden" });
    await waitForFixture(() => !items.some(({ id }) => id === 33),
      "account B completed while account A's request was held");
    const hasFirstDelete = () => batchCalls.some(({ account_id, actions }) =>
      account_id === 1 && actions.some(({ id }) => id === 31));
    await waitForFixture(hasFirstDelete, "the first account A delete reached the server");
    assert(items.some(({ id }) => id === 31));
    assert(await page.evaluate(() => !window.dispatchEvent(new Event("beforeunload", { cancelable: true }))),
      "the browser warns before leaving while a batch is held");
    await row("Follow-up one").getByRole("button", { name: "Mark as read" }).click();
    await row("Follow-up two").getByRole("button", { name: "Mark as read" }).click();
    await expectTitle(3);
    await page.evaluate(() => {
      window.reappearingDeletes = [];
      window.invalidUnreadTitles = [];
      new MutationObserver(() => {
        if (!/^\([34]\) inboxone$/.test(document.title)) window.invalidUnreadTitles.push(document.title);
      }).observe(document.head.querySelector("title"), { childList: true, subtree: true, characterData: true });
      new MutationObserver(() => {
        for (const node of document.querySelectorAll("[data-msg-row]")) {
          if (/Delete successful|Delete other account/.test(node.textContent)) {
            window.reappearingDeletes.push(node.textContent);
          }
        }
      }).observe(document.body, { childList: true, subtree: true, characterData: true });
    });
    releaseFirst();
    stale.release();
    await waitForFixture(() => batchCalls.some(({ account_id, actions }) => account_id === 1 &&
      [37, 38].every((id) => actions.some((action) => action.id === id && action.seen))),
    "both edits queued during the held write ran in the same follow-up");
    await row("Delete failed").waitFor();
    await expectTitle(4);
    assert(!batchCalls.some(({ actions }) => actions.some(({ id }) => id === 32)), "Undo cancels only its delete");
    assert.deepEqual(await page.evaluate(() => {
      const results = [...window.reappearingDeletes, ...window.invalidUnreadTitles];
      return results;
    }), []);

    const releaseFlag = holdBatch(2);
    flagFailuresOnce.add(35);
    const firstFlag = page.waitForRequest((request) => request.url().endsWith("/api/messages/batch") &&
      request.postDataJSON().actions.some(({ id, seen }) => id === 35 && seen));
    const otherRow = row("Keep other account unread");
    await otherRow.getByRole("button", { name: "Mark as read" }).click();
    await firstFlag;
    await expectTitle(3);
    await otherRow.getByRole("button", { name: "Mark as unread" }).click();
    await expectTitle(4);
    const latestFlag = page.waitForResponse((response) => response.url().endsWith("/api/messages/batch") &&
      response.request().postDataJSON().actions.some(({ id, seen }) => id === 35 && seen === false));
    releaseFlag();
    await latestFlag;
    await expectTitle(4);
    assert.equal(items.find(({ id }) => id === 35).is_seen, false, "the latest read flag survives an older failure");

    markAllFailures.add(3);
    const markResponse = page.waitForResponse((response) =>
      response.url().includes("mark-all-read?account_id=2"));
    await page.getByRole("button", { name: "Mark all as read" }).click();
    await markResponse;
    await expectTitle(1);
    await row("Keep other account unread").getByRole("button", { name: "Mark as read" }).waitFor();
    await row("Delete from pane").getByRole("button", { name: "Mark as unread" }).click();
    await expectTitle(2);
    await page.getByRole("checkbox", { name: "Unread", exact: true }).check();
    await row("Delete from pane").getByRole("button", { name: /Delete from pane/ }).click();
    await page.getByRole("heading", { name: "Delete from pane", exact: true }).waitFor();
    await row("Delete from pane").waitFor({ state: "hidden" });
    const paneDelete = page.waitForResponse((response) => response.url().endsWith("/api/messages/batch") &&
      response.request().postDataJSON().actions.some(({ id, delete: removed }) => id === 36 && removed));
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await paneDelete;
    assert(!items.some(({ id }) => id === 36), "the pane deletes a message removed from the unread list");

    await checkPhaseThree(browser);
    await checkDeferredFeatures(browser);
    assert.deepEqual(errors, []);
    console.log("Browser smoke passed: live sync, mailbox search, cached bodies, optimistic flags and deletes, Undo, partial mark-all, notifications, sending, attachments, reconnects, Settings and mobile.");
  } catch (error) {
    console.error("Recent requests:", calls.slice(-25));
    console.error("Batch requests:", JSON.stringify(batchCalls));
    console.error("Footer:", await page.locator("footer").allInnerTexts());
    throw error;
  } finally {
    await browser.close();
    for (const stream of streams) stream.end();
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
})().catch((error) => {
  console.error(error);
  for (const stream of streams) stream.end();
  server.closeAllConnections();
  server.close();
  process.exitCode = 1;
});
