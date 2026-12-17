#!/usr/bin/env bash
set -euo pipefail

image=${1:?pass the image tag to verify}
encryption_key=$(docker run --rm --network none --entrypoint python "$image" \
    -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
container=$(docker run -d --network none --tmpfs /data \
    -e APP_PASSWORD=synthetic -e SECRET_KEY=synthetic-only \
    -e ENCRYPTION_KEY="$encryption_key" "$image")
cleanup() {
    docker logs "$container"
    docker rm -f "$container" >/dev/null
}
trap cleanup EXIT

docker exec -i -w /app/backend "$container" python - <<'PY'
import asyncio
import sqlite3
import time
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
from alembic.config import Config
from alembic.script import ScriptDirectory
from imapclient import IMAPClient
from sqlalchemy import select

from app.db.models import Account, Message
from app.db.session import async_session_factory
from app.sync.worker import sync_account

with httpx.Client(base_url="http://127.0.0.1:8000") as client:
    for _ in range(60):
        try:
            if client.get("/login").status_code == 200:
                break
        except httpx.ConnectError:
            pass
        time.sleep(1)
    else:
        raise RuntimeError("The packaged login page did not start")

    root = client.get("/")
    root.raise_for_status()
    assert client.get("/inbox").content == root.content
    assert client.get("/settings/accounts").content == root.content
    client.get("/favicon.svg").raise_for_status()
    manifest = client.get("/manifest.webmanifest")
    manifest.raise_for_status()
    for icon in manifest.json()["icons"]:
        client.get(icon["src"]).raise_for_status()
    assets = list(Path("app/static/assets").iterdir())
    assert assets
    for asset in assets:
        client.get(f"/assets/{asset.name}").raise_for_status()
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/api/unknown").status_code == 404
    assert client.post("/api/auth/login", json={"password": "synthetic"}).json()["authenticated"]
    assert client.get("/api/accounts").json() == []

expected_revision = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
with sqlite3.connect("/data/app.db") as db:
    assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (expected_revision,)
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
print("Packaged startup, migrations, assets, routing and login passed")


async def verify_sync():
    provider = Mock(spec=IMAPClient)
    provider.has_capability.return_value = False
    provider.list_folders.return_value = [((), b"/", "INBOX")]
    provider.select_folder.return_value = {b"UIDVALIDITY": 1, b"UIDNEXT": 2, b"EXISTS": 1}
    provider.folder_status.return_value = {
        b"UIDVALIDITY": 1, b"UIDNEXT": 2, b"MESSAGES": 1, b"UNSEEN": 1
    }
    provider.search.return_value = [1]
    provider.fetch.return_value = {
        1: {b"FLAGS": (), b"BODY[HEADER]": b"Subject: Synthetic mail\r\n\r\n"}
    }
    async with async_session_factory() as session:
        account = Account(name="Synthetic", protocol="imap_basic")
        session.add(account)
        await session.commit()
        account_id = account.id
    connect = AsyncMock(return_value=provider)
    with patch("app.sync.worker.open_imap_connection", connect):
        await sync_account(account_id)
    connect.assert_awaited_once()
    provider.logout.assert_called_once()
    async with async_session_factory() as session:
        assert (await session.scalars(select(Message.subject))).all() == ["Synthetic mail"]


asyncio.run(verify_sync())
print("Packaged fake-provider sync passed")
PY
docker stop -t 25 "$container"
docker logs "$container" |& grep 'Application shutdown complete'
