# InboxOne modernization plan

Use this roadmap to improve mail correctness, reliability, maintainability, usability and performance across multiple agent sessions. Preserve existing functionality and upgrade paths.

## Progress

| Phase | Status |
| --- | --- |
| Initial review of `7448fa6` | Complete |
| 1. Correctness, security and privacy | Complete |
| 2. Architecture and reliability | Complete |
| 3. UI and user experience | Complete |
| 4. Performance | Complete |
| Optional features | Awaiting individual requests |

Work through phases in order. Complete Phase 1 before broad refactoring or visual redesign.

### Instructions for implementing agents

- Read repository instructions and this document. Inspect the current implementation and re-establish the baseline before starting the requested phase.
- Work only on the requested phase or subset. Keep changes focused, add regression tests and update the README when behavior changes.
- Use isolated databases, fake providers and synthetic mail. Never use real accounts for automated tests.
- Check off verified tasks, update the progress table and append a session report using the template below. Leave incomplete work unchecked.
- When creating or amending commits, use Conventional Commits, retain existing author credits and add the trailer `Co-authored-by: Codex <codex@openai.com>`. Verify it before pushing.

### Architectural constraints

- Keep the single-user, self-hosted, single-container deployment with FastAPI, SQLAlchemy, SQLite, React, TypeScript, Tailwind CSS, TanStack Query and Zustand.
- Preserve existing databases, encrypted credentials and account configuration during upgrades. Store message metadata locally and fetch bodies and attachments on demand. Keep message content out of persistent caches and logs.
- Preserve IMAP IDLE, reconciliation, QRESYNC, CONDSTORE and provider fallbacks. Keep independent accounts responsive.
- Use latest stable dependencies and runtimes without version pinning. Prefer simple changes that reuse existing modules.

### Review baseline

At `7448fa6`, 89 backend tests passed. Ruff, TypeScript and the production frontend build passed. The main JavaScript bundle measured 638 KB minified and 198 KB gzipped. Browser verification was pending. These are historical results. Record fresh results for each implementation session.

## Phase 1 — Correctness, security and privacy

### 1.1 Safe message deletion

Start with `backend/app/api/routes_messages.py` and `backend/app/services/imap_client.py`.

- [x] Route single and batch deletion through shared logic. Check account ownership, folder, UIDVALIDITY and UID presence before mutation.
- [x] Prefer IMAP MOVE, then UID-scoped expunge with UIDPLUS. Prevent unrelated expunges on older servers. Fail safely when scope cannot be guaranteed.
- [x] Reconcile source and Trash after partial failures. Preserve frontend undo and per-message batch outcomes.
- [x] Test stale UIDs, changed UIDVALIDITY, unrelated messages already marked deleted, missing Trash, failures after copying and cancellation during undo. Verify unrelated mail survives both endpoints.

### 1.2 SMTP delivery correctness

- [x] Inspect recipient refusals returned by `aiosmtplib.send()` in the SMTP service. Distinguish complete acceptance, partial acceptance and complete refusal.
- [x] Extend reply and forward responses with rejected recipients while retaining the existing `sent` and `warning` fields. Distinguish server acceptance from final delivery.
- [x] Show rejected recipients in the composer. Prevent accidental resubmission to accepted recipients. Keep the draft editable on complete failure.
- [x] Preserve Sent-copy handling and duplicate prevention. Test mixed refusals together with a Sent-folder write failure and verify both outcomes are visible.

### 1.3 Account identity and mailbox isolation

- [x] Distinguish password or token renewal from changes to the IMAP host or username. Check Microsoft identity during OAuth reconnect before saving credentials.
- [x] Require explicit confirmation for mailbox replacement. On cancellation, retain the previous mailbox and credentials unchanged.
- [x] Stop affected watchers, jobs and queued operations before replacement. Prevent old work from changing the replacement account.
- [x] Clear obsolete local folders, messages and sync cursors during confirmed replacement. Invalidate frontend caches and selections, then restart discovery and sync. Leave provider mail intact.
- [x] Test matching UIDVALIDITY and overlapping UIDs across different mailboxes, password-only edits, OAuth identity mismatch and replacement during sync.

### 1.4 Static file serving

