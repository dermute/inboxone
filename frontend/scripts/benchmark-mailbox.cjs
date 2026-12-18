/* Run against a production build: npm run build && npm run benchmark:mailbox */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const zlib = require("node:zlib");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright-core");

const root = path.resolve(process.env.INBOX_BENCH_DIST || "dist");
const sizes = [1_000, 10_000, 50_000, 100_000];
const repetitions = Number(process.env.INBOX_BENCH_RUNS || 3);
const maxRows = 2_000;
const pageSize = 50;
const frames = 120;
const date = Date.UTC(2025, 0, 1);
const accounts = [{ id: 1, mailbox_revision: 0, name: "Synthetic account", color: "#4f46e5",
  is_active: true, folders: [{ id: 1, imap_path: "INBOX", display_name: "Inbox", is_inbox: true,
    history_complete: true, unread_count: 0 }] }];
const status = { health: "green", refresh_seconds: 900, accounts: [] };
const appFiles = new Map();
const javascript = {};
for (const name of fs.readdirSync(path.join(root, "assets"))) {
  const data = fs.readFileSync(path.join(root, "assets", name));
  appFiles.set(`/assets/${name}`, data);
  if (name.endsWith(".js")) javascript[name] = { bytes: data.length, gzip: zlib.gzipSync(data).length };
}
const index = fs.readFileSync(path.join(root, "index.html"));

function message(offset, size) {
  const id = size - offset;
  return { id, account_id: 1, account_color: accounts[0].color, account_name: accounts[0].name,
    folder_id: 1, subject: `Synthetic message ${id}: Project ${id % 75} status and follow-up`,
    from_name: `Sender ${id % 400}`, from_addr: `sender${id % 400}@example.test`,
    to_addrs: ["benchmark@example.test"], cc_addrs: [], date_sent: new Date(date - offset * 3_600_000).toISOString(),
    is_seen: true, is_flagged: id % 29 === 0, is_answered: id % 11 === 0, has_attachments: id % 17 === 0,
    snippet: id % 13 ? "Synthetic parcel update, meeting notes, and project planning details for the coming week." : null };
}

function mailboxPage(offset, size) {
  const length = Math.min(pageSize, size - offset);
  return { items: Array.from({ length }, (_, i) => message(offset + i, size)),
    next_cursor: offset + length < size ? String(offset + length) : null };
}

const server = http.createServer((request, response) => {
  const url = new URL(request.url, "http://localhost");
  const pathname = url.pathname;
  const size = Number(request.headers["x-benchmark-size"]);
  let body;
  if (pathname === "/api/sync/events") {
    response.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" });
    response.write(`data: ${JSON.stringify({ type: "snapshot", status, items: [] })}\n\n`);
    return;
  }
  if (pathname === "/api/auth/me") body = { authenticated: true };
  else if (pathname === "/api/accounts") body = accounts;
  else if (pathname === "/api/settings") body = { sync_interval_seconds: 900 };
  else if (pathname === "/api/sync/activity") body = { items: [] };
  else if (pathname === "/api/sync/connections") body = status;
  else if (pathname === "/api/sync/presence") body = {};
  else if (pathname === "/api/messages") body = url.searchParams.has("notifications_only") ?
    { items: [], next_cursor: null } : mailboxPage(Number(url.searchParams.get("cursor")), size);
  else if (pathname === "/api/mailbox-queries") body = { id: "benchmark" };
  else if (pathname === "/api/mailbox-queries/benchmark") body = {
    ...mailboxPage(Number(url.searchParams.get("page")), size), query_status: "complete", folders_checked: 1, folders_total: 1,
  };
  if (body !== undefined) {
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify(body));
    return;
  }
  const data = appFiles.get(pathname);
  if (data) {
    response.writeHead(200, { "Content-Type": pathname.endsWith(".js") ? "text/javascript" : "text/css" });
    response.end(data);
  } else if (pathname === "/inbox") {
    response.writeHead(200, { "Content-Type": "text/html" });
    response.end(index);
  } else {
    response.writeHead(404);
    response.end();
  }
});

function percentile(values, proportion) {
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.ceil(sorted.length * proportion) - 1];
}

