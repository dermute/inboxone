from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import NamedTuple

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import activity
from app.db.models import Account, Folder, Message
from app.db.session import async_session_factory
from app.schemas.message import (
    ForwardRequest,
    ReplyRequest,
    SendResult,
)
from app.services import imap_client, imap_message, imap_sync, mail_parser, outgoing_mail
from app.services.account_connection import (
    close_imap_connection,
    open_imap_connection,
    run_imap_call,
)
from app.services.errors import ServiceError
from app.sync import live, worker
from app.sync.mailbox_state import lock_mailboxes, mailbox_lock, replacing, sync_slot
from app.sync.requests import request_sync

logger = logging.getLogger(__name__)

_MESSAGE_NOT_FOUND = "Message not found on this account"
_MESSAGE_STALE = "Message no longer exists on the mail server"
_TRASH_MISSING = "Could not find a Trash folder on this account"
_IN_TRASH = "Message is already in Trash"


class FlagChanges(NamedTuple):
    seen: bool | None = None
    flagged: bool | None = None

    def values(self) -> dict[str, bool]:
        return {
            name: value
            for name, value in (("is_seen", self.seen), ("is_flagged", self.flagged))
            if value is not None
        }


def _change_flags(client, uids: list[int], flags: FlagChanges) -> None:
    for value, name in ((flags.seen, b"\\Seen"), (flags.flagged, b"\\Flagged")):
        if value is not None:
            change = client.add_flags if value else client.remove_flags
            change(uids, [name])


