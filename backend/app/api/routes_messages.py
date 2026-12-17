from __future__ import annotations

import asyncio
import base64
import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import activity
from app.core.security import require_session
from app.db.models import Account, Folder, Message, Protocol
from app.db.session import DBSession, async_session_factory
from app.schemas.message import (
    AttachmentMeta,
    BatchSeenAction,
    FlagsUpdate,
    ForwardRequest,
    MessageBatchFailure,
    MessageBatchRequest,
    MessageBatchResult,
    MessageDetail,
    MessageListPage,
    MessageOut,
    ReplyRequest,
    SendResult,
)
from app.services import graph_client, imap_client, imap_sync, mail_parser, outgoing_mail
from app.services.account_connection import get_graph_token, open_imap_connection
from app.sync import live, worker
from app.sync.mailbox_state import replacing
from app.sync.requests import request_sync

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/messages", tags=["messages"], dependencies=[Depends(require_session)]
)

_MESSAGE_NOT_FOUND = "Message not found on this account"
_MESSAGE_STALE = "Message no longer exists on the mail server"
_TRASH_MISSING = "Could not find a Trash folder on this account"
_IN_TRASH = "Message is already in Trash"


def _encode_cursor(date_sent: datetime | None, message_id: int) -> str:
    payload = json.dumps([date_sent.isoformat() if date_sent else None, message_id])
    return base64.urlsafe_b64encode(payload.encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime | None, int]:
    date_str, message_id = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    return (datetime.fromisoformat(date_str) if date_str else None, message_id)


@router.get("", response_model=MessageListPage)
async def list_messages(
    db: DBSession,
    account_id: int | None = None,
    folder_id: int | None = None,
    unread_only: bool = False,
    notifications_only: bool = False,
    search: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
) -> MessageListPage:
    query = select(Message).options(selectinload(Message.account))
    if account_id is not None:
        query = query.where(Message.account_id == account_id)
    if folder_id is not None:
        query = query.where(Message.folder_id == folder_id)
    else:
        query = query.join(Folder).where(Folder.is_inbox.is_(True))
    if notifications_only:
        query = query.where(
            Message.notification_eligible.is_(True),
            Message.folder.has(Folder.is_inbox.is_(True)),
        )
    if unread_only:
        query = query.where(Message.is_seen.is_(False))
    if search and (term := search.strip()):
        # Search the locally cached envelope fields only. This keeps a unified
        # search fast and preserves the app's promise not to persist bodies.
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        query = query.where(
            or_(
                Message.subject.ilike(pattern, escape="\\"),
                Message.from_name.ilike(pattern, escape="\\"),
                Message.from_addr.ilike(pattern, escape="\\"),
                Message.to_addrs.ilike(pattern, escape="\\"),
                Message.cc_addrs.ilike(pattern, escape="\\"),
            )
        )

    if cursor:
        cursor_date, cursor_id = _decode_cursor(cursor)
        if cursor_date is None:
            query = query.where(Message.date_sent.is_(None), Message.id < cursor_id)
        else:
            query = query.where(
                or_(
                    Message.date_sent < cursor_date,
                    Message.date_sent.is_(None),
                    and_(Message.date_sent == cursor_date, Message.id < cursor_id),
                )
            )

    query = query.order_by(Message.date_sent.desc(), Message.id.desc()).limit(limit + 1)
    result = await db.execute(query)
    rows = list(result.scalars().all())

    has_more = len(rows) > limit
    rows = rows[:limit]

    items = [
        MessageOut(
            **{
                k: v
                for k, v in m.__dict__.items()
                if k in MessageOut.model_fields and k not in ("to_addrs", "cc_addrs")
            },
            account_color=m.account.color,
            account_name=m.account.name,
            to_addrs=json.loads(m.to_addrs or "[]"),
            cc_addrs=json.loads(m.cc_addrs or "[]"),
        )
        for m in rows
    ]

    next_cursor = _encode_cursor(rows[-1].date_sent, rows[-1].id) if has_more and rows else None
    return MessageListPage(items=items, next_cursor=next_cursor)


