# Development and releases

## Build from source

In `docker-compose.yml`, remove or comment out the published `image:` entry and enable the existing `build:` block. With your `.env` in place, start the source build.

```bash
docker compose up -d --build
```

The runtime build uses the floating `python:3-alpine` and `node:alpine` base tags. Dependency installs resolve current versions within the declared ranges. npm lockfile generation is disabled. Start with a fresh virtual environment and an empty `node_modules` to check current dependency compatibility.

## Run locally

Use stable Python 3.12 or newer and a current stable Node.js release. From the repository root, create a Python environment, install dependencies, and copy the example configuration for the backend.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e "./backend[dev]"
mkdir -p data
cp .env.example backend/.env
```

Set `APP_PASSWORD`, `SECRET_KEY`, and `ENCRYPTION_KEY` in `backend/.env`. Generate the two keys with the following commands. Set `DATABASE_URL=sqlite+aiosqlite:///../data/dev.db` to use `data/dev.db` when running from `backend/`. This database is separate from the Compose database at `data/app.db`.

```bash
python -c 'import secrets; print(secrets.token_urlsafe(32))'
python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
cd backend
alembic upgrade head
uvicorn app.main:app --reload
```

In another terminal, run Vite from the repository root and open its printed URL. Vite proxies `/api` requests to `http://localhost:8000`.

```bash
cd frontend
npm install
npm run dev
```

After updating the envelope geometry in `frontend/public/favicon.svg`, regenerate the installable app's icons with `python3 frontend/scripts/generate-icons.py`.

## Verification

From the repository root, with the development dependencies installed and the Python environment activated, run the checks.

```bash
(cd backend && python -m pytest -q && ruff check .)
(cd frontend && npm test && npm run typecheck && npm run build)
(cd frontend && npx playwright-core install chromium && npm run test:browser)
docker build --pull --no-cache -f docker/Dockerfile -t inboxone:verified .
bash docker/verify-image.sh inboxone:verified
```

On Linux, use `npx playwright-core install --with-deps chromium` from `frontend` if system dependencies are missing. Set `CHROMIUM_PATH` to use a system Chromium and `PLAYWRIGHT_MODULE` to use a Playwright installation outside the frontend. Set `INBOX_SCREENSHOTS` to a directory to save browser screenshots.

The backend live-sync tests use fake IMAP sockets and isolated SQLite databases. The browser smoke test runs the production build against a fake API with synthetic messages. It covers sync, session boundaries, external request blocking, offline reading, send outcomes, and delete undo across six desktop, tablet, and phone sizes in light and dark themes. The image check exercises startup, migrations, packaged assets, login, fake-provider sync, MCP authentication and tool discovery, and clean shutdown.

CI checks pull requests, pushes to `main`, and the weekly schedule. It pulls current base images and bypasses the build cache. Successful pushes to `main` publish the verified image to GHCR as `latest`. See [Performance measurements](../PERFORMANCE.md) for reproducible synthetic benchmarks.

## Publish a stable release

1. Set the same version `X.Y.Z` in `backend/pyproject.toml` and `frontend/package.json`. To supply release notes, add `docs/releases/X.Y.Z.md`. Otherwise the workflow generates notes from GitHub.
2. Land the release commit on `main` and wait for its verification and `latest` publication to pass.
3. Create and push a single annotated tag for that commit.

   ```bash
   git switch main
   git pull --ff-only origin main
   git tag -a vX.Y.Z RELEASE_COMMIT_SHA -m "inboxone X.Y.Z"
   git push origin vX.Y.Z
   ```

4. CI checks the stable tag against both version files and verifies that the tagged commit is on `main`. It tests the tagged build, publishes the verified image as `ghcr.io/dermute/inboxone:X.Y.Z`, and then creates the GitHub release. Confirm both the image and release are present. Rerun a failed workflow to recover from a transient failure.
