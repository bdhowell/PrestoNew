"""Expiring, user-owned poster edit leases for one process or Redis Memorystore."""

import asyncio
import logging
import math
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import suppress

from cachetools import TLRUCache
from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.requests import HTTPConnection

logger = logging.getLogger(__name__)


def timeout() -> int:
    value = int(os.environ.get("MULTIUSER_TIMEOUT", "300"))
    if value <= 0:
        raise ValueError("MULTIUSER_TIMEOUT must be positive")
    return value


def multiple_servers() -> bool:
    value = os.environ.get(
        "MULTIPLE_SERVERS", os.environ.get("MULTPLE_SERVERS", "false")
    )
    if value.lower() not in ("true", "yes", "false", "no"):
        raise ValueError("MULTIPLE_SERVERS must be TRUE, YES, FALSE, or NO")
    return value.lower() in ("true", "yes")


class LocalLeases:
    def __init__(self, timer: Callable[[], float] = time.monotonic) -> None:
        self.lock = asyncio.Lock()
        # A finite LRU limit could evict a live lease and admit a second editor.
        self.cache: TLRUCache[int, int] = TLRUCache(
            maxsize=math.inf,
            ttu=lambda pid, uid, now: now + timeout(),
            timer=timer,
        )

    async def touch(self, pid: int, uid: int, *, acquire: bool) -> bool:
        async with self.lock:
            owner = self.cache.get(pid)
            if owner != uid and (owner is not None or not acquire):
                return False
            self.cache.pop(pid, None)
            self.cache[pid] = uid
            return True

    async def release(self, pid: int, uid: int) -> None:
        async with self.lock:
            if self.cache.get(pid) == uid:
                del self.cache[pid]


class RedisLeases:
    _TOUCH = """
local owner = redis.call('GET', KEYS[1])
if owner == ARGV[1] or (not owner and ARGV[3] == '1') then
    redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
    return 1
end
return 0
"""
    _RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

    def __init__(self, url: str) -> None:
        self.url = url

    async def touch(self, pid: int, uid: int, *, acquire: bool) -> bool:
        async with Redis.from_url(
            self.url,
            socket_connect_timeout=5,
            socket_timeout=5,
        ) as connection:
            result = await connection.execute_command(
                "EVAL",
                self._TOUCH,
                1,
                f"presto:editing:{pid}",
                str(uid),
                str(timeout()),
                "1" if acquire else "0",
            )
        return result == 1

    async def release(self, pid: int, uid: int) -> None:
        async with Redis.from_url(
            self.url,
            socket_connect_timeout=5,
            socket_timeout=5,
        ) as connection:
            await connection.execute_command(
                "EVAL",
                self._RELEASE,
                1,
                f"presto:editing:{pid}",
                str(uid),
            )


_local = LocalLeases()


def backend() -> LocalLeases | RedisLeases:
    if multiple_servers():
        url = os.environ.get("MEMORYSTORE_REDIS_URL", "")
        if not url:
            raise ValueError("MEMORYSTORE_REDIS_URL is required with MULTIPLE_SERVERS")
        return RedisLeases(url)
    return _local


async def touch(pid: int, uid: int, *, acquire: bool) -> bool:
    try:
        return await backend().touch(pid, uid, acquire=acquire)
    except (RedisError, OSError, ValueError):
        logger.exception("Could not validate edit lease for poster %s", pid)
        raise HTTPException(
            503, "Poster editing is unavailable. Please try again."
        ) from None


async def release(pid: int, uid: int) -> None:
    try:
        await backend().release(pid, uid)
    except (RedisError, OSError, ValueError):
        logger.exception("Could not release edit lease for poster %s", pid)
        raise HTTPException(
            503, "The edit lease could not be released. Please try again."
        ) from None


async def require(connection: HTTPConnection, pid: int, uid: int) -> None:
    if not await touch(pid, uid, acquire=True):
        raise HTTPException(
            423,
            "This poster is being edited by another user. Please try again after they finish.",
        )
    connection.state.editing_pid = pid
    data = connection.scope.get("session")
    if data is not None:
        data["editing_pid"] = pid
    ready = getattr(connection.state, "editing_ready", None)
    if ready is not None:
        ready.set()


async def renew_request(connection: HTTPConnection) -> None:
    """Any request renews this user's active lease, but cannot take someone else's."""
    data = connection.scope.get("session")
    pid = data.get("editing_pid") if data is not None else None
    uid = getattr(connection.state, "user_id", None)
    if type(pid) is int and type(uid) is int:
        import posters

        poster = await posters.store().get(uid, pid)
        if poster is None or not poster.editor or poster.purchased:
            await release(pid, uid)
            if data is not None:
                data.pop("editing_pid", None)
        elif data is not None and not await touch(pid, uid, acquire=True):
            data.pop("editing_pid", None)


async def request_lease(connection: HTTPConnection) -> AsyncIterator[None]:
    try:
        await renew_request(connection)
    except HTTPException as error:
        if error.status_code != 503:
            raise
    if connection.scope["type"] != "http":
        yield
        return
    ready = asyncio.Event()
    connection.state.editing_ready = ready
    current = asyncio.current_task()
    failures: list[HTTPException] = []

    async def maintain() -> None:
        await ready.wait()
        while True:
            await asyncio.sleep(timeout() / 3)
            try:
                pid = connection.state.editing_pid
                uid = connection.state.user_id
                if not await touch(pid, uid, acquire=False):
                    raise HTTPException(
                        423, "Your edit lease expired. Please reopen the poster."
                    )
            except HTTPException as error:
                failures.append(error)
                if current is not None:
                    current.cancel()
                return

    task = asyncio.create_task(maintain())
    try:
        yield
    except asyncio.CancelledError:
        if failures:
            raise failures[0] from None
        raise
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
