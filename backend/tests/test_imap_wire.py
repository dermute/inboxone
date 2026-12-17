"""Exercise QRESYNC and LIST-STATUS through IMAPClient's real socket/parser stack."""

import socketserver
import threading
from contextlib import contextmanager

from imapclient import IMAPClient

from app.services import imap_sync


class ImapHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"* OK Test IMAP server\r\n")
        while line := self.rfile.readline():
            self.server.commands.append(line)
            tag, command, *rest = line.strip().split(b" ", 2)
            argument = rest[0] if rest else b""
            if command == b"CAPABILITY":
                self.wfile.write(
                    b"* CAPABILITY IMAP4rev1 "
                    + (b"ENABLE QRESYNC " if self.server.enable else b"")
                    + b"CONDSTORE LIST-STATUS\r\n"
                )
            elif command == b"ENABLE":
                self.wfile.write(b"* ENABLED " + argument + b"\r\n")
            elif command == b"EXAMINE":
                if self.server.reject and b"QRESYNC" in argument:
                    self.wfile.write(tag + b" BAD QRESYNC rejected\r\n")
                    continue
                self.wfile.write(
                    b"* 2 EXISTS\r\n* FLAGS (\\Seen \\Flagged)\r\n"
                    b"* OK [UIDVALIDITY 10] Validity\r\n"
                    b"* OK [UIDNEXT 5] Next UID\r\n"
                    b"* OK [HIGHESTMODSEQ 28] Sequence\r\n"
                )
                if b"QRESYNC" in argument:
                    self.wfile.write(
                        b"* 1 FETCH (UID 1 FLAGS (\\Seen) MODSEQ (26))\r\n"
                        b"* VANISHED (EARLIER) 2:3\r\n"
                    )
            elif command == b"UID":
                assert argument.startswith(b"FETCH ")
                self.wfile.write(
                    b"* 1 FETCH (UID 1 FLAGS (\\Flagged) MODSEQ (29))\r\n"
                    b"* 5 FETCH (UID 5 FLAGS (\\Seen) MODSEQ (30))\r\n"
                )
            elif command == b"LIST":
                self.wfile.write(
                    b'* LIST () "/" "Archive/&APg-"\r\n'
                    b'* STATUS "Archive/&APg-" (MESSAGES 2 UNSEEN 1 UIDNEXT 5 '
                    b"UIDVALIDITY 10 HIGHESTMODSEQ 28)\r\n"
                )
            elif command == b"LOGOUT":
                self.wfile.write(b"* BYE Closing\r\n" + tag + b" OK Logged out\r\n")
                return
            elif command != b"LOGIN":
                raise AssertionError(f"Unexpected command: {line!r}")
            self.wfile.write(tag + b" OK Completed\r\n")


@contextmanager
def connection(reject=False, enable=True):
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), ImapHandler) as server:
        server.commands = []
        server.reject = reject
        server.enable = enable
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = IMAPClient("127.0.0.1", port=server.server_address[1], ssl=False, timeout=3)
        client.login("test", "test")
        try:
            yield client, server.commands
        finally:
            client.logout()
            server.shutdown()
            thread.join()


def test_qresync_select_parses_flags_vanished_and_encodes_folder():
    with connection() as (client, commands):
        selected = imap_sync.select_for_sync(client, "Archive/ø", 10, 25, [1, 2, 3])
        assert selected.mode == "qresync" and selected.resynchronized
        assert selected.info[b"UIDVALIDITY"] == 10
        assert selected.info[b"HIGHESTMODSEQ"] == 28
        assert selected.flags == {1: (b"\\Seen",)}
        assert selected.vanished == {2, 3}
        assert client._imap.state == "SELECTED" and client._imap.is_readonly
        assert any(b'EXAMINE "Archive/&APg-" (QRESYNC (10 25 1:3))' in line for line in commands)
        assert imap_sync.changed_flags(client, 4, 28) == {1: (b"\\Flagged",)}
        assert any(
            b"UID FETCH 1:4 (UID FLAGS MODSEQ) (CHANGEDSINCE 28)" in line for line in commands
        )


def test_qresync_rejection_uses_condstore_and_list_status_decodes_folders():
    with connection(reject=True) as (client, commands):
        selected = imap_sync.select_for_sync(client, "Archive/ø", 10, 25, [1, 2, 3])
        assert selected.mode == "condstore" and not selected.resynchronized
        assert selected.info[b"UIDVALIDITY"] == 10
        statuses = imap_sync.folder_statuses(client, ["Archive/ø"])
        assert statuses == {
            "Archive/ø": {
                b"MESSAGES": 2,
                b"UNSEEN": 1,
                b"UIDNEXT": 5,
                b"UIDVALIDITY": 10,
                b"HIGHESTMODSEQ": 28,
            }
        }
        assert any(b'LIST "" "*" RETURN (STATUS (' in line for line in commands)


def test_condstore_without_enable_uses_examine_parameter():
    with connection(enable=False) as (client, commands):
        selected = imap_sync.select_for_sync(client, "Archive/ø", 10, 25, [1, 2, 3])
        assert selected.mode == "condstore" and selected.info[b"HIGHESTMODSEQ"] == 28
        assert any(b'EXAMINE "Archive/&APg-" (CONDSTORE)' in line for line in commands)
        assert not any(b" ENABLE " in line for line in commands)
