"""Mailbox identity changes must isolate local IDs, jobs, credentials and provider mail."""

import asyncio
import json

import pytest
from sqlalchemy import select
from test_folder_sync import Mailbox, folders
from test_folder_sync import mail as mailbox_fixture

from app.api import routes_oauth_ms
from app.db.models import Account, Folder, Message, Protocol
from app.services import imap_client, mailbox_messages, oauth_microsoft
from app.sync import requests, worker
from app.sync.mailbox_state import replacing

mail = mailbox_fixture


async def edit(mail, **fields):
    response = await mail.client.put(f"/api/accounts/{mail.account_id}", json=fields)
    return response


async def set_connection(mail):
    async with mail.factory() as db:
        account = await db.get(Account, mail.account_id)
        account.imap_host = "mail.example.test"
        account.imap_username = "original@example.test"
        account.imap_password_enc = "original-password"
        await db.commit()


@pytest.mark.asyncio
async def test_password_renewal_and_unconfirmed_changes_keep_mail_and_credentials(mail):
    await set_connection(mail)
    await worker.sync_account(mail.account_id)
    before = await folders(mail)
    response = await edit(mail, imap_password="renewed-password")
    assert response.status_code == 200, response.text
    assert response.json()["mailbox_revision"] == 0
    assert await folders(mail) == before

    response = await edit(mail, imap_host="other.example.test", imap_password="unsaved")
    assert response.status_code == 409
    assert await folders(mail) == before
    async with mail.factory() as db:
        account = await db.get(Account, mail.account_id)
        assert account.imap_host == "mail.example.test"
        assert account.imap_username == "original@example.test"
        assert account.imap_password_enc == "renewed-password"
        assert len((await db.scalars(select(Message))).all()) == 2


@pytest.mark.asyncio
async def test_replacement_during_sync_isolates_overlapping_uids(mail, monkeypatch):
    await set_connection(mail)
    await worker.sync_account(mail.account_id)
    old_folder_ids = {row["id"] for row in (await folders(mail)).values()}
    old_query = await mail.client.post("/api/mailbox-queries", json={"account_id": mail.account_id})
    assert old_query.status_code == 200
    async with mail.factory() as db:
        old = await db.scalar(select(Message).where(Message.folder_id == min(old_folder_ids)))
        old_id = old.id

    original = mail.mailbox
    replacement = Mailbox()
    replacement.folders = {"INBOX": {1: ()}}
    replacement_fetch = replacement.fetch

    def fetch(uids, items):
        result = replacement_fetch(uids, items)
        if items == imap_client.HEADER_FETCH_ITEMS:
            result[1][b"BODY[HEADER]"] = b"Subject: Replacement message\r\n\r\n"
        return result

    opening, finish_opening = asyncio.Event(), asyncio.Event()

    async def connect(_db, account):
        if account.imap_username == "replacement@example.test":
            return replacement
        opening.set()
        await finish_opening.wait()
        return original

    monkeypatch.setattr(replacement, "fetch", fetch)
    monkeypatch.setattr(original, "shutdown", lambda: None, raising=False)
    monkeypatch.setattr(worker, "open_imap_connection", connect)
    monkeypatch.setattr(mailbox_messages, "open_imap_connection", connect)
    stale_sync = requests.request_sync(mail.account_id)
    async with asyncio.timeout(5):
        await opening.wait()
        requests.request_sync(mail.account_id, old_folder_ids, False)
        replace = asyncio.create_task(
            edit(
                mail,
                imap_username="replacement@example.test",
                imap_password="replacement-password",
                replace_mailbox_revision=0,
            )
        )
        try:
            while mail.account_id not in replacing:
                await asyncio.sleep(0)
            assert not replace.done()
            assert mail.account_id not in requests.pending
            assert requests.request_sync(mail.account_id) is None
        finally:
            finish_opening.set()
        response = await replace
    assert response.status_code == 200, response.text
    assert stale_sync.cancelled()
    assert response.json()["mailbox_revision"] == 1
    assert response.json()["last_sync_at"] is None
    async with mail.factory() as db:
        assert await db.scalar(select(Message.id)) is None
        folder = await db.scalar(select(Folder))
        assert folder.id > max(old_folder_ids)
        assert folder.last_uidvalidity is None
        assert folder.last_seen_uid == 0
        assert folder.notification_uid is None
        assert folder.highest_modseq is None
        assert folder.last_uidnext is None

    await requests.request_sync(mail.account_id)
    async with mail.factory() as db:
        row = await db.scalar(select(Message))
        assert row.id != old_id
        assert (row.subject, row.uidvalidity, row.uid) == ("Replacement message", 1, 1)
    assert (await mail.client.get(f"/api/messages/{old_id}")).status_code == 404
    assert (await mail.client.delete(f"/api/messages/{old_id}")).status_code == 404
    stale_bulk = await mail.client.post(
        f"/api/messages/mark-all-read?account_id={mail.account_id}&mailbox_revision=0"
    )
    assert stale_bulk.status_code == 409
    expired_query = await mail.client.get(f"/api/mailbox-queries/{old_query.json()['id']}")
    assert expired_query.status_code == 410
    stale_confirmation = await edit(
        mail, imap_username="another@example.test", replace_mailbox_revision=0
    )
    assert stale_confirmation.status_code == 409
    assert not original.moved and not replacement.moved
    assert not original.marked and not replacement.marked


