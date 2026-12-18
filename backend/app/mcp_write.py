"""Opt-in MCP write tools with durable submission deduplication."""

import hashlib
import json
import logging
from email.message import EmailMessage

from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import Account, McpSubmission, Message
from app.db.session import async_session_factory
from app.schemas.message import SendResult
from app.services import compose, mailbox_messages, outgoing_mail
from app.services.errors import ServiceError
from app.sync.mailbox_state import mailbox_lock, replacing

logger = logging.getLogger(__name__)
_UNKNOWN = {
    "status": "unknown",
    "sent": None,
    "warning": "Submission is in progress or its outcome is unknown. Reusing the key will not send twice.",
}


def _request(idempotency_key: str, *fields: object) -> tuple[str, str]:
    if not get_settings().mcp_allow_send:
        raise ServiceError(403, "MCP sending is disabled.")
    if not idempotency_key.strip() or len(idempotency_key) > 256:
        raise ServiceError(422, "Idempotency key must be between 1 and 256 characters.")
    return (
        hashlib.sha256(idempotency_key.encode()).hexdigest(),
        hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode()).hexdigest(),
    )


def _replay(record: McpSubmission, fingerprint: str) -> dict[str, object]:
    if record.fingerprint != fingerprint:
        raise ServiceError(409, "Idempotency key already belongs to a different request.")
    result = json.loads(record.result) if record.result else _UNKNOWN
    return {**result, "replayed": True}


async def _lookup(db: AsyncSession, request: tuple[str, str]) -> dict[str, object] | None:
    key, fingerprint = request
    record = await db.get(McpSubmission, key)
    result = _replay(record, fingerprint) if record is not None else None
    await db.commit()
    return result


async def _submit(
    db: AsyncSession,
    request: tuple[str, str],
    account: Account,
    mime: EmailMessage,
    original: Message | None = None,
) -> dict[str, object]:
    key, fingerprint = request
    account_id = account.id
    # Commit the reservation before any provider I/O. A crash or uncertain provider
    # result leaves a reservation that prevents another submission using this key.
    await db.commit()
    statement = insert(McpSubmission).values(key=key, fingerprint=fingerprint)
    reserved = await db.scalar(statement.on_conflict_do_nothing().returning(McpSubmission.key))
    await db.commit()
    if reserved is None:
        record = await db.get(McpSubmission, key)
        return _replay(record, fingerprint)

    try:
        submission = await outgoing_mail.send_mime(db, account, mime)
    except Exception as exc:  # noqa: BLE001 - any provider failure may be ambiguous
        logger.warning(
            "MCP mail submission failed for account %s (%s)", account_id, type(exc).__name__
        )
        return {**_UNKNOWN, "replayed": False}

    result = {"status": "accepted" if submission.sent else "rejected", **submission.model_dump()}
    try:
        record = await db.get(McpSubmission, key)
        record.result = json.dumps(result)
        await db.commit()
    except SQLAlchemyError as exc:
        logger.warning(
            "Could not record MCP submission for account %s (%s)", account_id, type(exc).__name__
        )
        return {
            **result,
            "replayed": False,
            "warning": _warning(submission, "Could not cache the submission result."),
        }

    if original is not None and submission.sent:
        try:
            original.is_answered = True
            await db.commit()
        except SQLAlchemyError as exc:
            logger.warning(
                "Could not cache MCP reply for account %s (%s)", account_id, type(exc).__name__
            )
            result["warning"] = _warning(
                submission, "Could not mark the original message as answered."
            )
    return {**result, "replayed": False}


def _warning(submission: SendResult, warning: str) -> str:
    return " ".join(filter(None, (submission.warning, warning)))


async def send_email(
    account_id: int,
    to: list[str],
    subject: str,
    body: str,
    idempotency_key: str,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
) -> dict[str, object]:
    """Send a plain-text email from an explicit active account. Use a fresh key for each intended message."""
    request = _request(idempotency_key, "send", account_id, to, subject, body, cc or [], bcc or [])
    compose.validate_subject(subject)
    to, cc, bcc = compose.recipients(to), compose.recipients(cc), compose.recipients(bcc)
    if not to:
        raise ServiceError(422, "At least one To recipient is required.")
    async with async_session_factory() as db:
        if (previous := await _lookup(db, request)) is not None:
            return previous
        async with mailbox_lock(account_id):
            account = await db.get(Account, account_id)
            if account is None or not account.is_active:
                raise ServiceError(404, "Active send account not found.")
            if account_id in replacing:
                raise ServiceError(409, "Mailbox replacement is in progress.")
            mime = compose.compose(account, to=to, cc=cc, bcc=bcc, subject=subject, body=body)
            return await _submit(db, request, account, mime)


async def reply_email(
    message_id: int,
    body: str,
    idempotency_key: str,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
) -> dict[str, object]:
    """Reply in plain text from the original message's receiving account, using Reply-To or From."""
    request = _request(idempotency_key, "reply", message_id, body, cc or [], bcc or [])
    cc, bcc = compose.recipients(cc), compose.recipients(bcc)
    async with async_session_factory() as db:
        if (previous := await _lookup(db, request)) is not None:
            return previous
        async with mailbox_messages.reply_source(db, message_id) as (original, raw):
            to, subject, parent, references = compose.reply_fields(raw)
            mime = compose.compose(
                original.account,
                to=to,
                cc=cc,
                bcc=bcc,
                subject=subject,
                body=body,
                in_reply_to=parent,
                references=references,
            )
            return await _submit(db, request, original.account, mime, original)
