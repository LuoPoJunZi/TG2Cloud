"""Narrow adapter for the pinned Telethon download RPC boundary.

Retry scoped file-chunk RPCs after short Telegram waits. Both native flood
types (including SDK-cached waits) keep the same offset and output stream.
Metadata and unrelated requests retain the durable-cooldown policy.
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from math import ceil
from time import monotonic

from telethon import TelegramClient
from telethon.errors import FloodPremiumWaitError, FloodWaitError
from telethon.tl.functions.upload import GetCdnFileRequest, GetFileRequest

FLOOD_WAITS = (FloodWaitError, FloodPremiumWaitError)
MAX_CHUNK_WAITS = 5
MAX_CHUNK_WAIT_SECONDS = 60


@dataclass(frozen=True)
class _DownloadScope:
    task: asyncio.Task
    validate: Callable[[], None]
    waiting: Callable[[int], None]


_scope: ContextVar[_DownloadScope | None] = ContextVar("listener_download", default=None)


@contextmanager
def download_scope(validate, waiting):
    token = _scope.set(_DownloadScope(asyncio.current_task(), validate, waiting))
    try:
        yield
    finally:
        _scope.reset(token)


class ListeningClient(TelegramClient):
    async def _call(self, sender, request, ordered=False, flood_sleep_threshold=None):
        # Telethon's iter_download calls _call with the exported DC/CDN sender.
        # Overriding __call__ would miss that path. The pinned SDK is exercised
        # offline with its real download_media iterator in the regression suite.
        scope = _scope.get()
        scoped = (scope is not None and scope.task is asyncio.current_task()
                  and isinstance(request, (GetFileRequest, GetCdnFileRequest)))
        if not scoped:
            return await super()._call(sender, request, ordered=ordered,
                                       flood_sleep_threshold=flood_sleep_threshold)
        # Telethon may surface a cached premium wait as ordinary FloodWaitError.
        # Honour either type only inside an authorized file/CDN download scope;
        # preserve the server delay and the existing per-chunk wait bounds.
        gates = getattr(self, "_premium_download_gates", None)
        if gates is None:
            gates = self._premium_download_gates = {}
        key = request.CONSTRUCTOR_ID
        waits = waited = 0
        while True:
            deadline, error_type = gates.get(key, (0, FloodPremiumWaitError))
            remaining = max(0, ceil(deadline - monotonic()))
            if waits or remaining:
                scope.validate()
            if remaining:
                if waits >= MAX_CHUNK_WAITS or waited + remaining > MAX_CHUNK_WAIT_SECONDS:
                    raise error_type(request=request, capture=remaining)
                scope.waiting(remaining)
                waits += 1
                waited += remaining
                await asyncio.sleep(remaining)
                if gates.get(key) == (deadline, error_type):
                    gates.pop(key, None)  # Never clear a newer, longer wait.
                continue
            try:
                return await super()._call(
                    sender, request, ordered=ordered, flood_sleep_threshold=0,
                )
            except FLOOD_WAITS as exc:
                seconds = max(1, exc.seconds)
                candidate = monotonic() + seconds
                if candidate >= gates.get(key, (0, type(exc)))[0]:
                    gates[key] = (candidate, type(exc))
                # Next iteration waits, or leaves the long-wait cooldown to
                # CheckedSource. No byte or file handle has been rewound.


class DownloadBackoff:
    """Account-local admission cap; never cancel an already running transfer."""
    REDUCE_INTERVAL = 30
    RECOVER_INTERVAL = 60
    SUSTAINED_SECONDS = 300
    PROBE_INTERVAL = 600

    def __init__(self):
        self.cap = None
        self._last_reduction = None
        self._recover_after = 0.0
        self._samples = deque(maxlen=61)
        self._waits = deque(maxlen=61)
        self._trial = None
        self._since = monotonic()
        self._next_probe = self._since + self.SUSTAINED_SECONDS
        self._sustained_trial = False
        self._last_wait = None
        self.last_trial = None

    def progress(self, amount):
        second = int(monotonic())
        if not self._samples or self._samples[-1][0] != second:
            self._samples.append([second, 0])
        self._samples[-1][1] += amount

    def recent(self):
        now = monotonic()
        start = max(self._since, now - 60)
        received = sum(n for stamp, n in self._samples if stamp >= int(start))
        waits = [(count, duration) for stamp, count, duration in self._waits if stamp > now - 60]
        return int(received / max(1, now - start)), sum(c for c, _ in waits), sum(n for _, n in waits)

    def limited(self, total_window: int, seconds=0, *, cooldown_seconds: int = 0):
        now = monotonic()
        if self._last_wait is None or now - self._last_wait >= self.RECOVER_INTERVAL or cooldown_seconds:
            self._next_probe = max(self._next_probe, now + cooldown_seconds + self.SUSTAINED_SECONDS)
        self._last_wait = now
        if seconds:
            if not self._waits or self._waits[-1][0] != int(now):
                self._waits.append([int(now), 0, 0])
            self._waits[-1][1] += 1
            self._waits[-1][2] += seconds
        self._recover_after = max(
            self._recover_after,
            now + max(0, int(cooldown_seconds)) + self.RECOVER_INTERVAL,
        )
        if self._trial:
            # A sustained trial measures throughput including the enforced pauses.
            # A long or account-wide wait always ends it immediately.
            if self._sustained_trial and not cooldown_seconds and 0 < seconds <= 15:
                return
            self._sustained_trial = False
            previous = self._trial[0]
            self.last_trial = (previous, self._trial[1], self.recent()[0], "限流中止")
            self.cap = min(self.cap, previous) if self.cap is not None else previous
            self._trial = None
            self._last_reduction = now
            return
        # Concurrent chunks report the same wait. Do not halve once per task.
        if self._last_reduction is None or now - self._last_reduction >= self.REDUCE_INTERVAL:
            current = max(1, total_window)
            if self.cap is not None:
                current = min(current, self.cap)
            self.cap = max(1, current // 2)
            self._last_reduction = now

    def allowed(self, total_window: int, *, active=None) -> int:
        total_window = max(0, total_window)
        if self.cap is None or total_window == 0:
            return total_window
        now = monotonic()
        if self._trial and now >= self._trial[2]:
            previous, baseline, _ = self._trial
            self._trial = None
            self._sustained_trial = False
            measured = self.recent()[0]
            rollback = measured < baseline * 1.05
            self.last_trial = (previous, baseline, measured, "回退" if rollback else "保留")
            if rollback:
                self.cap = previous
            elif self.cap >= total_window:
                self.cap = None
                self._last_reduction = None
                self._recover_after = 0.0
                return total_window
            self._recover_after = max(self._recover_after, now + self.RECOVER_INTERVAL)
        if (not self._trial and active == self.cap == 1 and total_window >= 2
                and now >= self._next_probe and now < self._recover_after):
            rate, count, seconds = self.recent()
            if rate > 0 and count >= 2 and seconds < 60 and all(
                duration <= 15 for ts, _, duration in self._waits if ts > now - 60
            ):
                self._trial = (1, rate, now + self.RECOVER_INTERVAL)
                self._sustained_trial = True
                self._next_probe = now + self.PROBE_INTERVAL
                self.cap = 2
                self._recover_after = now + self.RECOVER_INTERVAL
        if (not self._trial and self.cap < total_window and active == self.cap
                and self._recover_after - 30 <= now < self._recover_after):
            rate, count, seconds = self.recent()
            if rate > 0 and count == 1 and seconds <= 5:
                self._trial = (self.cap, rate, now + 60)
                self.cap += 1
                self._recover_after = now + 60
        if now >= self._recover_after:
            steps = 1 + int((now - self._recover_after) // self.RECOVER_INTERVAL)
            self.cap += steps
            self._recover_after += steps * self.RECOVER_INTERVAL
            if self.cap >= total_window:
                self.cap = None
                self._last_reduction = None
                return total_window
        return min(total_window, self.cap)

    def tick(self, total_window: int) -> None:
        self.allowed(total_window)
