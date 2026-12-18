from __future__ import annotations

import asyncio
import logging
import time
from bisect import bisect_right
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import activity
from app.db.models import Account, Folder, Message
from app.db.session import async_session_factory
from app.services import imap_client, imap_sync
from app.services.account_connection import (
    close_imap_connection,
    open_imap_connection,
    run_imap_call,
)
from app.services.mail_parser import parse_header_block
from app.sync import live
from app.sync.mailbox_state import mailbox_lock, replacing, sync_slot

logger = logging.getLogger(__name__)
priority_folders: dict[int, set[int]] = {}
SYNC_BATCH_SIZE = 200


async def _discover_folders(client, db: AsyncSession, account: Account) -> list[int]:
    paths = set(await run_imap_call(client, imap_client.list_folders, client))
    existing = {folder.imap_path: folder for folder in account.folders}
    folders, changed = [], False
    for path in sorted(paths):
        folder = existing.get(path)
        if folder is None:
            folder = Folder(
                account_id=account.id,
                imap_path=path,
                display_name="Inbox" if path.lower() == "inbox" else path,
                is_inbox=path.lower() == "inbox",
            )
            db.add(folder)
            changed = True
        folders.append(folder)
    for path, folder in existing.items():
        if path not in paths:
            await db.delete(folder)
            changed = True
    await db.commit()
    if changed:
        live.publish("folders", account_id=account.id)
        from app.sync.scheduler import folders_changed

        folders_changed()
    return [folder.id for folder in folders]


async def reset_validity(db: AsyncSession, folder: Folder, validity: int) -> bool:
    if folder.last_uidvalidity == validity:
        return False
    await db.execute(delete(Message).where(Message.folder_id == folder.id))
    folder.last_uidvalidity = validity
    folder.last_seen_uid = 0
    folder.last_uidnext = None
    folder.highest_modseq = None
    folder.notification_uid = None
    folder.history_complete = False
    folder.reconcile_after_uid = 0
    folder.last_reconciled_at = None
    folder.last_sync_count = None
    return True


def apply_status(folder: Folder, status: dict) -> bool:
    changed = False
    for key, name in ((b"MESSAGES", "total_messages"), (b"UNSEEN", "unread_messages")):
        if key in status and getattr(folder, name) != status[key]:
            setattr(folder, name, status[key])
            changed = True
    return changed


async def cache_headers(
    db: AsyncSession, folder: Folder, headers: list, *, notifications: bool = False
) -> tuple[bool, list[Message]]:
    if not headers:
        return False, []
    cached = {
        m.uid: m
        for m in (
            await db.scalars(
                select(Message).where(
                    Message.folder_id == folder.id, Message.uid.in_([h.uid for h in headers])
                )
            )
        ).all()
    }
    changed = False
    messages = []
    for header in headers:
        message = cached.get(header.uid)
        if message is None:
            parsed = parse_header_block(header.header_bytes)
            parsed["date_sent"] = parsed["date_sent"] or header.internaldate
            message = Message(
                account_id=folder.account_id,
                folder_id=folder.id,
                uid=header.uid,
                uidvalidity=folder.last_uidvalidity,
                notification_eligible=False,
                size_bytes=header.size,
                has_attachments=b"multipart/mixed" in header.header_bytes.lower(),
                **parsed,
            )
            db.add(message)
            cached[header.uid] = message
            changed = True
        messages.append(message)
        if header.internaldate is not None and message.received_at != header.internaldate:
            message.received_at = header.internaldate
            changed = True
        if notifications and folder.notification_uid is not None:
            eligible = header.uid > folder.notification_uid
            if eligible and not message.notification_eligible:
                message.notification_eligible = True
                changed = True
        for name, flag in (
            ("is_seen", b"\\Seen"),
            ("is_flagged", b"\\Flagged"),
            ("is_answered", b"\\Answered"),
        ):
            value = flag in header.flags
            if getattr(message, name) != value:
                setattr(message, name, value)
                changed = True
    return changed, messages


async def _delete_uids(db, folder_id, uids) -> bool:
    values = list(uids)
    for offset in range(0, len(values), 500):
        await db.execute(
            delete(Message).where(
                Message.folder_id == folder_id, Message.uid.in_(values[offset : offset + 500])
            )
        )
    return bool(values)


