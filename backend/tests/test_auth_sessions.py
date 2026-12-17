from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from starlette.middleware.sessions import SessionMiddleware
from test_folder_sync import mail as mailbox_fixture

from app.api import routes_auth, routes_sync
from app.core import security
from app.db.session import get_db
from app.sync import live

mail = mailbox_fixture


@pytest.mark.asyncio
async def test_password_reset_revokes_active_sessions_and_streams(mail, monkeypatch):
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test-key")
    app.include_router(routes_auth.router)
    app.include_router(routes_sync.router)

    async def db():
        async with mail.factory() as connection:
            yield connection

    app.dependency_overrides[get_db] = db
    monkeypatch.setattr(routes_sync, "async_session_factory", mail.factory)
    monkeypatch.setattr("app.db.session.async_session_factory", mail.factory)
    async with mail.factory() as connection:
        await security.ensure_password_bootstrapped(connection)
    transport = httpx.ASGITransport(app=app)

    async def login(client, password="test-password"):
        return await client.post("/api/auth/login", json={"password": password})

    async def is_disconnected():
        return False

    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as first,
        httpx.AsyncClient(transport=transport, base_url="http://test") as second,
    ):
        assert (await login(first)).status_code == 200
        assert (await login(second)).status_code == 200
        assert (await first.get("/api/sync/activity")).status_code == 200
        stream_request = SimpleNamespace(
            session={
                security.SESSION_KEY: 1,
                "expires_at": int(security.time()) + security.SESSION_MAX_AGE,
            },
            is_disconnected=is_disconnected,
        )
        async with mail.factory() as connection:
            response = await routes_sync.events(stream_request, connection)
        stream = response.body_iterator
        assert '"type": "snapshot"' in await anext(stream)
        async with mail.factory() as connection:
            await security.set_password(connection, "replacement-password")
        for queue in live.subscribers:
            queue.put_nowait({"type": "counts"})
        assert (await anext(stream)).startswith("event: session-ended")
        with pytest.raises(StopAsyncIteration):
            await anext(stream)
        assert not live.subscribers
        for client in (first, second):
            assert (await client.get("/api/auth/me")).json() == {"authenticated": False}
            assert (await client.get("/api/sync/activity")).status_code == 401
        assert (await login(first)).status_code == 401
        assert (await login(first, "replacement-password")).status_code == 200
        assert (await first.post("/api/auth/logout")).json() == {"authenticated": False}
        assert (await first.get("/api/sync/activity")).status_code == 401
        assert (await login(first, "replacement-password")).status_code == 200
        future = security.time() + security.SESSION_MAX_AGE
        monkeypatch.setattr(security, "time", lambda: future)
        assert (await first.get("/api/sync/activity")).status_code == 401
        assert (await first.get("/api/auth/me")).json() == {"authenticated": False}
        assert (await login(first, "replacement-password")).status_code == 200
        assert (await first.get("/api/auth/me")).json() == {"authenticated": True}