- [x] Replace the custom file lookup in `backend/app/main.py` with directory-contained static serving and a fixed SPA entry point.
- [x] Preserve browser navigation, icons, assets and the web manifest. Return API errors for unknown API routes.
- [x] Test asset containment, SPA deep links, missing assets and API 404 responses against the packaged frontend.

### 1.5 Session management

- [x] Add persistent session versioning with an Alembic migration. Increment the version on password reset and invalidate older sessions, including live event streams.
- [x] Move blocking password hashing and verification off the async event loop.
- [x] Provide visible logout on desktop and mobile. Handle session expiry consistently, stop live connections and pending work, clear cached mail, accounts, selections and compose state, then show login.
- [x] Test password reset with multiple active sessions, logout, expiry and re-login. Verify no prior session content remains visible.

### 1.6 Email rendering and privacy

- [x] Keep the sandboxed reading frame. Block automatic external requests, including images and CSS resources, by default.
- [x] Add a per-message **Load external images** action and safe external link handling. Preserve readability in both themes.
- [x] Escape plain text and sender information consistently in replies and forwards. Prevent quoted content from loading external resources in the composer.
- [x] Use browser request interception to verify zero automatic third-party requests when reading, replying or forwarding. Verify image permission stays with the selected message.

### 1.7 Reply and attachment handling

- [x] Parse Reply-To and expose valid addresses in message details. Prefer them when replying and fall back to From when absent or invalid.
- [x] Encode international download filenames correctly. Support missing names and special characters while preserving attachment bytes and media types.
- [x] Warn before forwarding when original attachments will be omitted.
- [x] Test distinct From and Reply-To headers, malformed addresses, unnamed attachments and Unicode filenames such as `請求書.pdf`.

**Phase gate** — Run the verification checklist below. Confirm upgrade safety and browser coverage of login, logout, reading, replying, forwarding and deletion. Document privacy and behavior changes.

## Phase 2 — Architecture and reliability

### 2.1 Backend service boundaries

- [x] Keep HTTP validation and response mapping in routes. Move shared mailbox mutations, message retrieval, attachment handling and outgoing orchestration into reusable services.
- [x] Keep protocol-specific behavior in IMAP, SMTP and Graph integrations. Standardize service errors and remove duplicate mutation paths.
- [x] Preserve public API compatibility and the safeguards established in Phase 1. Avoid wrapper classes with no distinct responsibility.

### 2.2 Connection and concurrency management

- [x] Provide a shared account coordination interface. Remove direct access to private worker locks from routes and search services.
- [x] Document lock ownership and acquisition order for sync, search, replacement and mutations. Keep independent accounts parallel.
- [x] Audit blocking operations, cancellation and connection cleanup. Test removal during active work, provider timeouts and lock release after failures.

### 2.3 Frontend state management

| Responsibility | Owner |
| --- | --- |
| Server account and message data | TanStack Query |
| Pending actions, optimistic changes and undo | Mail queue |
| Selected account, folder and message | UI store |
| Visible messages and counts | Derived selectors |
| Refresh and invalidation | Live event handling |

- [x] Extract pure projection functions from `frontend/src/store/mailQueue.ts`. Separate queue execution from cache reconciliation.
- [x] Centralize query keys and invalidation rules. Remove duplicate state while preserving immediate feedback, batching and undo.
- [x] Test rapid read/unread toggles, delete and undo, failed batches, interleaved server events and concurrent accounts. Verify counts converge without double application.

### 2.4 Search and filtering

- [x] Align cached and remote filtering, including all-folder searches, active accounts and explicit folder selection.
- [x] Preserve cancellation and expired-query recovery. Identify incomplete results and retain cached matches from unavailable folders.
- [x] Label bulk-action scope and disable **Mark all as read** during an active search.
- [x] Test pagination across accounts and folders, offline fallback, partial provider failure and stale search responses.

### 2.5 Latest stable dependency and runtime policy

- [x] Use floating stable Python and Node.js Docker images. Resolve current stable frontend and backend packages without exact pins, restrictive upper bounds or dependency lockfiles.
- [x] Remove the existing frontend lockfile. Update Docker COPY instructions, replace `npm ci` with fresh installation and configure npm to avoid regenerating the lockfile. Align local development, Docker and CI.
- [x] Remove unused dependencies after checking usage. Update code and configuration for current stable releases, including any changes to private IMAPClient interfaces used in `imap_sync.py`.
- [x] Document the policy in the README. Address incompatibilities in code and tests. Obtain explicit user approval for exceptions.

