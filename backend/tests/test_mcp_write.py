from asyncio import gather
from base64 import b64decode
from email.parser import BytesParser
from email.policy import default
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import mcp_write
from app.db.models import Account, Folder, Message
from app.db.session import Base
from app.schemas.message import SendResult
from app.services import compose, graph_client, mailbox_messages, outgoing_mail, smtp_client
from app.services.errors import ServiceError


@pytest_asyncio.fixture
async def mailbox(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'mail.db'}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            db.add_all(
                Account(
                    id=aid,
                    name=f"Account {aid}",
                    protocol="oauth_microsoft",
                    imap_username=f"user{aid}@example.com",
                    is_active=active,
                )
                for aid, active in ((1, True), (2, True), (3, False))
            )
            db.add_all(
                Folder(id=fid, account_id=2, imap_path=path, is_inbox=inbox)
                for fid, path, inbox in ((1, "INBOX", True), (2, "Sent", False))
            )
            db.add_all(
                Message(id=mid, account_id=2, folder_id=mid, uid=mid, uidvalidity=1)
                for mid in (1, 2)
            )
            await db.commit()
        settings = SimpleNamespace(mcp_allow_send=True)
        monkeypatch.setattr(mcp_write, "get_settings", lambda: settings)
        monkeypatch.setattr(mcp_write, "async_session_factory", sessions)
        send = AsyncMock(return_value=SendResult(sent=True))
        monkeypatch.setattr(outgoing_mail, "send_mime", send)
        yield SimpleNamespace(settings=settings, send=send, sessions=sessions)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_send_deduplicates_concurrent_retries_and_plain_text(mailbox):
    options = {
        "account_id": 1,
        "to": ["outside@example.net"],
        "cc": ["copy@example.org"],
        "bcc": ["blind@example.org"],
        "subject": "An update",
        "body": "<b>This is literal</b>",
        "idempotency_key": "new-1",
    }
    results = await gather(mcp_write.send_email(**options), mcp_write.send_email(**options))
    assert all(result["sent"] is True for result in results)
    assert sorted(result["replayed"] for result in results) == [False, True]
    mailbox.send.assert_awaited_once()
    _, account, mime = mailbox.send.await_args.args
    assert account.id == 1
    assert str(mime["Cc"]) == "copy@example.org"
    assert str(mime["Bcc"]) == "blind@example.org"
    assert mime.get_content_type() == "text/plain"
    assert mime.get_content() == "<b>This is literal</b>\n"

    with pytest.raises(ServiceError) as error:
        await mcp_write.send_email(**{**options, "body": "Changed"})
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_ambiguous_submission_is_not_retried(mailbox):
    mailbox.send.side_effect = TimeoutError("sensitive provider response")
    args = (1, ["outside@example.net"], "subject", "body", "timeout")
    first = await mcp_write.send_email(*args)
    assert first["status"] == "unknown"
    assert "sensitive" not in str(first)
    second = await mcp_write.send_email(*args)
    assert second["status"] == "unknown"
    assert second["replayed"]
    mailbox.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_permission_account_and_headers(mailbox):
    args = (["outside@example.net"], "subject", "body", "disabled")
    mailbox.settings.mcp_allow_send = False
    with pytest.raises(ServiceError, match="disabled"):
        await mcp_write.send_email(1, *args)
    mailbox.settings.mcp_allow_send = True
    with pytest.raises(ServiceError, match="Active send account"):
        await mcp_write.send_email(3, *args)
    with pytest.raises(ServiceError, match="single email address"):
        await mcp_write.send_email(1, ["a@example.org, b@example.net"], "hi", "body", "bad")
    with pytest.raises(ServiceError, match="single line"):
        await mcp_write.send_email(1, args[0], "hi\nBcc: other@example.org", "body", "bad")
    mailbox.send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply_header", "expected"),
    [
        (b"Reply-To: Replies <reply@example.net>\r\n", "reply@example.net"),
        (b"Reply-To: missing-domain\r\n", "sender@example.net"),
    ],
)
async def test_reply_uses_receiving_account_and_thread(
    mailbox, monkeypatch, reply_header, expected
):
    client = SimpleNamespace(
        select_folder=lambda *args, **kwargs: {b"UIDVALIDITY": 1},
        fetch=lambda *args: {
            1: {
                b"BODY[HEADER]": b"From: Sender <sender@example.net>\r\n"
                + reply_header
                + b"Subject: Update\r\nMessage-ID: <latest@example.net>\r\n"
                + b"References: <early@example.net>\r\n\r\n"
            }
        },
    )
    monkeypatch.setattr(mailbox_messages, "open_imap_connection", AsyncMock(return_value=client))
    monkeypatch.setattr(mailbox_messages, "close_imap_connection", AsyncMock())
    result = await mcp_write.reply_email(1, "thanks", "reply-1")
    assert result["sent"]
    _, account, mime = mailbox.send.await_args.args
    assert account.id == 2
    assert str(mime["To"]) == expected
    assert str(mime["Subject"]) == "Re: Update"
    assert str(mime["In-Reply-To"]) == "<latest@example.net>"
    assert str(mime["References"]) == "<early@example.net> <latest@example.net>"
    async with mailbox.sessions() as db:
        message = await db.get(Message, 1)
        assert not message.is_seen
        assert message.is_answered
    with pytest.raises(ServiceError, match="Message not found"):
        await mcp_write.reply_email(2, "thanks", "reply-2")
    mailbox.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_graph_mime_transport(monkeypatch):
    sender = Account(
        id=1, name="Outlook", protocol="oauth_microsoft", imap_username="me@example.com"
    )
    mime = compose.compose(
        sender,
        to=["outside@example.net"],
        cc=[],
        bcc=["private@example.net"],
        subject="Re: Update",
        body="Still plain",
        in_reply_to="<original@example.net>",
        references="<original@example.net>",
    )
    token = AsyncMock(return_value="graph-token")
    monkeypatch.setattr(outgoing_mail, "get_graph_token", token)
    original_client = httpx.AsyncClient

    def check_request(request):
        assert request.url.path == "/v1.0/me/sendMail"
        assert request.headers["authorization"] == "Bearer graph-token"
        assert request.headers["content-type"] == "text/plain"
        payload = BytesParser(policy=default).parsebytes(b64decode(request.content))
        assert payload["Bcc"] == "private@example.net"
        assert payload["In-Reply-To"] == "<original@example.net>"
        assert payload["References"] == "<original@example.net>"
        assert payload.get_content_type() == "text/plain"
        return httpx.Response(202)

    monkeypatch.setattr(
        graph_client.httpx,
        "AsyncClient",
        lambda **options: original_client(transport=httpx.MockTransport(check_request), **options),
    )
    result = await outgoing_mail.send_mime(None, sender, mime)
    assert result.sent is True


@pytest.mark.asyncio
async def test_smtp_mime_transport(monkeypatch):
    sender = Account(
        id=1,
        name="Gmail",
        protocol="imap_basic",
        imap_host="imap.gmail.com",
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_use_tls=True,
        smtp_username="me@example.com",
        smtp_password_enc="password",
    )
    mime = compose.compose(
        sender, to=["outside@example.net"], cc=[], bcc=[], subject="Mail", body="Text"
    )
    send = AsyncMock(return_value=(True, []))
    monkeypatch.setattr(smtp_client, "send_basic_auth", send)
    result = await outgoing_mail.send_mime(None, sender, mime)
    assert result.sent is True
    assert send.await_args.args[0] is mime
    assert send.await_args.kwargs["host"] == "smtp.gmail.com"
