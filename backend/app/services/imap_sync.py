"""Capability-aware mailbox operations. All calls run on one connection's worker thread.

IMAPClient does not expose SELECT parameters or VANISHED. Keep the small protocol
bridge here, using its encoding, command and response parsers. In particular, never
expand server UID ranges: VANISHED can describe an arbitrarily large range.
"""

from __future__ import annotations

import re
from array import array
from dataclasses import dataclass, field

from imapclient import IMAPClient
from imapclient.exceptions import IMAPClientAbortError, IMAPClientError
from imapclient.imap_utf7 import decode as decode_utf7
from imapclient.response_parser import parse_fetch_response, parse_response


def supports(client, capability: str) -> bool:
    return bool(getattr(client, "has_capability", lambda _: False)(capability))


def enable_sync(client) -> str:
    if hasattr(client, "_inboxone_sync_mode"):
        return client._inboxone_sync_mode
    mode = "basic"
    extension_enabled = False
    if supports(client, "ENABLE"):
        for extension in ("QRESYNC", "CONDSTORE"):
            if not supports(client, extension):
                continue
            try:
                enabled = client.enable(extension)
                if extension.encode() in {value.upper() for value in enabled}:
                    mode = extension.lower()
                    extension_enabled = True
                    break
            except IMAPClientAbortError:
                raise
            except IMAPClientError:
                continue
    # CHANGEDSINCE itself enables CONDSTORE on servers without ENABLE.
    if mode == "basic" and supports(client, "CONDSTORE"):
        mode = "condstore"
    client._inboxone_sync_mode = mode
    client._inboxone_condstore_enabled = extension_enabled
    return mode


def uid_set(uids: list[int]) -> bytes:
    parts = []
    start = end = None
    for uid in sorted(set(uids)):
        if end is not None and uid == end + 1:
            end = uid
            continue
        if start is not None:
            parts.append(str(start) if start == end else f"{start}:{end}")
        start = end = uid
    if start is not None:
        parts.append(str(start) if start == end else f"{start}:{end}")
    return ",".join(parts).encode("ascii")


def vanished_uids(responses: list, known: list[int]) -> set[int]:
    ranges = []
    for response in responses:
        if not isinstance(response, bytes):
            raise TypeError("Invalid VANISHED response")
        value = re.sub(rb"^\(EARLIER\)\s*", b"", response, flags=re.IGNORECASE).strip()
        for item in value.split(b","):
            bounds = item.split(b":")
            if not 1 <= len(bounds) <= 2 or not all(x.isdigit() for x in bounds):
                raise ValueError("Invalid VANISHED UID set")
            low, high = int(bounds[0]), int(bounds[-1])
            ranges.append((min(low, high), max(low, high)))
    # Merge intervals and walk known UIDs once. A large non-contiguous expunge
    # must not turn reconciliation into len(known) * len(ranges) comparisons.
    merged = []
    for low, high in sorted(ranges):
        if merged and low <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], high))
        else:
            merged.append((low, high))
    vanished, position = set(), 0
    for uid in sorted(known):
        while position < len(merged) and merged[position][1] < uid:
            position += 1
        if position == len(merged):
            break
        if merged[position][0] <= uid:
            vanished.add(uid)
    return vanished


@dataclass
class Selection:
    info: dict
    mode: str
    flags: dict[int, tuple] = field(default_factory=dict)
    vanished: set[int] = field(default_factory=set)
    resynchronized: bool = False


def _examine(client, path: str, params: bytes) -> dict:
    wire = client._imap
    wire.untagged_responses = {}
    wire.is_readonly = True
    typ, data = client._raw_command(b"EXAMINE", [client._normalise_folder(path), params], uid=False)
    client._checkok("EXAMINE", typ, data)
    wire.state = "SELECTED"
    return wire.untagged_responses


def select_for_sync(
    client, path: str, validity: int | None, modseq: int | None, known: list[int]
) -> Selection:
    mode = enable_sync(client)
    if mode == "qresync" and validity and modseq:
        known_set = uid_set(known)
        # Known UIDs are optional in RFC 7162; bound the command line size.
        suffix = b" " + known_set if known_set and len(known_set) <= 6000 else b""
        params = b"(QRESYNC (" + f"{validity} {modseq}".encode() + suffix + b"))"
        try:
            responses = _examine(client, path, params)
            fetched = parse_fetch_response(responses.pop("FETCH", []), client.normalise_times, True)
            vanished = vanished_uids(responses.pop("VANISHED", []), known)
            info = client._process_select_response(responses)
            usable = bool(info.get(b"HIGHESTMODSEQ")) and b"NOMODSEQ" not in info
            return Selection(
                info,
                mode if usable else "basic",
                {uid: row[b"FLAGS"] for uid, row in fetched.items() if b"FLAGS" in row},
                vanished,
                usable,
            )
        except IMAPClientAbortError:
            raise
        except IMAPClientError:
            # A server can advertise QRESYNC but reject it for a mailbox.
            mode = "condstore" if supports(client, "CONDSTORE") else "basic"
            client._inboxone_sync_mode = mode
    if mode == "condstore" and not getattr(client, "_inboxone_condstore_enabled", False):
        try:
            info = client._process_select_response(_examine(client, path, b"(CONDSTORE)"))
        except IMAPClientAbortError:
            raise
        except IMAPClientError:
            mode = "basic"
            client._inboxone_sync_mode = mode
            info = client.select_folder(path, readonly=True)
    else:
        info = client.select_folder(path, readonly=True)
    if b"NOMODSEQ" in info:
        mode = "basic"
    return Selection(info, mode)