### 2.6 Continuous integration

- [x] Run backend tests, Ruff, frontend tests, TypeScript, production build and fake-API browser checks on pull requests and pushes to main.
- [x] Build and validate the Docker image. Gate publication on successful checks and retain the existing `latest` deployment workflow on main.
- [x] Schedule fresh compatibility builds to catch upstream changes. Ensure cached layers cannot hide dependency updates in these checks. Keep scheduled checks separate from publication.

**Phase gate** — Verify clean builds with freshly resolved stable packages, shared mutation and locking behavior, consistent search results and automated projection tests. Confirm failed checks block publication.

## Phase 3 — UI and user experience

### 3.1 Visual system and layout

- [x] Preserve the three-pane desktop layout, account colors, mobile drawer and single-pane mobile navigation.
- [x] Simplify translucent surfaces, animation, blur and decorative effects. Use consistent color, spacing, typography, borders and radii. Aim for 12–16 px radii on major panels.
- [x] Add resizable sidebar and list widths, locally remembered layout preferences and comfortable or compact density.
- [x] Verify light, dark and system themes, contrast, keyboard focus, reduced motion and smaller desktop layouts.

### 3.2 Message list and reading pane

- [x] Distinguish selected, read and unread rows. Improve account identification in combined views and remove empty snippet placeholders.
- [x] Clarify search, filtering, empty, loading, incomplete and failure states. Keep actions accessible by keyboard and touch. Preserve scroll position across refresh and navigation.
- [x] Add collapsible sender and recipient metadata, including CC. Handle long subjects and addresses.
- [x] Group reading actions consistently, integrate privacy controls and improve attachment names and sizes. Preserve reading space on mobile.

### 3.3 Composer

- [x] Add recipient validation, address chips, BCC and basic TipTap formatting. Make the sending account clear.
- [x] Protect dirty drafts during navigation and reload using in-memory state and discard warnings. Do not persist message bodies without explicit approval.
- [x] Preserve draft content until submission results are known. Test pending, partial acceptance and complete failure states.

**Phase gate** — Extend browser regressions and inspect realistic synthetic mail at 1920×1080, 1366×768, 1024×768, 768×1024, 390×844 and 320×568. Cover both themes, keyboard and touch, long headers, empty and large mailboxes, offline operation and provider errors.

## Phase 4 — Performance

### 4.1 Benchmark first

- [x] Generate reproducible synthetic mailboxes of 1,000, 10,000, 50,000 and 100,000 messages.
- [x] Record sync duration, peak memory, database growth, search and pagination latency, and time to open mail with large attachments.
- [x] Measure frontend rendering, scrolling and bundle size. Record environment, dataset and procedure for repeatable comparisons.

### 4.2 Optimize measured bottlenecks

- [x] Evaluate full UID enumeration, search snapshot memory, query plans, indexes, repeated queries and transaction counts.
- [x] Evaluate selective MIME retrieval to avoid downloading large attachments for body display. Preserve provider fallbacks.
- [x] Lazy-load settings and the composer. Evaluate list virtualization, rerenders, in-memory body cache limits, query expiration and background refresh.
- [x] Repeat benchmarks under equivalent conditions. Document improvements, tradeoffs and changes deferred for lack of measured benefit.

**Phase gate** — Report before-and-after measurements. Recheck synchronization correctness, provider compatibility, privacy and storage guarantees.

### Optional backlog — separate request required for each feature

- [ ] Standalone new-message composition
- [ ] Reply All
- [ ] Outgoing attachments
- [ ] Forward original attachments
- [ ] Multi-message selection and bulk actions
- [ ] Move messages between folders
- [ ] Archive functionality
- [ ] Additional keyboard shortcuts
- [ ] Gmail OAuth support

## Verification and handover

Run relevant checks during implementation and the full applicable suite at each phase gate. Update commands when tooling changes.

