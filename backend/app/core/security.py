from time import time

import bcrypt
from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.db.models import AppSettings
from app.db.session import DBSession

SESSION_KEY = "session_version"
SESSION_MAX_AGE = 60 * 60 * 24 * 30
SETTINGS_ROW_ID = 1


def _hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


async def ensure_password_bootstrapped(db: AsyncSession) -> None:
    """Seed the stored password from APP_PASSWORD only when no row exists."""
    if await db.scalar(select(AppSettings.id).where(AppSettings.id == SETTINGS_ROW_ID)):
        return
    password_hash = await run_in_threadpool(_hash_password, get_settings().app_password)
    await db.execute(
        insert(AppSettings).values(id=SETTINGS_ROW_ID, password_hash=password_hash)
        .on_conflict_do_nothing(index_elements=[AppSettings.id])
    )
    await db.commit()


async def set_password(db: AsyncSession, new_password: str) -> None:
    password_hash = await run_in_threadpool(_hash_password, new_password)
    await db.execute(
        insert(AppSettings).values(id=SETTINGS_ROW_ID, password_hash=password_hash)
        .on_conflict_do_update(
            index_elements=[AppSettings.id],
            set_={"password_hash": password_hash, "session_version": AppSettings.session_version + 1},
        )
    )
    await db.commit()


async def verify_app_password(db: AsyncSession, password: str) -> int | None:
    """Return the version paired with the hash that was verified."""
    row = (
        await db.execute(
            select(AppSettings.password_hash, AppSettings.session_version)
            .where(AppSettings.id == SETTINGS_ROW_ID)
        )
    ).one_or_none()
    if row is None:
        return None
    try:
        valid = await run_in_threadpool(bcrypt.checkpw, password.encode(), row.password_hash.encode())
    except ValueError:
        return None
    return row.session_version if valid else None


def login_session(request: Request, version: int) -> None:
    request.session.clear()
    request.session[SESSION_KEY] = version
    request.session["expires_at"] = int(time()) + SESSION_MAX_AGE


def logout_session(request: Request) -> None:
    request.session.clear()


async def is_authenticated(request: Request, db: AsyncSession) -> bool:
    version = request.session.get(SESSION_KEY)
    expiry = request.session.get("expires_at")
    if type(version) is not int or type(expiry) is not int or expiry <= time():
        return False
    current = await db.scalar(
        select(AppSettings.session_version).where(AppSettings.id == SETTINGS_ROW_ID)
    )
    return version == current


async def require_session(request: Request, db: DBSession) -> None:
    if not await is_authenticated(request, db):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