@router.post("/mark-all-read")
async def mark_all_read(
    db: DBSession,
    account_id: int | None = None,
    folder_id: int | None = None,
    mailbox_revision: int | None = None,
) -> dict:
    query = (
        select(Folder.account_id, Folder.id, Account.mailbox_revision)
        .join(Account)
        .where(Account.is_active.is_(True))
    )
    if account_id is not None:
        query = query.where(Folder.account_id == account_id)
    query = (
        query.where(Folder.id == folder_id)
        if folder_id is not None
        else query.where(Folder.is_inbox.is_(True))
    )
    if mailbox_revision is not None and account_id is None:
        raise HTTPException(422, "A mailbox revision requires an account.")
    by_mailbox: dict[tuple[int, int], list[int]] = {}
    for aid, fid, revision in (await db.execute(query.order_by(Folder.id))).all():
        if mailbox_revision is not None and revision != mailbox_revision:
            raise HTTPException(409, "Mailbox changed. Reload before marking messages as read.")
        by_mailbox.setdefault((aid, revision), []).append(fid)
    await db.commit()
    results = await asyncio.gather(
        *(_mark_account_read(aid, revision, ids) for (aid, revision), ids in by_mailbox.items())
    )
    updated = sum(count for count, _ in results)
    failed = [fid for _, failures in results for fid in failures]
    return {"updated": updated, **({"failed_folders": failed} if failed else {})}


async def _logout(client) -> None:
    try:
        await asyncio.to_thread(client.logout)
    except Exception:
        logger.exception("IMAP logout failed")


async def _mark_account_read(
    aid: int, revision: int, folder_ids: list[int]
) -> tuple[int, list[int]]:
    updated, failed = 0, []
    async with (
        worker._account_locks.setdefault(aid, asyncio.Lock()),
        worker._sync_semaphore,
        async_session_factory() as db,
    ):
        with activity.track("Marking messages as read…", kind="flags", account_id=aid):
            try:
                account = await db.get(Account, aid)
                if (
                    account is None
                    or not account.is_active
                    or account.mailbox_revision != revision
                    or aid in replacing
                ):
                    return 0, folder_ids
                await db.commit()
                client = await open_imap_connection(db, account)
            except Exception:
                logger.exception("Bulk read connection failed for account %s", aid)
                return 0, folder_ids
            try:
                for fid in folder_ids:
                    try:
                        folder = await db.get(Folder, fid)
                        if folder is None or folder.account_id != aid:
                            failed.append(fid)
                            continue
                        await db.commit()
                        info = await asyncio.to_thread(
                            client.select_folder, folder.imap_path, readonly=False
                        )
                        uids = list(await asyncio.to_thread(client.search, ["UNSEEN"]))
                        for offset in range(0, len(uids), 500):
                            await asyncio.to_thread(
                                client.add_flags, uids[offset : offset + 500], [b"\\Seen"]
                            )
                        await worker.reset_validity(db, folder, info[b"UIDVALIDITY"])
                        await db.execute(
                            update(Message).where(Message.folder_id == fid).values(is_seen=True)
                        )
                        folder.unread_messages = 0
                        await db.commit()
                        updated += len(uids)
                        live.publish(
                            "folder",
                            account_id=aid,
                            folder_id=fid,
                            flags_only=True,
                            removed_only=True,
                        )
                    except Exception:
                        logger.exception("Bulk read failed for folder %s", fid)
                        failed.append(fid)
                        await db.rollback()
            finally:
                await _logout(client)
    if failed:
        request_sync(aid, set(failed), False)
    return updated, failed


@router.post("/batch", response_model=MessageBatchResult)
async def batch_messages(payload: MessageBatchRequest, db: DBSession) -> MessageBatchResult:
    actions = {
        action.id: action.seen if isinstance(action, BatchSeenAction) else None
        for action in payload.actions
    }
    errors = await _apply_message_actions(db, payload.account_id, actions)
    return MessageBatchResult(
        succeeded=[mid for mid in actions if mid not in errors],
        failed=[MessageBatchFailure(id=mid, error=errors[mid]) for mid in actions if mid in errors],
    )


