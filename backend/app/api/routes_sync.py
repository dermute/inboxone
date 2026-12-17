import asyncio
import json
from datetime import UTC, datetime
from time import monotonic

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core import activity
from app.core.security import is_authenticated, require_session
from app.db.models import Account, Folder
from app.db.session import DBSession, async_session_factory
from app.sync import live
from app.sync.requests import request_sync

router = APIRouter(prefix="/api/sync", tags=["sync"], dependencies=[Depends(require_session)])


@router.get("/activity")
async def get_activity() -> dict:
    return {"items": activity.snapshot()}


class Presence(BaseModel):
    client_id: str = Field(min_length=1, max_length=128)
    visible: bool


@router.post("/presence")
async def set_presence(payload: Presence) -> dict:
    live.presence(payload.client_id, payload.visible)
    return {"ok": True}


@router.get("/connections")
async def connections() -> dict:
    return await live.snapshot()


@router.get("/events")
async def events(request: Request, db: DBSession):
    # The router guard and this handler share a request-scoped session. Release
    # its connection before streaming and use fresh, short checks below.
    await db.close()
    async def stream():
        queue: asyncio.Queue = asyncio.Queue(maxsize=64)
        live.subscribers.add(queue)
        try:
            event = {"type": "snapshot"}
            last_emit = monotonic()
            while not await request.is_disconnected():
                if event is not None and event["type"] == "snapshot":
                    event["status"] = await live.snapshot()
                    event["items"] = activity.snapshot()
                async with async_session_factory() as session:
                    valid = await is_authenticated(request, session)
                if not valid:
                    yield "event: session-ended\ndata: {}\n\n"
                    return
                if event is not None:
                    yield "data: " + json.dumps(event) + "\n\n"
                    last_emit = monotonic()
                elif monotonic() - last_emit >= 15:
                    yield ": heartbeat\n\n"
                    last_emit = monotonic()
                try:
                    event = await asyncio.wait_for(queue.get(), 2)
                except TimeoutError:
                    event = None
        finally:
            live.subscribers.discard(queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/trigger")
async def trigger_sync(
    db: DBSession,
    account_id: int | None = None,
    folder_id: int | None = None,
    navigation: bool = False,
) -> dict:
    if folder_id is not None:
        folder = await db.get(Folder, folder_id)
        if folder is None:
            raise HTTPException(404, "Folder not found")
        if account_id is not None and account_id != folder.account_id:
            raise HTTPException(400, "Folder does not belong to account")
        account_id = folder.account_id
    query = select(Account.id).where(Account.is_active.is_(True))
    if account_id is not None:
        query = query.where(Account.id == account_id)
    ids = list((await db.scalars(query)).all())
    triggered = []
    for aid in ids:
        if navigation:
            scope_query = select(Folder).where(Folder.account_id == aid)
            scope_query = (
                scope_query.where(Folder.id == folder_id)
                if folder_id is not None
                else scope_query.where(Folder.is_inbox.is_(True))
            )
            targets = (await db.scalars(scope_query)).all()
            stale = {
                folder.id
                for folder in targets
                if folder.last_synced_at is None
                or (datetime.now(UTC) - folder.last_synced_at).total_seconds() >= 30
            }
            if stale:
                request_sync(aid, stale, False, priority=True)
                triggered.append(aid)
        else:
            request_sync(aid, {folder_id} if folder_id is not None else None, folder_id is None)
            triggered.append(aid)
    return {"triggered": triggered}


@router.post("/retry")
async def retry(db: DBSession, account_id: int) -> dict:
    from app.sync.scheduler import schedule_account_sync

    active = await db.scalar(
        select(Account.id).where(Account.id == account_id, Account.is_active.is_(True))
    )
    if active is None:
        raise HTTPException(404, "Active account not found")
    schedule_account_sync(account_id)
    # Queue catch-up immediately, including while the old connection shuts down.
    request_sync(account_id)
    return {"triggered": [account_id]}


@router.get("/status")
async def sync_status(db: DBSession) -> list[dict]:
    # Select only plain columns - this view never needs credentials, and loading
    # full Account rows would decrypt them just to discard the values, needlessly
    # failing the whole endpoint if any one account's stored secret is undecryptable.
    result = await db.execute(
        select(
            Account.id,
            Account.name,
            Account.last_sync_at,
            Account.last_sync_status,
            Account.last_sync_error,
        )
    )
    return [
        {
            "account_id": row.id,
            "name": row.name,
            "last_sync_at": row.last_sync_at,
            "last_sync_status": row.last_sync_status,
            "last_sync_error": "Mail synchronization failed. Retry or check account settings."
            if row.last_sync_error
            else None,
        }
        for row in result.all()
    ]