async def mark_all_read(
    db: AsyncSession,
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
    by_mailbox: dict[tuple[int, int], list[int]] = {}
    for aid, fid, revision in (await db.execute(query.order_by(Folder.id))).all():
        if mailbox_revision is not None and revision != mailbox_revision:
            raise ServiceError(409, "Mailbox changed. Reload before marking messages as read.")
        by_mailbox.setdefault((aid, revision), []).append(fid)
    await db.commit()
    results = await asyncio.gather(
        *(_mark_account_read(aid, revision, ids) for (aid, revision), ids in by_mailbox.items())
    )
    updated = sum(count for count, _ in results)
    failed = [fid for _, failures in results for fid in failures]
    return {"updated": updated, **({"failed_folders": failed} if failed else {})}


async def _mark_account_read(
    aid: int, revision: int, folder_ids: list[int]
) -> tuple[int, list[int]]:
    updated, failed = 0, []
    async with (
        mailbox_lock(aid),
        sync_slot,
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
                        info = await run_imap_call(
                            client, client.select_folder, folder.imap_path, readonly=False
                        )
                        uids = list(await run_imap_call(client, client.search, ["UNSEEN"]))
                        for offset in range(0, len(uids), 500):
                            await run_imap_call(
                                client,
                                _change_flags,
                                client,
                                uids[offset : offset + 500],
                                FlagChanges(seen=True),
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
                await close_imap_connection(client)
    if failed:
        request_sync(aid, set(failed), False)
    return updated, failed


async def apply_message_actions(
    db: AsyncSession, aid: int, actions: dict[int, FlagChanges | None]
) -> dict[int, str]:
    async with mailbox_lock(aid):
        account = await db.get(Account, aid)
        if account is None or not account.is_active or aid in replacing:
            return dict.fromkeys(actions, _MESSAGE_NOT_FOUND)
        errors, reconcile, discover = await _apply_actions_locked(db, account, actions)
    _request_reconciliation(aid, reconcile, discover)
    return errors


async def _apply_actions_locked(
    db: AsyncSession, account: Account, actions: dict[int, FlagChanges | None]
) -> tuple[dict[int, str], set[int], bool]:
    aid = account.id
    errors = dict.fromkeys(actions, _MESSAGE_NOT_FOUND)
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
    if not folders:
        return errors, set(), False
    with activity.track("Updating selected messages…", kind="flags", account_id=aid):
        reconcile, discover = await _apply_batch(db, account, folders, actions, errors)
    return errors, reconcile, discover


def _request_reconciliation(aid: int, reconcile: set[int], discover: bool) -> None:
    if discover:
        request_sync(aid, None, True)
    elif reconcile:
        request_sync(aid, reconcile, False)


async def _apply_batch(
    db: AsyncSession,
    account: Account,
    folders: dict[tuple[int, str], list[tuple[int, int, int]]],
    actions: dict[int, FlagChanges | None],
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
                trash_path = await run_imap_call(client, imap_client.find_trash_folder, client)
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
            groups: dict[FlagChanges | None, dict[int, int]] = {}
            try:
                info = await run_imap_call(client, client.select_folder, path, readonly=False)
                matching = {
                    mid: uid for mid, uid, validity in rows if info[b"UIDVALIDITY"] == validity
                }
                present = await run_imap_call(
                    client,
                    imap_client.fetch_flags,
                    client,
                    path,
                    list(matching.values()),
                    selected=True,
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
            for flags, targets in groups.items():
                uids = list(targets.values())
                if flags is None and (trash_path is None or trash_path == path):
                    error = _IN_TRASH if trash_path else _TRASH_MISSING
                    errors.update(dict.fromkeys(targets, error))
                    continue
                try:
                    if flags is None:
                        await run_imap_call(
                            client, imap_client.move_selected_to_trash, client, uids, trash_path
                        )
                    else:
                        await run_imap_call(client, _change_flags, client, uids, flags)
                except imap_client.ScopedDeleteUnavailable as exc:
                    errors.update(dict.fromkeys(targets, str(exc)))
                    continue
                except Exception:
                    logger.exception("Batch mutation failed for folder %s", fid)
                    reconcile.add(fid)
                    if flags is None:
                        if trash_id is None:
                            discover = True
                        else:
                            reconcile.add(trash_id)
                    continue
                completed[flags] = list(targets)
                for mid in targets:
                    del errors[mid]
                if flags is None and trash_id is None:
                    discover = True
            if completed:
                cached = await _cache_batch(db, client, aid, fid, path, trash_path, completed)
                if not cached:
                    reconcile.add(fid)
                    if None in completed and trash_id is not None:
                        reconcile.add(trash_id)
    finally:
        await close_imap_connection(client)
    return reconcile, discover


async def _cache_batch(
    db: AsyncSession,
    client,
    aid: int,
    fid: int,
    path: str,
    trash_path: str | None,
    completed: dict[FlagChanges | None, list[int]],
) -> bool:
    paths = [path]
    moved = None in completed
    if moved and trash_path is not None:
        paths.append(trash_path)
    statuses = {}
    for folder_path in paths:
        try:
            statuses[folder_path] = await run_imap_call(
                client, imap_sync.folder_status, client, folder_path
            )
        except Exception:
            logger.exception("Batch status refresh failed for folder %s", folder_path)

    changed = {fid}
    try:
        for flags, ids in completed.items():
            if flags is None:
                statement = delete(Message).where(Message.id.in_(ids))
            elif values := flags.values():
                statement = update(Message).where(Message.id.in_(ids)).values(**values)
            else:
                continue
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
        metadata = (
            {"removed_only": True}
            if folder_id == fid and all(flags is None or flags.seen is True for flags in completed)
            else {}
        )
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
        raise ServiceError(404, "Message not found")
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
    async with lock_mailboxes(*accounts):
        if accounts & replacing:
            raise ServiceError(409, "Mailbox replacement is in progress.")
        if target != source or revision is not None:
            current = await db.scalar(select(Account.mailbox_revision).where(Account.id == target))
            if current is None:
                raise ServiceError(404, "Send-as account not found")
            if current != revisions.get(target) or (revision is not None and current != revision):
                raise ServiceError(
                    409, "Send-as mailbox changed. Reopen the message before sending."
                )
        yield


@asynccontextmanager
async def _message_connection(
    db: AsyncSession, message: Message, mark_seen: bool = False, activity_kind: str = "message"
):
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
            info = await run_imap_call(
                client, client.select_folder, message.folder.imap_path, readonly=not mark_seen
            )
            validity = info[b"UIDVALIDITY"]
            if validity != message.uidvalidity:
                raise ServiceError(
                    status_code=404, detail="Message no longer exists on the mail server"
                )
            yield client
        except imap_client.MessageNotFoundError as exc:
            raise ServiceError(status_code=404, detail=str(exc)) from exc
        except ServiceError:
            raise
        except Exception as exc:
            logger.warning("Failed fetching message %s (%s)", message.id, type(exc).__name__)
            raise ServiceError(
                status_code=502, detail="Could not fetch message from the mail server"
            ) from exc
        finally:
            if client is not None:
                await close_imap_connection(client)


async def _fetch_and_parse(db: AsyncSession, message: Message, mark_seen: bool) -> dict:
    selective = (
        message.has_attachments
        and (message.size_bytes or 0) >= imap_message.SELECTIVE_FETCH_MIN_SIZE
    )
    path = message.folder.imap_path
    async with _message_connection(db, message, mark_seen) as client:
        result = await run_imap_call(
            client,
            imap_message.fetch_for_display,
            client,
            path,
            message.uid,
            mark_seen,
            selective=selective,
        )
        if mark_seen:
            status = await run_imap_call(client, imap_sync.folder_status, client, path)
            worker.apply_status(message.folder, status)
    if isinstance(result, bytes):
        return await asyncio.to_thread(mail_parser.parse_full_message, result)
    return result


async def _fetch_raw(db: AsyncSession, message: Message, *, activity_kind: str) -> bytes:
    async with _message_connection(db, message, activity_kind=activity_kind) as client:
        return await run_imap_call(
            client,
            imap_client.fetch_full_message,
            client,
            message.folder.imap_path,
            message.uid,
            False,
            selected=True,
        )


async def _load_message(db: AsyncSession, message_id: int) -> Message:
    message = await db.scalar(
        select(Message)
        .where(Message.id == message_id)
        .options(selectinload(Message.account), selectinload(Message.folder))
    )
    if message is None:
        raise ServiceError(404, "Message not found")
    return message


async def get_message(
    message_id: int, db: AsyncSession, mark_seen: bool = True, *, included_only: bool = False
) -> tuple[Message, dict]:
    async with _message_mailboxes(db, message_id):
        message = await _load_message(db, message_id)
        if included_only and (not message.account.is_active or not message.folder.is_inbox):
            raise ServiceError(404, "Message not found")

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

        return message, parsed


async def get_attachment(message_id: int, part_index: str, db: AsyncSession):
    async with _message_mailboxes(db, message_id):
        message = await _load_message(db, message_id)

        raw = await _fetch_raw(db, message, activity_kind="attachment")
        try:
            payload, content_type, filename = await asyncio.to_thread(
                mail_parser.extract_attachment_bytes, raw, part_index
            )
        except ValueError as exc:
            raise ServiceError(status_code=404, detail="Attachment not found") from exc
        return payload, content_type, filename


async def update_flags(message_id: int, flags: FlagChanges, db: AsyncSession) -> Message:
    aid = await _message_account(db, message_id)
    reconcile, discover = set(), False
    try:
        async with mailbox_lock(aid):
            if aid in replacing:
                raise ServiceError(409, "Mailbox replacement is in progress.")
            account = await db.get(Account, aid)
            if account is None:
                raise ServiceError(404, "Message not found")
            errors, reconcile, discover = await _apply_actions_locked(
                db, account, {message_id: flags}
            )
            if error := errors.get(message_id):
                status = 404 if error in {_MESSAGE_NOT_FOUND, _MESSAGE_STALE} else 502
                raise ServiceError(status, error)
            return await _load_message(db, message_id)
    finally:
        _request_reconciliation(aid, reconcile, discover)


async def delete_message(message_id: int, db: AsyncSession) -> None:
    aid = await _message_account(db, message_id)
    errors = await apply_message_actions(db, aid, {message_id: None})
    if error := errors.get(message_id):
        status = {
            _MESSAGE_NOT_FOUND: 404,
            _MESSAGE_STALE: 409,
            _TRASH_MISSING: 422,
            _IN_TRASH: 400,
            imap_client.SAFE_DELETE_UNAVAILABLE: 422,
        }.get(error, 502)
        raise ServiceError(status, error)


async def _message_account(db: AsyncSession, message_id: int) -> int:
    aid = await db.scalar(select(Message.account_id).where(Message.id == message_id))
    if aid is None:
        raise ServiceError(404, "Message not found")
    await db.commit()
    return aid


async def send_from_message(
    message_id: int, payload: ReplyRequest | ForwardRequest, db: AsyncSession, *, reply: bool
) -> SendResult:
    async with _message_mailboxes(db, message_id, payload.account_id, payload.mailbox_revision):
        original = await db.get(Message, message_id)
        if original is None:
            raise ServiceError(404, "Message not found")
        account = await db.get(Account, payload.account_id or original.account_id)
        if account is None:
            raise ServiceError(404, "Send-as account not found")

        # End the read transaction while the provider accepts the submission.
        await db.commit()
        submission = await outgoing_mail.send(
            db, account, payload, message_id, original if reply else None
        )
        if reply and submission.sent:
            original.is_answered = True
            try:
                await db.commit()
            except Exception:
                logger.exception("Could not cache reply status for message %s", message_id)
                warning = "inboxone could not mark the original message as answered."
                submission.warning = " ".join(filter(None, (submission.warning, warning)))
        return submission


@asynccontextmanager
async def reply_source(db: AsyncSession, message_id: int):
    """Load headers without marking the original as seen, holding the mailbox lock."""
    async with _message_mailboxes(db, message_id):
        message = await _load_message(db, message_id)
        if (
            not message.account.is_active
            or not message.folder.is_inbox
            or message.account_id != message.folder.account_id
        ):
            raise ServiceError(404, "Message not found")
        await db.commit()
        async with _message_connection(db, message) as client:
            headers = await run_imap_call(
                client,
                imap_client.fetch_headers,
                client,
                message.folder.imap_path,
                [message.uid],
                selected=True,
            )
        if not headers or not headers[0].header_bytes:
            raise ServiceError(404, _MESSAGE_STALE)
        yield message, headers[0].header_bytes