async def _apply_message_actions(
    db: AsyncSession, aid: int, actions: dict[int, bool | None]
) -> dict[int, str]:
    errors = dict.fromkeys(actions, _MESSAGE_NOT_FOUND)
    reconcile = set()
    discover = False
    async with worker._account_locks.setdefault(aid, asyncio.Lock()):
        account = await db.get(Account, aid)
        if account is not None and account.is_active and aid not in replacing:
            folders: dict[tuple[int, str], list[tuple[int, int, int]]] = {}
            rows = await db.execute(
                select(Message.id, Message.uid, Message.uidvalidity, Folder.id, Folder.imap_path)
                .join(Folder)
                .where(Message.account_id == aid, Folder.account_id == aid, Message.id.in_(actions))
            )
            for mid, uid, validity, fid, path in rows:
                folders.setdefault((fid, path), []).append((mid, uid, validity))
                errors[mid] = "Could not update message on the mail server"
            await db.commit()
            if folders:
                with activity.track("Updating selected messages…", kind="flags", account_id=aid):
                    reconcile, discover = await _apply_batch(db, account, folders, actions, errors)
    if discover:
        request_sync(aid, None, True)
    elif reconcile:
        request_sync(aid, reconcile, False)
    return errors


async def _apply_batch(
    db: AsyncSession,
    account: Account,
    folders: dict[tuple[int, str], list[tuple[int, int, int]]],
    actions: dict[int, bool | None],
    errors: dict[int, str],
) -> tuple[set[int], bool]:
    aid = account.id
    reconcile = set()
    discover = False
    try:
        client = await open_imap_connection(db, account)
    except Exception:
        logger.exception("Batch connection failed for account %s", aid)
        return reconcile, discover
    try:
        trash_path = None
        trash_id = None
        if any(actions[mid] is None for rows in folders.values() for mid, _, _ in rows):
            try:
                trash_path = await asyncio.to_thread(imap_client.find_trash_folder, client)
            except Exception:
                logger.exception("Trash discovery failed for account %s", aid)
            if trash_path is not None:
                trash_id = await db.scalar(
                    select(Folder.id).where(
                        Folder.account_id == aid, Folder.imap_path == trash_path
                    )
                )
                await db.commit()
        for (fid, path), rows in folders.items():
            groups: dict[bool | None, dict[int, int]] = {}
            try:
                info = await asyncio.to_thread(client.select_folder, path, readonly=False)
                matching = {
                    mid: uid for mid, uid, validity in rows if info[b"UIDVALIDITY"] == validity
                }
                present = await asyncio.to_thread(
                    imap_client.fetch_flags, client, path, list(matching.values()), selected=True
                )
                for mid, _, _ in rows:
                    uid = matching.get(mid)
                    if uid in present:
                        groups.setdefault(actions[mid], {})[mid] = uid
                    else:
                        errors[mid] = _MESSAGE_STALE
                        reconcile.add(fid)
            except Exception:
                logger.exception("Batch selection failed for folder %s", fid)
                continue
            completed = {}
            for seen, targets in groups.items():
                uids = list(targets.values())
                if seen is None and (trash_path is None or trash_path == path):
                    error = _IN_TRASH if trash_path else _TRASH_MISSING
                    errors.update(dict.fromkeys(targets, error))
                    continue
                try:
                    if seen is None:
                        await asyncio.to_thread(
                            imap_client.move_selected_to_trash, client, uids, trash_path
                        )
                    else:
                        change = client.add_flags if seen else client.remove_flags
                        await asyncio.to_thread(change, uids, [b"\\Seen"])
                except imap_client.ScopedDeleteUnavailable as exc:
                    errors.update(dict.fromkeys(targets, str(exc)))
                    continue
                except Exception:
                    logger.exception("Batch mutation failed for folder %s", fid)
                    reconcile.add(fid)
                    if seen is None:
                        if trash_id is None:
                            discover = True
                        else:
                            reconcile.add(trash_id)
                    continue
                completed[seen] = list(targets)
                for mid in targets:
                    del errors[mid]
                if seen is None and trash_id is None:
                    discover = True
            if completed:
                cached = await _cache_batch(db, client, aid, fid, path, trash_path, completed)
                if not cached:
                    reconcile.add(fid)
                    if None in completed and trash_id is not None:
                        reconcile.add(trash_id)
    finally:
        await _logout(client)
    return reconcile, discover


