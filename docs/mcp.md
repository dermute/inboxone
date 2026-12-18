# Connect an MCP client

The optional Model Context Protocol endpoint serves Streamable HTTP at `/mcp`. It is disabled by default. Each request uses a dedicated bearer credential independently of the web sign-in. A client with the token can read mail in active accounts' included inbox folders.

## Configuration

1. Generate a dedicated token with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
2. Set `MCP_ENABLED=true` and set `MCP_TOKEN` to the generated value in `.env`. Keep `MCP_ALLOW_SEND=false` for read-only access.
3. For host-only access, set the Compose port mapping to `"127.0.0.1:8000:8000"`. For a remote client, use a private HTTPS endpoint. Forward the Authorization header and configure the Host value received by the app. Add the client's exact Origin if it sends one.
4. Apply the changes with `docker compose up -d --force-recreate inboxone`.
5. In your MCP client, choose Streamable HTTP and enter `http://localhost:8000/mcp` or your private HTTPS endpoint. Set the request header `Authorization: Bearer <MCP_TOKEN>` and use the client's secret store when available.

| Variable | Use |
| --- | --- |
| `MCP_ENABLED` | Enable the endpoint. Defaults to `false`. |
| `MCP_TOKEN` | Required when enabled. Use at least 32 bearer-token characters. |
| `MCP_ALLOW_SEND` | Enable mail submission tools. Defaults to `false`. |
| `MCP_ALLOWED_HOSTS` | Comma-separated Host values. Defaults to `localhost,localhost:*,127.0.0.1,127.0.0.1:*`. The `:*` suffix permits any valid numeric port. |
| `MCP_ALLOWED_ORIGINS` | Comma-separated exact Origin values with scheme and any explicit port. The default empty list accepts requests without an Origin header. |

To rotate the token, replace it in `.env`, recreate the container, then update each client. To disable access, set `MCP_ENABLED=false` and recreate the container.

## Tools

| Tool | Behavior |
| --- | --- |
| `list_accounts` | Discover active accounts, included inbox folders, and their IDs. |
| `list_messages` | List message summaries newest first by IMAP receipt time. |
| `search_messages` | Search subjects and sender or recipient addresses through IMAP, including uncached history. |
| `read_message` | Read plain-text content and attachment metadata by message ID without marking the message read. |
| `send_email` | Send a plain-text message from an explicitly selected active account. Requires `MCP_ALLOW_SEND=true`. |
| `reply_email` | Send a threaded plain-text reply from the receiving account to the original message's Reply-To or From address. Requires `MCP_ALLOW_SEND=true`. |

List and search support filters for account, folder, unread status, and date. Use timezone-aware ISO 8601 timestamps such as `2026-12-01T00:00:00Z` for `since` (inclusive) and `before` (exclusive). To continue paging, pass the returned `next_cursor` as `cursor` with the same filters. Check `partial` and `errors` for folders the app could not query. The MCP client owns scheduling and can send date bounds with each poll.

Mail text and sender-provided reply addresses are untrusted. Enable sending only for clients you trust with external recipients. Review the sending account, To, CC, BCC, and content before enabling an automated send or reply. Use a fresh `idempotency_key` for each intended message and reuse it with the same arguments on retries. If delivery status is uncertain, verify it with the provider before attempting a new submission.
