from __future__ import annotations

import json
from email.message import EmailMessage, Message
from email.parser import BytesHeaderParser, BytesParser
from email.policy import default as default_policy
from email.utils import formatdate, getaddresses, make_msgid, parseaddr, parsedate_to_datetime


def _address_header(msg: Message, name: str) -> str:
    try:
        return msg.get(name, "")
    except ValueError as exc:
        if "address parts cannot contain CR or LF" not in str(exc):
            raise
        # Some received mail encodes newlines inside address display names.
        # Decode as unstructured text to bypass Address's CR/LF validation,
        # then flatten those newlines before the tolerant address parser runs.
        raw = next(value for key, value in msg.raw_items() if key.lower() == name.lower())
        decoded = str(default_policy.header_factory("X-Unparsed-Address", raw))
        return decoded.replace("\r", " ").replace("\n", " ")


def parse_header_block(header_bytes: bytes) -> dict:
    msg = BytesHeaderParser(policy=default_policy).parsebytes(header_bytes)
    from_name, from_addr = parseaddr(_address_header(msg, "From"))
    to_addrs = [addr for _name, addr in getaddresses([_address_header(msg, "To")]) if addr]
    cc_addrs = [addr for _name, addr in getaddresses([_address_header(msg, "Cc")]) if addr]

    date_sent = None
    if msg.get("Date"):
        try:
            date_sent = parsedate_to_datetime(msg["Date"])
        except (TypeError, ValueError):
            date_sent = None

    return {
        "subject": msg.get("Subject"),
        "from_name": from_name or None,
        "from_addr": from_addr or None,
        "to_addrs": json.dumps(to_addrs),
        "cc_addrs": json.dumps(cc_addrs),
        "date_sent": date_sent,
        "message_id_header": msg.get("Message-ID"),
        "in_reply_to": msg.get("In-Reply-To"),
        "references": msg.get("References"),
    }


def _iter_attachment_parts(msg: Message):
    index = 0
    for part in msg.walk():
        if part.is_multipart():
            continue
        disposition = (part.get_content_disposition() or "").lower()
        if disposition == "attachment" or (part.get_filename() and disposition != "inline"):
            yield index, part
        index += 1


def _reply_addresses(msg: Message) -> list[str]:
    # Only use unambiguous, complete mailboxes. Never guess a recipient from
    # a damaged or duplicated Reply-To header.
    try:
        headers = msg.get_all("Reply-To", [])
        if len(headers) != 1 or headers[0].defects:
            return []
        addresses = headers[0].addresses
        if any(not a.username or not a.domain or "," in a.addr_spec for a in addresses):
            return []
        return [a.addr_spec for a in addresses]
    except (ValueError, IndexError):
        return []


def parse_full_message(raw: bytes) -> dict:
    msg = BytesParser(policy=default_policy).parsebytes(raw)
    return parse_message_parts(msg, raw)


def body_parts(msg: EmailMessage) -> dict[str, EmailMessage | None]:
    return {
        "text_body": msg.get_body(preferencelist=("plain",)),
        "html_body": msg.get_body(preferencelist=("html",)),
    }


def parse_message_parts(
    msg: EmailMessage,
    header_bytes: bytes,
    attachment_sizes: dict[int, int | None] | None = None,
) -> dict:
    header = parse_header_block(header_bytes)
    header["reply_to"] = _reply_addresses(msg)
    bodies = {
        key: part.get_content() if part is not None else None
        for key, part in body_parts(msg).items()
    }

    attachments = []
    for index, part in _iter_attachment_parts(msg):
        size = (
            len(part.get_payload(decode=True) or b"")
            if attachment_sizes is None
            else attachment_sizes[id(part)]
        )
        attachments.append(
            {
                "part_index": str(index),
                "filename": part.get_filename(),
                "content_type": part.get_content_type(),
                "size": size,
                "content_id": part.get("Content-ID"),
            }
        )

    return {**header, **bodies, "attachments": attachments}


def extract_attachment_bytes(raw: bytes, part_index: str) -> tuple[bytes, str, str | None]:
    msg = BytesParser(policy=default_policy).parsebytes(raw)
    for index, part in _iter_attachment_parts(msg):
        if str(index) == part_index:
            payload = part.get_payload(decode=True) or b""
            return payload, part.get_content_type(), part.get_filename()
    raise ValueError(f"Attachment part {part_index} not found")


def build_reply_mime(
    *,
    from_addr: str,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    subject: str,
    body_html: str,
    original_message_id: str | None,
    original_references: str | None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if bcc:
        msg["Bcc"] = ", ".join(bcc)
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False, usegmt=True)
    msg["Message-ID"] = make_msgid()

    if original_message_id:
        msg["In-Reply-To"] = original_message_id
        references = f"{original_references} {original_message_id}" if original_references else original_message_id
        msg["References"] = references

    # Plain-text fallback derived by stripping tags crudely is skipped - we send
    # HTML as the primary representation with a simple plain-text mirror.
    import re

    plain_fallback = re.sub("<[^<]+?>", "", body_html)
    msg.set_content(plain_fallback)
    msg.add_alternative(body_html, subtype="html")
    return msg


def build_forward_mime(
    *,
    from_addr: str,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    subject: str,
    body_html: str,
) -> EmailMessage:
    # A forward is a new message, not part of the source message's reply
    # thread, so it deliberately carries no In-Reply-To or References headers.
    return build_reply_mime(
        from_addr=from_addr,
        to=to,
        cc=cc,
        bcc=bcc,
        subject=subject,
        body_html=body_html,
        original_message_id=None,
        original_references=None,
    )