```bash
(cd backend && python -m pytest -q && ruff check .)
(cd frontend && npm test && npm run typecheck && npm run build)
(cd frontend && npx playwright-core install chromium && npm run test:browser)
docker build --pull --no-cache -f docker/Dockerfile -t inboxone:verified .
bash docker/verify-image.sh inboxone:verified
```

The browser script needs the production build, Playwright and Chromium. See README verification instructions for `PLAYWRIGHT_MODULE` and `CHROMIUM_PATH`. Use the fake API and synthetic mail.

- [x] Verify Alembic on a clean database and on a disposable prior-version fixture. Check configuration, metadata, foreign keys and cleanup of obsolete records.
- [x] Build the Docker image from a clean environment. Verify startup, migrations, public assets, SPA routing, login, fake-provider sync and graceful shutdown.
- [x] Update documentation, checkboxes and phase status. Report skipped checks and concrete blockers separately from passes.

### Session report template

Copy this section for each handoff.

- Date, starting revision and phase
- Completed tasks and behavior changes
- Architectural decisions and deviations
- Checks run and results
- Remaining limitations and skipped checks
- Next unfinished task

## Session report — 2026-12-17

- Started from `7448fa6` and completed Phase 1 only. The baseline passed 89 backend tests, Ruff, TypeScript, Vite and the existing Chromium regression.
- Single and batch deletes now share UID validation, scoped removal and reconciliation. SMTP reports refusals separately from Sent-copy warnings. Confirmed mailbox replacement drains affected work and isolates cached IDs. Microsoft reconnect checks the existing principal, tenant and username.
- Migrations 0007 and 0008 add session and mailbox versions and prevent folder ID reuse. Reset revokes active sessions and event streams. Logout and expiry clear pending actions and load a fresh login document. Static serving is contained and SPA routes are explicit.
- The reader rebuilds safe HTML inside a sandbox. External images require per-message consent. Sender CSS is discarded, so complex layouts may look simpler. Quoted mail cannot fetch remote images. Reply-To, Unicode downloads and omitted attachment warnings are covered.
- Final checks passed with 119 backend tests, Ruff, TypeScript, Vite, the full fake-API Chromium script and git diff whitespace checks. The main bundle measured 645.17 kB minified and 200.01 kB gzipped. The existing bundle warning remains. A large-mailbox test timed out during the concurrent container build and passed in the full sequential rerun.
- Verified fixture upgrades, retained metadata and configuration, foreign keys and cascade cleanup. Built a clean image with the Docker CLI backed by Podman. A disposable network-isolated container passed fresh migrations, startup, public assets, SPA and API routing, login, fake-provider sync and graceful shutdown.
- No required checks skipped. Used synthetic data and fake providers throughout. Browser tests used Chromium with temporary runtime libraries. No real mail accounts or deployment changes.
- Next unfinished task is Phase 2.1, pending a separate request.

## Phase 2 session report — 2026-12-17

- Started from `348ca7d` and completed Phase 2. The archived baseline passed 119 backend tests, Ruff, TypeScript, Vite and the full synthetic Chromium suite.
- Moved message reads, mailbox mutations and outgoing mail orchestration into services. Shared account coordination covers replacement, removal, sync, search and mutations while independent accounts can proceed in parallel. Tests cover provider timeouts, cancellation cleanup, mutation conflicts and atomic flag responses.
- Centralized query keys and invalidation. Separated optimistic projection, operation execution and cache reconciliation. Tests cover rapid toggles, independent overlapping undo, failed batches, interleaved count events and concurrent accounts.
- Aligned local and remote search scope, retained cached results for unavailable folders, and kept cancellation and expired-query recovery. Scoped bulk actions and disabled folder-wide mark-as-read during search. Verified offline and partial provider failures and pagination across accounts and folders with 144 unique synthetic hits. Servers without SORT retain the documented UID-order fallback.
- Resolved stable packages in clean environments without tracked lockfiles or exact package pins. Migrated Tailwind, TypeScript and backend test tooling for current releases. Verified QRESYNC, CONDSTORE and LIST-STATUS against IMAPClient 4.3.0 and added coverage for unsolicited FETCH responses outside the requested UID range.
- The final clean image built successfully. All 124 backend tests passed under Python 3.15.3 in an isolated container, with Ruff and pip check passing. The migration tests exercised a prior-version fixture. The production image passed startup, fresh migration to revision 0008, static asset and SPA routing, login, fake-provider sync and graceful shutdown. Four Node tests, TypeScript, Vite and the full fake-API Chromium suite also passed.
- The production JavaScript bundle grew from 645.17 kB to 829.57 kB minified and from 200.01 kB to 260.22 kB gzipped. Vite still reports the chunk size warning. Bundle attribution and optimization are deferred to Phase 4.
- The workflow passed local actionlint and checks for its triggers, permissions, fresh image builds and publication prerequisites. Pull requests and weekly runs are configured for verification. A successful main push publishes the tested image after all jobs pass. Hosted execution and publication were not exercised in this session. All runtime checks used synthetic data and fake providers.
- The next unfinished task is Phase 3.1, pending a separate request.

