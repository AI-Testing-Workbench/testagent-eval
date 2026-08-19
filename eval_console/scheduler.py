from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Dict, Optional

from .runner import Runner
from .judge import Judge
from .store import Store
from .util import stamp


class Scheduler:
    def __init__(self, store: Store, runner: Runner, limit: int):
        self.store = store
        self.runner = runner
        self.limit = limit
        self.stop = asyncio.Event()
        self.wake = asyncio.Event()
        self.task: Optional[asyncio.Task] = None
        self.active: Dict[asyncio.Task, str] = {}

    async def start(self) -> None:
        self.store.recover()
        self.task = asyncio.create_task(self.loop())

    async def close(self) -> None:
        self.stop.set()
        self.wake.set()
        for item, name in tuple(self.active.items()):
            self.runner.cancel(name)
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        for item in tuple(self.active):
            item.cancel()
        for item in tuple(self.active):
            with suppress(asyncio.CancelledError):
                await item

    def notify(self) -> None:
        self.wake.set()

    async def loop(self) -> None:
        while not self.stop.is_set():
            while len(self.active) < self.limit:
                job = self.store.claim(stamp())
                if not job:
                    break
                item = asyncio.create_task(self.run(job))
                self.active[item] = job["id"]
                item.add_done_callback(lambda value, task=item: self.active.pop(task, None))
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=1)
            except asyncio.TimeoutError:
                continue

    async def run(self, job: dict[str, object]) -> None:
        await self.runner.run(job)


class EvaluationScheduler:
    def __init__(self, store: Store, judge: Judge):
        self.store = store
        self.judge = judge
        self.stop = asyncio.Event()
        self.wake = asyncio.Event()
        self.task: Optional[asyncio.Task] = None
        self.active: Dict[asyncio.Task, str] = {}

    async def start(self) -> None:
        self.task = asyncio.create_task(self.loop())

    async def close(self) -> None:
        self.stop.set()
        self.wake.set()
        for item, name in tuple(self.active.items()):
            self.judge.cancel(name)
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        for item in tuple(self.active):
            item.cancel()
        for item in tuple(self.active):
            with suppress(asyncio.CancelledError):
                await item

    def notify(self) -> None:
        self.wake.set()

    async def loop(self) -> None:
        while not self.stop.is_set():
            while len(self.active) < self.judge.settings.evaluations:
                item = self.store.claim_evaluation()
                if not item:
                    break
                task = asyncio.create_task(self.run(item))
                self.active[task] = item["id"]
                task.add_done_callback(lambda value, task=task: self.active.pop(task, None))
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=1)
            except asyncio.TimeoutError:
                continue

    async def run(self, item: dict[str, object]) -> None:
        await self.judge.task(item)
