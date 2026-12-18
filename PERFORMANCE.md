# inboxone performance measurements

These tests use generated messages, disposable databases and fake providers.
They measure application work on one host. Real providers add network latency,
server search costs and rate limits.

## Reproducing the comparison

Use the development dependencies and Chromium setup from the [verification
guide](docs/development.md#verification). Run each workload separately on an idle host.
For the baseline, export commit `2820667` into a separate directory, copy the
benchmark scripts into the same relative paths and use the same dependencies.
Build each frontend separately. No production configuration or mail is needed.

```bash
(cd backend && PYTHONPATH=. python scripts/benchmark_mailboxes.py)
(cd backend && PYTHONPATH=. python scripts/benchmark_large_attachment.py)
(cd frontend && npm run build && INBOX_BENCH_RUNS=1 node scripts/benchmark-mailbox.cjs)
```

Measured on Linux 6.12, ARM64 Neoverse N1, one available logical CPU, Python
3.12.16, SQLite 3.46.1, SQLAlchemy 2.1.10, IMAPClient 4.3.0, Node 26.15.0 and
Chromium 160.0.8195.19. Each pair below shows baseline → Phase 4. Times are
milliseconds. Small differences are sensitive to host load.

## Mailbox workloads

The fake IMAP mailbox skips every third UID. The initial sync imports the latest
200 headers. The harness then seeds the remaining metadata directly, measures
a steady sync, removes an old message and delivers a replacement. Seeding time
is separate from sync time. Searches match approximately 5% of subjects or scan
for a missing term. Each page contains up to 50 messages. The deep cursor is
about 90% through the sorted mailbox. Offline measurements simulate a provider
that fails immediately.

Each size runs in three fresh processes. Times are medians, peak resident memory
is the maximum across those trials and the database size includes the seeded
metadata. A separate trial uses Python allocation tracing per operation. This
avoids counting the tracer itself in the timed runs. The script also emits SQL
and commit counts, provider call counts and SQLite query plans.

| Messages | Initial sync | Steady sync | Changed sync | Offline first page | Offline next page |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 318.72 → 330.82 | 29.39 → 31.01 | 38.82 → 39.23 | 35.27 → 21.65 | 5.79 → 5.63 |
| 10,000 | 309.99 → 324.49 | 42.51 → 30.75 | 61.9 → 62.82 | 323.32 → 84.42 | 5.87 → 5.75 |
| 50,000 | 662.27 → 322.12 | 112.39 → 33.46 | 152.99 → 148.23 | 1,785.26 → 371.2 | 5.49 → 5.94 |
| 100,000 | 444.43 → 319.55 | 176.06 → 38.55 | 273.35 → 271.93 | 3,366.76 → 796.77 | 5.72 → 7.5 |

| Messages | Server search | Server first page | Server next page | Deep cached page | Cached search miss |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 28.58 → 27.32 | 20.72 → 20.25 | 16.52 → 11.35 | 7.21 → 7.13 | 5.85 → 8.59 |
| 10,000 | 28.55 → 29.91 | 23.49 → 24.46 | 13.9 → 16.37 | 9.63 → 7.47 | 29.6 → 28.66 |
| 50,000 | 28.38 → 28.83 | 34.38 → 34.27 | 14.61 → 11.27 | 18.24 → 10.83 | 122.21 → 122.59 |
| 100,000 | 27.67 → 29.27 | 51.05 → 47.78 | 15.29 → 14.76 | 50.27 → 8.53 | 289.09 → 246.23 |

| Messages | Process peak MiB | Initial database bytes | Seeded database bytes |
| ---: | ---: | ---: | ---: |
| 1,000 | 91.7 → 89.4 | 110,592 → 110,592 | 389,120 → 389,120 |
| 10,000 | 115.0 → 95.4 | 110,592 → 110,592 | 3,346,432 → 3,346,432 |
| 50,000 | 219.6 → 102.4 | 110,592 → 110,592 | 17,068,032 → 17,068,032 |
| 100,000 | 346.7 → 115.6 | 110,592 → 110,592 | 34,594,816 → 34,594,816 |

At 100,000 messages the initial UID response shrank from 100,000 to 267.
Steady sync peaked at 0.60 MB of traced allocations, down from 16.94 MB.
Changed sync remained about 272 ms and traced allocations rose from 19.40 to
20.94 MB. The remote listing retained 0.52 MB after the first page, down from
4.12 MB. Offline first-page peak allocations fell from 252.88 to 16.19 MB.
The first and subsequent remote pages used 8 and 5 SQL statements, down from
9 and 6. Commit counts stayed at 5 and 3. Database growth was unchanged.

The initial sync tries the newest 400 UID values and keeps 200 matching
headers. Sparse or unsupported ranges fall back to a full search. The basic
IMAP steady pass reads up to 201 cached UIDs for a 200-message flag batch.
Changes that may include expunges still require a complete snapshot on basic
IMAP. QRESYNC retains the known set for VANISHED processing.

Remote jobs store unsigned 32-bit UIDs and reuse the rows returned by header
caching. Offline queries stream IDs, folder IDs and dates in batches of 500.
Retaining the sort keys keeps page membership stable if flags change during
navigation. It still consumes memory proportional to the matching messages.

The existing folder/date/ID index supports seeking to a dated cursor. Undated
messages are fetched separately only when the dated query needs to fill a page
or check for another row. No schema migration was needed. Substring searches
still scan candidate envelopes. A text index would add storage and require
matching existing substring and address semantics. No transaction boundaries
were removed across network calls.

## Opening attachments

The loopback IMAP fixture sends a short text part and a Base64 file. The timer
includes the connection, fetch and MIME parsing. Payload sizes exclude protocol
framing. The fixture measures opening a message, independently of mailbox size.
It excludes a subsequent explicit attachment download.

| File size | FETCH payload bytes | Median open time |
| ---: | ---: | ---: |
| 100 KiB | 140,559 → 140,559 | 11.366 → 12.183 |
| 4 MiB | 5,740,007 → 618 | 297.294 → 10.165 |
| 25 MiB | 35,872,769 → 619 | 1,930.848 → 5.943 |

Each time is the median of seven opens after one warm-up. The 100 KiB control
still uses a single full fetch. The larger cases use three FETCH commands
instead of one. Two extra round trips can matter on slow networks. The reader
falls back to a full fetch if a provider rejects selective requests or returns
inconsistent parts. An encoded part's decoded size can be unknown until download.
Use `--legacy` with the attachment script for a full-fetch control on the current
checkout.

## Browser workloads

The production browser fixture serves synthetic API pages on demand. A fresh
browser context opens each mailbox. The first render ends two animation frames
after rows appear. The scrolling test advances 192 pixels per frame for 120
frames inside the loaded region. Keyboard timing covers ten ArrowDown steps.

Only the first 1,000 or 2,000 rows are paged in. The larger cases exercise the
same loaded row count against different mailbox totals. Each size has one baseline run
and two Phase 4 runs at 1440 × 900, separated by a slash. Treat timing differences as directional. The script
defaults to three runs for follow-up measurements.

| Messages | First rows | Median next page | Scroll frame p95 | Focus step |
| ---: | ---: | ---: | ---: | ---: |
| 1,000 | 532.6 → 999.2 / 599 | 348.5 → 159 / 148.2 | 16.7 → 50 / 16.8 | 269.29 → 31.68 / 45.69 |
| 10,000 | 464.7 → 857.7 / 517.8 | 563.4 → 236.9 / 205 | 33.4 → 83.4 / 33.4 | 504.76 → 94.09 / 44.6 |
| 50,000 | 487.5 → 544.5 / 421 | 627.9 → 206.9 / 166.7 | 100 → 66.6 / 33.4 | 878.9 → 44.19 / 46.64 |
| 100,000 | 572.5 → 402.5 / 451.5 | 716.5 → 178.2 / 156.4 | 66.7 → 83.4 / 66.7 | 758.07 → 66.52 / 52.73 |

Both Phase 4 trials improved pagination and keyboard traversal across all sizes.
First render and scroll frame timings varied. The first optimized trial was
especially slow at the two smaller sizes. These samples do not demonstrate
a consistent speedup for first paint or scrolling.

The initial JavaScript fell from 843,956 to 414,285 bytes (261,902 to 128,997
with Node gzip). Loading both deferred features brings the total to 847,831
bytes (264,701 compressed). The composer accounts for 413,918 bytes and
Settings for 19,628. The benefit is concentrated at startup. The first visit
to either feature now needs an extra request. A failed download leaves a way
back to the inbox. The separate clean container build with freshly resolved
dependencies produced a 421.20 kB initial chunk (132.40 kB with Vite gzip).
The comparison above uses identical local dependencies for both revisions.

Stable callbacks, memoized rows, shared date formatters and direct sibling
navigation reduce repeated work. Virtualization remains deferred. It would
require handling variable row heights, keyboard focus and scroll restoration
when items leave the DOM. All loaded rows remain mounted, so very long sessions
can still incur layout and memory costs.

### Memory and refresh

Opening 100 synthetic messages with 524,288 HTML code units each retained
52,428,800 inactive code units before the change and 8,388,608 afterward (16
messages). These are string lengths, not process memory. The regression in
`frontend/scripts/mail-state.test.mjs` also covers an oversized active message,
session cleanup and a 50-entry ceiling for smaller messages. The upper bound
trades offline access to older messages for predictable retention. Content stays
in browser memory only.

The five-minute inactive query lifetime remains in place. Pending server pages
poll at 750 ms and stop when ready. Live events already target affected scopes,
and focus refetching is disabled. No refresh interval changes were justified.
