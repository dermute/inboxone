"""Read-only MCP access to active accounts and folders included in the inbox."""

from __future__ import annotations

import asyncio
import heapq
import json
import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import Annotated, NamedTuple

from imapclient.exceptions import IMAPClientAbortError, IMAPClientError
from itsdangerous import BadData, URLSafeTimedSerializer
from pydantic import Field
from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import Account, Folder, Message
from app.db.session import async_session_factory
from app.services import imap_client, imap_sync, mailbox_messages
from app.services.account_connection import (
    close_imap_connection,
    open_imap_connection,
    run_imap_call,
)
from app.services.errors import ServiceError
from app.services.mailbox_scope import folder_scope
from app.sync import live, worker
from app.sync.mailbox_state import mailbox_lock, replacing

logger = logging.getLogger(__name__)
MAX_BODY_CHARS = 32_000
_CURSOR_AGE = 3600
_OLDEST = datetime.min.replace(tzinfo=UTC)
_foreground = asyncio.Semaphore(3)
PageLimit = Annotated[int, Field(ge=1, le=200)]


class Filters(NamedTuple):
    account_id: int | None
    folder_id: int | None
    query: str
    since: datetime | None
    before: datetime | None
    unread_only: bool

    def signature(self):
        return [
            self.account_id,
            self.folder_id,
            self.query,
            _iso(self.since),
            _iso(self.before),
            self.unread_only,
        ]


class Mailbox(NamedTuple):
    account_id: int
    revision: int
    folder_id: int


def _iso(value):
    return value.isoformat() if value is not None else None


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _timestamp(value: str | None, name: str) -> datetime | None:
    if value is None:
        return None
    try:
        result = datetime.fromisoformat(value)
        if result.utcoffset() is not None:
            return result.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    raise ValueError(f"{name} must be an ISO 8601 timestamp with a timezone")


def _cursor_serializer():
    return URLSafeTimedSerializer(get_settings().secret_key, salt="inboxone-mcp-read")


def _scope(account_id=None, folder_id=None):
    return (*folder_scope(account_id, folder_id, all_folders=True), Folder.is_inbox.is_(True))


async def list_accounts() -> dict[str, object]:
    """List active accounts and their included inbox folders."""
    async with async_session_factory() as db:
        accounts = (
            await db.execute(
                select(Account.id, Account.name)
                .where(Account.is_active.is_(True))
                .order_by(Account.id)
            )
        ).all()
        folders = defaultdict(list)
        for folder in await db.scalars(
            select(Folder).join(Account).where(*_scope()).order_by(Folder.id)
        ):
            folders[folder.account_id].append(
                {"folder_id": folder.id, "name": folder.display_name or folder.imap_path}
            )
    return {
        "accounts": [
            {"account_id": aid, "name": name, "folders": folders[aid]} for aid, name in accounts
        ]
    }


def _matching_uids(client, filters: Filters, anchor_date: datetime | None):
    criteria = imap_sync.envelope_criteria(filters.query, filters.unread_only)
    # IMAP compares calendar days, ignoring each message's time and offset.
    # Pad the date search and apply the exact UTC instant bounds after fetching.
    if filters.since and filters.since.date() > datetime.min.date():
        criteria.extend(["SINCE", filters.since.date() - timedelta(days=1)])
    upper = min(
        value
        for value in (filters.before, anchor_date, datetime.max.replace(tzinfo=UTC))
        if value is not None
    )
    if upper.date() < datetime.max.date() - timedelta(days=1):
        criteria.extend(["BEFORE", upper.date() + timedelta(days=2)])
    try:
        return client.search(criteria, charset="UTF-8" if filters.query else None)
    except IMAPClientAbortError:
        raise
    except IMAPClientError:
        if not filters.query or not filters.query.isascii():
            raise
        return client.search(criteria)


def _summary(message: Message) -> dict:
    return {
        "message_id": message.id,
        "account_id": message.account_id,
        "folder_id": message.folder_id,
        "subject": message.subject,
        "from_name": message.from_name,
        "from_addr": message.from_addr,
        "to_addrs": json.loads(message.to_addrs or "[]"),
        "cc_addrs": json.loads(message.cc_addrs or "[]"),
        "received_at": _iso(_utc(message.received_at)) if message.received_at is not None else None,
        "date_sent": _iso(message.date_sent),
        "is_seen": message.is_seen,
        "has_attachments": message.has_attachments,
    }