async def _apply_flags(db, folder_id, flags) -> bool:
    changed = False
    uids = list(flags)
    for offset in range(0, len(uids), 500):
        messages = (
            await db.scalars(
                select(Message).where(
                    Message.folder_id == folder_id, Message.uid.in_(uids[offset : offset + 500])
                )
            )
        ).all()
        for message in messages:
            for name, flag in (
                ("is_seen", b"\\Seen"),
                ("is_flagged", b"\\Flagged"),
                ("is_answered", b"\\Answered"),
            ):
                value = flag in flags[message.uid]
                if getattr(message, name) != value:
                    setattr(message, name, value)
                    changed = True
    return changed


async def _known_uids(db: AsyncSession, folder_id: int) -> list[int]:
    with db.no_autoflush:
        return list(
            (
                await db.scalars(
                    select(Message.uid).where(Message.folder_id == folder_id).order_by(Message.uid)
                )
            ).all()
        )


async def _reconciliation_uids(
    db: AsyncSession, folder: Folder, known: list[int] | None
) -> Sequence[int]:
    limit = SYNC_BATCH_SIZE + 1
    if known is not None:
        position = bisect_right(known, folder.reconcile_after_uid)
        return known[position : position + limit] or known[:limit]
    query = (
        select(Message.uid).where(Message.folder_id == folder.id).order_by(Message.uid).limit(limit)
    )
    with db.no_autoflush:
        uids = (await db.scalars(query.where(Message.uid > folder.reconcile_after_uid))).all()
        if not uids and folder.reconcile_after_uid:
            uids = (await db.scalars(query)).all()
    return uids


