"""Process-local replacement state shared by mailbox jobs and account routes."""

import asyncio

replacing: set[int] = set()
configuration_locks: dict[int, asyncio.Lock] = {}
