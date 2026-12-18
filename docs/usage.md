# Use the inbox

## Browse and search

The sidebar lists active accounts and the combined inbox. Expand an account to see its folders. Select the account itself to see its included inbox folders. To choose which folders drive inbox views, total unread badges, and notifications, open **Settings → Accounts → Inbox folders**. A standard `INBOX` is included by default. Copies in more than one included folder appear separately.

Search by subject, sender, or recipient in the current view. For a broader search, choose **Search all folders** to check the selected account or all active accounts in the combined inbox. The server search includes older mail that is outside the local cache. If a folder could not be queried, results indicate that the search is incomplete. **Unread** filters the view. **Mark all as read** applies to the selected inbox or folder, including unread messages outside the cache.

Use the arrow keys to navigate the message list and Enter to open the focused message. Expand **Message details** to see full sender, recipient, and CC addresses. To load remote images in an open message, select **Load external images**. See [Privacy and storage](privacy.md) for how external content is handled.

## Compose, reply, and manage messages

- Compose with address chips, CC, BCC, and basic formatting. Replies and forwards default to the account that received the message. Replies use valid Reply-To addresses when available and fall back to From. Forwards include the original message text. The composer asks for confirmation before omitting original attachments.
- Drafts stay in memory while the editor is open. The editor asks before discarding changes and keeps the draft open during a send. Failed submissions preserve the draft. The browser can warn before leaving or reloading with changes.
- If SMTP refuses every recipient, edit the draft and try again. If it accepts some recipients, the result lists refused addresses and blocks resending that draft. Send a separate message to the refused addresses. A Sent-copy failure appears separately from delivery. Gmail and Microsoft usually save Sent copies themselves.
- Read status changes run in the current tab, in order per account. Deleting a message hides it immediately and offers a five-second **Undo** before queuing the move to Trash. If the provider lacks a safe move or has no Trash folder, the move fails. Check both folders before retrying an interrupted move. Leaving the tab after its warning discards actions that are still waiting to be sent.
- **Sign out** clears open mail, drafts, and pending actions in tabs that share the session. Changes already submitted to a provider may still complete.

## Appearance and installation

Open **Settings → Appearance** to select a light, dark, or system theme and a comfortable or compact message list. The browser remembers these settings and desktop pane widths. Drag a divider or focus it and use the left and right arrow keys. Hold Shift for larger steps and use Home or End to reach the limits. Double-click to restore the default width. Smaller screens use an accounts drawer and show the message list or reader one at a time.

On Windows, open inboxone in Edge or Chrome over HTTPS or at `http://localhost:8000` on the machine that runs it. Use the install button above **Settings** when available, or choose the browser's install action. In Edge, use **More tools → Apps → Install this site as an app**. You can pin the installed app to the taskbar. The app loads from the server each time it opens and updates without reinstalling. Plain HTTP on a LAN address does not support installation.

## New-mail notifications

Click the bell button in inboxone and grant browser notification permission. On Windows, enable operating-system notifications for the browser or installed app as well. Keep an inboxone tab or app window open, even if minimized. Suspending the browser can delay notifications. Closing all inboxone tabs and windows stops browser delivery, while the backend continues watching inboxes. Older mail loaded through browsing or search does not trigger alerts.

## Refresh and connection status

New messages arrive as the provider reports them. The background refresh runs every 15 minutes by default. Change **Automatic refresh** in Settings to a whole-minute interval from 1 to 1,440. Use **Refresh all** in the status bar to refresh all active accounts immediately.

Click the connection indicator in the status bar or Settings to see per-account health, last successful syncs, sanitized errors, retry times, and a **Retry** action. Green means active inboxes are healthy. Yellow indicates connection setup, a retry, scheduled polling, or a disconnected browser event stream. Red indicates an account or reconciliation failure awaiting recovery. The overall color reflects the worst active state.

The status bar stays visible on smaller screens and shows current work separately from connection health. It lists additional tasks in the connection dialog. Cached messages stay visible during refresh.
