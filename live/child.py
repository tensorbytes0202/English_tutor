"""One class's tutor as a process of its own:  python -m live.child --class 2 [--open-floor] [--test 3]

The tutor listens to every microphone and answers in real time. In a process of its own, a slow server request or a crash in the
audio library can no longer make the class lose messages or take the whole server down. The server (live/manager.py) starts it,
and closes its standard input to ask it to finish; it also finishes by itself if the server disappears.
"""
import argparse
import asyncio
import logging
import os
import sys
import time

import requests

from core import prompts, voice
from core.prompts import PRAISE, RETRY
from core.tutor import RIGHT_OPENERS, TEACHER_MODEL, WRONG_OPENERS, corrector_model, warm

from . import worker
from .tools import real_tools

log = logging.getLogger("tutor")
STALL = 0.25  # seconds the loop may be busy before we say so


async def watch_lag():
    """Say so when this process's loop is held up: that is what makes audio and messages arrive late."""
    while True:
        before = time.perf_counter()
        await asyncio.sleep(0.1)
        late = time.perf_counter() - before - 0.1
        if late > STALL:
            log.warning("tutor loop was busy for %.0f ms", late * 1000)


def wait_for_close():
    sys.stdin.buffer.read()  # returns when the server closes it (or dies)


def warm_up(tools):
    """Load the recogniser and the voice, and make the tutor's stock lines, before joining the room. Loading the voice for the first time
    holds up everything else in the process for about a second: that must not happen while students are talking."""
    voice._whisper()
    for line in PRAISE + RETRY + RIGHT_OPENERS + WRONG_OPENERS + [prompts.ERROR_LINE, prompts.STOPPED_LINE, *prompts.SAFE_LINES.values()]:
        tools.speak(line)
    try:
        warm(TEACHER_MODEL)
        warm(corrector_model())
    except requests.RequestException:
        pass  # Ollama is not running yet; the first answer says so


async def main(class_id, open_floor, test):
    tools = real_tools(corrector_model(), "US female")
    await asyncio.get_running_loop().run_in_executor(None, warm_up, tools)
    lag = asyncio.ensure_future(watch_lag())
    runner = asyncio.ensure_future(worker.run_class(class_id, tools, open_floor=open_floor, test=test))
    closed = asyncio.get_running_loop().run_in_executor(None, wait_for_close)
    try:
        await asyncio.wait({runner, closed}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        lag.cancel()
        runner.cancel()
        await asyncio.gather(runner, lag, return_exceptions=True)
    if runner.done() and not runner.cancelled() and runner.exception():
        raise runner.exception()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--class", dest="class_id", type=int, required=True)
    parser.add_argument("--open-floor", action="store_true")
    parser.add_argument("--test", type=int, default=0)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    code = 1
    try:
        asyncio.run(main(args.class_id, args.open_floor, worker.load_test(args.test) if args.test else None))
        code = 0
    except Exception:  # noqa: BLE001  said in the log; the server starts a fresh tutor
        log.exception("tutor stopped")
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)  # the stdin reader thread may still be blocked; nothing is left to save
