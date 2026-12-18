"""Measure opening synthetic mail through the backend and a loopback IMAP server."""

import argparse
import asyncio
import base64
import json
import os
import platform
import socket
import socketserver
import statistics
import threading
from time import perf_counter
from types import SimpleNamespace


def make_message(attachment_size):
    header = (
        b"From: sender@example.test\r\nTo: reader@example.test\r\n"
        b"Subject: Synthetic message\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="synthetic"\r\n\r\n'
    )
    text_mime = (
        b"Content-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: 7bit\r\n\r\n"
    )
    text = b"Synthetic message body"
    file_mime = (
        b"Content-Type: application/octet-stream\r\nContent-Transfer-Encoding: base64\r\n"
        b'Content-Disposition: attachment; filename="payload.bin"\r\n\r\n'
    )
    payload = base64.encodebytes(b"a" * attachment_size).rstrip(b"\n").replace(b"\n", b"\r\n")
    raw = (
        header
        + b"--synthetic\r\n"
        + text_mime
        + text
        + b"\r\n--synthetic\r\n"
        + file_mime
        + payload
        + b"\r\n--synthetic--\r\n"
    )
    structure = (
        b'(("TEXT" "PLAIN" ("CHARSET" "utf-8") NIL NIL "7BIT" '
        + str(len(text)).encode()
        + b' 1 NIL NIL NIL NIL)("APPLICATION" "OCTET-STREAM" NIL NIL NIL "BASE64" '
        + str(len(payload)).encode()
        + b' NIL ("ATTACHMENT" ("FILENAME" "payload.bin")) NIL NIL) "MIXED" '
        + b'("BOUNDARY" "synthetic") NIL NIL NIL)'
    )
    return {
        b"BODY[]": raw,
        b"BODY[HEADER]": header,
        b"BODY[1.MIME]": text_mime,
        b"BODY[2.MIME]": file_mime,
        b"BODY[1]": text,
        b"BODY[2]": payload,
        b"BODYSTRUCTURE": structure,
    }


class SyntheticImap(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.wfile.write(b"* OK Synthetic IMAP server\r\n")
        while line := self.rfile.readline():
            tag, command, *args = line.strip().split(b" ", 2)
            if command == b"CAPABILITY":
                self.wfile.write(b"* CAPABILITY IMAP4rev1\r\n")
            elif command == b"EXAMINE":
                self.wfile.write(b"* 1 EXISTS\r\n* OK [UIDVALIDITY 1] Stable\r\n")
            elif command == b"UID":
                self.fetch(args[0])
            elif command == b"LOGOUT":
                self.wfile.write(b"* BYE Closing\r\n" + tag + b" OK Logged out\r\n")
                return
            elif command != b"LOGIN":
                raise ValueError(f"Unexpected command {command!r}")
            self.wfile.write(tag + b" OK Completed\r\n")

    def fetch(self, arguments):
        kind, uid, items = arguments.split(b" ", 2)
        if (kind, uid) != (b"FETCH", b"1"):
            raise ValueError("Benchmark expects UID FETCH for message 1")
        self.server.fetch_count += 1
        self.wfile.write(b"* 1 FETCH (UID 1")
        for item in items.removeprefix(b"(").removesuffix(b")").split():
            key = item.replace(b"BODY.PEEK[", b"BODY[")
            data = self.server.message[key]
            self.server.payload_bytes += len(data)
            if key == b"BODYSTRUCTURE":
                self.wfile.write(b" " + key + b" " + data)
            else:
                self.wfile.write(b" " + key + b" {" + str(len(data)).encode() + b"}\r\n")
                self.wfile.write(data)
        self.wfile.write(b")\r\n")


async def benchmark(attachment_size, repeats, legacy):
    from app.services.mailbox_messages import _fetch_and_parse

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), SyntheticImap) as server:
        server.message = make_message(attachment_size)
        server.fetch_count = 0
        server.payload_bytes = 0
        raw_size = len(server.message[b"BODY[]"])
        message = SimpleNamespace(
            account=SimpleNamespace(
                id=1,
                name="Synthetic",
                protocol="imap_basic",
                imap_host="127.0.0.1",
                imap_port=server.server_address[1],
                imap_use_tls=False,
                imap_username="benchmark",
                imap_password_enc="benchmark",
            ),
            id=1,
            folder_id=1,
            uid=1,
            uidvalidity=1,
            size_bytes=raw_size,
            has_attachments=not legacy,
            folder=SimpleNamespace(imap_path="INBOX"),
        )
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            await _fetch_and_parse(None, message, mark_seen=False)
            samples = []
            for _ in range(repeats):
                started = perf_counter()
                detail = await _fetch_and_parse(None, message, mark_seen=False)
                samples.append(1000 * (perf_counter() - started))
                assert detail["text_body"] == "Synthetic message body"
                (attachment,) = detail["attachments"]
                assert attachment["filename"] == "payload.bin"
                assert attachment["size"] in (None, attachment_size)
        finally:
            server.shutdown()
            thread.join()
    return {
        "attachment_bytes": attachment_size,
        "raw_message_bytes": raw_size,
        "fetch_payload_bytes_per_open": server.payload_bytes // (repeats + 1),
        "fetch_commands_per_open": server.fetch_count // (repeats + 1),
        "median_open_ms": round(statistics.median(samples), 3),
        "min_open_ms": round(min(samples), 3),
        "max_open_ms": round(max(samples), 3),
    }


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--attachment-kib", type=int, nargs="+", default=[100, 4096, 25600])
    parser.add_argument("--legacy", action="store_true", help="Use the full-message fetch path")
    args = parser.parse_args()
    if args.repeats < 1 or min(args.attachment_kib) < 1:
        parser.error("Sample count and attachment sizes must be positive")
    print(
        json.dumps(
            {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "mode": "full" if args.legacy else "default",
                "repeats": args.repeats,
                "warmups": 1,
            }
        )
    )
    for kib in args.attachment_kib:
        print(json.dumps(await benchmark(kib * 1024, args.repeats, args.legacy)))


if __name__ == "__main__":
    os.environ.update(
        APP_PASSWORD="benchmark",
        SECRET_KEY="benchmark",
        ENCRYPTION_KEY=base64.urlsafe_b64encode(bytes(32)).decode("ascii"),
        DATABASE_URL="sqlite+aiosqlite:///:memory:",
    )
    asyncio.run(main())
