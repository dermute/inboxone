"""Read multipart message details without fetching attachment payloads."""

from __future__ import annotations

from dataclasses import dataclass
from email.parser import BytesHeaderParser
from email.policy import default

from imapclient import IMAPClient
from imapclient.exceptions import IMAPClientAbortError, IMAPClientError
from imapclient.response_types import BodyData

from app.services import imap_client, mail_parser

SELECTIVE_FETCH_MIN_SIZE = 1024 * 1024
_MAX_PARTS = 64
_MAX_DEPTH = 10
_UNENCODED = {"7bit", "8bit", "binary"}


class _SelectiveFetchUnavailable(Exception):
    pass


@dataclass(frozen=True)
class _Part:
    section: str
    media_type: str
    size: int | None = None
    encoding: str | None = None


def _parts(structure: BodyData, section: str = ""):
    if not isinstance(structure, BodyData) or section.count(".") >= _MAX_DEPTH:
        raise _SelectiveFetchUnavailable
    if structure.is_multipart:
        children, subtype, *_ = structure
        yield _Part(section, f"multipart/{_atom(subtype)}")
        prefix = f"{section}." if section else ""
        for index, child in enumerate(children, 1):
            yield from _parts(child, f"{prefix}{index}")
        return

    main_type, subtype, _, _, _, encoding, size, *_ = structure
    main_type = _atom(main_type)
    # Encapsulated messages have different section numbering and walk order.
    if main_type in {"message", "multipart"} or not isinstance(size, int) or size < 0:
        raise _SelectiveFetchUnavailable
    yield _Part(section, f"{main_type}/{_atom(subtype)}", size, _atom(encoding))


def _atom(value) -> str:
    if not isinstance(value, bytes):
        raise _SelectiveFetchUnavailable
    return value.decode("ascii").lower()


def _fetch_parts(client: IMAPClient, uid: int, sections: list[str]) -> dict:
    if not sections:
        return {}
    result = client.fetch([uid], [f"BODY.PEEK[{section}]" for section in sections]).get(uid, {})
    return {section: _body_literal(result, section) for section in sections}


def _body_literal(response: dict, section: str) -> bytes:
    literal = response.get(f"BODY[{section}]".encode("ascii"))
    if not isinstance(literal, bytes):
        raise _SelectiveFetchUnavailable
    return literal


def _fetch_selectively(client: IMAPClient, uid: int) -> dict:
    result = client.fetch([uid], ["BODYSTRUCTURE", "BODY.PEEK[HEADER]"]).get(uid, {})
    header = _body_literal(result, "HEADER")
    parts = []
    for spec in _parts(result.get(b"BODYSTRUCTURE")):
        parts.append(spec)
        if len(parts) > _MAX_PARTS:
            raise _SelectiveFetchUnavailable
    if parts[0].size is not None:
        raise _SelectiveFetchUnavailable

    headers = _fetch_parts(client, uid, [f"{spec.section}.MIME" for spec in parts[1:]])
    parser = BytesHeaderParser(policy=default)
    tree = {}
    leaves = {}
    sizes = {}
    for spec in parts:
        raw = headers[f"{spec.section}.MIME"] if spec.section else header
        part = parser.parsebytes(raw)
        if part.defects or part.get_payload() or part.get_content_type() != spec.media_type:
            raise _SelectiveFetchUnavailable
        if spec.size is None:
            if not part.get_boundary():
                raise _SelectiveFetchUnavailable
            part.set_payload([])
        else:
            encoding = (part.get("Content-Transfer-Encoding") or "7bit").strip().lower()
            if encoding != spec.encoding:
                raise _SelectiveFetchUnavailable
            leaves[id(part)] = spec
            # BODYSTRUCTURE reports transfer-encoded octets. Encodings such as
            # base64 cannot provide an exact decoded size from that count.
            sizes[id(part)] = spec.size if encoding in _UNENCODED else None
        tree[spec.section] = part
        if spec.section:
            tree[spec.section.rpartition(".")[0]].attach(part)

    message = tree[""]
    bodies = {
        leaves[id(part)].section: part
        for part in mail_parser.body_parts(message).values()
        if part is not None
    }
    payloads = _fetch_parts(client, uid, list(bodies))
    for section, part in bodies.items():
        payload = payloads[section]
        if len(payload) != leaves[id(part)].size:
            raise _SelectiveFetchUnavailable
        part.set_payload(payload)
    return mail_parser.parse_message_parts(message, header, sizes)


def fetch_for_display(
    client: IMAPClient, path: str, uid: int, mark_seen: bool, *, selective: bool
) -> dict | bytes:
    if selective:
        try:
            detail = _fetch_selectively(client, uid)
        except IMAPClientAbortError:
            raise
        except (
            IMAPClientError,
            _SelectiveFetchUnavailable,
            LookupError,
            ValueError,
            RecursionError,
        ):
            # Some providers reject these data items or return incomplete MIME
            # trees. Use the same UID and selected folder for the full fetch.
            pass
        else:
            if mark_seen:
                client.add_flags([uid], [b"\\Seen"])
            return detail

    return imap_client.fetch_full_message(client, path, uid, mark_seen, selected=True)
