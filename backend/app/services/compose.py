"""Plain-text composition and reply header handling."""

import re
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from email.parser import BytesHeaderParser
from email.policy import default
from email.utils import formatdate, make_msgid

from app.db.models import Account, Protocol
from app.services.errors import ServiceError
from app.services.mail_parser import reply_addresses

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_MESSAGE_ID = re.compile(r"<[^<>\s]+@[^<>\s]+>")


def _mailbox(value: str) -> str:
    if _CONTROL.search(value):
        raise ValueError
    address = Address(addr_spec=value.strip())
    if not address.username or not address.domain:
        raise ValueError
    return address.addr_spec


def recipients(values: list[str] | None) -> list[str]:
    try:
        return list(dict.fromkeys(_mailbox(value) for value in values or []))
    except (ValueError, IndexError, MessageError):
        raise ServiceError(422, "Each recipient must be a single email address.") from None


def validate_subject(subject: str) -> None:
    if _CONTROL.search(subject):
        raise ServiceError(422, "Subject must be a single line.")


def reply_fields(raw: bytes) -> tuple[list[str], str, str | None, str | None]:
    headers = BytesHeaderParser(policy=default).parsebytes(raw)
    to = reply_addresses(headers)
    if to:
        to = recipients(to)
    else:
        try:
            sender = headers.get_all("From", [])
            if len(sender) != 1 or sender[0].defects or len(sender[0].addresses) != 1:
                raise ValueError
            to = [_mailbox(sender[0].addresses[0].addr_spec)]
        except (ValueError, IndexError, MessageError):
            raise ServiceError(422, "Original message has no valid reply address.") from None

    subject = _CONTROL.sub(" ", str(headers.get("Subject", ""))).strip()
    if not re.match(r"^re\s*:", subject, re.IGNORECASE):
        subject = f"Re: {subject}"
    original_ids = headers.get_all("Message-ID", [])
    parent = str(original_ids[0]).strip() if len(original_ids) == 1 else ""
    if not _MESSAGE_ID.fullmatch(parent):
        return to, subject, None, None
    references = _MESSAGE_ID.findall(str(headers.get("References", "")))
    if not references:
        references = _MESSAGE_ID.findall(str(headers.get("In-Reply-To", "")))
    return to, subject, parent, " ".join(dict.fromkeys([*references, parent]))


def compose(
    account: Account,
    *,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    subject: str,
    body: str,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> EmailMessage:
    if account.protocol == Protocol.OAUTH_MICROSOFT.value:
        sender = account.imap_username
    elif account.protocol == Protocol.IMAP_BASIC.value:
        if not (account.smtp_host and account.smtp_port and account.smtp_password_enc):
            raise ServiceError(422, "Account is missing SMTP settings.")
        sender = account.smtp_username
    else:
        raise ServiceError(422, "Account cannot send mail.")
    try:
        sender = _mailbox(sender or "")
    except (ValueError, IndexError, MessageError):
        raise ServiceError(422, "Account is missing a valid sender address.") from None

    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    if bcc:
        message["Bcc"] = ", ".join(bcc)
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=False, usegmt=True)
    message["Message-ID"] = make_msgid()
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
    if references:
        message["References"] = references
    message.set_content(body, cte="quoted-printable")
    return message
