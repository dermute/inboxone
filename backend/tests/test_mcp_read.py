from datetime import UTC, date, datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import mcp_read
from app.db.models import Account, Folder, Message
from app.db.session import Base
from app.services import imap_client, mailbox_messages


class Mailbox:
    def __init__(self):
        self.searches = []
        self.fetches = []
        self.dates = {
            1: datetime(2026, 9, 10, 0, tzinfo=UTC),
            2: datetime(2026, 9, 10, 1, tzinfo=UTC),
            3: datetime(2026, 9, 9, 20, tzinfo=timezone(-timedelta(hours=5))),
            4: datetime(2026, 9, 9, 23, 59, tzinfo=UTC),
        }

    def select_folder(self, path, readonly=True):
        assert readonly
        if path == "Unavailable":
            raise RuntimeError("sensitive provider message")
        assert path == "INBOX"
        return {b"UIDVALIDITY": 1}

    def search(self, filters, charset=None):
        self.searches.append((filters, charset))
        return list(self.dates)

    def fetch(self, uids, items):
        self.fetches.append((uids, items))
        return {
            uid: {
                b"FLAGS": (b"\\Seen",) if uid == 2 else (),
                b"INTERNALDATE": self.dates[uid],
                b"BODY[HEADER]": f"Subject: Mail {uid}\r\nDate: Wed, 1 Jan 2020 00:00:00 +0000\r\n\r\n".encode(),
                b"BODY[]": (
                    b"Content-Type: text/html; charset=utf-8\r\n\r\n"
                    b"<script>hidden</script><img src='https://example.test/'>Hi &amp; welcome"
                ),
            }
            for uid in uids
        }

    def logout(self):
        pass


@pytest_asyncio.fixture
async def mailbox(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'mcp.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        db.add_all(
            [
                Account(id=1, name="Primary", protocol="imap_basic"),
                Account(id=2, name="Disabled", protocol="imap_basic", is_active=False),
                Folder(id=1, account_id=1, imap_path="INBOX", is_inbox=True, last_uidvalidity=1),
                Folder(id=2, account_id=1, imap_path="Excluded", is_inbox=False),
                Folder(id=3, account_id=2, imap_path="Disabled", is_inbox=True),
                Folder(id=4, account_id=1, imap_path="Unavailable", is_inbox=True),
                Message(id=1, account_id=1, folder_id=2, uid=1, uidvalidity=1),
                Message(id=2, account_id=2, folder_id=3, uid=1, uidvalidity=1),
                Message(
                    id=3,
                    account_id=1,
                    folder_id=1,
                    uid=1,
                    uidvalidity=1,
                    subject="Mail 1",
                    date_sent=datetime(2020, 1, 1, tzinfo=UTC),
                ),
            ]
        )
        await db.commit()
    fake = Mailbox()
    monkeypatch.setattr(mcp_read, "async_session_factory", factory)
    monkeypatch.setattr(mcp_read, "open_imap_connection", AsyncMock(return_value=fake))
    monkeypatch.setattr(mailbox_messages, "open_imap_connection", AsyncMock(return_value=fake))
    yield fake, factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_exact_imap_dates_pagination_and_scope(mailbox):
    fake, factory = mailbox
    accounts = (await mcp_read.list_accounts())["accounts"]
    assert [a["account_id"] for a in accounts] == [1]
    assert [f["folder_id"] for f in accounts[0]["folders"]] == [1, 4]
    bounds = {"since": "2026-09-10T00:00:00Z", "before": "2026-09-10T01:00:00Z"}
    exact = await mcp_read.search_messages("Mail", folder_id=1, **bounds)
    assert [m["subject"] for m in exact["messages"]] == ["Mail 1"]
    criteria, charset = fake.searches[-1]
    assert criteria[-4:] == ["SINCE", date(2026, 9, 9), "BEFORE", date(2026, 9, 12)]
    assert ["SUBJECT", "Mail"] in criteria and charset == "UTF-8"
    assert fake.fetches[-1] == ([1], imap_client.HEADER_FETCH_ITEMS)
    assert exact["messages"][0]["received_at"] == "2026-09-10T00:00:00+00:00"
    assert exact["messages"][0]["date_sent"] == "2020-01-01T00:00:00+00:00"
    assert exact["messages"][0]["message_id"] == 3
    async with factory() as db:
        assert (await db.get(Message, 3)).received_at == fake.dates[1]
    first = await mcp_read.list_messages(limit=1, unread_only=True)
    assert [m["subject"] for m in first["messages"]] == ["Mail 3"]
    assert first["messages"][0]["received_at"] == "2026-09-10T01:00:00+00:00"
    assert first["partial"] and first["errors"][0]["folder_id"] == 4
    second = await mcp_read.list_messages(limit=2, unread_only=True, cursor=first["next_cursor"])
    assert [m["subject"] for m in second["messages"]] == ["Mail 1", "Mail 4"]
    assert second["next_cursor"] is None
    with pytest.raises(ValueError, match="cursor"):
        await mcp_read.list_messages(cursor=first["next_cursor"])
    async with factory() as db:
        folder = await db.get(Folder, 1)
        folder.is_inbox = False
        await db.commit()
    with pytest.raises(ValueError, match="included"):
        await mcp_read.list_messages(unread_only=True, cursor=first["next_cursor"])


@pytest.mark.asyncio
async def test_read_message_is_peek_and_bounded_html_fallback(mailbox, monkeypatch):
    fake, factory = mailbox
    for message_id in (1, 2):
        with pytest.raises(ValueError, match="Message not found"):
            await mcp_read.read_message(message_id)
    assert not fake.fetches
    listed = await mcp_read.list_messages(folder_id=1, unread_only=True, limit=1)
    message_id = listed["messages"][0]["message_id"]
    monkeypatch.setattr(mcp_read, "MAX_BODY_CHARS", 4)
    result = await mcp_read.read_message(message_id)
    assert result["body_text"] == "Hi &"
    assert result["body_truncated"] is True
    assert result["attachments"] == []
    assert fake.fetches[-1][1] == ["BODY.PEEK[]"]
    async with factory() as db:
        assert await db.scalar(select(Message.is_seen).where(Message.id == message_id)) is False


@pytest.mark.asyncio
async def test_invalid_bounds_and_limit():
    with pytest.raises(ValueError, match="timezone"):
        await mcp_read.list_messages(since="2026-09-10T00:00:00")
    with pytest.raises(ValueError, match="earlier"):
        await mcp_read.list_messages(since="2026-09-10T00:00:00Z", before="2026-09-10T00:00:00Z")
    with pytest.raises(ValueError, match="limit"):
        await mcp_read.list_messages(limit=201)
