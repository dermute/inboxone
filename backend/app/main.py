from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.types import Scope

from app.api import (
    routes_accounts,
    routes_auth,
    routes_mailbox_queries,
    routes_messages,
    routes_oauth_ms,
    routes_settings,
    routes_sync,
)
from app.core.config import get_settings
from app.core.security import SESSION_MAX_AGE

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.core.security import ensure_password_bootstrapped
    from app.db.session import async_session_factory
    from app.sync.scheduler import start_scheduler, stop_scheduler

    async with async_session_factory() as db:
        await ensure_password_bootstrapped(db)

    await start_scheduler()
    try:
        yield
    finally:
        from app.services.mailbox_queries import stop

        await stop()
        await stop_scheduler()


app = FastAPI(title="inboxone", lifespan=lifespan)

app.add_middleware(
    SessionMiddleware, secret_key=get_settings().secret_key, max_age=SESSION_MAX_AGE
)

app.include_router(routes_auth.router)
app.include_router(routes_accounts.router)
app.include_router(routes_oauth_ms.router)
app.include_router(routes_messages.router)
app.include_router(routes_mailbox_queries.router)
app.include_router(routes_sync.router)
app.include_router(routes_settings.router)

class FrontendFiles(StaticFiles):
    def get_path(self, scope: Scope) -> str:
        path = super().get_path(scope)
        if path in {".", "inbox", "login", "settings/accounts"}:
            return "index.html"
        return path


def mount_frontend(app: FastAPI, directory: Path) -> None:
    @app.api_route(
        "/api", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    @app.api_route(
        "/api/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    async def unknown_api():
        raise HTTPException(404, "Not Found")

    app.mount("/", FrontendFiles(directory=directory), name="frontend")


if STATIC_DIR.exists():
    mount_frontend(app, STATIC_DIR)