async function run(browser, url, size) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-US",
    timezoneId: "UTC", reducedMotion: "reduce", serviceWorkers: "block",
    extraHTTPHeaders: { "x-benchmark-size": String(size) } });
  try {
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.addInitScript(() => {
      const observer = new MutationObserver(() => {
        if (document.querySelector("[data-msg-row]")) {
          observer.disconnect();
          requestAnimationFrame(() => requestAnimationFrame(() => {
            window.firstRowsPaint = performance.now();
          }));
        }
      });
      observer.observe(document, { childList: true, subtree: true });
    });
    const snapshot = page.waitForResponse((response) =>
      new URL(response.url()).pathname === "/api/mailbox-queries/benchmark" && response.ok());
    await page.goto(`${url}/inbox`);
    await snapshot;
    await page.waitForFunction(() => window.firstRowsPaint &&
      document.querySelectorAll("[data-msg-row]").length >= 50 &&
      !document.querySelector('[aria-label="Mailbox updates"]').textContent.trim());
    const cold = await page.evaluate(() => ({ ms: window.firstRowsPaint,
      scripts: performance.getEntriesByType("resource").map(({ name }) => new URL(name).pathname)
        .filter((name) => name.endsWith(".js")).map((name) => name.split("/").at(-1)) }));
    const targetRows = Math.min(maxRows, size);
    const pagination = await page.evaluate(async ({ size, targetRows, pageSize }) => {
      const list = document.querySelector('[aria-label="Messages"]');
      const fetchTimes = [];
      for (let loaded = pageSize; loaded < targetRows; loaded += pageSize) {
        const start = performance.now();
        const id = size - loaded - pageSize + 1;
        list.scrollTop = list.scrollHeight;
        while (!list.querySelector(`[data-msg-row="${id}"]`)) {
          if (performance.now() - start > 20_000) throw new Error(`Timed out loading message ${id}`);
          await new Promise(requestAnimationFrame);
        }
        fetchTimes.push(performance.now() - start);
      }
      return fetchTimes;
    }, { size, targetRows, pageSize });
    const scroll = await page.evaluate(async ({ frames }) => {
      const list = document.querySelector('[aria-label="Messages"]');
      // Scroll within the populated region so frame metrics exclude network pagination.
      list.scrollTop = 0;
      const interval = [];
      let previous = await new Promise(requestAnimationFrame);
      for (let frame = 0; frame < frames; frame++) {
        list.scrollTop += 192;
        const time = await new Promise(requestAnimationFrame);
        interval.push(time - previous);
        previous = time;
      }
      const rowsInDom = list.querySelectorAll("[data-msg-row]").length;
      const focusStart = performance.now();
      list.querySelector("[data-msg-row]").focus();
      // Simulate roving focus across 10 loaded rows and give each update a frame.
      for (let row = 0; row < 10; row++) {
        document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
        await new Promise(requestAnimationFrame);
      }
      return { interval, rowsInDom, focusMs: (performance.now() - focusStart) / 10 };
    }, { frames });
    assert.deepEqual(errors, []);
    return { firstRowsMs: cold.ms, initialJsBytes: cold.scripts.reduce((sum, name) => sum + javascript[name].bytes, 0),
      initialJsGzip: cold.scripts.reduce((sum, name) => sum + javascript[name].gzip, 0), loadedRows: targetRows,
      rowsInDom: scroll.rowsInDom, paginationMedianMs: percentile(pagination, .5), paginationP95Ms: percentile(pagination, .95),
      scrollFrameP95Ms: percentile(scroll.interval, .95), scrollFramesOver25Ms: scroll.interval.filter((time) => time > 25).length,
      focusStepMs: scroll.focusMs };
  } finally {
    await context.close();
  }
}

async function main() {
  assert(Number.isInteger(repetitions) && repetitions > 0);
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH, args: ["--no-sandbox"] });
  try {
    await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
    const url = `http://127.0.0.1:${server.address().port}`;
    const environment = { node: process.version, browser: browser.version(), os: `${os.platform()} ${os.release()}`,
      architecture: os.arch(), cpu: os.cpus()[0].model, logicalCpus: os.availableParallelism(),
      viewport: "1440x900", pageSize, maxRows, repetitions, frames };
    console.log(JSON.stringify({ environment, javascript }));
    for (const size of sizes) {
      const samples = [];
      for (let repetition = 0; repetition < repetitions; repetition++) samples.push(await run(browser, url, size));
      const medians = Object.fromEntries(Object.keys(samples[0]).map((key) =>
        [key, Number(percentile(samples.map((sample) => sample[key]), .5).toFixed(2))]));
      console.log(JSON.stringify({ size, medians, samples }));
    }
  } finally {
    await browser.close();
    server.close();
  }
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
