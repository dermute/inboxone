import asyncio
from types import SimpleNamespace

import pytest
from imapclient import IMAPClient
from imapclient.exceptions import IMAPClientError
from sqlalchemy import func, select
from test_folder_sync import Mailbox, folders
from test_folder_sync import mail as mailbox_fixture

from app.db.models import Account, Folder, Message
from app.services import imap_sync, mailbox_queries
from app.sync import live, requests, worker

mail = mailbox_fixture


async def page(mail, query_id, number=0):
    async with asyncio.timeout(10):
        while True:
            response = await mail.client.get(f"/api/mailbox-queries/{query_id}?page={number}")
            assert response.status_code == 200, response.text
            data = response.json()
            if data["query_status"] != "pending":
                return data
            await asyncio.sleep(0.01)


async def start(mail, **spec):
    response = await mail.client.post("/api/mailbox-queries", json=spec)
    assert response.status_code == 200, response.text
    return response.json()["id"]


@pytest.mark.asyncio
async def test_old_uncached_mail_is_searchable_and_never_notifies(mail):
    mail.mailbox.folders = {"INBOX": {uid: () for uid in range(1, 1001)}, "Archive": {7: ()}}
    await worker.sync_account(mail.account_id)
    found = await folders(mail)
    inbox_id = found["INBOX"]["id"]
    async with mail.factory() as db:
        assert (
            await db.scalar(
                select(Message).where(Message.folder_id == inbox_id, Message.uid == 500)
            )
            is None
        )
    query_id = await start(mail, folder_id=inbox_id, search="Mail 500")
    result = await page(mail, query_id)
    assert any(item["subject"] == "Mail 500" for item in result["items"])
    assert all(item["folder_id"] == inbox_id for item in result["items"])
    async with mail.factory() as db:
        folder = await db.get(Folder, inbox_id)
        assert folder.last_seen_uid == 1000 and folder.notification_uid == 1000
        assert not folder.history_complete
        assert (
            await db.scalar(
                select(func.count(Message.id)).where(Message.notification_eligible.is_(True))
            )
            == 0
        )
    mail.mailbox.folders["INBOX"][1001] = ()
    await worker.sync_account(mail.account_id, {inbox_id}, False)
    notification = await mail.client.get("/api/messages?notifications_only=true&unread_only=true")
    assert [item["subject"] for item in notification.json()["items"]] == ["Mail 1001"]


@pytest.mark.asyncio
async def test_bootstrap_limits_uid_search_and_preserves_sparse_fallback(mail):
    largest_uid = 2**32 - 1
    mail.mailbox.folders = {
        "INBOX": {uid: () for uid in range(1, 1001)},
        "Archive": {**dict.fromkeys(range(1, 251), ()), largest_uid: ()},
    }

    await worker.sync_account(mail.account_id)
    found = await folders(mail)
    assert mail.mailbox.searches == [
        ("Archive", ["UID", f"{largest_uid - 399}:{largest_uid}"]),
        ("Archive", ["ALL"]),
        ("INBOX", ["UID", "601:1000"]),
    ]
    assert mail.mailbox.header_batches == [
        [*range(52, 251), largest_uid],
        list(range(801, 1001)),
    ]

    result = await page(mail, await start(mail, folder_id=found["Archive"]["id"]))
    assert any(item["subject"] == f"Mail {largest_uid}" for item in result["items"])


@pytest.mark.asyncio
async def test_basic_flag_reconciliation_advances_through_cached_history(mail):
    mail.mailbox.folders = {"INBOX": dict.fromkeys([1, *range(201, 401)], ())}
    await worker.sync_account(mail.account_id)
    folder_id = (await folders(mail))["INBOX"]["id"]
    await page(mail, await start(mail, folder_id=folder_id, search="Mail 1"))

    mail.mailbox.fetches.clear()
    mail.mailbox.searches.clear()
    mail.mailbox.folders["INBOX"][400] = (b"\\Seen",)
    await worker.sync_account(mail.account_id, {folder_id}, False)
    await worker.sync_account(mail.account_id, {folder_id}, False)
    assert mail.mailbox.searches == []
    assert mail.mailbox.fetches == [
        ("INBOX", [1, *range(201, 400)], ["FLAGS"]),
        ("INBOX", [400], ["FLAGS"]),
    ]
    async with mail.factory() as db:
        folder = await db.get(Folder, folder_id)
        assert folder.reconcile_after_uid == 0
        assert folder.last_reconciled_at is not None
        assert await db.scalar(select(Message.is_seen).where(Message.uid == 400))


