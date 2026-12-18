"""Sparse folder synchronization and inbox API integration."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import routes_accounts, routes_mailbox_queries, routes_messages, routes_sync
from app.core.security import require_session
from app.db.models import Account, Folder, Message
from app.db.session import Base, get_db
from app.services import imap_client, mailbox_messages, mailbox_queries
from app.sync import mailbox_state, worker


class Mailbox:
    def __init__(self):
        self.folders = {"INBOX": {1: ()}, "Archive/Old": {1: (b"\\Seen",)}}
        self.selected = None
        self.validity = 1
        self.failed_folder = None
        self.fail_header_batch = None
        self.header_batches = []
        self.marked = []
        self.unmarked = []
        self.moved = []
        self.list_error = False
        self.selects = []
        self.searches = []
        self.fetches = []

    def list_folders(self):
        if self.list_error:
            raise RuntimeError("LIST unavailable")
        return [((), b"/", path) for path in self.folders] + [((b"\\Noselect",), b"/", "Archive")]

    def select_folder(self, path, readonly=True):
        if path == self.failed_folder:
            raise RuntimeError("Folder unavailable")
        self.selected = path
        self.selects.append(path)
        return {
            b"UIDVALIDITY": self.validity,
            b"UIDNEXT": max(self.folders[path], default=0) + 1,
            b"EXISTS": len(self.folders[path]),
        }

    def folder_status(self, path, items=None):
        return {
            b"UIDVALIDITY": self.validity,
            b"UIDNEXT": max(self.folders[path], default=0) + 1,
            b"MESSAGES": len(self.folders[path]),
            b"UNSEEN": sum(b"\\Seen" not in flags for flags in self.folders[path].values()),
        }

    def search(self, criteria, charset=None):
        self.searches.append((self.selected, criteria))

        messages = self.folders[self.selected]

        def compile_criteria(tokens):
            def term(index):
                token = tokens[index]
                if isinstance(token, list):
                    return compile_criteria(token), index + 1
                if token == "ALL":
                    return lambda uid: True, index + 1
                if token == "UNSEEN":
                    return lambda uid: b"\\Seen" not in messages[uid], index + 1
                if token == "OR":
                    left, index = term(index + 1)
                    right, index = term(index)
                    return lambda uid: left(uid) or right(uid), index
                if token == "UID":
                    low, high = tokens[index + 1].split(":")
                    first = int(low)
                    last = max(messages, default=0) if high == "*" else int(high)
                    return lambda uid: first <= uid <= last, index + 2
                search = tokens[index + 1].lower()
                if token == "SUBJECT":
                    return lambda uid: search in f"mail {uid}", index + 2
                value = {"FROM": "sender@example.com", "TO": "", "CC": ""}[token]
                return lambda uid: search in value, index + 2

            terms = []
            index = 0
            while index < len(tokens):
                match, index = term(index)
                terms.append(match)
            return lambda uid: all(match(uid) for match in terms)

        match = compile_criteria(criteria)
        return [uid for uid in messages if match(uid)]

    def fetch(self, uids, items):
        self.fetches.append((self.selected, list(uids), items))
        if items == imap_client.HEADER_FETCH_ITEMS:
            self.header_batches.append(list(uids))
            if len(self.header_batches) == self.fail_header_batch:
                raise RuntimeError("Interrupted fetch")
        result = {}
        for uid in uids:
            if uid not in self.folders[self.selected]:
                continue
            if items == ["BODY[]"]:
                self.folders[self.selected][uid] = (b"\\Seen",)
            raw = f"Subject: Mail {uid}\r\nFrom: sender@example.com\r\n\r\nHello".encode()
            result[uid] = {
                b"FLAGS": self.folders[self.selected][uid],
                b"BODY[HEADER]": raw,
                b"BODY[]": raw,
                b"INTERNALDATE": datetime(2026, 1, 1, tzinfo=UTC),
            }
        return result

    def add_flags(self, uids, flags):
        self.marked.append((self.selected, list(uids)))
        for uid in uids:
            self.folders[self.selected][uid] = tuple(
                set(self.folders[self.selected][uid]) | set(flags)
            )

    def remove_flags(self, uids, flags):
        self.unmarked.append((self.selected, list(uids)))
        for uid in uids:
            self.folders[self.selected][uid] = tuple(
                set(self.folders[self.selected][uid]) - set(flags)
            )

    def has_capability(self, capability):
        return capability == "MOVE"

    def find_special_folder(self, flag):
        return "Trash" if flag == b"\\Trash" and "Trash" in self.folders else None

    def move(self, uids, destination):
        self.moved.append((self.selected, list(uids), destination))
        target = self.folders[destination]
        for uid in uids:
            target[max(target, default=0) + 1] = self.folders[self.selected].pop(uid)

    def logout(self):
        pass


@pytest_asyncio.fixture
async def mail(monkeypatch, tmp_path):
    # File-backed SQLite matches production and supports concurrent independent
    # sessions, including cancellation invalidating one connection.
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'mail.db'}")

    @event.listens_for(engine.sync_engine, "connect")
    def foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        account = Account(name="Primary", protocol="imap_basic")
        db.add(account)
        await db.commit()
        account_id = account.id
    mailbox = Mailbox()
    connect = AsyncMock(return_value=mailbox)
    monkeypatch.setattr(worker, "async_session_factory", factory)
    monkeypatch.setattr(mailbox_state, "_mailbox_locks", {})
    monkeypatch.setattr(worker, "sync_slot", asyncio.Semaphore(5))
    monkeypatch.setattr(mailbox_queries, "_foreground", asyncio.Semaphore(3))
    monkeypatch.setattr(worker, "open_imap_connection", connect)
    monkeypatch.setattr(mailbox_messages, "open_imap_connection", connect)
    monkeypatch.setattr(mailbox_messages, "async_session_factory", factory)
    monkeypatch.setattr(mailbox_queries, "open_imap_connection", connect)
    monkeypatch.setattr(mailbox_queries, "async_session_factory", factory)

    async def session():
        async with factory() as db:
            yield db

    app = FastAPI()
    app.include_router(routes_accounts.router)
    app.include_router(routes_messages.router)
    app.include_router(routes_mailbox_queries.router)
    app.include_router(routes_sync.router)
    app.dependency_overrides[get_db] = session
    app.dependency_overrides[require_session] = lambda: None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield SimpleNamespace(
            client=client,
            factory=factory,
            mailbox=mailbox,
            account_id=account_id,
        )
    await mailbox_queries.stop()
    await engine.dispose()


async def folders(mail):
    response = await mail.client.get("/api/accounts")
    assert response.status_code == 200
    return {folder["imap_path"]: folder for folder in response.json()[0]["folders"]}


@pytest.mark.asyncio
async def test_sync_continues_past_encoded_newlines_in_addresses(mail, monkeypatch):
    mail.mailbox.folders = {"INBOX": {1: (), 2: ()}}
    original_fetch = mail.mailbox.fetch

    def fetch(uids, items):
        result = original_fetch(uids, items)
        if items == imap_client.HEADER_FETCH_ITEMS and 1 in result:
            result[1][b"BODY[HEADER]"] = (
                b"From: =?utf-8?Q?Alice=0D=0ASmith?= <alice@example.com>\r\n"
                b"Subject: Malformed sender\r\n\r\n"
            )
        return result

    monkeypatch.setattr(mail.mailbox, "fetch", fetch)
    await worker.sync_account(mail.account_id)

    async with mail.factory() as db:
        account = await db.get(Account, mail.account_id)
        assert account.last_sync_status == "ok"
        assert account.last_sync_error is None
        messages = list((await db.scalars(select(Message).order_by(Message.uid))).all())
        assert [message.uid for message in messages] == [1, 2]
        assert messages[0].from_addr == "alice@example.com"
    assert (await folders(mail))["INBOX"]["history_complete"] is True


@pytest.mark.asyncio
async def test_discovers_all_selectable_folders_and_preserves_inbox_choices(mail):
    await worker.sync_account(mail.account_id)
    found = await folders(mail)
    assert set(found) == {"INBOX", "Archive/Old"}
    assert found["INBOX"]["is_inbox"] is True
    assert found["Archive/Old"]["is_inbox"] is False
    assert all(folder["history_complete"] for folder in found.values())
    response = await mail.client.put(
        f"/api/accounts/{mail.account_id}/folders",
        json={
            "folders": [{"imap_path": "INBOX", "is_inbox": False}],
        },
    )
    assert response.status_code == 200
    mail.mailbox.folders["Sent"] = {5: (b"\\Seen",)}
    await worker.sync_account(mail.account_id)
    found = await folders(mail)
    assert found["INBOX"]["is_inbox"] is False
    assert found["Sent"]["is_inbox"] is False
    assert "sync_enabled" not in found["Sent"]


@pytest.mark.asyncio
async def test_recent_bootstrap_retries_preserves_ids_and_does_not_skip_live_mail(mail):
    mail.mailbox.folders = {"INBOX": {uid: () for uid in range(1, 652)}}
    async with mail.factory() as db:
        folder = Folder(
            account_id=mail.account_id,
            imap_path="INBOX",
            is_inbox=True,
            last_uidvalidity=1,
            last_seen_uid=0,
        )
        db.add(folder)
        await db.flush()
        old = Message(account_id=mail.account_id, folder_id=folder.id, uid=600, uidvalidity=1)
        db.add(old)
        await db.commit()
        old_id = old.id
    mail.mailbox.fail_header_batch = 1
    await worker.sync_account(mail.account_id)
    async with mail.factory() as db:
        folder = await db.scalar(select(Folder))
        assert folder.last_seen_uid == 0
        assert folder.history_complete is False
        assert await db.scalar(select(func.count(Message.id))) == 1
    await worker.sync_account(mail.account_id)
    async with mail.factory() as db:
        folder = await db.scalar(select(Folder))
        assert folder.last_seen_uid == 651
        assert folder.notification_uid == 651
        assert folder.history_complete is False
        assert await db.scalar(select(func.count(Message.id))) == 200
        assert (await db.get(Message, old_id)).uid == 600
        assert (
            await db.scalar(
                select(func.count(Message.id)).where(Message.notification_eligible.is_(True))
            )
            == 0
        )
    assert max(map(len, mail.mailbox.header_batches)) == 200
    assert mail.mailbox.header_batches[-1][0] == 452
    # New arrivals are eligible, historical imports never become notifications.
    mail.mailbox.folders["INBOX"][652] = ()
    await worker.sync_account(mail.account_id)
    response = await mail.client.get("/api/messages?notifications_only=true&unread_only=true")
    assert [m["subject"] for m in response.json()["items"]] == ["Mail 652"]


@pytest.mark.asyncio
async def test_reconciles_old_flags_expunges_and_uidvalidity(mail):
    mail.mailbox.folders = {"INBOX": {uid: () for uid in range(1, 452)}}
    await worker.sync_account(mail.account_id)
    mail.mailbox.folders["INBOX"][252] = (b"\\Seen", b"\\Flagged", b"\\Answered")
    del mail.mailbox.folders["INBOX"][253]
    await worker.sync_account(mail.account_id)
    async with mail.factory() as db:
        message = await db.scalar(select(Message).where(Message.uid == 252))
        assert message.is_seen and message.is_flagged and message.is_answered
        assert await db.scalar(select(Message).where(Message.uid == 253)) is None
    mail.mailbox.validity = 2
    mail.mailbox.folders = {"INBOX": {1: ()}}
    await worker.sync_account(mail.account_id)
    async with mail.factory() as db:
        messages = list((await db.scalars(select(Message))).all())
        assert len(messages) == 1
        assert messages[0].uidvalidity == 2
        assert messages[0].notification_eligible is False


@pytest.mark.asyncio
async def test_folder_failure_isolated_and_failed_discovery_preserves_data(mail):
    mail.mailbox.failed_folder = "Archive/Old"
    await worker.sync_account(mail.account_id)
    found = await folders(mail)
    assert found["INBOX"]["history_complete"] is True
    assert found["Archive/Old"]["history_complete"] is False
    response = await mail.client.get("/api/accounts")
    assert response.json()[0]["last_sync_status"] == "error"
    assert "Archive/Old" in response.json()[0]["last_sync_error"]
    mail.mailbox.list_error = True
    await worker.sync_account(mail.account_id)
    assert len(await folders(mail)) == 2
    mail.mailbox.list_error = False
    del mail.mailbox.folders["INBOX"]
    await worker.sync_account(mail.account_id)
    assert set(await folders(mail)) == {"Archive/Old"}
    async with mail.factory() as db:
        assert await db.scalar(select(func.count(Message.id))) == 0


@pytest.mark.asyncio
async def test_inbox_filters_search_explicit_folder_bulk_read_and_counts(mail):
    mail.mailbox.folders["Archive/Old"][1] = ()
    await worker.sync_account(mail.account_id)
    found = await folders(mail)
    inbox_id = found["INBOX"]["id"]
    archive_id = found["Archive/Old"]["id"]
    assert found["Archive/Old"]["unread_count"] == 1
    for params in ("", f"account_id={mail.account_id}", "unread_only=true&search=Mail"):
        response = await mail.client.get(f"/api/messages?{params}")
        assert [m["folder_id"] for m in response.json()["items"]] == [inbox_id]
    response = await mail.client.get(f"/api/messages?folder_id={archive_id}")
    assert [m["folder_id"] for m in response.json()["items"]] == [archive_id]
    response = await mail.client.post("/api/messages/mark-all-read")
    assert response.json() == {"updated": 1}
    assert mail.mailbox.marked == [("INBOX", [1])]
    response = await mail.client.post(f"/api/messages/mark-all-read?folder_id={archive_id}")
    assert response.json() == {"updated": 1}
    response = await mail.client.put(
        f"/api/accounts/{mail.account_id}/folders",
        json={
            "folders": [{"imap_path": "INBOX", "is_inbox": False}],
        },
    )
    assert response.status_code == 200
    assert (await mail.client.get("/api/messages")).json()["items"] == []
    assert len((await mail.client.get(f"/api/messages?folder_id={inbox_id}")).json()["items"]) == 1
    response = await mail.client.put(
        f"/api/accounts/{mail.account_id}/folders",
        json={
            "folders": [{"imap_path": "Unknown", "is_inbox": True}],
        },
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_folder_exclusion_waits_for_mailbox_work(mail, monkeypatch):
    await worker.sync_account(mail.account_id)
    lock = mailbox_state.mailbox_lock(mail.account_id)
    update_waiting = asyncio.Event()

    def update_lock(account_id):
        assert account_id == mail.account_id
        assert mailbox_state.configuration_lock(account_id).locked()
        update_waiting.set()
        return lock

    monkeypatch.setattr(routes_accounts, "mailbox_lock", update_lock)
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        async with lock:
            response = tasks.create_task(
                mail.client.put(
                    f"/api/accounts/{mail.account_id}/folders",
                    json={"folders": [{"imap_path": "INBOX", "is_inbox": False}]},
                )
            )
            await update_waiting.wait()
            assert (await folders(mail))["INBOX"]["is_inbox"]
        assert (await response).status_code == 200
    assert not (await folders(mail))["INBOX"]["is_inbox"]


@pytest.mark.asyncio
async def test_reading_any_folder_and_missing_remote_message(mail):
    mail.mailbox.folders["Archive/Old"][1] = ()
    await worker.sync_account(mail.account_id)
    archive_id = (await folders(mail))["Archive/Old"]["id"]
    summary = (await mail.client.get(f"/api/messages?folder_id={archive_id}")).json()["items"][0]
    preview = await mail.client.get(f"/api/messages/{summary['id']}?mark_seen=false")
    assert preview.status_code == 200
    assert preview.json()["text_body"] == "Hello"
    assert mail.mailbox.fetches[-1][2] == ["BODY.PEEK[]"]
    assert mail.mailbox.folders["Archive/Old"][1] == ()
    async with mail.factory() as db:
        assert (await db.get(Message, summary["id"])).is_seen is False
    response = await mail.client.get(f"/api/messages/{summary['id']}")
    assert response.status_code == 200
    assert response.json()["text_body"] == "Hello"
    async with mail.factory() as db:
        assert (await db.get(Message, summary["id"])).is_seen is True
    del mail.mailbox.folders["Archive/Old"][1]
    response = await mail.client.get(f"/api/messages/{summary['id']}")
    assert response.status_code == 404
    mail.mailbox.validity = 2
    response = await mail.client.get(f"/api/messages/{summary['id']}")
    assert response.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [2, 3])
async def test_pagination_seeks_within_tied_dates_and_crosses_into_undated_mail(mail, limit):
    async with mail.factory() as db:
        folder = Folder(account_id=mail.account_id, imap_path="INBOX", is_inbox=True)
        db.add(folder)
        await db.flush()
        for uid in range(1, 9):
            db.add(Message(
                account_id=mail.account_id, folder_id=folder.id, uid=uid, uidvalidity=1,
                date_sent=datetime(2026, 1, 1, tzinfo=UTC) if uid <= 4 else None,
                subject=f"Row {uid}", is_seen=uid == 8,
            ))
        await db.commit()

    params = {"folder_id": folder.id, "limit": limit, "unread_only": True}
    subjects = []
    for _ in range(4):
        response = await mail.client.get("/api/messages", params=params)
        response.raise_for_status()
        page = response.json()
        subjects.extend(item["subject"] for item in page["items"])
        if not page["next_cursor"]:
            break
        assert len(page["items"]) == limit
        params["cursor"] = page["next_cursor"]
    assert not page["next_cursor"]
    assert subjects == [f"Row {uid}" for uid in (4, 3, 2, 1, 7, 6, 5)]


@pytest.mark.asyncio
async def test_pagination_includes_messages_without_date(mail):
    await worker.sync_account(mail.account_id)
    async with mail.factory() as db:
        folder = await db.scalar(select(Folder).where(Folder.is_inbox.is_(True)))
        for uid in (10, 11, 12):
            db.add(Message(account_id=mail.account_id, folder_id=folder.id, uid=uid, uidvalidity=1))
        await db.commit()
    ids = []
    cursor = None
    while True:
        params = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        response = await mail.client.get("/api/messages", params=params)
        assert response.status_code == 200
        page = response.json()
        ids.extend(m["id"] for m in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(ids) == len(set(ids)) == 4


@pytest.mark.asyncio
async def test_account_scope_excludes_other_accounts_and_non_inbox_notifications(mail):
    await worker.sync_account(mail.account_id)
    async with mail.factory() as db:
        other = Account(name="Other", protocol="oauth_microsoft")
        db.add(other)
        await db.flush()
        folder = Folder(
            account_id=other.id, imap_path="INBOX", is_inbox=True, history_complete=True
        )
        db.add(folder)
        await db.flush()
        db.add(
            Message(
                account_id=other.id,
                folder_id=folder.id,
                uid=1,
                uidvalidity=1,
                notification_eligible=True,
            )
        )
        await db.commit()
        other_id = other.id
    response = await mail.client.get(f"/api/messages?account_id={other_id}")
    assert [message["account_id"] for message in response.json()["items"]] == [other_id]
    response = await mail.client.get(f"/api/messages?account_id={mail.account_id}")
    assert [message["account_id"] for message in response.json()["items"]] == [mail.account_id]
    mail.mailbox.folders["Archive/Old"][2] = ()
    await worker.sync_account(mail.account_id)
    archive_id = (await folders(mail))["Archive/Old"]["id"]
    response = await mail.client.get(
        f"/api/messages?notifications_only=true&folder_id={archive_id}"
    )
    assert response.json()["items"] == []


@pytest.mark.asyncio
async def test_read_errors_are_retryable_and_do_not_mark_cached_message_read(mail, monkeypatch):
    await worker.sync_account(mail.account_id)
    summary = (await mail.client.get("/api/messages")).json()["items"][0]
    monkeypatch.setattr(
        mailbox_messages,
        "open_imap_connection",
        AsyncMock(side_effect=RuntimeError("Disconnected")),
    )
    response = await mail.client.get(f"/api/messages/{summary['id']}")
    assert response.status_code == 502
    async with mail.factory() as db:
        assert (await db.get(Message, summary["id"])).is_seen is False
    monkeypatch.setattr(
        mailbox_messages, "open_imap_connection", AsyncMock(return_value=mail.mailbox)
    )
    response = await mail.client.get(f"/api/messages/{summary['id']}")
    assert response.status_code == 200
    assert response.json()["account_id"] == mail.account_id
    assert response.json()["folder_id"] == summary["folder_id"]


@pytest.mark.asyncio
async def test_scheduler_and_manual_syncs_are_serialized_per_account(mail, monkeypatch):
    import asyncio

    original = worker._sync_folder
    active = 0
    peak = 0

    async def tracked(*args):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            await original(*args)
        finally:
            active -= 1

    monkeypatch.setattr(worker, "_sync_folder", tracked)
    await asyncio.gather(worker.sync_account(mail.account_id), worker.sync_account(mail.account_id))
    assert peak == 1
    async with mail.factory() as db:
        assert await db.scalar(select(func.count(Message.id))) == 2


@pytest.mark.asyncio
async def test_attachment_download_from_non_inbox_does_not_mark_read(mail, monkeypatch):
    from email.message import EmailMessage

    mail.mailbox.folders["Archive/Old"][1] = ()
    await worker.sync_account(mail.account_id)
    archive_id = (await folders(mail))["Archive/Old"]["id"]
    summary = (await mail.client.get(f"/api/messages?folder_id={archive_id}")).json()["items"][0]
    message = EmailMessage()
    message.set_content("Body")
    message.add_attachment(
        b"attachment contents",
        maintype="application",
        subtype="octet-stream",
        filename="example.bin",
    )
    original_fetch = mail.mailbox.fetch

    def fetch(uids, items):
        if items == ["BODY.PEEK[]"]:
            return {uids[0]: {b"BODY[]": message.as_bytes()}}
        return original_fetch(uids, items)

    monkeypatch.setattr(mail.mailbox, "fetch", fetch)
    response = await mail.client.get(f"/api/messages/{summary['id']}/attachments/1")
    assert response.status_code == 200
    assert response.content == b"attachment contents"
    assert "example.bin" in response.headers["content-disposition"]
    async with mail.factory() as db:
        assert (await db.get(Message, summary["id"])).is_seen is False
    response = await mail.client.get(f"/api/messages/{summary['id']}/attachments/99")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_batch_groups_uid_operations_and_reports_per_message_failures(mail, monkeypatch):
    mail.mailbox.folders = {
        "INBOX": {1: (), 2: (), 3: (), 4: (), 5: (), 6: ()},
        "Archive/Old": {1: (b"\\Seen", b"\\Flagged")},
        "Trash": {1: ()},
    }
    await worker.sync_account(mail.account_id)
    async with mail.factory() as db:
        ids = {
            (path, uid): mid
            for path, uid, mid in await db.execute(
                select(Folder.imap_path, Message.uid, Message.id).join(Message)
            )
        }
    inbox = [ids["INBOX", uid] for uid in range(1, 7)]
    archive = ids["Archive/Old", 1]
    trash = ids["Trash", 1]
    del mail.mailbox.folders["INBOX"][6]
    connect = AsyncMock(return_value=mail.mailbox)
    monkeypatch.setattr(mailbox_messages, "open_imap_connection", connect)
    reconciliations = []
    monkeypatch.setattr(
        mailbox_messages, "request_sync", lambda *args: reconciliations.append(args)
    )
    published = []
    monkeypatch.setattr(worker.live, "publish", lambda kind, **data: published.append((kind, data)))
    response = await mail.client.post(
        "/api/messages/batch",
        json={
            "account_id": mail.account_id,
            "actions": [
                {"id": inbox[0], "seen": True},
                {"id": inbox[1], "seen": True},
                {"id": inbox[2], "delete": True},
                {"id": inbox[3], "delete": True},
                {"id": archive, "seen": False},
                {"id": trash, "delete": True},
                {"id": inbox[5], "seen": True},
                {"id": 999, "seen": True},
            ],
        },
    )
    assert response.status_code == 200
    assert response.json()["succeeded"] == [*inbox[:4], archive]
    assert [item["id"] for item in response.json()["failed"]] == [trash, inbox[5], 999]
    assert connect.await_count == 1
    assert [(path, sorted(uids)) for path, uids in mail.mailbox.marked] == [("INBOX", [1, 2])]
    assert mail.mailbox.unmarked == [("Archive/Old", [1])]
    assert [
        (path, sorted(uids), destination) for path, uids, destination in mail.mailbox.moved
    ] == [("INBOX", [3, 4], "Trash")]
    assert mail.mailbox.folders["Archive/Old"][1] == (b"\\Flagged",)
    async with mail.factory() as db:
        assert (await db.get(Message, inbox[0])).is_seen
        assert (await db.get(Message, inbox[2])) is None
        assert not (await db.get(Message, archive)).is_seen
        assert (
            await db.scalar(select(Folder.unread_messages).where(Folder.imap_path == "Trash")) == 3
        )
    assert [data["flags_only"] for kind, data in published if kind == "folder"].count(False) == 2
    assert sum(data.get("removed_only", False) for kind, data in published if kind == "folder") == 1

    response = await mail.client.post(
        "/api/messages/batch",
        json={
            "account_id": mail.account_id,
            "actions": [{"id": archive, "seen": True}, {"id": archive, "delete": True}],
        },
    )
    assert response.status_code == 422
    mail.mailbox.validity += 1
    response = await mail.client.post(
        "/api/messages/batch",
        json={"account_id": mail.account_id, "actions": [{"id": inbox[4], "delete": True}]},
    )
    assert response.json()["failed"][0]["id"] == inbox[4]
    assert 5 in mail.mailbox.folders["INBOX"]
    assert len(reconciliations) == 2


@pytest.mark.asyncio
async def test_batch_reconciles_both_folders_after_indeterminate_move(mail, monkeypatch):
    mail.mailbox.folders["Trash"] = {}
    await worker.sync_account(mail.account_id)
    source = (await mail.client.get("/api/messages")).json()["items"][0]
    trash = (await folders(mail))["Trash"]["id"]
    scheduled = []
    move = mail.mailbox.move

    def disconnect_after_move(uids, destination):
        move(uids, destination)
        raise OSError("Connection lost")

    def request_sync(account_id, folder_ids, discover):
        assert not mailbox_state.mailbox_lock(account_id).locked()
        scheduled.append((account_id, folder_ids, discover))

    monkeypatch.setattr(mail.mailbox, "move", disconnect_after_move)
    monkeypatch.setattr(mailbox_messages, "request_sync", request_sync)
    response = await mail.client.post(
        "/api/messages/batch",
        json={"account_id": mail.account_id, "actions": [{"id": source["id"], "delete": True}]},
    )
    assert response.json()["succeeded"] == []
    assert response.json()["failed"][0]["id"] == source["id"]
    assert mail.mailbox.moved == [("INBOX", [1], "Trash")]
    assert scheduled == [(mail.account_id, {source["folder_id"], trash}, False)]


async def delete_via_endpoint(mail, message_id, batch):
    if batch:
        return await mail.client.post(
            "/api/messages/batch",
            json={"account_id": mail.account_id, "actions": [{"id": message_id, "delete": True}]},
        )
    return await mail.client.delete(f"/api/messages/{message_id}")


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize(
    ("scenario", "single_status", "error"),
    [
        ("stale", 409, "Message no longer exists on the mail server"),
        ("changed_validity", 409, "Message no longer exists on the mail server"),
        ("no_trash", 422, "Could not find a Trash folder on this account"),
        ("legacy", 422, "The mail server does not support safe deletion"),
        ("uidplus", 200, None),
        ("expunge_failed", 502, "Could not update message on the mail server"),
    ],
)
async def test_delete_is_uid_scoped_and_checks_identity(
    mail, monkeypatch, batch, scenario, single_status, error
):
    box = mail.mailbox
    box.folders["INBOX"][2] = (b"\\Deleted",)
    if scenario != "no_trash":
        box.folders["Trash"] = {}
    await worker.sync_account(mail.account_id)
    messages = (await mail.client.get("/api/messages")).json()["items"]
    target = next(item for item in messages if item["subject"] == "Mail 1")

    if scenario == "stale":
        del box.folders["INBOX"][1]
    if scenario == "changed_validity":
        box.validity += 1
    if scenario in ("legacy", "uidplus", "expunge_failed"):
        monkeypatch.setattr(
            box, "has_capability", lambda cap: scenario != "legacy" and cap == "UIDPLUS"
        )
    monkeypatch.setattr(mailbox_messages, "open_imap_connection", AsyncMock(return_value=box))
    reconciliations = []
    monkeypatch.setattr(
        mailbox_messages, "request_sync", lambda *args: reconciliations.append(args)
    )

    commands = []

    def copy(uids, trash):
        commands.append(("COPY", uids))
        for uid in uids:
            box.folders[trash][uid] = box.folders["INBOX"][uid]

    def delete_messages(uids):
        commands.append(("STORE", uids))
        box.add_flags(uids, [b"\\Deleted"])

    def expunge(uids=None):
        commands.append(("EXPUNGE", uids))
        if scenario == "expunge_failed":
            raise OSError("Connection lost after copying")
        for uid in list(box.folders["INBOX"] if uids is None else uids):
            if b"\\Deleted" in box.folders["INBOX"][uid]:
                del box.folders["INBOX"][uid]

    monkeypatch.setattr(box, "copy", copy, raising=False)
    monkeypatch.setattr(box, "delete_messages", delete_messages, raising=False)
    monkeypatch.setattr(box, "expunge", expunge, raising=False)

    response = await delete_via_endpoint(mail, target["id"], batch)

    assert response.status_code == (200 if batch else single_status)
    if batch:
        assert response.json() == {
            "succeeded": [] if error else [target["id"]],
            "failed": [{"id": target["id"], "error": error}] if error else [],
        }
    elif error:
        assert response.json()["detail"] == error
    else:
        assert response.json() == {"deleted": True}
    assert box.folders["INBOX"][2] == (b"\\Deleted",)
    assert box.moved == []
    if scenario in ("uidplus", "expunge_failed"):
        assert commands == [("COPY", [1]), ("STORE", [1]), ("EXPUNGE", [1])]
        assert 1 in box.folders["Trash"]
        assert (1 in box.folders["INBOX"]) == (scenario == "expunge_failed")
    else:
        assert commands == []
    if scenario == "expunge_failed":
        trash_id = (await folders(mail))["Trash"]["id"]
        assert reconciliations == [(mail.account_id, {target["folder_id"], trash_id}, False)]


@pytest.mark.asyncio
async def test_mark_all_reads_accounts_concurrently_with_isolated_failure(mail, monkeypatch):
    await worker.sync_account(mail.account_id)
    async with mail.factory() as db:
        account = Account(name="Secondary", protocol="imap_basic")
        db.add(account)
        await db.flush()
        secondary = account.id
        db.add(Folder(account_id=secondary, imap_path="INBOX", is_inbox=True))
        await db.commit()
        failed_folder = await db.scalar(select(Folder.id).where(Folder.account_id == secondary))
    connections = {}
    ready = asyncio.Event()

    async def open_connection(db, account):
        connections[account.id] = db
        if len(connections) == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), timeout=2)
        assert mailbox_state.mailbox_lock(account.id).locked()
        if account.id == secondary:
            raise OSError("Unavailable")
        return mail.mailbox

    monkeypatch.setattr(mailbox_messages, "open_imap_connection", open_connection)
    response = await mail.client.post("/api/messages/mark-all-read")
    assert response.json() == {"updated": 1, "failed_folders": [failed_folder]}
    assert connections[mail.account_id] is not connections[secondary]


@pytest.mark.asyncio
async def test_single_flags_share_batch_validation_and_update_both_flags(mail, monkeypatch):
    await worker.sync_account(mail.account_id)
    inbox_id = (await folders(mail))["INBOX"]["id"]
    listing = await mail.client.get("/api/messages", params={"folder_id": inbox_id})
    mid = listing.json()["items"][0]["id"]
    url = f"/api/messages/{mid}/flags"
    load_message = mailbox_messages._load_message

    async def load_response(db, message_id):
        assert mailbox_state.mailbox_lock(mail.account_id).locked()
        return await load_message(db, message_id)

    monkeypatch.setattr(mailbox_messages, "_load_message", load_response)
    with monkeypatch.context() as paused:
        paused.setattr(mailbox_messages, "replacing", {mail.account_id})
        conflict = await mail.client.post(url, json={"flagged": True})
        assert conflict.status_code == 409
        assert b"\\Flagged" not in mail.mailbox.folders["INBOX"][1]

    response = await mail.client.post(url, json={"seen": True, "flagged": True})
    assert response.status_code == 200
    assert response.json()["is_seen"] is True
    assert response.json()["is_flagged"] is True
    assert set(mail.mailbox.folders["INBOX"][1]) == {b"\\Seen", b"\\Flagged"}

    reconciliations = []
    monkeypatch.setattr(
        mailbox_messages, "request_sync", lambda *args: reconciliations.append(args)
    )
    mail.mailbox.validity += 1
    response = await mail.client.post(url, json={"flagged": False})
    assert response.status_code == 404
    assert b"\\Flagged" in mail.mailbox.folders["INBOX"][1]
    assert reconciliations == [(mail.account_id, {inbox_id}, False)]
