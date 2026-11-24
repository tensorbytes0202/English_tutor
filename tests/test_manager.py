import asyncio
import sys
import time

from live.manager import ProcessManager

WAITS = "import sys; sys.stdin.buffer.read()"  # stays alive until it is told to finish
DIES = "import sys; sys.exit(3)"


def run(coro):
    return asyncio.run(coro)


def command(code):
    return lambda class_id, open_floor, test_id: [sys.executable, "-c", code]


def test_a_tutor_is_started_once_and_stopped_by_closing_its_input():
    async def go():
        m = ProcessManager(command(WAITS))
        await m.start(1)
        first = m.procs[1]
        await m.start(1)
        assert m.is_running(1) and m.procs[1] is first
        await m.stop(1)
        assert not m.is_running(1) and first.returncode == 0
    run(go())


def test_the_options_reach_the_tutor_process():
    seen = []

    def spy(class_id, open_floor, test_id):
        seen.append((class_id, open_floor, test_id))
        return [sys.executable, "-c", WAITS]

    async def go():
        m = ProcessManager(spy)
        await m.start(4, open_floor=True, test_id=9)
        await m.stop(4)
    run(go())
    assert seen == [(4, True, 9)]


def test_the_default_command_runs_the_child_module():
    cmd = ProcessManager._command(2, True, 7)
    assert cmd[1:] == ["-m", "live.child", "--class", "2", "--open-floor", "--test", "7"]
    assert "--test" not in ProcessManager._command(2, False, 0)


def test_a_tutor_that_dies_is_started_again_a_few_times_then_left_alone():
    starts = []

    def dying(class_id, open_floor, test_id):
        starts.append(time.monotonic())
        return [sys.executable, "-c", DIES]

    async def go():
        m = ProcessManager(dying)
        await m.start(1)
        for _ in range(100):
            await asyncio.sleep(0.1)
            if len(starts) > 3 and not m.is_running(1):
                break
        await asyncio.sleep(0.5)
        return m
    m = run(go())
    assert len(starts) == 4  # the first start and three more
    assert not m.is_running(1)


def test_stopping_a_class_that_is_not_running_is_fine():
    run(ProcessManager(command(WAITS)).stop(3))