def changed_flags(client, highest_uid: int, modseq: int | None) -> dict[int, tuple]:
    if highest_uid <= 0:
        return {}
    # Use the raw parser: IMAPClient 4.x's fetch() filters results by converting
    # its input to integers, which does not accept a UID range such as 1:50000.
    args = [f"1:{highest_uid}".encode(), b"(UID FLAGS MODSEQ)"]
    if modseq is not None:
        args.append(f"(CHANGEDSINCE {modseq})".encode())
    data = client._raw_command_untagged(b"FETCH", args)
    return {
        uid: row[b"FLAGS"]
        for uid, row in parse_fetch_response(data, client.normalise_times, True).items()
        if 1 <= uid <= highest_uid and b"FLAGS" in row
    }


STATUS_ITEMS = ["MESSAGES", "UNSEEN", "UIDNEXT", "UIDVALIDITY"]


def folder_status(client, path: str) -> dict:
    items = STATUS_ITEMS + (
        ["HIGHESTMODSEQ"] if supports(client, "CONDSTORE") or supports(client, "QRESYNC") else []
    )
    return client.folder_status(path, items)


def folder_statuses(client, paths: list[str]) -> dict[str, dict]:
    if supports(client, "LIST-STATUS") and isinstance(client, IMAPClient):
        items = STATUS_ITEMS + (
            ["HIGHESTMODSEQ"]
            if supports(client, "CONDSTORE") or supports(client, "QRESYNC")
            else []
        )
        try:
            client._imap.untagged_responses.pop("STATUS", None)
            typ, data = client._raw_command(
                b"LIST",
                [b'""', b'"*"', f"RETURN (STATUS ({' '.join(items)}))".encode()],
                uid=False,
            )
            client._checkok("LIST-STATUS", typ, data)
            statuses = {}
            parsed = parse_response(client._imap.untagged_responses.pop("STATUS", []))
            for offset in range(0, len(parsed), 2):
                name, values = parsed[offset : offset + 2]
                path = decode_utf7(name) if client.folder_encode else name.decode("utf-8")
                statuses[path] = dict(zip(values[::2], values[1::2]))
            return statuses
        except IMAPClientAbortError:
            raise
        except (IMAPClientError, ValueError, IndexError):
            pass
    # Isolate a removed/inaccessible mailbox; discovery alone controls deletions.
    result = {}
    for path in paths:
        try:
            result[path] = folder_status(client, path)
        except IMAPClientAbortError:
            raise
        except IMAPClientError:
            continue
    return result


def recent_uids(client, uidnext: int | None, exists: int | None, count: int) -> list[int]:
    if uidnext is not None and uidnext > 1:
        # UID gaps are allowed. Try a small tail window, then use a full
        # snapshot if it cannot establish the latest batch.
        first = max(1, uidnext - count * 2)
        try:
            result = sorted(
                uid
                for uid in client.search(["UID", f"{first}:{uidnext - 1}"])
                if first <= uid < uidnext
            )
            if len(result) >= count or len(result) == exists:
                return result[-count:]
        except IMAPClientAbortError:
            raise
        except IMAPClientError:
            pass
    return sorted(client.search(["ALL"]))[-count:]


def envelope_criteria(search: str, unread: bool) -> list:
    criteria: list = ["UNSEEN"] if unread else ["ALL"]
    if search:
        # Structured criteria let IMAPClient quote user input and use literals.
        criteria += [
            "OR",
            ["SUBJECT", search],
            ["OR", ["FROM", search], ["OR", ["TO", search], ["CC", search]]],
        ]
    return criteria


def matching_uids(client, search: str = "", unread: bool = False) -> array:
    criteria = envelope_criteria(search, unread)
    if supports(client, "SORT"):
        try:
            return array("I", client.sort(["REVERSE", "DATE"], criteria, charset="UTF-8"))
        except IMAPClientAbortError:
            raise
        except IMAPClientError:
            # Broken SORT and BADCHARSET do not prevent baseline IMAP search.
            pass
    try:
        result = client.search(criteria, charset="UTF-8" if search else None)
    except IMAPClientAbortError:
        raise
    except IMAPClientError:
        if not search.isascii():
            raise
        result = client.search(criteria)
    result.sort(reverse=True)
    # IMAP UIDs are unsigned 32-bit integers. Pack the retained search snapshot
    # once in the worker thread and keep provider ordering.
    return array("I", result)
