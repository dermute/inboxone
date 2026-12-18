#!/usr/bin/env bash
set -euo pipefail

image=${1:?pass the image tag to verify}
encryption_key=$(docker run --rm --network none --entrypoint python "$image" \
    -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
container=$(docker run -d --network none --tmpfs /data \
    -e APP_PASSWORD=synthetic -e SECRET_KEY=synthetic-only \
    -e ENCRYPTION_KEY="$encryption_key" "$image")
mcp_container=
cleanup() {
    if [[ -n "$mcp_container" ]]; then
        docker logs "$mcp_container"
        docker rm -f "$mcp_container" >/dev/null
    fi
    docker logs "$container"
    docker rm -f "$container" >/dev/null
}
trap cleanup EXIT

docker exec -i -w /app/backend "$container" python - <<'PY'
import asyncio
import sqlite3
import time
from importlib.metadata import version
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
    manifest_data = manifest.json()
    assert manifest_data["name"] == manifest_data["short_name"] == "inboxone"
    for icon in manifest_data["icons"]:
        client.get(icon["src"]).raise_for_status()
    schema = client.get("/openapi.json")
    schema.raise_for_status()
    assert schema.json()["info"] == {"title": "inboxone", "version": version("inboxone")}
    assets = list(Path("app/static/assets").iterdir())
    assert assets
    for asset in assets:
        client.get(f"/assets/{asset.name}").raise_for_status()
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/api/unknown").status_code == 404
    assert client.get("/mcp").status_code == 404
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

mcp_container=$(docker run -d --network none --tmpfs /data \
    -e APP_PASSWORD=synthetic -e SECRET_KEY=synthetic-only \
    -e ENCRYPTION_KEY="$encryption_key" -e MCP_ENABLED=true \
    -e MCP_TOKEN=synthetic-packaged-mcp-bearer-token "$image")
docker exec -i -w /app/backend "$mcp_container" python - <<'PY'
import asyncio
import os

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def verify_mcp():
    url = "http://127.0.0.1:8000/mcp"
    async with httpx.AsyncClient() as client:
        for _ in range(60):
            try:
                response = await client.post(url)
                break
            except httpx.ConnectError:
                await asyncio.sleep(1)
        else:
            raise RuntimeError("The packaged MCP endpoint did not start")

        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
        client.headers["Authorization"] = f"Bearer {os.environ['MCP_TOKEN']}"
        async with (
            asyncio.timeout(10),
            streamable_http_client(url, http_client=client) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            assert (await session.initialize()).serverInfo.name == "inboxone"
            assert {tool.name for tool in (await session.list_tools()).tools} == {
                "list_accounts", "list_messages", "search_messages", "read_message"
            }
            accounts = await session.call_tool("list_accounts", {})
            assert not accounts.isError
            assert accounts.structuredContent == {"accounts": []}


asyncio.run(verify_mcp())
print("Packaged MCP authentication, discovery and account listing passed")
PY
docker stop -t 25 "$mcp_container"
docker logs "$mcp_container" |& grep 'Application shutdown complete'