async def _scan_folder(client, db, folder, filters, anchor, count):
    path = folder.imap_path
    validity = await run_imap_call(client, imap_client.select_folder_uidvalidity, client, path)
    anchor_date = anchor[0] if anchor is not None and anchor[0] != _OLDEST else None
    uids = await run_imap_call(client, _matching_uids, client, filters, anchor_date)
    candidates = []
    missing_dates = False
    for start in range(0, len(uids), worker.SYNC_BATCH_SIZE):
        metadata = await run_imap_call(
            client,
            client.fetch,
            list(uids[start : start + worker.SYNC_BATCH_SIZE]),
            ["FLAGS", "INTERNALDATE"],
        )
        for uid, data in metadata.items():
            if filters.unread_only and b"\\Seen" in data.get(b"FLAGS", ()):
                continue
            received = data.get(b"INTERNALDATE")
            if received is None and (filters.since or filters.before):
                missing_dates = True
                continue
            if received is not None:
                received = _utc(received)
                if (filters.since and received < filters.since) or (
                    filters.before and received >= filters.before
                ):
                    continue
            key = (received or _OLDEST, folder.id, uid)
            if anchor is not None and key >= anchor:
                continue
            if len(candidates) < count:
                heapq.heappush(candidates, key)
            elif key > candidates[0]:
                heapq.heapreplace(candidates, key)
    headers = (
        await run_imap_call(
            client,
            imap_client.fetch_headers,
            client,
            path,
            [uid for _, _, uid in candidates],
            selected=True,
        )
        if candidates
        else []
    )
    previous = folder.last_uidvalidity
    reset = await worker.reset_validity(db, folder, validity)
    _, rows = await worker.cache_headers(db, folder, headers)
    await db.commit()
    if reset and previous is not None:
        live.publish("folder", account_id=folder.account_id, folder_id=folder.id, reset=True)
    by_uid = {row.uid: row for row in rows}
    return [
        (key, _summary(by_uid[uid]))
        for key in candidates
        if (uid := key[2]) in by_uid and (not filters.unread_only or not by_uid[uid].is_seen)
    ], missing_dates


async def _scan_account(sources, filters, anchor, count):
    source = sources[0]
    aid = source.account_id
    matches, errors = [], []

    def failed(folder_id, error="Could not read this folder from the mail server"):
        errors.append({"account_id": aid, "folder_id": folder_id, "error": error})

    try:
        async with _foreground, mailbox_lock(aid), async_session_factory() as db:
            account = await db.get(Account, aid)
            if (
                account is None
                or not account.is_active
                or account.mailbox_revision != source.revision
                or aid in replacing
            ):
                raise ValueError("Account is no longer available")
            await db.commit()
            client = await open_imap_connection(db, account)
            try:
                for source in sources:
                    try:
                        folder = await db.scalar(
                            select(Folder).join(Account).where(*_scope(aid, source.folder_id))
                        )
                        await db.commit()
                        if folder is None:
                            failed(source.folder_id, "Folder is no longer included")
                            continue
                        rows, missing_dates = await _scan_folder(
                            client, db, folder, filters, anchor, count
                        )
                        matches = heapq.nlargest(count, (*matches, *rows), key=lambda row: row[0])
                        if missing_dates:
                            failed(source.folder_id, "Some messages had no IMAP receipt timestamp")
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "MCP read failed for folder %s (%s)",
                            source.folder_id,
                            type(exc).__name__,
                        )
                        await db.rollback()
                        failed(source.folder_id)
            finally:
                await close_imap_connection(client)
    except Exception as exc:  # noqa: BLE001
        logger.warning("MCP read connection failed for account %s (%s)", aid, type(exc).__name__)
        for source in sources:
            failed(source.folder_id)
    return matches, errors


