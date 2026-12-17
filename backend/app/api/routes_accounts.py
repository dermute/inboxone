import asyncio

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload

from app.core import activity
from app.core.security import require_session
from app.db.models import Account, Folder, Message, Protocol
from app.db.session import DBSession
from app.schemas.account import (
    AccountCreateBasic,
    AccountOut,
    AccountUpdateBasic,
    FolderListUpdate,
    FolderOut,
    TestConnectionResult,
)
from app.services import smtp_client
from app.services.account_connection import open_imap_connection
from app.sync import live, worker
from app.sync.mailbox_state import configuration_locks, replacing

router = APIRouter(
    prefix="/api/accounts", tags=["accounts"], dependencies=[Depends(require_session)]
)


async def _get_account_or_404(db: AsyncSession, account_id: int) -> Account:
    result = await db.execute(
        select(Account).where(Account.id == account_id).options(selectinload(Account.folders))
    )
    account = result.scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")
    return account


def _sync_scheduler_upsert(account_id: int) -> None:
    from app.sync.scheduler import schedule_account_sync

    schedule_account_sync(account_id)


def _sync_scheduler_remove(account_id: int) -> None:
    from app.sync.scheduler import unschedule_account_sync

    unschedule_account_sync(account_id)


_ACCOUNT_LIST_COLUMNS = (
    Account.id,
    Account.mailbox_revision,
    Account.name,
    Account.color,
    Account.protocol,
    Account.is_active,
    Account.imap_host,
    Account.imap_port,
    Account.imap_use_tls,
    Account.imap_username,
    Account.smtp_host,
    Account.smtp_port,
    Account.smtp_use_tls,
    Account.smtp_username,
    Account.oauth_client_id,
    Account.oauth_tenant,
    Account.sync_interval_seconds,
    Account.last_sync_at,
    Account.last_sync_status,
    Account.last_sync_error,
)


async def _populate_unread_counts(db: AsyncSession, folders: list[Folder]) -> None:
    unknown = [folder.id for folder in folders if folder.unread_messages is None]
    counts = (
        dict(
            (
                await db.execute(
                    select(Message.folder_id, func.count(Message.id))
                    .where(Message.folder_id.in_(unknown), Message.is_seen.is_(False))
                    .group_by(Message.folder_id)
                )
            ).all()
        )
        if unknown
        else {}
    )
    for folder in folders:
        folder.unread_count = (
            folder.unread_messages
            if folder.unread_messages is not None
            else counts.get(folder.id, 0)
        )


@router.get("", response_model=list[AccountOut])
async def list_accounts(db: DBSession) -> list[Account]:
    # load_only deliberately excludes the encrypted credential/token columns - none
    # of them are in AccountOut anyway, and loading (and thus decrypting) them here
    # would let one account with an undecryptable secret break the whole listing.
    result = await db.execute(
        select(Account).options(load_only(*_ACCOUNT_LIST_COLUMNS), selectinload(Account.folders))
    )
    accounts = list(result.scalars().all())

    await _populate_unread_counts(
        db, [folder for account in accounts for folder in account.folders]
    )

    return accounts


@router.post("", response_model=AccountOut)
async def create_account(payload: AccountCreateBasic, db: DBSession) -> Account:
    account = Account(
        name=payload.name,
        color=payload.color,
        protocol=Protocol.IMAP_BASIC.value,
        imap_host=payload.imap_host,
        imap_port=payload.imap_port,
        imap_use_tls=payload.imap_use_tls,
        imap_username=payload.imap_username,
        imap_password_enc=payload.imap_password,
        smtp_host=payload.smtp_host,
        smtp_port=payload.smtp_port,
        smtp_use_tls=payload.smtp_use_tls,
        smtp_username=payload.smtp_username,
        smtp_password_enc=payload.smtp_password,
        sync_interval_seconds=payload.sync_interval_seconds,
    )
    db.add(account)
    await db.commit()
    await db.refresh(account, attribute_names=["folders"])

    # Discovery adds all other selectable folders during the first sync.
    inbox = Folder(account_id=account.id, imap_path="INBOX", display_name="Inbox", is_inbox=True)
    db.add(inbox)
    await db.commit()
    await db.refresh(account, attribute_names=["folders"])

    _sync_scheduler_upsert(account.id)
    return account


def _mailbox_identity(account: Account, updates: dict) -> tuple[str | None, str | None]:
    return updates.get("imap_host", account.imap_host), updates.get(
        "imap_username", account.imap_username
    )


