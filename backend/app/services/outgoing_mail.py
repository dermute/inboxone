"""SMTP submission and provider-side storage of the sender's copy."""

from __future__ import annotations

import logging
from email.message import EmailMessage
from email.policy import SMTP

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import activity
from app.db.models import Account, Message, Protocol
from app.schemas.message import ForwardRequest, ReplyRequest, SendResult
from app.services import graph_client, imap_client, mail_parser, smtp_client
from app.services.account_connection import (
    close_imap_connection,
    get_graph_token,
    open_imap_connection,
    run_imap_call,
)
from app.services.errors import ServiceError

logger = logging.getLogger(__name__)


async def send_smtp_and_save(
    db: AsyncSession, account: Account, message: EmailMessage
) -> SendResult:
    """Report server acceptance separately from the result of saving a Sent copy."""
    # Freeze MIME boundaries before SMTP serializes its own copy of the message.
    raw = message.as_bytes(policy=SMTP)
    # Gmail saves SMTP submissions itself, even if its copy appears later over
    # IMAP. Appending here would race that copy and could create duplicates.
    # https://support.google.com/mail/answer/78892
    gmail_saves_sent = (account.smtp_host or "").lower() in {
        "smtp.gmail.com",
        "smtp.googlemail.com",
    } and (account.imap_host or "").lower() in {"imap.gmail.com", "imap.googlemail.com"}

    client = None
    try:
        if not gmail_saves_sent:
            # Check access and resolve/create Sent before sending, while a
            # failure can still safely be retried without duplicate delivery.
            client = await open_imap_connection(db, account)
            sent_path = await run_imap_call(client, imap_client.ensure_sent_folder, client)

        sent, rejected = await smtp_client.send_basic_auth(
            message,
            host=account.smtp_host,
            port=account.smtp_port,
            use_tls=account.smtp_use_tls,
            username=account.smtp_username,
            password=account.smtp_password_enc,
        )
        result = SendResult(sent=sent, rejected_recipients=rejected)

        if sent and client is not None:
            try:
                await run_imap_call(
                    client,
                    imap_client.append_sent_message,
                    client,
                    sent_path,
                    raw,
                    str(message["Message-ID"]),
                )
            except Exception as exc:  # noqa: BLE001 - delivery already succeeded
                logger.warning(
                    "Sent mail could not be saved for account %s (%s)",
                    account.id,
                    type(exc).__name__,
                )
                result.warning = "The copy could not be saved in the account's Sent folder."
    finally:
        if client is not None:
            await close_imap_connection(client)

    return result


async def send(
    db: AsyncSession,
    account: Account,
    payload: ReplyRequest | ForwardRequest,
    message_id: int,
    original: Message | None,
) -> SendResult:
    fields = {
        "subject": payload.subject,
        "body_html": payload.body_html,
        "to": payload.to,
        "cc": payload.cc,
        "bcc": payload.bcc,
    }
    message_id_header = original.message_id_header if original is not None else None
    references = original.references if original is not None else None
    with activity.track(
        f"Sending from {account.name}…", kind="send", account_id=account.id, message_id=message_id
    ):
        try:
            if account.protocol == Protocol.OAUTH_MICROSOFT.value:
                token = await get_graph_token(db, account)
                await graph_client.send_mail(
                    access_token=token,
                    in_reply_to=message_id_header,
                    references=references,
                    **fields,
                )
                return SendResult(sent=True)

            if original is not None:
                mime = mail_parser.build_reply_mime(
                    from_addr=account.smtp_username,
                    original_message_id=message_id_header,
                    original_references=references,
                    **fields,
                )
            else:
                mime = mail_parser.build_forward_mime(from_addr=account.smtp_username, **fields)
            return await send_smtp_and_save(db, account, mime)
        except Exception as exc:
            logger.warning(
                "Mail submission failed for account %s (%s)", account.id, type(exc).__name__
            )
            raise ServiceError(502, "Could not submit message to the mail server") from exc


async def send_mime(db: AsyncSession, account: Account, message: EmailMessage) -> SendResult:
    with activity.track(f"Sending from {account.name}…", kind="send", account_id=account.id):
        if account.protocol == Protocol.OAUTH_MICROSOFT.value:
            token = await get_graph_token(db, account)
            await graph_client.send_mime(access_token=token, raw=message.as_bytes(policy=SMTP))
            return SendResult(sent=True)
        return await send_smtp_and_save(db, account, message)