@pytest.mark.asyncio
async def test_all_folders_search_is_explicit_and_does_not_import_unmatched_history(mail):
    mail.mailbox.folders = {"INBOX": {1: ()}, "Archive": {uid: () for uid in range(1, 1001)}}
    await worker.sync_account(mail.account_id, set(), True)  # discovery and counts only
    found = await folders(mail)
    inbox_id = found["INBOX"]["id"]
    result = await page(
        mail, await start(mail, folder_id=inbox_id, search="Mail 500", all_folders=True)
    )
    assert result["items"] == []
    result = await page(mail, await start(mail, search="Mail 500", all_folders=True))
    assert any(item["subject"] == "Mail 500" for item in result["items"])
    assert result["folders_checked"] == result["folders_total"] == 2
    assert all(item["folder_id"] == found["Archive"]["id"] for item in result["items"])
    assert max(map(len, mail.mailbox.header_batches)) <= 50
    async with mail.factory() as db:
        assert await db.scalar(select(func.count(Message.id))) <= 50


@pytest.mark.asyncio
async def test_remote_pagination_is_bounded_stable_and_survives_expunge(mail):
    mail.mailbox.folders = {"INBOX": {uid: () for uid in range(1, 231)}}
    await worker.sync_account(mail.account_id, set(), True)
    inbox_id = (await folders(mail))["INBOX"]["id"]
    query_id = await start(mail, folder_id=inbox_id)
    first = await page(mail, query_id)
    assert len(first["items"]) == 50
    # Expunges in a later, not-yet-fetched range do not duplicate earlier pages.
    del mail.mailbox.folders["INBOX"][1]
    ids = [item["id"] for item in first["items"]]
    subjects = [item["subject"] for item in first["items"]]
    current = first
    while current["next_cursor"] is not None:
        current = await page(mail, query_id, int(current["next_cursor"]))
        ids.extend(item["id"] for item in current["items"])
        subjects.extend(item["subject"] for item in current["items"])
    assert len(ids) == len(set(ids)) == 229
    assert "Mail 2" in subjects and "Mail 230" in subjects
    assert max(map(len, mail.mailbox.header_batches)) == 50


@pytest.mark.asyncio
async def test_bulk_read_and_unread_view_include_uncached_messages(mail):
    mail.mailbox.folders = {
        "INBOX": {uid: (b"\\Seen",) if uid > 10 else () for uid in range(1, 1001)}
    }
    await worker.sync_account(mail.account_id)
    inbox_id = (await folders(mail))["INBOX"]["id"]
    assert (await folders(mail))["INBOX"]["unread_count"] == 10
    result = await page(mail, await start(mail, folder_id=inbox_id, unread_only=True))
    assert len(result["items"]) == 10
    # Also cover a folder with no cached unread records at all.
    async with mail.factory() as db:
        from sqlalchemy import delete

        await db.execute(delete(Message).where(Message.uid <= 10))
        await db.commit()
    response = await mail.client.post(f"/api/messages/mark-all-read?folder_id={inbox_id}")
    assert response.json() == {"updated": 10}
    assert all(b"\\Seen" in flags for flags in mail.mailbox.folders["INBOX"].values())
    assert (await folders(mail))["INBOX"]["unread_count"] == 0


@pytest.mark.asyncio
async def test_partial_search_cancel_expiry_and_scope_validation(mail, monkeypatch):
    await worker.sync_account(mail.account_id, set(), True)
    found = await folders(mail)
    mail.mailbox.failed_folder = "Archive/Old"
    query_id = await start(mail, all_folders=True)
    result = await page(mail, query_id)
    assert result["query_status"] == "partial" and len(result["errors"]) == 1
    assert any(item["folder_id"] == found["INBOX"]["id"] for item in result["items"])
    assert "password" not in str(result["errors"])
    response = await mail.client.post(
        "/api/mailbox-queries",
        json={
            "folder_id": found["INBOX"]["id"],
            "account_id": 999,
        },
    )
    assert response.status_code == 400
    await mail.client.delete(f"/api/mailbox-queries/{query_id}")
    assert (await mail.client.get(f"/api/mailbox-queries/{query_id}")).status_code == 410
    query_id = await start(mail, folder_id=found["INBOX"]["id"])
    mailbox_queries.queries[query_id].created -= mailbox_queries.QUERY_TTL + 1
    assert (await mail.client.get(f"/api/mailbox-queries/{query_id}")).status_code == 410


