"""Bounded, cancellable server searches and on-demand mailbox pagination.

Jobs retain UID snapshots and small per-folder buffers, never message bodies. The
browser can continue showing cached mail while server results become available.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core import activity
from app.db.models import Account, Folder, Message
from app.db.session import async_session_factory
from app.services import imap_client, imap_sync
from app.services.account_connection import (
    close_imap_connection,
    open_imap_connection,
    run_imap_call,
)
from app.services.mailbox_scope import envelope_matches, folder_scope
from app.sync import live, worker
from app.sync.mailbox_state import mailbox_lock, replacing

logger = logging.getLogger(__name__)
PAGE_SIZE = 50
MAX_QUERIES = 32
QUERY_TTL = 300
_foreground = asyncio.Semaphore(3)


class QuerySpec(BaseModel):
    account_id: int | None = None
    folder_id: int | None = None
    search: str = Field(default="", max_length=200)
    unread_only: bool = False
    all_folders: bool = False


@dataclass
class Source:
    account_id: int
    folder_id: int
    name: str
    validity: int | None = None
    uids: list[int] = field(default_factory=list)
    position: int = 0
    failed: bool = False
    fallback_loaded: bool = False
    buffer: deque[tuple[datetime, int]] = field(default_factory=deque)


@dataclass
class MailboxQuery:
    id: str
    spec: QuerySpec
    sources: list[Source]
    created: float = field(default_factory=time.monotonic)
    checked: int = 0
    errors: list[dict] = field(default_factory=list)
    pages: list[list[int]] = field(default_factory=list)
    more: list[bool] = field(default_factory=list)
    task: asyncio.Task | None = None
    cancelled: bool = False
    emitted: set[int] = field(default_factory=set)


queries: OrderedDict[str, MailboxQuery] = OrderedDict()
_retired: dict[asyncio.Task, set[int]] = {}


def cancel(query_id: str) -> None:
    query = queries.pop(query_id, None)
    if query is not None:
        query.cancelled = True
        if query.task and not query.task.done():
            _retired[query.task] = {source.account_id for source in query.sources}
            query.task.add_done_callback(_retired.pop)
            query.task.cancel()


async def stop() -> None:
    for query_id in list(queries):
        cancel(query_id)
    await asyncio.gather(*_retired, return_exceptions=True)


def cancel_account(account_id: int) -> None:
    for query_id, query in list(queries.items()):
        if any(source.account_id == account_id for source in query.sources):
            cancel(query_id)


def retired_for_account(account_id: int) -> list[asyncio.Task]:
    return [task for task, accounts in _retired.items() if account_id in accounts]


async def create(db, spec: QuerySpec) -> MailboxQuery:
    for query_id, query in list(queries.items()):
        if time.monotonic() - query.created >= QUERY_TTL:
            cancel(query_id)
    while len(queries) >= MAX_QUERIES:
        cancel(next(iter(queries)))
    paused = replacing.copy()
    statement = (
        select(Folder, Account.name)
        .join(Account)
        .where(*folder_scope(spec.account_id, spec.folder_id, spec.all_folders))
    )
    sources = [
        Source(folder.account_id, folder.id, f"{name} · {folder.display_name or folder.imap_path}")
        for folder, name in (await db.execute(statement.order_by(Folder.id))).all()
        if folder.account_id not in paused and folder.account_id not in replacing
    ]
    query = MailboxQuery(uuid.uuid4().hex, spec, sources)
    queries[query.id] = query
    query.task = asyncio.create_task(_prepare(query))
    return query


def get(query_id: str) -> MailboxQuery | None:
    query = queries.get(query_id)
    if query is not None and time.monotonic() - query.created >= QUERY_TTL:
        cancel(query_id)
        return None
    return query


@asynccontextmanager
async def _connection(account_id):
    async with _foreground, async_session_factory() as db:
        lock = mailbox_lock(account_id)
        client = None
        try:
            async with lock:
                if account_id in replacing:
                    raise ValueError("Mailbox replacement is in progress")
                account = await db.get(Account, account_id)
                if account is None or not account.is_active:
                    raise ValueError("Account is no longer active")
                await db.commit()
                opening = asyncio.create_task(open_imap_connection(db, account))
                try:
                    client = await asyncio.shield(opening)
                except asyncio.CancelledError:
                    client = await opening
                    raise
            yield client, db, lock
        finally:
            if client is not None:
                await close_imap_connection(client)


def _failed(query, source):
    if source.failed:
        return
    query.errors.append(
        {
            "folder_id": source.folder_id,
            "name": source.name,
            "error": "This folder could not be checked. Retry the search.",
        }
    )
    source.failed = True
    source.position = len(source.uids)
    source.buffer.clear()


async def _scan_account(query, account_id, sources):
    try:
        async with _connection(account_id) as (client, db, lock):
            for source in sources:
                try:
                    async with lock:
                        folder = await db.get(Folder, source.folder_id)
                        if folder is None:
                            raise ValueError("Folder was removed")
                        path = folder.imap_path
                        await db.commit()
                        selection = await run_imap_call(
                            client, imap_sync.select_for_sync, client, path, None, None, []
                        )
                        source.validity = selection.info[b"UIDVALIDITY"]
                        previous_validity = folder.last_uidvalidity
                        reset = await worker.reset_validity(db, folder, source.validity)
                        await db.commit()
                        if reset and previous_validity is not None:
                            live.publish(
                                "folder",
                                account_id=account_id,
                                folder_id=source.folder_id,
                                reset=True,
                                origin_query=query.id,
                            )
                        source.uids = await run_imap_call(
                            client,
                            imap_sync.matching_uids,
                            client,
                            query.spec.search.strip(),
                            query.spec.unread_only,
                        )
                except Exception:
                    logger.exception("Mailbox query failed for folder %s", source.folder_id)
                    await db.rollback()
                    _failed(query, source)
                finally:
                    query.checked += 1
                await asyncio.sleep(0)
    except Exception:
        logger.exception("Mailbox query connection failed for account %s", account_id)
        for source in sources:
            _failed(query, source)
        # Each source is counted once even when connecting failed halfway through.
        query.checked = sum(
            1
            for s in query.sources
            if s.validity is not None or any(e["folder_id"] == s.folder_id for e in query.errors)
        )


async def _fill_account(query, account_id, sources):
    try:
        async with _connection(account_id) as (client, db, lock):
            for source in sources:
                try:
                    async with lock:
                        folder = await db.get(Folder, source.folder_id)
                        if folder is None:
                            raise ValueError("Folder was removed")
                        path = folder.imap_path
                        await db.commit()
                        validity = await run_imap_call(
                            client, imap_client.select_folder_uidvalidity, client, path
                        )
                        if validity != source.validity:
                            raise ValueError("Folder changed during query")
                        batch = source.uids[source.position : source.position + PAGE_SIZE]
                        headers = await run_imap_call(
                            client, imap_client.fetch_headers, client, path, batch, selected=True
                        )
                        await worker.cache_headers(db, folder, headers)
                        await db.flush()
                        rows = (
                            await db.scalars(
                                select(Message).where(
                                    Message.folder_id == source.folder_id,
                                    Message.uid.in_([header.uid for header in headers]),
                                )
                            )
                        ).all()
                        source.buffer.extend(
                            sorted(
                                (
                                    _sort_key(row)
                                    for row in rows
                                    if not query.spec.unread_only or not row.is_seen
                                ),
                                reverse=True,
                            )
                        )
                        await db.commit()
                        source.position += len(batch)
                except Exception:
                    logger.exception("Mailbox page failed for folder %s", source.folder_id)
                    await db.rollback()
                    _failed(query, source)
                await asyncio.sleep(0)
    except Exception:
        logger.exception("Mailbox page connection failed for account %s", account_id)
        for source in sources:
            _failed(query, source)


def _sort_key(message):
    date = message.date_sent or datetime.min.replace(tzinfo=UTC)
    if date.tzinfo is None:
        date = date.replace(tzinfo=UTC)
    return date.astimezone(UTC), message.id


async def _fill_cached(query):
    sources = {
        source.folder_id: source
        for source in query.sources
        if source.failed and not source.fallback_loaded
    }
    if not sources:
        return
    async with async_session_factory() as db:
        statement = (
            select(Message)
            .join(Folder, Message.folder_id == Folder.id)
            .join(Account, Message.account_id == Account.id)
            .where(Message.folder_id.in_(sources), Account.is_active.is_(True))
        )
        if search := query.spec.search.strip():
            statement = statement.where(envelope_matches(search))
        if query.spec.unread_only:
            statement = statement.where(Message.is_seen.is_(False))
        for message in await db.scalars(statement):
            if message.id not in query.emitted:
                sources[message.folder_id].buffer.append(_sort_key(message))
    for source in sources.values():
        source.buffer = deque(sorted(source.buffer, reverse=True))
        source.fallback_loaded = True


async def _fill(query):
    groups = defaultdict(list)
    for source in query.sources:
        if not source.buffer and source.position < len(source.uids):
            groups[source.account_id].append(source)
    await asyncio.gather(*(_fill_account(query, aid, sources) for aid, sources in groups.items()))

    await _fill_cached(query)


async def _page(query):
    page = []
    while len(page) < PAGE_SIZE:
        await _fill(query)
        available = [source for source in query.sources if source.buffer]
        if not available:
            if any(s.position < len(s.uids) for s in query.sources):
                continue  # Every message in a fetched batch may have been expunged.
            break
        source = max(available, key=lambda item: item.buffer[0])
        _, message_id = source.buffer.popleft()
        page.append(message_id)
        query.emitted.add(message_id)
    query.pages.append(page)
    query.more.append(
        any(source.buffer or source.position < len(source.uids) for source in query.sources)
    )


async def _prepare(query):
    try:
        async with asyncio.timeout(120):
            label = "Searching mail…" if query.spec.search else "Loading mailbox…"
            with activity.track(
                label, kind="list", account_id=query.spec.account_id, folder_id=query.spec.folder_id
            ):
                groups = defaultdict(list)
                for source in query.sources:
                    groups[source.account_id].append(source)
                await asyncio.gather(
                    *(_scan_account(query, aid, sources) for aid, sources in groups.items())
                )
                await _page(query)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Mailbox query failed")
        for source in query.sources:
            _failed(query, source)
        if not query.pages:
            await _page(query)


async def _next_page(query):
    try:
        async with asyncio.timeout(120):
            with activity.track(
                "Loading more messages…",
                kind="list",
                account_id=query.spec.account_id,
                folder_id=query.spec.folder_id,
            ):
                await _page(query)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Mailbox pagination failed")
        for source in query.sources:
            _failed(query, source)
        await _page(query)


def request_page(query, page: int) -> None:
    if (
        page == len(query.pages)
        and query.pages
        and query.more[-1]
        and (query.task is None or query.task.done())
    ):
        query.task = asyncio.create_task(_next_page(query))
