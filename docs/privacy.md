# Privacy and storage

inboxone runs on your server and communicates directly with your mail providers. Its local SQLite database holds account configuration, the app password hash, encrypted IMAP/SMTP credentials and Microsoft OAuth tokens, sync state, and message metadata such as subject, addresses, date, flags, folder, and size. Credentials are decrypted in memory when needed. Protect the database and `ENCRYPTION_KEY` together.

Opening a message or downloading an attachment fetches it from the mail provider. inboxone does not persist bodies or attachments to disk. The browser can reuse recently opened bodies from memory during the session. An attachment you download is saved by your browser as usual.

The sandboxed message reader preserves common layout and text styles while blocking scripts, embedded documents, external stylesheets and CSS images. **Load external images** permits image requests for the open message until you switch away. Image hosts can see your IP address and may track opens. HTTP and HTTPS links open in a separate tab without a referrer. Replies and forwards omit remote images and sender styles.

The web UI uses one app-wide password. Run the application for a single user on a private network. For remote access, use a trusted VPN or a reverse proxy with independent authentication. Optional MCP clients have separate bearer access and may store or process any mail you share with them. Review the [MCP guide](mcp.md) before connecting one.

## Limitations

- Gmail uses generic IMAP/SMTP with an app password.
- A fresh session requires network access. Recently opened bodies may be available in browser memory during a brief outage, but reopening an evicted body, downloading an attachment, and opening the installed app require a connection.
- Browser notifications require an open inboxone tab or app window. Suspension can delay notifications.
- Message-list snippets are unpopulated because synchronizing mail only fetches metadata.
- Provider acceptance of a send confirms submission. Check with the provider if delivery is uncertain.