async def _sync_folder(client, db: AsyncSession, account: Account, folder: Folder) -> bool:
    """One bounded pass. Return True when another new-mail batch is needed."""
    started = time.monotonic()
    status = await run_imap_call(client, imap_sync.folder_status, client, folder.imap_path)
    previous_total = folder.last_sync_count
    changed = apply_status(folder, status)
    validity = status[b"UIDVALIDITY"]
    reset = await reset_validity(db, folder, validity)
    modseq = status.get(b"HIGHESTMODSEQ") or None
    uidnext = status.get(b"UIDNEXT")
    if not reset and modseq and modseq == folder.highest_modseq and uidnext == folder.last_uidnext:
        folder.last_synced_at = datetime.now(UTC)
        await db.commit()
        if changed:
            live.publish("counts", account_id=account.id, folder_id=folder.id)
        logger.debug(
            "Mailbox account=%s folder=%s unchanged=True elapsed_ms=%.1f",
            account.id,
            folder.id,
            1000 * (time.monotonic() - started),
        )
        return False

    known = None
    if not reset and (
        folder.notification_uid is None
        or (
            folder.highest_modseq
            and await run_imap_call(client, imap_sync.supports, client, "QRESYNC")
        )
    ):
        known = await _known_uids(db, folder.id)
    await db.commit()
    selection = await run_imap_call(
        client,
        imap_sync.select_for_sync,
        client,
        folder.imap_path,
        folder.last_uidvalidity,
        folder.highest_modseq,
        known or [],
    )
    reset = await reset_validity(db, folder, selection.info[b"UIDVALIDITY"]) or reset
    if reset:
        known = []
    selected_next = selection.info.get(b"UIDNEXT", uidnext)
    selected_modseq = selection.info.get(b"HIGHESTMODSEQ") or None
    if b"NOMODSEQ" in selection.info:
        selected_modseq = None
    if b"EXISTS" in selection.info:
        folder.total_messages = selection.info[b"EXISTS"]

    initial = folder.notification_uid is None
    snapshot = None
    if (initial and known) or (
        not initial
        and not selection.resynchronized
        and (uidnext != folder.last_uidnext or status.get(b"MESSAGES") != previous_total)
    ):
        snapshot = sorted(await run_imap_call(client, client.search, ["ALL"]))
        if known is None:
            known = await _known_uids(db, folder.id)
        changed = await _delete_uids(db, folder.id, set(known) - set(snapshot)) or changed
    if initial:
        if snapshot is None:
            candidates = await run_imap_call(
                client,
                imap_sync.recent_uids,
                client,
                selection.info.get(b"UIDNEXT"),
                selection.info.get(b"EXISTS"),
                SYNC_BATCH_SIZE,
            )
        else:
            candidates = snapshot[-SYNC_BATCH_SIZE:]
        cutoff = (selected_next - 1) if selected_next else max(candidates, default=0)
        folder.notification_uid = cutoff
        target_uid = cutoff
        more = False
    else:
        if snapshot is not None:
            candidates = [uid for uid in snapshot if uid > folder.last_seen_uid]
        elif selected_next is not None and selected_next <= folder.last_seen_uid + 1:
            candidates = []
        else:
            upper = selected_next - 1 if selected_next else "*"
            candidates = sorted(
                await run_imap_call(
                    client, client.search, ["UID", f"{folder.last_seen_uid + 1}:{upper}"]
                )
            )
            candidates = [uid for uid in candidates if uid > folder.last_seen_uid]
        more = len(candidates) > SYNC_BATCH_SIZE
        candidates = candidates[:SYNC_BATCH_SIZE]
        target_uid = (
            candidates[-1]
            if candidates
            else (selected_next - 1 if selected_next else folder.last_seen_uid)
        )

    if candidates:
        headers = await run_imap_call(
            client, imap_client.fetch_headers, client, folder.imap_path, candidates, selected=True
        )
        headers_changed, _ = await cache_headers(db, folder, headers, notifications=not initial)
        changed = headers_changed or changed
    folder.last_seen_uid = max(folder.last_seen_uid, target_uid)

    if not reset and selection.resynchronized:
        changed = await _apply_flags(db, folder.id, selection.flags) or changed
        changed = await _delete_uids(db, folder.id, selection.vanished) or changed
    elif not reset and selection.mode != "basic" and selected_modseq:
        if known is None:
            with db.no_autoflush:
                highest_cached_uid = (
                    await db.scalar(
                        select(func.max(Message.uid)).where(Message.folder_id == folder.id)
                    )
                    or 0
                )
        else:
            highest_cached_uid = known[-1] if known else 0
        flags = await run_imap_call(
            client, imap_sync.changed_flags, client, highest_cached_uid, folder.highest_modseq
        )
        changed = await _apply_flags(db, folder.id, flags) or changed
    elif not reset:
        # Without MODSEQ, old cached history is reconciled in bounded portions.
        uids = await _reconciliation_uids(db, folder, known)
        if uids:
            batch = uids[:SYNC_BATCH_SIZE]
            flags = await run_imap_call(
                client, imap_client.fetch_flags, client, folder.imap_path, batch, selected=True
            )
            changed = await _apply_flags(db, folder.id, flags) or changed
            changed = await _delete_uids(db, folder.id, set(batch) - set(flags)) or changed
            if len(uids) > SYNC_BATCH_SIZE:
                folder.reconcile_after_uid = batch[-1]
            else:
                folder.reconcile_after_uid = 0
                folder.last_reconciled_at = datetime.now(UTC)

    folder.last_uidnext = selected_next if not more else None
    folder.highest_modseq = selected_modseq
    folder.last_sync_count = folder.total_messages
    folder.last_synced_at = datetime.now(UTC)
    await db.flush()
    count = await db.scalar(select(func.count(Message.id)).where(Message.folder_id == folder.id))
    folder.history_complete = folder.total_messages is not None and count >= folder.total_messages
    await db.commit()
    if changed or reset:
        live.publish("folder", account_id=account.id, folder_id=folder.id, reset=reset)
    logger.debug(
        "Mailbox account=%s folder=%s mode=%s candidates=%s cached=%s remote=%s elapsed_ms=%.1f",
        account.id,
        folder.id,
        selection.mode,
        len(candidates),
        count,
        folder.total_messages,
        1000 * (time.monotonic() - started),
    )
    return more


