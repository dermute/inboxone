# Architecture and synchronization

## Runtime

The Docker image builds a React, TypeScript, Vite, and Tailwind CSS frontend that FastAPI serves alongside its API. The frontend uses TanStack Query for cached server state and Zustand for local UI state. Settings and composer code load on first use.

The Python backend uses async SQLAlchemy with SQLite, IMAPClient for reading and synchronizing mail, and aiosmtplib for basic-auth SMTP. Outlook.com uses MSAL device-code OAuth2 for sign-in, IMAP for reading, and Microsoft Graph for sending.

Run one backend process. The API and sync supervisor share in-memory presence, event subscriptions, activity, and connection state. The browser subscribes to authenticated server-sent events at `/api/sync/events`. The response disables caching and buffering and sends a heartbeat every 15 seconds. Reverse proxies must support this long-lived response.

## Folder discovery and refresh

- Startup and scheduled refreshes discover selectable folders, including Sent, Archive, Junk, and Trash. A successful discovery removes folders from the local cache when they are gone from the provider. LIST-STATUS batches folder counters where available.
- Every included inbox folder on an active account has one persistent IMAP IDLE connection and a dedicated waiting thread. Usual mail operations use transient connections. Account edits, OAuth reconnects, folder choices, deactivation, and deletion update watchers automatically.
- IDLE changes trigger reconciliation. Connections renew every ten minutes and reconnect with jittered exponential backoff from five seconds to five minutes, acquiring fresh OAuth credentials and catching up. Unsupported IDLE and provider connection limits fall back to scheduled polling, visible in the connection dialog.
- The global refresh interval defaults to 15 minutes. Scheduled work covers inbox safety checks, polling fallback, previously opened folders, discovery, and unread counts for unopened folders. A settings change persists and takes effect without a reconnect. The legacy per-account `sync_interval_seconds` and interval environment settings are accepted for compatibility.
- Navigation shows cached mail immediately and requests a scoped refresh for a folder at least 30 seconds stale. Opening or reloading a tab loads its selected view. Returning to a tab does not trigger a sync or refetch. Requests across tabs merge into active work with at most one follow-up per account. Work yields between bounded folder passes, letting navigation prioritize the requested folder.
- Visibility leases renew every 20 seconds and expire after 60 seconds. Scheduled provider refreshes run regardless of browser visibility. After an event stream disconnect, browser mail caches poll every 60 seconds and visible pages check activity every two seconds until reconnecting.

## Metadata and live updates

The first inbox sync caches the latest 200 headers, then tracks arrivals using a separate live UID cursor. Browsing and searching fetch headers in pages of 50. Existing cached history is retained. Historical page loads do not raise new-mail events.

QRESYNC uses a resynchronizing EXAMINE with the saved UIDVALIDITY, modification sequence, and a compact known UID set. Responses update changed flags and remove VANISHED messages. Servers that reject QRESYNC fall back to CONDSTORE CHANGEDSINCE, then baseline IMAP, including per-mailbox NOMODSEQ. With a modification sequence, an unchanged folder needs only a status check. Baseline IMAP reconciles flags in rotating batches of 200.

Committed folder events are coalesced for 250 milliseconds and update affected lists and counters. Unchanged passes publish connection state alone. Ordinary folder events do not refetch the open body. The browser shows queued or running work separately from health and prioritizes actions in the current tab. IDLE waits, presence renewals, and heartbeats do not count as active work. Failed and cancelled operations clear their busy state.

Deletion uses IMAP MOVE or UIDPLUS to move only the selected mail to Trash. A provider without the required capabilities or a Trash folder returns an error. Read and unread changes are queued in the current tab and run in order per account.

## Search and message retrieval

Search shows cached matches while a cancellable IMAP query checks the chosen folders. It pages through matching headers, including uncached history. Unavailable folders produce partial-results feedback. Servers with SORT can order results by date. Otherwise, the backend queries in descending UID order and merges fetched page buffers by message date. Jobs expire after five minutes and are recreated when needed. Changing a pending search cancels its work. Unread counts and bulk read actions include uncached messages.

Bodies and attachments are fetched on demand. For messages at least 1 MiB in size identified as multipart/mixed, the reader fetches the message structure, MIME headers, and displayable text parts. It falls back to retrieving the full message if selective retrieval fails or the structure is ambiguous. Explicit attachment downloads retrieve the full message. Decoded attachment sizes may be unknown until download.

A previously opened body can be reused in browser memory. Up to 50 inactive messages are retained for up to five minutes, with a combined limit of 8,388,608 UTF-16 code units across their text and HTML bodies. Messages currently in use stay available. Reopening cached content still marks the message read.

Startup applies database migrations automatically. The cache migration added indexes, retained existing message IDs and headers, and prevented ID reuse after a mailbox reset. See [Performance measurements](../PERFORMANCE.md) for the synthetic workloads and measured costs.