class DeltaMailbox:
    """Real response parsing around a scripted QRESYNC wire adapter."""

    def __init__(self, base, qresync=True):
        self.base = base
        self.qresync = qresync
        self.normalise_times = True
        self._imap = SimpleNamespace(untagged_responses={}, state="AUTH", is_readonly=True)
        self.modseq = 1
        self.changes = []
        self.wire_commands = []
        self.reject = False
        self.nomodseq = False

    def __getattr__(self, name):
        return getattr(self.base, name)

    def has_capability(self, capability):
        return capability in (
            {"ENABLE", "QRESYNC", "CONDSTORE"} if self.qresync else {"ENABLE", "CONDSTORE"}
        )

    def enable(self, capability):
        self.wire_commands.append(("ENABLE", capability))
        return [capability.encode()]

    def folder_status(self, path, items=None):
        return {
            **self.base.folder_status(path, items),
            b"HIGHESTMODSEQ": 0 if self.nomodseq else self.modseq,
        }

    def select_folder(self, path, readonly=True):
        info = self.base.select_folder(path, readonly)
        return {
            **info,
            **({b"NOMODSEQ": True} if self.nomodseq else {b"HIGHESTMODSEQ": self.modseq}),
        }

    def _normalise_folder(self, path):
        return f'"{path}"'.encode()

    def _checkok(self, command, typ, data):
        if typ != "OK":
            raise IMAPClientError("Extension rejected")

    def _process_select_response(self, responses):
        return IMAPClient._process_select_response(self, responses)

    def response(self, uid, flags, modseq):
        return f"1 (UID {uid} FLAGS ({' '.join(flag.decode() for flag in flags)}) MODSEQ ({modseq}))".encode()

    def _raw_command(self, command, args, uid=False):
        self.wire_commands.append((command, args))
        assert command == b"EXAMINE" and not uid
        if self.reject:
            return "BAD", [b"Unsupported QRESYNC parameter"]
        path = args[0].decode().strip('"')
        info = self.select_folder(path)
        responses = {
            key.decode(): [str(value).encode()] for key, value in info.items() if key != b"NOMODSEQ"
        }
        if self.nomodseq:
            responses["NOMODSEQ"] = [b""]
        old = int(args[1].split()[2].rstrip(b")"))
        responses["FETCH"] = [
            self.response(uid, flags, modseq)
            for modseq, uid, flags in self.changes
            if modseq > old and flags is not None
        ]
        deleted = [
            str(uid) for modseq, uid, flags in self.changes if modseq > old and flags is None
        ]
        if deleted:
            responses["VANISHED"] = [b"(EARLIER) " + ",".join(deleted).encode()]
        self._imap.untagged_responses = responses
        return "OK", [b"Selected"]

    def _raw_command_untagged(self, command, args):
        self.wire_commands.append((command, args))
        assert command == b"FETCH"
        threshold = int(args[2].split()[1].rstrip(b")")) if len(args) > 2 else 0
        upper = int(args[0].split(b":")[1])
        return [
            self.response(uid, flags, modseq)
            for modseq, uid, flags in self.changes
            if modseq > threshold and uid <= upper and flags is not None
        ]


