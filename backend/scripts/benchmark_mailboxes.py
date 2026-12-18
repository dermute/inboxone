#!/usr/bin/env python3
"""Compare synthetic mailbox performance using disposable SQLite and fake IMAP."""

import argparse
import asyncio
import importlib.metadata
import json
import logging
import os
import platform
import resource
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from collections import Counter
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

SIZES = (1_000, 10_000, 50_000, 100_000)
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
SENDER = "sender@example.test"
RECIPIENT = "recipient@example.test"
SEEN = (b"\\Seen",)


def subject(uid):
    return f"Synthetic {'needle' if uid % 20 == 0 else 'mail'} {uid:07d}"


def date(uid):
    return EPOCH + timedelta(seconds=uid)


class Mailbox:
    """Two messages per three UIDs, alternating flags, every twentieth UID matches."""

    def __init__(self, size):
        self.last = (size // 2) * 3 - 1
        self.removed = set()
        self.counts = Counter()
        self.offline = False

    def present(self, uid):
        return 0 < uid <= self.last and uid % 3 != 0 and uid not in self.removed

    def uids(self, low=1, high=None):
        high = self.last if high is None else min(self.last, high)
        return (uid for uid in range(low, high + 1) if self.present(uid))

    def folder_status(self, path, items):
        self.counts["status"] += 1
        return {
            b"UIDVALIDITY": 7,
            b"UIDNEXT": self.last + 1,
            b"MESSAGES": self.last - self.last // 3 - len(self.removed),
            b"UNSEEN": (self.last + 2) // 3 - len(self.removed),
        }

    def select_folder(self, path, readonly=True):
        self.counts["select"] += 1
        return {
            b"UIDVALIDITY": 7,
            b"UIDNEXT": self.last + 1,
            b"EXISTS": self.last - self.last // 3 - len(self.removed),
        }

    def search(self, criteria, charset=None):
        self.counts["search"] += 1
        if criteria[0] == "UID":
            low, high = criteria[1].split(":")
            result = list(self.uids(int(low), None if high == "*" else int(high)))
        elif criteria == ["ALL"]:
            result = list(self.uids())
        else:
            assert criteria == [
                "ALL",
                "OR",
                ["SUBJECT", "needle"],
                ["OR", ["FROM", "needle"], ["OR", ["TO", "needle"], ["CC", "needle"]]],
            ], criteria
            result = [uid for uid in range(20, self.last + 1, 20) if self.present(uid)]
        self.counts["returned_uids"] += len(result)
        return result

    def fetch(self, uids, items):
        self.counts["fetch"] += 1
        self.counts["fetched_uids"] += len(uids)
        result = {}
        for uid in uids:
            if not self.present(uid):
                continue
            entry = {b"FLAGS": SEEN if uid % 2 == 0 else ()}
            if items != ["FLAGS"]:
                entry.update(
                    {
                        b"INTERNALDATE": date(uid),
                        b"RFC822.SIZE": 2_048 + uid % 4_096,
                        b"BODY[HEADER]": (
                            f"Message-ID: <{uid}@example.test>\r\n"
                            f"From: Sender <{SENDER}>\r\nTo: Recipient <{RECIPIENT}>\r\n"
                            f"Subject: {subject(uid)}\r\nDate: {format_datetime(date(uid))}\r\n\r\n"
                        ).encode(),
                    }
                )
            result[uid] = entry
        return result

    def logout(self):
        pass


async def benchmark(size, trace_memory, path):
    # Set these before importing app code. No local settings or endpoint are used.
    os.environ.update(
        APP_PASSWORD="benchmark-only",
        SECRET_KEY="benchmark-only",
        ENCRYPTION_KEY="MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
        DATABASE_URL=f"sqlite+aiosqlite:///{path}",
    )
    from sqlalchemy import event, select

    from app.api.routes_mailbox_queries import query_page
    from app.api.routes_messages import _encode_cursor, list_messages
    from app.db.models import Account, Folder, Message
    from app.db.session import Base, _engine, async_session_factory
    from app.services import mailbox_queries
    from app.sync import worker

    logging.disable(logging.CRITICAL)
    mailbox = Mailbox(size)
    counts = Counter()
    statements = []
    results = {}

    @event.listens_for(_engine.sync_engine, "before_cursor_execute")
    def count_sql(_conn, _cursor, statement, params, _context, _executemany):
        counts["sql"] += 1
        if statement.startswith("SELECT messages."):
            statements.append((statement, params))

    @event.listens_for(_engine.sync_engine, "commit")
    def count_commit(_conn):
        counts["commits"] += 1

    async def connect(_db, _account):
        mailbox.counts["connections"] += 1
        if mailbox.offline:
            raise OSError("Synthetic provider offline")
        return mailbox

    async def measure(name, operation, *, explain=False, storage=False):
        counts.clear()
        statements.clear()
        mailbox.counts.clear()
        before_bytes = path.stat().st_size
        if trace_memory:
            tracemalloc.start()
        started = time.perf_counter()
        result = await operation()
        elapsed = (time.perf_counter() - started) * 1000
        metrics = {"ms": round(elapsed, 2), **counts, **mailbox.counts}
        if trace_memory:
            current, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            metrics.update(peak_python_bytes=peak, retained_python_bytes=current)
        if storage:
            metrics["db_bytes"] = path.stat().st_size
            metrics["db_growth_bytes"] = metrics["db_bytes"] - before_bytes
        if explain:
            with sqlite3.connect(path) as connection:
                metrics["plan"] = [
                    row[3]
                    for row in connection.execute(
                        "EXPLAIN QUERY PLAN " + statements[0][0], statements[0][1]
                    )
                ]
        results[name] = metrics
        return result

    async with _engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_session_factory() as db:
        account = Account(name="Synthetic account", protocol="imap_basic")
        db.add(account)
        await db.flush()
        folder = Folder(account_id=account.id, imap_path="INBOX", is_inbox=True)
        db.add(folder)
        await db.commit()
        account_id, folder_id = account.id, folder.id

    async def sync():
        await worker.sync_account(account_id, {folder_id}, discover=False)

    async def seed():
        # Populate the rest of the cache directly so deep cached workloads do
        # not require issuing thousands of API page requests on each repeat.
        async with _engine.begin() as connection:
            cached = set(await connection.scalars(select(Message.uid)))
            batch = []
            for uid in mailbox.uids():
                if uid in cached:
                    continue
                batch.append(
                    {
                        "account_id": account_id,
                        "folder_id": folder_id,
                        "uid": uid,
                        "uidvalidity": 7,
                        "message_id_header": f"<{uid}@example.test>",
                        "subject": subject(uid),
                        "from_name": "Sender",
                        "from_addr": SENDER,
                        "to_addrs": json.dumps([RECIPIENT]),
                        "cc_addrs": "[]",
                        "is_seen": uid % 2 == 0,
                        "size_bytes": 2_048 + uid % 4_096,
                        "date_sent": date(uid),
                    }
                )
                if len(batch) == 1_000:
                    await connection.execute(Message.__table__.insert(), batch)
                    batch.clear()
            if batch:
                await connection.execute(Message.__table__.insert(), batch)

    async def start_query(search):
        async with async_session_factory() as db:
            query = await mailbox_queries.create(
                db, mailbox_queries.QuerySpec(folder_id=folder_id, search=search)
            )
        await query.task
        return query

    async def remote_page(query, number):
        mailbox_queries.request_page(query, number)
        await query.task
        async with async_session_factory() as db:
            return await query_page(query.id, db, page=number)

    async def cached_page(*, search=None, cursor=None):
        async with async_session_factory() as db:
            return await list_messages(
                db, folder_id=folder_id, limit=50, search=search, cursor=cursor
            )

    try:
        with (
            patch.object(worker, "open_imap_connection", connect),
            patch.object(mailbox_queries, "open_imap_connection", connect),
        ):
            await measure("initial_sync", sync, storage=True)
            await measure("seed_full_cache", seed, storage=True)
            await measure("steady_sync", sync)
            mailbox.removed.add(1)
            mailbox.last += 2
            await measure("changed_sync", sync, storage=True)
            async with async_session_factory() as db:
                account = await db.get(Account, account_id)
                assert account.last_sync_status == "ok", account.last_sync_error
                assert await db.scalar(select(Message.id).where(Message.uid == 1)) is None
                assert await db.scalar(
                    select(Message.notification_eligible).where(Message.uid == mailbox.last)
                )
                deep_uid = (size // 20) * 3 - 1
                deep_id = await db.scalar(select(Message.id).where(Message.uid == deep_uid))

            async def first_remote(search):
                query = await start_query(search)
                page = await remote_page(query, 0)
                assert page.items and page.query_status == (
                    "partial" if mailbox.offline else "complete"
                )
                return query, page

            search, page = await measure("remote_search", lambda: first_remote("needle"))
            assert all("needle" in item.subject for item in page.items)
            mailbox_queries.cancel(search.id)
            listing, first = await measure("remote_first_page", lambda: first_remote(""))
            page = await measure("remote_next_page", lambda: remote_page(listing, 1))
            assert len(page.items) == 50 and page.items[0].id != first.items[-1].id
            mailbox_queries.cancel(listing.id)
            deep = await measure(
                "cached_deep_page",
                lambda: cached_page(cursor=_encode_cursor(date(deep_uid), deep_id)),
                explain=True,
            )
            assert len(deep.items) == 50
            cached = await measure(
                "cached_search_miss",
                lambda: cached_page(search="no match"),
                explain=True,
            )
            assert not cached.items
            mailbox.offline = True
            fallback, first = await measure("offline_first_page", lambda: first_remote(""))
            page = await measure("offline_next_page", lambda: remote_page(fallback, 1))
            assert len(page.items) == 50 and page.items[0].id != first.items[-1].id
    finally:
        await mailbox_queries.stop()
        await _engine.dispose()
    return {
        "size": size,
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "operations": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, choices=SIZES, default=SIZES)
    parser.add_argument("--repeats", type=int, default=3, help="timed trials per size")
    parser.add_argument("--skip-memory", action="store_true", help="skip the extra traced trial")
    parser.add_argument("--case", type=int, choices=SIZES, help=argparse.SUPPRESS)
    parser.add_argument("--trace-memory", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be at least one")
    if args.case is not None:
        with tempfile.TemporaryDirectory(prefix="inboxone-mailbox-") as tmp:
            print(
                json.dumps(
                    asyncio.run(benchmark(args.case, args.trace_memory, Path(tmp) / "mail.db"))
                )
            )
        return

    def trial(size, *options):
        command = [sys.executable, __file__, "--case", str(size), *options]
        return json.loads(subprocess.check_output(command, text=True))

    cases = []
    for size in args.sizes:
        samples = [trial(size) for _ in range(args.repeats)]
        traced = {} if args.skip_memory else trial(size, "--trace-memory")["operations"]
        metrics = samples[0]["operations"]
        for name, operation in metrics.items():
            operation["ms"] = round(
                statistics.median(s["operations"][name]["ms"] for s in samples), 2
            )
            operation.update(
                (key, value)
                for key, value in traced.get(name, {}).items()
                if key.endswith("_python_bytes")
            )
        cases.append(
            {
                "size": size,
                "peak_rss_kib": max(sample["peak_rss_kib"] for sample in samples),
                "operations": metrics,
            }
        )
    print(
        json.dumps(
            {
                "environment": {
                    "system": platform.platform(),
                    "python": platform.python_version(),
                    "sqlite": sqlite3.sqlite_version,
                    "sqlalchemy": importlib.metadata.version("sqlalchemy"),
                    "imapclient": importlib.metadata.version("imapclient"),
                },
                "timed_trials_per_size": args.repeats,
                "cases": cases,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
