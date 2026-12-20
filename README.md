# inboxone

One inbox for all your email accounts.

![inboxone in dark mode with three color-coded accounts, a unified message list, and an open email](demo.jpg)

- Combine IMAP/SMTP and Outlook.com accounts in one color-coded inbox.
- Self-host everything in a single Docker container.
- Keep message metadata and encrypted credentials in local SQLite. Fetch bodies and attachments on demand without saving them to the database.
- Search on the mail server, including older mail, and see new messages as they arrive.
- Read and reply on desktop, tablet, and mobile.
- Let AI assistants read mail through optional MCP access, with sending separately enabled.

## See it in action (25 seconds)

https://github.com/user-attachments/assets/bdcae991-7438-467e-9712-c3898483b930

## Quick start

With Docker and Docker Compose installed, clone the repo and generate two secrets using the published image.

```bash
git clone https://github.com/dermute/inboxone.git
cd inboxone
cp .env.example .env
docker compose pull
docker compose run --rm --no-deps --entrypoint python inboxone -c \
  'import secrets; from cryptography.fernet import Fernet; print("SECRET_KEY=" + secrets.token_urlsafe(32)); print("ENCRYPTION_KEY=" + Fernet.generate_key().decode())'
```

Set `APP_PASSWORD` in `.env` and replace `SECRET_KEY` and `ENCRYPTION_KEY` with the printed values.

```bash
docker compose up -d
```

Open [localhost:8000](http://localhost:8000), sign in with `APP_PASSWORD`, and add an account in **Settings → Accounts**. Compose defaults to `latest`. To pin 1.1.0, set `image: ghcr.io/dermute/inboxone:1.1.0` in `docker-compose.yml` before pulling the image.

> inboxone is a single-user app for private or local-network use. For remote access, use a trusted VPN or a reverse proxy with independent authentication.

## Documentation

- [Setup and account providers](docs/setup.md)
- [Using the inbox and notifications](docs/usage.md)
- [MCP client setup and tools](docs/mcp.md)
- [Privacy, storage, and limitations](docs/privacy.md)
- [Architecture and synchronization](docs/architecture.md)
- [Development, verification, and releases](docs/development.md)
- [Performance measurements](PERFORMANCE.md)

## Credits and license

Developed with AI assistance. [AIA EAI Hin Nr v1.0](https://aiattribution.github.io/statements/AIA-EAI-Hin-Nr-v1.0).

Demo music is “Happy Beats / Business Moves Vol. 12” by Sascha Ende, ende.app. Edited for length and faded. [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · [ende.app license](https://ende.app/en/standard-license).

inboxone is licensed under the [MIT License](LICENSE).