@pytest.mark.asyncio
async def test_qresync_applies_flags_vanished_and_arrivals_then_skips_unchanged(mail, monkeypatch):
    mail.mailbox.folders = {"INBOX": {uid: () for uid in range(1, 401)}}
    delta = DeltaMailbox(mail.mailbox)

    async def connect(*args):
        return delta

    monkeypatch.setattr(worker, "open_imap_connection", connect)
    await worker.sync_account(mail.account_id)
    inbox_id = (await folders(mail))["INBOX"]["id"]
    mail.mailbox.folders["INBOX"][201] = (b"\\Seen", b"\\Flagged")
    del mail.mailbox.folders["INBOX"][202]
    mail.mailbox.folders["INBOX"][401] = ()
    delta.modseq = 4
    delta.changes = [(2, 201, (b"\\Seen", b"\\Flagged")), (3, 202, None), (4, 401, ())]
    mail.mailbox.searches.clear()
    await worker.sync_account(mail.account_id, {inbox_id}, False)
    async with mail.factory() as db:
        old = await db.scalar(select(Message).where(Message.uid == 201))
        assert old.is_seen and old.is_flagged
        assert await db.scalar(select(Message).where(Message.uid == 202)) is None
        new = await db.scalar(select(Message).where(Message.uid == 401))
        assert new.notification_eligible
        folder = await db.get(Folder, inbox_id)
        assert folder.highest_modseq == 4
    assert any(command == b"EXAMINE" for command, _ in delta.wire_commands)
    assert not any(criteria == ["ALL"] for _, criteria in mail.mailbox.searches)
    delta.wire_commands.clear()
    mail.mailbox.fetches.clear()
    mail.mailbox.searches.clear()
    events = asyncio.Queue()
    live.subscribers.add(events)
    try:
        await worker.sync_account(mail.account_id, {inbox_id}, False)
        assert not delta.wire_commands and not mail.mailbox.fetches and not mail.mailbox.searches
        assert not any(event["type"] == "folder" for event in list(events._queue))
    finally:
        live.subscribers.discard(events)


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected", [False, True])
async def test_condstore_fallback_and_unsigned_modseq(mail, monkeypatch, rejected):
    mail.mailbox.folders = {"INBOX": {1: (), 2: ()}}
    delta = DeltaMailbox(mail.mailbox, qresync=rejected)
    delta.modseq = 2**63 + 1

    async def connect(*args):
        return delta

    monkeypatch.setattr(worker, "open_imap_connection", connect)
    await worker.sync_account(mail.account_id)
    inbox_id = (await folders(mail))["INBOX"]["id"]
    mail.mailbox.folders["INBOX"][1] = (b"\\Seen",)
    delta.reject = rejected
    delta.changes = [(delta.modseq + 1, 1, (b"\\Seen",))]
    delta.modseq += 1
    await worker.sync_account(mail.account_id, {inbox_id}, False)
    async with mail.factory() as db:
        assert (await db.scalar(select(Message).where(Message.uid == 1))).is_seen
        assert (await db.get(Folder, inbox_id)).highest_modseq == delta.modseq
    assert any(
        command == b"FETCH" and b"CHANGEDSINCE" in args[-1]
        for command, args in delta.wire_commands
        if isinstance(command, bytes)
    )
    # A pure expunge changes neither UIDNEXT nor the unread count here.
    del mail.mailbox.folders["INBOX"][1]
    delta.modseq += 1
    delta.changes.append((delta.modseq, 1, None))
    await worker.sync_account(mail.account_id)
    async with mail.factory() as db:
        assert await db.scalar(select(Message).where(Message.uid == 1)) is None
    delta.nomodseq = True
    await worker.sync_account(mail.account_id, {inbox_id}, False)
    async with mail.factory() as db:
        assert (await db.get(Folder, inbox_id)).highest_modseq is None


def test_uid_sets_are_compact_and_vanished_ranges_are_not_expanded():
    assert imap_sync.uid_set([1, 2, 3, 8, 10, 11]) == b"1:3,8,10:11"
    assert imap_sync.vanished_uids([b"(EARLIER) 1:4294967295"], [2, 9, 10000]) == {2, 9, 10000}
    with pytest.raises(ValueError):
        imap_sync.vanished_uids([b"1:*"], [1])
    sparse = list(range(1, 10000, 2))
    assert imap_sync.vanished_uids(
        [",".join(map(str, sparse)).encode()], list(range(10000))
    ) == set(sparse)


@pytest.mark.asyncio
async def test_five_accounts_75_folders_bootstrap_is_bounded_and_navigation_is_fresh(
    mail, monkeypatch
):
    boxes = {}
    scopes = {}
    active, peak = 0, 0

    class CountedMailbox(Mailbox):
        def logout(self):
            nonlocal active
            active -= 1

    async with mail.factory() as db:
        for index in range(5):
            if index == 0:
                account = await db.get(Account, mail.account_id)
            else:
                account = Account(name=f"Account {index}", protocol="imap_basic")
                db.add(account)
                await db.flush()
            folder = Folder(account_id=account.id, imap_path="INBOX", is_inbox=True)
            db.add(folder)
            await db.flush()
            scopes[account.id] = folder.id
            box = CountedMailbox()
            box.folders = {
                "INBOX": {uid: () for uid in range(1, 50001)},
                **{f"Folder {number}": {} for number in range(14)},
            }
            boxes[account.id] = box
        await db.commit()

    async def connect(db, account):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        return boxes[account.id]

    monkeypatch.setattr(worker, "open_imap_connection", connect)
    monkeypatch.setattr(mailbox_queries, "open_imap_connection", connect)
    await asyncio.gather(*(worker.sync_account(aid, {fid}, True) for aid, fid in scopes.items()))
    async with mail.factory() as db:
        assert await db.scalar(select(func.count(Folder.id))) == 75
        assert await db.scalar(select(func.count(Message.id))) == 1000
    assert all(
        len(box.header_batches) == 1 and len(box.header_batches[0]) == 200 for box in boxes.values()
    )
    assert active == 0
    # Rapid navigation within the freshness window does not enqueue sync work.
    for folder_id in scopes.values():
        response = await mail.client.post(
            f"/api/sync/trigger?folder_id={folder_id}&navigation=true"
        )
        assert response.json() == {"triggered": []}
    peak = 0
    result = await page(mail, await start(mail, search="Mail 50000", all_folders=True))
    assert len(result["items"]) == 5
    assert result["folders_checked"] == result["folders_total"] == 75
    assert 0 < peak <= 3 and active == 0


