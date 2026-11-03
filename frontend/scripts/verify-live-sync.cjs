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
let health = "green";
let acceptStream = true;
let notifications = [];
let items = [];
let activities = [];
let pagination = false;
let failedQuery = false;
let refreshSeconds = 900;
const failures = new Set();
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
  ] };
const snapshot = () => ({ health, refresh_seconds: refreshSeconds, accounts: [{
  account_id: 1, name: account.name, color: account.color, health, folders: [{
    folder_id: 1, name: "Inbox", is_inbox: true, mode: "idle",
    state: health === "green" ? "connected" : health === "red" ? "error" : "polling",
  }],
}] });
function event(type, extra = {}) {
  for (const stream of streams) stream.write("data: " + JSON.stringify({
    type, account_id: 1, folder_id: 1, ...extra,
  }) + "\n\n");
}
function activity(value) { activities = value; event("activity", { items: value }); }
function summary(id, subject, folder_id = 1) {
  return { id, subject, folder_id, account_id: 1, account_name: account.name,
    account_color: account.color, from_addr: "sender@example.test", to_addrs: [], cc_addrs: [],
    date_sent: new Date().toISOString(), is_seen: false, is_flagged: false, is_answered: false,
    has_attachments: false, snippet: "Test" };
}
const ancient = summary(20, "Ancient invoice", 2);
const older = summary(99, "Older mail", 2);
function matching(spec, values) {
  const term = (spec.search || "").toLowerCase();
  return values.filter((item) => (!term || item.subject.toLowerCase().includes(term)) &&
    (!spec.unread_only || !item.is_seen));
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
  if (url.pathname === "/api/auth/me") body = { authenticated: true };
  else if (url.pathname === "/api/settings") {
    if (req.method === "PATCH") { refreshSeconds = payload.sync_interval_seconds; event("settings"); }
    body = { sync_interval_seconds: refreshSeconds };
  } else if (url.pathname === "/api/accounts") body = [account];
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
      if (!job) { res.writeHead(410, { "Content-Type": "application/json" }); res.end(JSON.stringify({ detail: "Expired" })); return; }
      const page = Number(url.searchParams.get("page") || 0);
      const values = [...items, ancient, older];
      const pending = job.spec.search === "Slow";
      body = {
        items: pending || failedQuery ? [] : page === 1 ? [older] : job.ids.map((id) => values.find((item) => item.id === id)).filter(Boolean),
        next_cursor: !pending && page === 0 && job.paginate ? "1" : null,
        query_status: pending ? "pending" : failedQuery ? "partial" : "complete", folders_checked: pending ? 0 : 2,
        folders_total: 2, errors: failedQuery ? [{ folder_id: 1, name: "Inbox" }, { folder_id: 2, name: "Archive" }] : [],
      };
    }
  } else if (/^\/api\/messages\/\d+$/.test(url.pathname)) {
    const id = Number(url.pathname.split("/").pop());
    const item = [...items, ancient, older].find((message) => message.id === id);
    if (req.method === "DELETE") { items = items.filter((message) => message.id !== id); body = { deleted: true }; }
    else { item.is_seen = true; body = { ...item, text_body: "Message body", html_body: null,
      attachments: [{ part_index: "1", filename: "test.txt" }], references: null }; }
  } else if (url.pathname.endsWith("/flags")) {
    const id = Number(url.pathname.split("/")[3]);
    const item = [...items, ancient, older].find((message) => message.id === id);
    Object.assign(item, { ...(payload.seen !== undefined ? { is_seen: payload.seen } : {}),
      ...(payload.flagged !== undefined ? { is_flagged: payload.flagged } : {}) });
    body = item;
  } else if (url.pathname.endsWith("/attachments/1")) { res.end("attachment"); return; }
  else if (/\/(reply|forward)$/.test(url.pathname)) body = { sent: true, warning: null };
  else if (url.pathname === "/api/messages") body = {
    items: url.searchParams.has("notifications_only") ? notifications : matching({
      search: url.searchParams.get("search"), unread_only: url.searchParams.has("unread_only"),
    }, items), next_cursor: null,
  };
  res.writeHead(200, { "Content-Type": "application/json" });
  res.end(JSON.stringify(body));
});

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
      window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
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

    await page.getByRole("button", { name: "Expand folders for Test mail" }).click();
    const archive = page.getByRole("button", { name: "Archive", exact: true });
    const releaseNav = hold("POST", "/api/sync/trigger?folder_id=2&navigation=true");
    await archive.click();
    await footer.getByText("Test mail · Refreshing Archive…", { exact: true }).waitFor();
    await page.getByText("Live arrival", { exact: true }).waitFor();
    releaseNav();
    await connected().waitFor();
    assert(calls.includes("POST /api/sync/trigger?folder_id=2&navigation=true"));

    activity([{ id: "background", label: "Syncing another account…", kind: "sync", account_id: 9 }]);
    let release = hold("GET", "/api/messages/1");
    await page.getByRole("button", { name: /Historical import/ }).click();
    await footer.getByText("Opening message…", { exact: true }).waitFor();
    await footer.getByText("+1 more", { exact: true }).waitFor();
    release();
    await page.getByRole("button", { name: "Reply", exact: true }).waitFor();
    activity([]);
    await connected().waitFor();

    const bodyFetches = count("GET /api/messages/1");
    const listFetches = count("GET /api/messages?account_id=1&folder_id=2");
    for (let i = 0; i < 50; i++) event("folder", { folder_id: 1 });
    await page.waitForTimeout(600);
    assert.equal(count("GET /api/messages/1"), bodyFetches, "other-folder batches never refetch the body");
    assert.equal(count("GET /api/messages?account_id=1&folder_id=2"), listFetches, "other-folder batches do not refresh this list");
    await page.getByRole("button", { name: /Live arrival/ }).click();
    await page.getByRole("heading", { name: "Live arrival", exact: true }).waitFor();
    await page.getByRole("button", { name: /Historical import/ }).click();
    await page.getByRole("heading", { name: "Historical import", exact: true }).waitFor();
    await connected().waitFor();
    assert.equal(count("GET /api/messages/1"), bodyFetches, "reopening uses the cached body");
    assert(count("POST /api/messages/1/flags") > 0, "reopening still marks the message as read");

    release = hold("GET", "/api/messages/1/attachments/1");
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
    await page.getByText("No messages match these filters.", { exact: true }).waitFor();
    assert(queryRequests.findLast((request) => request.search === "Ancient").all_folders === false);
    await page.getByRole("checkbox", { name: "Search all folders" }).check();
    await page.getByText("Ancient invoice", { exact: true }).waitFor();
    assert(queryRequests.findLast((request) => request.search === "Ancient").all_folders === true);
    assert(calls.includes("DELETE /api/mailbox-queries/" + slow.id), "superseded searches are cancelled");
    await search.fill("");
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
    release = hold("DELETE", "/api/messages/99");
    await page.getByRole("listitem").filter({ hasText: "Older mail" }).getByRole("button", { name: "Delete message" }).click();
    await footer.getByText("Deleting message…", { exact: true }).waitFor();
    release();
    await connected().waitFor();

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
    failures.add("GET /api/messages/3");
    await page.getByRole("button", { name: /Reconnect catch-up/ }).click();
    await page.getByRole("alert").filter({ hasText: "Mail server unavailable" }).waitFor();
    failures.delete("GET /api/messages/3");
    await page.getByRole("button", { name: "Retry", exact: true }).click();
    await page.getByRole("heading", { name: "Reconnect catch-up", exact: true }).waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole("button", { name: "Back to message list", exact: true }).waitFor();
    const bounds = await footer.boundingBox();
    assert(bounds && bounds.y + bounds.height <= 844 && bounds.y > 750);
    await connected().click();
    await page.getByRole("dialog", { name: "Connection status" }).waitFor();
    await page.getByRole("button", { name: "Close", exact: true }).click();
    assert.deepEqual(errors, []);
    console.log("Browser smoke passed: on-demand loading, scoped events, cached bodies/read flags, historical search/all folders, cancellation, pagination, notifications, sending, attachments, reconnects, Settings and mobile.");
  } catch (error) {
    console.error("Recent requests:", calls.slice(-25));
    console.error("Footer:", await page.locator("footer").innerText());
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