def token_cache(principal, username, marker):
    return json.dumps(
        {
            "Account": {
                principal: {
                    "home_account_id": principal,
                    "realm": "test-tenant",
                    "username": username,
                }
            },
            "marker": marker,
        }
    )


@pytest.mark.asyncio
async def test_oauth_reconnect_checks_stable_principal_and_retains_previous_cache(
    mail, monkeypatch
):
    username = "original@example.test"
    previous = token_cache("principal-a", username, "original")
    async with mail.factory() as db:
        account = await db.get(Account, mail.account_id)
        account.protocol = Protocol.OAUTH_MICROSOFT.value
        account.imap_username = username
        account.oauth_token_cache_enc = previous
        await db.commit()

    async def reconnect(result):
        monkeypatch.setitem(
            routes_oauth_ms._pending_metadata,
            "test-flow",
            {"mode": "reconnect", "account_id": mail.account_id},
        )
        monkeypatch.setattr(oauth_microsoft, "poll_device_flow", lambda _: result)
        async with mail.factory() as db:
            return await routes_oauth_ms.poll("test-flow", db)

    for changed_principal, changed_username in (
        ("principal-b", username),
        ("principal-a", "other@example.test"),
        ("principal-a", None),
    ):
        result = await reconnect(
            {
                "status": "complete",
                "username": changed_username,
                "token_cache": token_cache(changed_principal, changed_username, "unverified"),
            }
        )
        assert result.status == "error"
        async with mail.factory() as db:
            account = await db.get(Account, mail.account_id)
            assert account.imap_username == username
            assert account.oauth_token_cache_enc == previous
            assert account.mailbox_revision == 0

    renewed = token_cache("principal-a", username.upper(), "renewed")
    result = await reconnect(
        {"status": "complete", "username": username.upper(), "token_cache": renewed}
    )
    assert result.status == "complete"
    async with mail.factory() as db:
        account = await db.get(Account, mail.account_id)
        assert account.imap_username == username
        assert account.oauth_token_cache_enc == renewed
        assert account.mailbox_revision == 0


@pytest.mark.asyncio
async def test_removal_waits_for_active_message_work_and_expires_search(mail, monkeypatch):
    from app.sync.mailbox_state import mailbox_lock

    await worker.sync_account(mail.account_id)
    async with mail.factory() as db:
        message_id = await db.scalar(select(Message.id).order_by(Message.id).limit(1))
    query = await mail.client.post("/api/mailbox-queries", json={"account_id": mail.account_id})
    query_id = query.json()["id"]

    entered, release = asyncio.Event(), asyncio.Event()

    async def open_message(_db, _account):
        entered.set()
        await release.wait()
        return mail.mailbox

    monkeypatch.setattr(mailbox_messages, "open_imap_connection", open_message)
    message = asyncio.create_task(mail.client.get(f"/api/messages/{message_id}?mark_seen=false"))
    async with asyncio.timeout(5):
        await entered.wait()
        removal = asyncio.create_task(mail.client.delete(f"/api/accounts/{mail.account_id}"))
        try:
            while mail.account_id not in replacing:
                await asyncio.sleep(0)
            assert not removal.done()
        finally:
            release.set()
        assert (await message).status_code == 200
        assert (await removal).status_code == 200

    assert not mailbox_lock(mail.account_id).locked()
    assert (await mail.client.get(f"/api/mailbox-queries/{query_id}")).status_code == 410
    assert (await mail.client.get(f"/api/messages/{message_id}")).status_code == 404
    async with mail.factory() as db:
        assert await db.get(Account, mail.account_id) is None
        assert await db.scalar(select(Message.id)) is None


@pytest.mark.asyncio
async def test_provider_timeout_closes_socket_and_releases_mailbox(mail, monkeypatch):
    from unittest.mock import Mock

    from app.sync.mailbox_state import mailbox_lock

    await worker.sync_account(mail.account_id)
    async with mail.factory() as db:
        message_id = await db.scalar(select(Message.id).order_by(Message.id).limit(1))

    logout = Mock()
    monkeypatch.setattr(mail.mailbox, "logout", logout)
    with monkeypatch.context() as failed:
        failed.setattr(mail.mailbox, "fetch", Mock(side_effect=TimeoutError("Timed out")))
        response = await mail.client.get(f"/api/messages/{message_id}?mark_seen=false")
    assert response.status_code == 502
    logout.assert_called_once()
    assert not mailbox_lock(mail.account_id).locked()
    assert (await mail.client.get(f"/api/messages/{message_id}?mark_seen=false")).status_code == 200


@pytest.mark.asyncio
async def test_cancellation_drains_provider_work_before_releasing_mailbox():
    from threading import Event

    from app.services.account_connection import run_imap_call
    from app.sync.mailbox_state import mailbox_lock

    entered = asyncio.Event()
    release = Event()
    drained = Event()
    loop = asyncio.get_running_loop()
    client = Mailbox()

    def blocked_fetch():
        loop.call_soon_threadsafe(entered.set)
        release.wait(5)
        drained.set()
        raise TimeoutError("Socket interrupted")

    client.shutdown = release.set

    async def work():
        async with mailbox_lock(900001):
            await run_imap_call(client, blocked_fetch)

    task = asyncio.create_task(work())
    async with asyncio.timeout(5):
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with mailbox_lock(900001):
            assert drained.is_set()
