# Set up inboxone

Use the [Docker Compose quick start](../README.md#quick-start) to start the application. By default the service listens on port 8000, stores its database under `./data`, and uses `ghcr.io/dermute/inboxone:latest`. To run a specific release, put its version in the Compose image tag, for example `ghcr.io/dermute/inboxone:1.0.0`.

For access only from the host, change the Compose port mapping to `"127.0.0.1:8000:8000"`. Keep the service on a private network. For remote access, use a trusted VPN or a reverse proxy with independent authentication. Configure proxies to keep `/api/sync/events` open with buffering and caching disabled so live updates reach the browser.

## Environment variables

Copy `.env.example` to `.env` and set these values before the first start.

| Variable | Use |
| --- | --- |
| `APP_PASSWORD` | Seeds the first web sign-in password. Choose a private password. |
| `SECRET_KEY` | Random secret used to sign the session cookie. |
| `ENCRYPTION_KEY` | Fernet key that encrypts stored passwords and OAuth tokens. Preserve this key with your data. Changing it without migrating encrypted values makes existing provider credentials unreadable. |
| `DATABASE_URL` | SQLite URL. The Compose default is `sqlite+aiosqlite:////data/app.db`, in the host's `./data` directory. |
| `SYNC_DEFAULT_INTERVAL_SECONDS`, `SYNC_MIN_INTERVAL_SECONDS` | Legacy settings accepted for compatibility. Set the refresh interval in the app. |

See the [MCP guide](mcp.md) for the optional endpoint and its environment variables. Recreate the service to apply changes to `.env`.

```bash
docker compose up -d --force-recreate inboxone
```

## Add a mail account

Open **Settings → Accounts → Add account**.

### Generic IMAP/SMTP

Choose **Generic IMAP/SMTP** and enter your provider's IMAP and SMTP hosts, ports, username, and password. Use an app-specific password if your provider requires one. Use the provider's recommended encryption settings.

### Gmail

Set up 2-Step Verification and generate an [App Password](https://myaccount.google.com/apppasswords). In the generic account form, use your full Gmail address and the app password for IMAP and SMTP. Use `imap.gmail.com` on port 993 and `smtp.gmail.com` on port 587, with **Use TLS** enabled for both.

### Outlook.com

Choose **Outlook**, enter a display name, and select **Connect Microsoft account**. Enter the displayed code at [Microsoft device sign-in](https://microsoft.com/devicelogin) and sign in to your account. inboxone uses a built-in OAuth2 client configuration.

#### Use your own Azure app

1. In the [Microsoft Entra admin center](https://entra.microsoft.com/), create an app registration that supports accounts in any organizational directory and personal Microsoft accounts.
2. Under **Authentication**, turn on **Allow public client flows** for device-code sign-in.
3. Under **API permissions**, add the delegated `IMAP.AccessAsUser.All` permission for Office 365 Exchange Online and the delegated `Mail.Send`, `offline_access`, and `User.Read` permissions for Microsoft Graph.
4. Copy the application (client) ID. In inboxone, expand the advanced options when adding the Outlook account, paste the ID into **Client ID**, and start the sign-in flow.

Updating a provider password retains cached metadata. Changing the IMAP host or username requires confirmation and replaces that account's local metadata, folder choices, and pending work. The provider keeps its mail. Reconnecting an Outlook account requires the same verified account and tenant. Add a separate account to connect a different Microsoft identity.

## Update the container

```bash
docker compose pull
docker compose up -d
```

Keep your database and `ENCRYPTION_KEY` together if you back up or move your installation. Existing databases migrate on startup. A large cache can make the first start after an upgrade take longer. If upgrading from a version that predates custom inbox folders, review **Settings → Accounts → Inbox folders** and add the folders you want alongside the standard `INBOX`.

## Reset the web password

After initial setup, the database holds the password hash. To replace the password, run the reset command inside the running container.

```bash
docker compose exec inboxone python -m app.cli reset-password
```

Enter the new password when prompted. A reset invalidates existing sessions and live connections. Sessions expire after 30 days, and an upgrade from an earlier session format may require you to sign in again.