async def _cache_batch(
    db: AsyncSession,
    client,
    aid: int,
    fid: int,
    path: str,
    trash_path: str | None,
    completed: dict[bool | None, list[int]],
) -> bool:
    paths = [path]
    moved = None in completed
    if moved and trash_path is not None:
        paths.append(trash_path)
    statuses = {}
    for folder_path in paths:
        try:
            statuses[folder_path] = await asyncio.to_thread(
                imap_sync.folder_status, client, folder_path
            )
        except Exception:
            logger.exception("Batch status refresh failed for folder %s", folder_path)

    changed = {fid}
    try:
        for seen, ids in completed.items():
            if seen is None:
                statement = delete(Message).where(Message.id.in_(ids))
            else:
                statement = update(Message).where(Message.id.in_(ids)).values(is_seen=seen)
            await db.execute(statement)
        for folder in await db.scalars(
            select(Folder).where(Folder.account_id == aid, Folder.imap_path.in_(paths))
        ):
            changed.add(folder.id)
            worker.apply_status(folder, statuses.get(folder.imap_path, {}))
        await db.commit()
    except Exception:
        logger.exception("Failed to cache completed batch for folder %s", fid)
        await db.rollback()
        return False
    for folder_id in changed:
        metadata = {"removed_only": True} if folder_id == fid and False not in completed else {}
        live.publish(
            "folder", account_id=aid, folder_id=folder_id, flags_only=not moved, **metadata
        )
    return len(statuses) == len(paths)


@asynccontextmanager
async def _message_mailboxes(
    db: AsyncSession,
    message_id: int,
    send_account_id: int | None = None,
    revision: int | None = None,
):
    source = await db.scalar(select(Message.account_id).where(Message.id == message_id))
    if source is None:
        raise HTTPException(404, "Message not found")
    target = send_account_id or source
    accounts = {source, target}
    revisions = dict(
        (
            await db.execute(
                select(Account.id, Account.mailbox_revision).where(Account.id.in_(accounts))
            )
        ).all()
    )
    await db.commit()
    async with AsyncExitStack() as locks:
        for aid in sorted(accounts):
            await locks.enter_async_context(worker._account_locks.setdefault(aid, asyncio.Lock()))
        if accounts & replacing:
            raise HTTPException(409, "Mailbox replacement is in progress.")
        if target != source or revision is not None:
            current = await db.scalar(select(Account.mailbox_revision).where(Account.id == target))
            if current is None:
                raise HTTPException(404, "Send-as account not found")
            if current != revisions.get(target) or (revision is not None and current != revision):
                raise HTTPException(
                    409, "Send-as mailbox changed. Reopen the message before sending."
                )
        yield


async def _fetch_raw(
    db: AsyncSession, message: Message, mark_seen: bool = False, activity_kind: str = "message"
) -> bytes:
    account = message.account
    label = (
        f"Downloading attachment from {account.name}…"
        if activity_kind == "attachment"
        else f"Opening message from {account.name}…"
    )
    with activity.track(
        label,
        kind=activity_kind,
        account_id=account.id,
        folder_id=message.folder_id,
        message_id=message.id,
    ):
        client = None
        try:
            client = await open_imap_connection(db, account)
            info = await asyncio.to_thread(
                client.select_folder, message.folder.imap_path, readonly=not mark_seen
            )
            validity = info[b"UIDVALIDITY"]
            if validity != message.uidvalidity:
                raise HTTPException(
                    status_code=404, detail="Message no longer exists on the mail server"
                )
            raw = await asyncio.to_thread(
                imap_client.fetch_full_message,
                client,
                message.folder.imap_path,
                message.uid,
                mark_seen,
                selected=True,
            )
            if mark_seen:
                status = await asyncio.to_thread(
                    imap_sync.folder_status, client, message.folder.imap_path
                )
                worker.apply_status(message.folder, status)
        except imap_client.MessageNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("Failed fetching message %s", message.id)
            raise HTTPException(
                status_code=502, detail="Could not fetch message from the mail server"
            ) from exc
        finally:
            if client is not None:
                try:
                    await asyncio.to_thread(client.logout)
                except Exception:
                    logger.exception("Logout failed after fetching message %s", message.id)
    return raw


async def _fetch_and_parse(db: AsyncSession, message: Message, mark_seen: bool) -> dict:
    return mail_parser.parse_full_message(await _fetch_raw(db, message, mark_seen))