@router.put("/{account_id}", response_model=AccountOut)
async def update_account(account_id: int, payload: AccountUpdateBasic, db: DBSession) -> Account:
    from app.sync.scheduler import stop_mailbox_work

    updates = payload.model_dump(exclude_unset=True, exclude={"replace_mailbox_revision"})
    async with configuration_locks.setdefault(account_id, asyncio.Lock()):
        account = await _get_account_or_404(db, account_id)
        replacement = _mailbox_identity(account, updates) != _mailbox_identity(account, {})
        confirmed_revision = payload.replace_mailbox_revision
        if confirmed_revision is not None and confirmed_revision != account.mailbox_revision:
            raise HTTPException(409, "Mailbox changed. Reload the account before saving.")
        if replacement:
            if account.protocol != Protocol.IMAP_BASIC.value:
                raise HTTPException(422, "Microsoft mailbox identity is managed by Microsoft.")
            if confirmed_revision is None:
                raise HTTPException(409, "Confirm mailbox replacement before saving.")
            host, username = _mailbox_identity(account, updates)
            if not host or not host.strip() or not username or not username.strip():
                raise HTTPException(422, "Enter an IMAP host and username for the new mailbox.")

        try:
            # Release the read transaction while the current mailbox work finishes.
            await db.commit()
            if replacement:
                await stop_mailbox_work(account_id)
            async with worker._account_locks.setdefault(account_id, asyncio.Lock()):
                account = await _get_account_or_404(db, account_id)
                for key, value in updates.items():
                    if key == "imap_password":
                        account.imap_password_enc = value
                    elif key == "smtp_password":
                        account.smtp_password_enc = value
                    else:
                        setattr(account, key, value)
                if replacement:
                    await db.execute(delete(Folder).where(Folder.account_id == account_id))
                    db.add(
                        Folder(
                            account_id=account_id,
                            imap_path="INBOX",
                            display_name="Inbox",
                            is_inbox=True,
                        )
                    )
                    account.mailbox_revision += 1
                    account.last_sync_at = None
                    account.last_sync_status = None
                    account.last_sync_error = None
                await db.commit()
                await db.refresh(account, attribute_names=["folders"])
                await _populate_unread_counts(db, account.folders)
                if replacement:
                    live.publish(
                        "mailbox_replaced", account_id=account_id, revision=account.mailbox_revision
                    )
        finally:
            replacing.discard(account_id)
            _sync_scheduler_upsert(account_id)
        return account


@router.delete("/{account_id}")
async def delete_account(account_id: int, db: DBSession) -> dict:
    async with configuration_locks.setdefault(account_id, asyncio.Lock()):
        # Deliberately a raw delete-by-id rather than loading the account first: it must
        # be possible to remove an account even if its stored credentials can no longer
        # be decrypted. Folders/messages are cleaned up by the DB's ON DELETE CASCADE
        # (SQLite foreign key enforcement is turned on in db/session.py).
        result = await db.execute(delete(Account).where(Account.id == account_id))
        await db.commit()
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="Account not found")
        _sync_scheduler_remove(account_id)
        return {"ok": True}


@router.post("/{account_id}/test-connection", response_model=TestConnectionResult)
async def test_connection(account_id: int, db: DBSession) -> TestConnectionResult:
    if account_id in replacing:
        raise HTTPException(409, "Mailbox replacement is in progress.")
    async with worker._account_locks.setdefault(account_id, asyncio.Lock()):
        account = await _get_account_or_404(db, account_id)

        with activity.track(f"Testing {account.name}…", kind="test", account_id=account.id):
            imap_ok, imap_error = True, None
            try:
                client = await open_imap_connection(db, account)
                client.logout()
            except Exception as exc:  # noqa: BLE001 - surfaced to the caller, not swallowed silently
                imap_ok, imap_error = False, str(exc)

            if account.protocol != Protocol.IMAP_BASIC.value:
                return TestConnectionResult(imap_ok=imap_ok, imap_error=imap_error)

            smtp_ok, smtp_error = True, None
            try:
                await smtp_client.test_smtp_connection(
                    host=account.smtp_host,
                    port=account.smtp_port,
                    use_tls=account.smtp_use_tls,
                    username=account.smtp_username,
                    password=account.smtp_password_enc,
                )
            except Exception as exc:  # noqa: BLE001
                smtp_ok, smtp_error = False, str(exc)

        return TestConnectionResult(
            imap_ok=imap_ok, imap_error=imap_error, smtp_ok=smtp_ok, smtp_error=smtp_error
        )


@router.get("/{account_id}/folders", response_model=list[FolderOut])
async def list_account_folders(account_id: int, db: DBSession) -> list[Folder]:
    account = await _get_account_or_404(db, account_id)
    await _populate_unread_counts(db, account.folders)
    return account.folders


@router.put("/{account_id}/folders", response_model=list[FolderOut])
async def update_account_folders(
    account_id: int, payload: FolderListUpdate, db: DBSession
) -> list[Folder]:
    async with configuration_locks.setdefault(account_id, asyncio.Lock()):
        account = await _get_account_or_404(db, account_id)
        existing = {f.imap_path: f for f in account.folders}
        if any(selection.imap_path not in existing for selection in payload.folders):
            raise HTTPException(status_code=404, detail="Folder not found")
        for selection in payload.folders:
            folder = existing[selection.imap_path]
            folder.is_inbox = selection.is_inbox
            if selection.display_name:
                folder.display_name = selection.display_name
        await db.commit()
        await db.refresh(account, attribute_names=["folders"])
        _sync_scheduler_upsert(account.id)
        await _populate_unread_counts(db, account.folders)
        return account.folders
