"""Process-local coordination for account configuration and mailbox work.

Configuration changes acquire the configuration lock first. Replacement and
removal pause new work and drain scheduled sync/search before taking the mailbox
lock, since drained tasks can themselves be waiting on that lock. Foreground
operations that touch multiple accounts acquire mailbox locks in ascending ID
order. Sync and bulk read acquire the shared sync slot after the mailbox lock.
Search holds its own concurrency slot before taking a mailbox lock. No mailbox
operation acquires a configuration lock or a search slot while holding a mailbox
lock. Independent accounts use independent mailbox locks.
"""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager

from app.core.config import get_settings

replacing: set[int] = set()
_configuration_locks: dict[int, asyncio.Lock] = {}
_mailbox_locks: dict[int, asyncio.Lock] = {}
sync_slot = asyncio.Semaphore(get_settings().max_concurrent_syncs)


def configuration_lock(account_id: int) -> asyncio.Lock:
    return _configuration_locks.setdefault(account_id, asyncio.Lock())


def mailbox_lock(account_id: int) -> asyncio.Lock:
    return _mailbox_locks.setdefault(account_id, asyncio.Lock())


@asynccontextmanager
async def lock_mailboxes(*account_ids: int):
    async with AsyncExitStack() as stack:
        for account_id in sorted(set(account_ids)):
            await stack.enter_async_context(mailbox_lock(account_id))
        yield