@pytest.mark.asyncio
async def test_navigation_priority_runs_before_remaining_background_folders(mail, monkeypatch):
    mail.mailbox.folders = {path: {1: ()} for path in ("A", "B", "INBOX", "Z")}
    await worker.sync_account(mail.account_id, set(), True)
    urgent_id = (await folders(mail))["Z"]["id"]
    entered, release = asyncio.Event(), asyncio.Event()
    original = worker._sync_folder
    order = []

    async def tracked(client, db, account, folder):
        order.append(folder.imap_path)
        if len(order) == 1:
            entered.set()
            await release.wait()
        return await original(client, db, account, folder)

    monkeypatch.setattr(worker, "_sync_folder", tracked)
    task = requests.request_sync(mail.account_id)
    try:
        await asyncio.wait_for(entered.wait(), 3)
        requests.request_sync(mail.account_id, {urgent_id}, False, priority=True)
        release.set()
        await task
        assert order[:3] == ["A", "Z", "B"]
        assert not requests.pending and not requests.running
    finally:
        release.set()
        requests.cancel_account(mail.account_id)


@pytest.mark.asyncio
async def test_remote_pages_handle_missing_dates_with_mixed_internaldate_timezones(
    mail, monkeypatch
):
    from datetime import UTC, datetime

    await worker.sync_account(mail.account_id, set(), True)
    original = mail.mailbox.fetch

    def fetched(uids, items):
        result = original(uids, items)
        for uid, row in result.items():
            row[b"INTERNALDATE"] = datetime(2026, 1, uid, tzinfo=UTC if uid % 2 else None)
        return result

    mail.mailbox.folders["INBOX"][2] = ()
    monkeypatch.setattr(mail.mailbox, "fetch", fetched)
    inbox_id = (await folders(mail))["INBOX"]["id"]
    result = await page(mail, await start(mail, folder_id=inbox_id))
    assert result["query_status"] == "complete" and len(result["items"]) == 2


@pytest.mark.asyncio
async def test_search_pages_merge_remote_and_unavailable_cached_folders(mail, monkeypatch):
    primary = mail.mailbox
    primary.folders = {"INBOX": {1: ()}, "Archive": {uid: () for uid in range(2, 85)}}
    secondary = Mailbox()
    secondary.folders = {
        "INBOX": {uid: () for uid in range(85, 145)},
        "Archive": {145: (b"\\Seen",)},
    }
    inactive = Mailbox()
    async with mail.factory() as db:
        other = Account(name="Secondary", protocol="imap_basic")
        inactive_account = Account(name="Inactive", protocol="imap_basic")
        db.add_all([other, inactive_account])
        await db.commit()
        other_id, inactive_id = other.id, inactive_account.id
    boxes = {mail.account_id: primary, other_id: secondary, inactive_id: inactive}

    async def connect(db, account):
        return boxes[account.id]

    monkeypatch.setattr(worker, "open_imap_connection", connect)
    monkeypatch.setattr(mailbox_queries, "open_imap_connection", connect)
    for aid in boxes:
        await worker.sync_account(aid)
    async with mail.factory() as db:
        account = await db.get(Account, inactive_id)
        account.is_active = False
        await db.commit()
    primary.failed_folder = "Archive"

    query_id = await start(mail, all_folders=True, search="  mail  ", unread_only=True)
    ids = []
    subjects = set()
    index = 0
    while True:
        result = await page(mail, query_id, index)
        assert result["query_status"] == "partial"
        assert result["folders_checked"] == result["folders_total"] == 4
        assert len(result["errors"]) == 1
        ids.extend(item["id"] for item in result["items"])
        subjects.update(item["subject"] for item in result["items"])
        if result["next_cursor"] is None:
            break
        index = int(result["next_cursor"])
    assert len(ids) == len(set(ids)) == 144
    assert subjects == {f"Mail {uid}" for uid in range(1, 145)}
    assert index == 2

    response = await mail.client.get(
        "/api/messages",
        params={"all_folders": True, "search": "mail", "unread_only": True, "limit": 200},
    )
    assert {item["id"] for item in response.json()["items"]} == set(ids)

    inbox_id = (await folders(mail))["INBOX"]["id"]
    response = await mail.client.get(
        "/api/messages", params={"all_folders": True, "folder_id": inbox_id, "search": "mail"}
    )
    assert [item["subject"] for item in response.json()["items"]] == ["Mail 1"]