## Phase 3 session report — 2026-12-17

- Started from `db9e4f2`. The archived baseline passed 124 backend tests, Ruff, dependency checks, four Node tests, TypeScript, Vite and the synthetic Chromium suite.
- Retained the desktop three-pane layout and the mobile drawer. Added pointer and keyboard resizing for the accounts and message list panes, solid surfaces, local width and density preferences, and light, dark and system theme controls.
- Updated the message list and reader for mailbox scope, account labels, offline and incomplete results, scroll restoration, touch actions, recipient details and attachment names and sizes.
- Added validated address chips and BCC, basic TipTap formatting and sending-account details. Drafts remain in memory. The editor protects edits during discard, reload and pending submission, keeps drafts on failure and reports partial acceptance.
- The production Chromium viewport checks passed at 1920×1080, 1366×768, 1024×768, 768×1024, 390×844 and 320×568 in both themes. The checks cover the drawer, mobile Back focus, width and density persistence, system theme changes, text contrast and reduced motion. Reviewed the inbox, reader, drawer and Settings screenshots from the synthetic mailbox. Set `INBOX_SCREENSHOTS` to save a new set.
- The backend verification passed 125 tests and Ruff, including a test that BCC addresses reach the SMTP envelope and stay out of transmitted MIME. The 50,000-message fixture timed out during an overlapping duplicate test run. It passed in the full verification run and in isolated rechecks.
- The frontend passed seven Node tests, TypeScript, the Vite production build and the full synthetic Chromium suite. The reader and composer regressions cover offline mail, provider errors, pending submission, partial acceptance and full failure. The production JavaScript bundle is 843.95 kB minified and 264.59 kB gzipped. The Vite bundle size warning remains.
- The clean image built with freshly resolved Alpine bases and dependencies. Its JavaScript and CSS asset hashes matched the Chromium-tested build. The network-isolated container passed startup, fresh migration to revision 0008, static assets, SPA and API routing, login, fake-provider sync and graceful shutdown.
- The Phase 3 gate is complete. All mail and provider checks used synthetic data. The next unfinished task is Phase 4.1, pending a separate request.

## Phase 4 session report — 2026-12-18

- Preserved the completed Phase 3 work as `2820667`. The [performance report](PERFORMANCE.md) includes benchmarks, environment, commands, limitations and before-and-after measurements for all four sizes.
- Limited initial UID enumeration and steady reconciliation, packed remote UID snapshots, removed a repeated header query, streamed offline sort keys and used the existing date index for deep pagination. Basic IMAP still checks all UIDs when deletions are possible.
- Added selective IMAP retrieval for large multipart messages with a full-fetch fallback. Message bodies and attachments remain transient. No database or credential migration was needed.
- Deferred Settings and composer downloads, limited inactive browser bodies and reduced row rerenders. Kept the existing refresh policy and deferred virtualization. First paint and scroll timing varied across runs.
- The five-account baseline test failed during concurrent workloads and passed in isolation. After updating the attachment fixture to mock the provider connection, all 136 backend tests passed, including upgrade, synchronization, provider fallback and attachment checks. Ruff, eight frontend tests, TypeScript, Vite and the full synthetic Chromium suite passed, including deferred feature download failures.
- The clean container passed network-isolated startup, migrations, routing, authentication, static assets, fake-provider sync and graceful shutdown. The full Chromium suite also passed against the packaged assets. No real mail or provider accounts were used. The optional backlog remains separate.