async def sync_account(
    account_id: int, folder_ids: set[int] | None = None, discover: bool = True
) -> None:
    lock = mailbox_lock(account_id)
    async with async_session_factory() as db:
        errors, client, account, cancelled = [], None, None, False
        revision = None
        try:
            account = await db.scalar(
                select(Account)
                .where(Account.id == account_id, Account.is_active.is_(True))
                .options(selectinload(Account.folders))
            )
            if account is None:
                return
            revision = account.mailbox_revision
            await db.commit()
            with activity.track(
                f"Syncing {account.name}…",
                kind="sync",
                account_id=account_id,
                folder_ids=folder_ids,
                state="queued",
            ):
                async with lock, sync_slot:
                    current_revision = await db.scalar(
                        select(Account.mailbox_revision).where(Account.id == account_id)
                    )
                    if account_id in replacing or current_revision != revision:
                        return
                    await db.commit()
                    with activity.track(
                        "Connecting to mail server…", kind="sync", account_id=account_id
                    ):
                        opening = asyncio.create_task(open_imap_connection(db, account))
                        try:
                            client = await asyncio.shield(opening)
                        except asyncio.CancelledError:
                            client = await opening
                            raise
                        discovered = (
                            await _discover_folders(client, db, account)
                            if discover
                            else [f.id for f in account.folders]
                        )
                live.account_errors.pop(account_id, None)
                remaining = list(discovered)
                while remaining:
                    urgent = priority_folders.get(account_id, set())
                    folder_id = next((fid for fid in remaining if fid in urgent), remaining[0])
                    remaining.remove(folder_id)
                    folder = await db.get(Folder, folder_id)
                    if folder is None or (
                        folder_ids is not None
                        and folder_id not in folder_ids
                        and folder_id not in urgent
                    ):
                        continue
                    priority_folders.get(account_id, set()).discard(folder_id)
                    path = folder.imap_path
                    try:
                        async with lock, sync_slot:
                            await db.refresh(folder)
                            with activity.track(
                                f"Syncing {path}…",
                                kind="sync",
                                account_id=account_id,
                                folder_id=folder_id,
                            ):
                                more = await _sync_folder(client, db, account, folder)
                            live.synced(account_id, folder_id)
                        if more:
                            from app.sync.requests import request_sync

                            request_sync(account_id, {folder_id}, False)
                    except Exception as exc:
                        logger.exception("Sync failed for account %s folder %s", account_id, path)
                        errors.append(f"{path}: {live.safe_error(exc)}")
                        live.sync_failed(account_id, folder_id, exc)
                        await db.rollback()
                        await db.refresh(account)
                    await asyncio.sleep(0)
                if discover:
                    # Populate unopened-folder counters after visible mail is ready.
                    # Baseline STATUS calls yield account ownership between folders.
                    targets = list(
                        (await db.scalars(select(Folder).where(Folder.id.in_(discovered)))).all()
                    )
                    await db.commit()
                    if imap_sync.supports(client, "LIST-STATUS"):
                        async with lock, sync_slot:
                            statuses = await run_imap_call(
                                client,
                                imap_sync.folder_statuses,
                                client,
                                [f.imap_path for f in targets],
                            )
                            counts_changed = False
                            for folder in targets:
                                counts_changed = (
                                    apply_status(folder, statuses.get(folder.imap_path, {}))
                                    or counts_changed
                                )
                            await db.commit()
                    else:
                        counts_changed = False
                        for folder in targets:
                            async with lock, sync_slot:
                                status = await run_imap_call(
                                    client, imap_sync.folder_status, client, folder.imap_path
                                )
                                counts_changed = apply_status(folder, status) or counts_changed
                                await db.commit()
                            await asyncio.sleep(0)
                    if counts_changed:
                        live.publish("counts", account_id=account_id)
        except asyncio.CancelledError:
            cancelled = True
            if client is not None:
                try:
                    await asyncio.to_thread(client.shutdown)
                except Exception:
                    logger.debug("Cancelled connection already closed", exc_info=True)
            raise
        except Exception as exc:
            logger.exception("Sync failed for account %s", account_id)
            errors.append(live.safe_error(exc))
            live.sync_failed(account_id, None, exc)
            await db.rollback()
        finally:
            if client is not None:
                await close_imap_connection(client)
            if not cancelled and account_id not in replacing and (account is not None or errors):
                status = update(Account).where(Account.id == account_id)
                if revision is not None:
                    status = status.where(Account.mailbox_revision == revision)
                await db.execute(
                    status.values(
                        last_sync_status="error" if errors else "ok",
                        last_sync_error="; ".join(errors) if errors else None,
                        last_sync_at=datetime.now(UTC),
                    )
                )
                await db.commit()
