import logging
import secrets
from unittest.mock import AsyncMock

import anyio
import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError
from test_folder_sync import mail as mailbox_fixture

from app.core.config import Settings
from app.db.session import get_db
from app.main import create_app

mail = mailbox_fixture
READ_TOOLS = {"list_accounts", "list_messages", "search_messages", "read_message"}


def test_enabled_mcp_requires_a_valid_token():
    for token in ("", "short-secret"):
        with pytest.raises(ValidationError, match="32 bearer-token characters") as error:
            Settings(mcp_enabled=True, mcp_token=token)
        if token:
            assert token not in str(error.value)


@pytest.mark.asyncio
async def test_mcp_disabled_by_default():
    app = create_app(Settings(mcp_enabled=False))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000"
    ) as client:
        assert (await client.get("/mcp")).status_code == 404


@pytest.mark.parametrize("allow_send", [False, True])
@pytest.mark.asyncio
async def test_mcp_streamable_http(mail, monkeypatch, caplog, allow_send):
    token = secrets.token_urlsafe(32)
    auth = {"Authorization": f"Bearer {token}"}
    settings = Settings(
        mcp_enabled=True,
        mcp_token=token,
        mcp_allow_send=allow_send,
        mcp_allowed_hosts="localhost:*, proxy.example",
        mcp_allowed_origins="https://mail.example, https://agent.example",
    )
    app = create_app(settings)

    async def db():
        async with mail.factory() as connection:
            yield connection

    app.dependency_overrides[get_db] = db
    monkeypatch.setattr("app.db.session.async_session_factory", mail.factory)
    monkeypatch.setattr("app.mcp_read.async_session_factory", mail.factory)
    monkeypatch.setattr("app.sync.scheduler.start_scheduler", AsyncMock())
    monkeypatch.setattr("app.sync.scheduler.stop_scheduler", AsyncMock())
    caplog.set_level(logging.DEBUG)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000"
        ) as client,
    ):
        response = await client.post("/mcp", headers={"Authorization": "Bearer wrong"})
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert (await client.post("/api/auth/login", json={"password": "test-password"})).is_success
        assert (await client.post("/mcp")).status_code == 401
        client.cookies.clear()
        assert (await client.get("/api/settings", headers=auth)).status_code == 401
        assert (await client.post("/mcp", headers={**auth, "Host": "invalid.example"})).status_code == 421
        assert (await client.post("/mcp", headers={**auth, "Origin": "https://invalid.example"})).status_code == 403
        assert (await client.post("/mcp", headers={**auth, "Origin": ""})).status_code == 403
        client.headers.update({**auth, "Origin": "https://agent.example", "Host": "proxy.example"})
        with anyio.fail_after(10):
            async with streamable_http_client(
                str(client.base_url.join("mcp")), http_client=client
            ) as (read, write, session_id), ClientSession(read, write) as session:
                result = await session.initialize()
                assert result.serverInfo.name == "InboxOne"
                assert session_id() is None
                tools = {tool.name for tool in (await session.list_tools()).tools}
                expected = READ_TOOLS | {"send_email", "reply_email"} if allow_send else READ_TOOLS
                assert tools == expected
                accounts = await session.call_tool("list_accounts", {})
                assert not accounts.isError
                assert accounts.structuredContent["accounts"][0]["name"] == "Primary"
                if not allow_send:
                    assert (await session.call_tool("send_email", {})).isError

        assert (await client.post("/mcp", headers={"Authorization": ""})).status_code == 401

    assert token not in caplog.text