@router.get("/{message_id}", response_model=MessageDetail)
async def get_message(message_id: int, db: DBSession, mark_seen: bool = True) -> MessageDetail:
    async with _message_mailboxes(db, message_id):
        result = await db.execute(
            select(Message)
            .where(Message.id == message_id)
            .options(selectinload(Message.account), selectinload(Message.folder))
        )
        message = result.scalar_one_or_none()
        if message is None:
            raise HTTPException(status_code=404, detail="Message not found")

        parsed = await _fetch_and_parse(db, message, mark_seen=mark_seen)

        if mark_seen and not message.is_seen:
            message.is_seen = True
            await db.commit()
            live.publish(
                "folder",
                account_id=message.account_id,
                folder_id=message.folder_id,
                flags_only=True,
            )
        elif mark_seen and db.dirty:
            await db.commit()

        return MessageDetail(
            id=message.id,
            account_id=message.account_id,
            account_name=message.account.name,
            account_color=message.account.color,
            folder_id=message.folder_id,
            subject=parsed.get("subject"),
            from_name=parsed.get("from_name"),
            from_addr=parsed.get("from_addr"),
            reply_to=parsed.get("reply_to", []),
            to_addrs=json.loads(parsed.get("to_addrs") or "[]"),
            cc_addrs=json.loads(parsed.get("cc_addrs") or "[]"),
            date_sent=parsed.get("date_sent"),
            text_body=parsed.get("text_body"),
            html_body=parsed.get("html_body"),
            attachments=[AttachmentMeta(**a) for a in parsed.get("attachments", [])],
            message_id_header=parsed.get("message_id_header"),
            references=parsed.get("references"),
        )


