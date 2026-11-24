"""Starts and stops the tutor for a class. One tutor per class.

ProcessManager runs each tutor as a process of its own (live/child.py). Manager runs it as a task inside the calling process; it is
what the tests use.
"""
import asyncio
import logging
import subprocess
import sys
import time
from pathlib import Path

from starlette.concurrency import run_in_threadpool

log = logging.getLogger("tutor")
ROOT = Path(__file__).parent.parent
MAX_RESTARTS, RESTART_WINDOW = 3, 300  # a tutor that dies is started again, but not forever


class Manager:
    def __init__(self, runner):
        """runner(class_id, **options) is a coroutine that runs the tutor in that class's room until it is cancelled."""
        self.runner, self.tasks = runner, {}

    def is_running(self, class_id):
        task = self.tasks.get(class_id)
        return bool(task and not task.done())

    async def start(self, class_id, **options):
        if self.is_running(class_id):
            return
        task = asyncio.ensure_future(self.runner(class_id, **options))
        task.add_done_callback(lambda t: t.cancelled() or t.exception() is None or log.error("class %s stopped: %r", class_id, t.exception()))
        self.tasks[class_id] = task

    async def stop(self, class_id):
        task = self.tasks.pop(class_id, None)
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class ProcessManager:
    def __init__(self, command=None):
        """command(class_id, open_floor, test_id) -> the argument list that starts one tutor."""
        self.command, self.procs, self._deaths = command or self._command, {}, {}

    @property
    def tasks(self):  # the server walks this on shutdown
        return self.procs

    @staticmethod
    def _command(class_id, open_floor, test_id):
        return [sys.executable, "-m", "live.child", "--class", str(class_id), *(["--open-floor"] if open_floor else []),
                *(["--test", str(test_id)] if test_id else [])]

    def is_running(self, class_id):
        proc = self.procs.get(class_id)
        return bool(proc and proc.poll() is None)

    async def start(self, class_id, open_floor=False, test_id=0):
        if self.is_running(class_id):
            return
        proc = subprocess.Popen(self.command(class_id, open_floor, test_id), stdin=subprocess.PIPE, cwd=ROOT)
        self.procs[class_id] = proc
        asyncio.ensure_future(self._watch(class_id, proc, open_floor, test_id))

    async def _watch(self, class_id, proc, open_floor, test_id):
        """If the tutor dies on its own (not because it was stopped), start it again a few times."""
        code = await run_in_threadpool(proc.wait)
        if self.procs.get(class_id) is not proc:
            return  # stopped on purpose
        self.procs.pop(class_id, None)
        now = time.monotonic()
        deaths = [t for t in self._deaths.get(class_id, []) if now - t < RESTART_WINDOW] + [now]
        self._deaths[class_id] = deaths
        if len(deaths) > MAX_RESTARTS:
            log.error("class %s tutor stopped (exit %s) too many times; not starting it again", class_id, code)
            return
        log.error("class %s tutor stopped (exit %s); starting it again", class_id, code)
        await self.start(class_id, open_floor, test_id)

    async def stop(self, class_id):
        proc = self.procs.pop(class_id, None)
        if not proc or proc.poll() is not None:
            return
        try:
            proc.stdin.close()  # asks the tutor to leave the room and finish
        except OSError:
            pass
        try:
            await run_in_threadpool(proc.wait, 8)
        except subprocess.TimeoutExpired:
            proc.kill()
            await run_in_threadpool(proc.wait)