async def _list(filters, limit, cursor):
    if not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    if filters.since and filters.before and filters.since >= filters.before:
        raise ValueError("since must be earlier than before")
    if len(filters.query) > 200:
        raise ValueError("query must contain at most 200 characters")
    serializer = _cursor_serializer()
    anchor = None
    if cursor is not None:
        try:
            signature, date, fid, uid = serializer.loads(cursor, max_age=_CURSOR_AGE)
            if signature != filters.signature():
                raise ValueError("Cursor filters changed")
            anchor = (datetime.fromisoformat(date), fid, uid)
        except (BadData, ValueError, TypeError) as exc:
            raise ValueError("Invalid or expired cursor for these filters") from exc
    groups = defaultdict(list)
    async with async_session_factory() as db:
        query = select(Folder.account_id, Account.mailbox_revision, Folder.id).join(Account)
        for row in await db.execute(
            query.where(*_scope(filters.account_id, filters.folder_id)).order_by(Folder.id)
        ):
            mailbox = Mailbox(*row)
            groups[mailbox.account_id].append(mailbox)
    if (filters.folder_id is not None and not groups) or (
        anchor is not None
        and not any(m.folder_id == anchor[1] for group in groups.values() for m in group)
    ):
        raise ValueError("Folder is unavailable or is no longer included")

    results = await asyncio.gather(
        *(_scan_account(group, filters, anchor, limit + 1) for group in groups.values())
    )
    ordered = heapq.nlargest(
        limit + 1, (row for rows, _ in results for row in rows), key=lambda row: row[0]
    )
    errors = [error for _, failures in results for error in failures]
    next_cursor = None
    if len(ordered) > limit:
        date, fid, uid = ordered[limit - 1][0]
        next_cursor = serializer.dumps([filters.signature(), _iso(date), fid, uid])
    return {
        "messages": [row for _, row in ordered[:limit]],
        "next_cursor": next_cursor,
        "partial": bool(errors),
        "errors": errors,
    }


async def list_messages(
    account_id: int | None = None,
    folder_id: int | None = None,
    since: str | None = None,
    before: str | None = None,
    unread_only: bool = False,
    limit: PageLimit = 50,
    cursor: str | None = None,
) -> dict[str, object]:
    """List messages newest first by IMAP receipt time. Use timezone-aware ISO 8601 bounds (since inclusive, before exclusive)."""
    return await _list(
        Filters(
            account_id,
            folder_id,
            "",
            _timestamp(since, "since"),
            _timestamp(before, "before"),
            unread_only,
        ),
        limit,
        cursor,
    )


async def search_messages(
    query: str,
    account_id: int | None = None,
    folder_id: int | None = None,
    since: str | None = None,
    before: str | None = None,
    unread_only: bool = False,
    limit: PageLimit = 50,
    cursor: str | None = None,
) -> dict[str, object]:
    """Search subjects and sender or recipient addresses through IMAP, including uncached history."""
    query = query.strip()
    if not query:
        raise ValueError("query must not be empty")
    return await _list(
        Filters(
            account_id,
            folder_id,
            query,
            _timestamp(since, "since"),
            _timestamp(before, "before"),
            unread_only,
        ),
        limit,
        cursor,
    )


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.length = 0
        self.hidden = None

    def handle_starttag(self, tag, attrs):
        if self.hidden is None and tag in {"head", "script", "style", "template"}:
            self.hidden = tag
        elif tag in {"br", "p", "div", "li", "tr", "blockquote"}:
            self.handle_data("\n")

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden = None
        elif tag in {"p", "div", "li", "tr", "blockquote"}:
            self.handle_data("\n")

    def handle_data(self, data):
        if self.hidden is None and self.length <= MAX_BODY_CHARS:
            part = data[: MAX_BODY_CHARS + 1 - self.length]
            self.parts.append(part)
            self.length += len(part)


async def read_message(message_id: int) -> dict[str, object]:
    """Read plain-text message content and attachment metadata without marking it seen."""
    async with _foreground, async_session_factory() as db:
        try:
            message, parsed = await mailbox_messages.get_message(
                message_id, db, mark_seen=False, included_only=True
            )
        except ServiceError as exc:
            raise ValueError(exc.detail) from exc
        result = _summary(message)

    body = parsed.get("text_body") or ""
    if not body.strip() and parsed.get("html_body"):
        parser = _HTMLText()
        parser.feed(parsed["html_body"])
        parser.close()
        body = "".join(parser.parts)
    return {
        **result,
        "body_text": body[:MAX_BODY_CHARS],
        "body_truncated": len(body) > MAX_BODY_CHARS,
        "attachments": parsed.get("attachments", []),
    }