@router.get("/{message_id}/attachments/{part_index}")
async def get_attachment(message_id: int, part_index: str, db: DBSession):
    async with _message_mailboxes(db, message_id):
        result = await db.execute(
            select(Message)
            .where(Message.id == message_id)
            .options(selectinload(Message.account), selectinload(Message.folder))
        )
        message = result.scalar_one_or_none()
        if message is None:
            raise HTTPException(status_code=404, detail="Message not found")

        parsed = await _fetch_raw(db, message, activity_kind="attachment")
        try:
            payload, content_type, filename = mail_parser.extract_attachment_bytes(
                parsed, part_index
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Attachment not found") from exc
        encoded = quote(filename or "attachment", safe="")
        headers = {
            "Content-Disposition": f"attachment; filename=\"attachment\"; filename*=UTF-8''{encoded}",
            "X-Content-Type-Options": "nosniff",
        }
        return Response(content=payload, media_type=content_type, headers=headers)


@router.post("/{message_id}/flags", response_model=MessageOut)
async def update_flags(message_id: int, payload: FlagsUpdate, db: DBSession) -> Message:
    async with _message_mailboxes(db, message_id):
        result = await db.execute(
            select(Message)
            .where(Message.id == message_id)
            .options(selectinload(Message.account), selectinload(Message.folder))
        )
        message = result.scalar_one_or_none()
        if message is None:
            raise HTTPException(status_code=404, detail="Message not found")

        def _apply_flags():
            info = client.select_folder(message.folder.imap_path, readonly=False)
            if info[b"UIDVALIDITY"] != message.uidvalidity:
                raise HTTPException(404, "Message no longer exists on the mail server")
            if payload.seen is not None:
                (client.add_flags if payload.seen else client.remove_flags)(
                    [message.uid], [b"\\Seen"]
                )
            if payload.flagged is not None:
                (client.add_flags if payload.flagged else client.remove_flags)(
                    [message.uid], [b"\\Flagged"]
                )

        with activity.track(
            f"Updating read status for {message.account.name}…",
            kind="flags",
            account_id=message.account_id,
            folder_id=message.folder_id,
            message_id=message.id,
        ):
            client = await open_imap_connection(db, message.account)
            try:
                await asyncio.to_thread(_apply_flags)
                if payload.seen is not None:
                    message.is_seen = payload.seen
                if payload.flagged is not None:
                    message.is_flagged = payload.flagged
                status = await asyncio.to_thread(
                    imap_sync.folder_status, client, message.folder.imap_path
                )
                worker.apply_status(message.folder, status)
            finally:
                await asyncio.to_thread(client.logout)

        await db.commit()
        live.publish(
            "folder", account_id=message.account_id, folder_id=message.folder_id, flags_only=True
        )
        return MessageOut(
            **{
                k: v
                for k, v in message.__dict__.items()
                if k in MessageOut.model_fields and k not in ("to_addrs", "cc_addrs")
            },
            account_color=message.account.color,
            account_name=message.account.name,
            to_addrs=json.loads(message.to_addrs or "[]"),
            cc_addrs=json.loads(message.cc_addrs or "[]"),
        )


@router.delete("/{message_id}")
async def delete_message(message_id: int, db: DBSession) -> dict:
    aid = await db.scalar(select(Message.account_id).where(Message.id == message_id))
    if aid is None:
        raise HTTPException(status_code=404, detail="Message not found")
    await db.commit()

    errors = await _apply_message_actions(db, aid, {message_id: None})
    if error := errors.get(message_id):
        status = {
            _MESSAGE_NOT_FOUND: 404,
            _MESSAGE_STALE: 409,
            _TRASH_MISSING: 422,
            _IN_TRASH: 400,
            imap_client.SAFE_DELETE_UNAVAILABLE: 422,
        }.get(error, 502)
        raise HTTPException(status_code=status, detail=error)
    return {"deleted": True}


@router.post("/{message_id}/reply")
async def reply(message_id: int, payload: ReplyRequest, db: DBSession) -> SendResult:
    async with _message_mailboxes(db, message_id, payload.account_id, payload.mailbox_revision):
        result = await db.execute(
            select(Message)
            .where(Message.id == message_id)
            .options(selectinload(Message.account), selectinload(Message.folder))
        )
        original = result.scalar_one_or_none()
        if original is None:
            raise HTTPException(status_code=404, detail="Message not found")

        send_account_id = payload.account_id or original.account_id
        account_result = await db.execute(select(Account).where(Account.id == send_account_id))
        account = account_result.scalar_one_or_none()
        if account is None:
            raise HTTPException(status_code=404, detail="Send-as account not found")

        submission = SendResult(sent=True)
        with activity.track(
            f"Sending from {account.name}…",
            kind="send",
            account_id=account.id,
            message_id=message_id,
        ):
            if account.protocol == Protocol.OAUTH_MICROSOFT.value:
                token = await get_graph_token(db, account)
                await graph_client.send_mail(
                    access_token=token,
                    subject=payload.subject,
                    body_html=payload.body_html,
                    to=payload.to,
                    cc=payload.cc,
                    bcc=payload.bcc,
                    in_reply_to=original.message_id_header,
                    references=original.references,
                )
            else:
                mime = mail_parser.build_reply_mime(
                    from_addr=account.smtp_username,
                    to=payload.to,
                    cc=payload.cc,
                    bcc=payload.bcc,
                    subject=payload.subject,
                    body_html=payload.body_html,
                    original_message_id=original.message_id_header,
                    original_references=original.references,
                )
                submission = await outgoing_mail.send_smtp_and_save(db, account, mime)

        if submission.sent:
            original.is_answered = True
            try:
                await db.commit()
            except Exception:
                logger.exception("Could not cache reply status for message %s", message_id)
                warning = "InboxOne could not mark the original message as answered."
                submission.warning = " ".join(filter(None, (submission.warning, warning)))
        return submission


@router.post("/{message_id}/forward")
async def forward(message_id: int, payload: ForwardRequest, db: DBSession) -> SendResult:
    async with _message_mailboxes(db, message_id, payload.account_id, payload.mailbox_revision):
        result = await db.execute(select(Message).where(Message.id == message_id))
        original = result.scalar_one_or_none()
        if original is None:
            raise HTTPException(status_code=404, detail="Message not found")

        send_account_id = payload.account_id or original.account_id
        account_result = await db.execute(select(Account).where(Account.id == send_account_id))
        account = account_result.scalar_one_or_none()
        if account is None:
            raise HTTPException(status_code=404, detail="Send-as account not found")

        submission = SendResult(sent=True)
        with activity.track(
            f"Sending from {account.name}…",
            kind="send",
            account_id=account.id,
            message_id=message_id,
        ):
            if account.protocol == Protocol.OAUTH_MICROSOFT.value:
                token = await get_graph_token(db, account)
                await graph_client.send_mail(
                    access_token=token,
                    subject=payload.subject,
                    body_html=payload.body_html,
                    to=payload.to,
                    cc=payload.cc,
                    bcc=payload.bcc,
                )
            else:
                mime = mail_parser.build_forward_mime(
                    from_addr=account.smtp_username,
                    to=payload.to,
                    cc=payload.cc,
                    bcc=payload.bcc,
                    subject=payload.subject,
                    body_html=payload.body_html,
                )
                submission = await outgoing_mail.send_smtp_and_save(db, account, mime)

        return submission
