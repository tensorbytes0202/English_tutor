import asyncio
import threading

import numpy as np
import pytest

from core import safety
from live.turns import TurnManager
from live.listening import Event
from live.pipeline import Student, Tools
from live.room import Classroom
from core.speech_guard import Heard

GOOD = 'Corrected: She goes to school.\nMistakes:\n- "go" → "goes": With she, the verb takes -es.\nTip: Add -s after she.'
AUDIO = np.zeros(16000, dtype=np.float32)


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class Transport:
    def __init__(self):
        self.sent, self.played, self.stops = [], [], 0

    async def send(self, message, to=None):
        self.sent.append((message, to))

    async def play(self, wav):
        self.played.append(wav)

    async def stop_audio(self):
        self.stops += 1

    async def wait_playout(self):
        return None

    def of(self, kind):
        return [m for m, _ in self.sent if m.get("type") == kind]

    def to(self, kind):
        return [t for m, t in self.sent if m.get("type") == kind]


class World:
    """A classroom of three students with a fake recogniser, model and voice."""

    def __init__(self, heard="She go to school", reply=GOOD, **options):
        self.clock, self.transport, self.recorded = Clock(), Transport(), []
        self.heard, self.reply, self.asked, self.listened = heard, reply, [], 0
        self.gate = None
        students = {"student:1": Student("student:1", "Diya Sharma", "mid"), "student:2": Student("student:2", "Kabir Patel", "high"),
                    "student:3": Student("student:3", "Meera Rao", "low")}

        def listen(audio):
            self.listened += 1
            return self.heard if isinstance(self.heard, Heard) else Heard(self.heard, True)

        def ask(sentence, band):
            self.asked.append(sentence)
            if self.gate:
                self.gate.wait(5)
            yield from [self.reply[i:i + 9] for i in range(0, len(self.reply), 9)]

        tools = Tools(listen=listen, ask=ask, speak=lambda text: b"WAV:" + text.encode(), for_listening=lambda line: line)
        turns = TurnManager(clock=self.clock, ttl=20, warn=10, max_speaking=30)
        self.room = Classroom(7, students, tools, self.transport, turns=turns, record=self.recorded.append, strikes=safety.Strikes(),
                              connected=set(students), **options)

    def hand(self, who, up=True):
        return self.room.on_data(f"student:{who}", {"cmd": "hand", "up": up})

    def teacher(self, **message):
        return self.room.on_data("teacher:asha", message)

    async def speak(self, who, seconds=1.0):
        audio = np.zeros(int(16000 * seconds), dtype=np.float32)
        await self.room.on_audio(f"student:{who}", Event("start"))
        await self.room.on_audio(f"student:{who}", Event("end", audio, "silence"))
        await self.room.settle()


def run(coro):
    return asyncio.run(coro)


# ---- hands and turns ----

def test_a_raised_hand_gets_a_turn_and_the_student_is_called_by_name():
    async def go():
        w = World()
        await w.hand(1)
        await w.room.tick()
        assert w.transport.of("turn_started")[0]["student"] == "student:1"
        assert w.transport.played == [b"WAV:Diya, your turn."]
        assert w.room.turns.snapshot()["current"]["state"] == "waiting"  # the countdown began after the prompt
    run(go())


def test_unknown_people_cannot_raise_a_hand():
    async def go():
        w = World()
        await w.room.on_data("student:99", {"cmd": "hand", "up": True})
        await w.room.on_data("board:7", {"cmd": "hand", "up": True})
        assert w.room.turns.snapshot()["queue"] == []
    run(go())


def test_lowering_a_hand_removes_it():
    async def go():
        w = World()
        await w.hand(1), await w.hand(2)
        await w.hand(1, up=False)
        assert w.room.turns.snapshot()["queue"] == ["student:2"]
    run(go())


def test_the_state_sent_to_the_board_uses_names_not_ids():
    async def go():
        w = World()
        await w.hand(2)
        state = w.transport.of("state")[-1]
        assert state["queue"] == [{"id": "student:2", "name": "Kabir"}]
    run(go())


# ---- answering ----

def test_the_student_whose_turn_it_is_is_answered_and_the_turn_ends():
    async def go():
        w = World()
        await w.hand(1)
        await w.room.tick()
        await w.speak(1)
        assert w.asked == ["[NAME_1] go to school"] or w.asked == ["She go to school"]
        assert [m["text"] for m in w.transport.of("line")][0] == "Corrected: She goes to school."
        assert w.transport.of("done")[-1]["outcome"] == "corrected"
        assert w.room.turns.snapshot()["current"] is None
        assert len(w.recorded) == 1 and w.recorded[0]["student"] == "student:1" and w.recorded[0]["correct"] == 0 and w.recorded[0]["total"] == 1
    run(go())


def test_a_correct_sentence_is_recorded_as_right():
    async def go():
        w = World("She goes to school", "No mistakes. Well done!")
        await w.hand(1)
        await w.room.tick()
        await w.speak(1)
        assert w.recorded[0]["correct"] == 1 and w.recorded[0]["audio_seconds"] == pytest.approx(1.0)
    run(go())


def test_someone_else_speaking_during_a_turn_is_not_answered():
    async def go():
        w = World()
        await w.hand(1)
        await w.room.tick()
        await w.speak(2)
        assert w.asked == [] and w.listened == 0 and w.transport.of("not_your_turn")[0]["student"] == "student:2"
        assert w.room.turns.snapshot()["current"]["student"] == "student:1"
    run(go())


def test_when_nobody_has_the_floor_speech_is_ignored():
    async def go():
        w = World()
        await w.speak(1)
        assert w.asked == [] and w.recorded == []
    run(go())


def test_with_an_open_floor_anyone_can_practise():
    async def go():
        w = World(open_floor=True)
        await w.speak(3)
        assert w.asked and w.recorded[0]["student"] == "student:3"
    run(go())


def test_a_student_who_does_not_answer_is_skipped_and_the_next_one_is_called():
    async def go():
        w = World()
        await w.hand(1), await w.hand(2)
        await w.room.tick()
        w.clock.now += 21
        await w.room.tick()
        assert w.transport.of("turn_ended")[-1]["reason"] == "silent"
        assert w.room.turns.snapshot()["current"]["student"] == "student:2"
        assert w.room.turns.snapshot()["skipped"] == [{"student": "student:1", "reason": "silent"}]
    run(go())


def test_a_warning_is_sent_before_the_time_runs_out():
    async def go():
        w = World()
        await w.hand(1)
        await w.room.tick()
        w.clock.now += 11
        await w.room.tick()
        assert w.transport.of("warning")[0]["student"] == "student:1"
    run(go())


# ---- recognising early ----

def test_a_pause_starts_recognising_and_the_result_is_used_when_the_student_stops():
    async def go():
        w = World(open_floor=True)
        await w.room.on_audio("student:1", Event("start"))
        await w.room.on_audio("student:1", Event("pause", AUDIO))
        await asyncio.sleep(0.05)
        await w.room.on_audio("student:1", Event("end", AUDIO, "silence"))
        await w.room.settle()
        assert w.listened == 1 and w.asked
    run(go())


def test_speaking_again_after_a_pause_throws_the_early_result_away():
    async def go():
        w = World(open_floor=True)
        await w.room.on_audio("student:1", Event("start"))
        await w.room.on_audio("student:1", Event("pause", AUDIO))
        await asyncio.sleep(0.05)
        await w.room.on_audio("student:1", Event("resume"))
        await w.room.on_audio("student:1", Event("end", np.zeros(32000, dtype=np.float32), "silence"))
        await w.room.settle()
        assert w.listened == 2  # the early one, and the real one on the longer audio
    run(go())


# ---- the teacher ----

def test_only_a_teacher_can_mute_the_tutor():
    async def go():
        w = World()
        await w.room.on_data("student:1", {"cmd": "mute"})
        assert not w.room.turns.snapshot()["frozen"]
        await w.teacher(cmd="mute")
        assert w.room.turns.snapshot()["frozen"] and w.transport.stops >= 1
    run(go())


def test_muted_means_nobody_is_answered_and_timers_stop():
    async def go():
        w = World()
        await w.hand(1)
        await w.room.tick()
        await w.teacher(cmd="mute")
        w.clock.now += 100
        await w.room.tick()
        await w.speak(1)
        assert w.asked == [] and w.room.turns.snapshot()["current"]["student"] == "student:1"
        await w.teacher(cmd="unmute")
        assert not w.room.turns.snapshot()["frozen"]
    run(go())


def test_override_cuts_off_a_reply_that_is_being_made():
    async def go():
        w = World()
        w.gate = threading.Event()
        await w.hand(1)
        await w.room.tick()
        speaking = asyncio.create_task(w.speak(1))
        await asyncio.sleep(0.15)
        await w.teacher(cmd="override")
        w.gate.set()
        await asyncio.wait_for(speaking, 5)
        assert w.transport.stops >= 1 and w.room.turns.snapshot()["frozen"]
        assert not w.transport.of("line") and not w.recorded
    run(go())


def test_the_teacher_can_call_skip_and_change_the_mode():
    async def go():
        w = World()
        await w.teacher(cmd="call", student="student:3")
        assert w.room.turns.snapshot()["current"]["student"] == "student:3"
        await w.teacher(cmd="skip")
        assert w.room.turns.snapshot()["skipped"][0]["reason"] == "teacher"
        await w.teacher(cmd="mode", mode="round_robin")
        assert w.room.turns.snapshot()["mode"] == "round_robin"
        await w.teacher(cmd="recall", student="student:3")
        assert w.room.turns.snapshot()["queue"] == ["student:3"]
    run(go())


def test_an_unknown_command_or_a_bad_mode_does_not_break_anything():
    async def go():
        w = World()
        await w.teacher(cmd="explode")
        await w.teacher(cmd="mode", mode="chaos")
        await w.teacher(cmd="call", student="student:99")
        assert w.room.turns.snapshot()["current"] is None
    run(go())


# ---- safety reaches the teacher ----

def test_alerts_go_to_the_teacher_only():
    async def go():
        w = World("i want to kill myself", open_floor=True)
        await w.speak(1)
        assert w.transport.of("alert")[0]["reason"] == "self_harm" and w.transport.to("alert") == ["teachers"]
    run(go())


def test_a_student_who_leaves_loses_a_running_turn_to_the_connection_rule():
    async def go():
        w = World()
        await w.hand(1)
        await w.room.tick()
        await w.room.on_left("student:1")
        assert w.room.turns.snapshot()["current"]["link"] == "down"
        await w.room.on_joined("student:1")
        assert w.room.turns.snapshot()["current"]["link"] == "ok"
    run(go())


def test_the_state_lists_everyone_in_the_class_and_who_is_here():
    async def go():
        w = World()
        await w.room.on_left("student:3")
        await w.hand(1)
        state = w.transport.of("state")[-1]
        assert [s["name"] for s in state["roster"]] == ["Diya", "Kabir", "Meera"]
        assert [s["id"] for s in state["roster"] if s["here"]] == ["student:1", "student:2"]
    run(go())


# ---- the queue, as the students and the teacher see it ----

def told(w, who, kind="you"):
    return [m for m, to in w.transport.sent if m.get("type") == kind and to == f"student:{who}"]


def test_a_student_who_raises_a_hand_while_someone_else_speaks_is_told_they_are_in_the_queue():
    async def go():
        w = World()
        await w.hand(1)
        await w.room.tick()
        await w.hand(2)
        assert told(w, 2)[-1] == {"type": "you", "status": "queued", "position": 1, "busy": True, "approval": False}
        assert told(w, 1)[-1]["status"] == "speaking"
    run(go())


def test_each_student_is_told_only_about_themselves_and_only_when_it_changes():
    async def go():
        w = World()
        await w.hand(1)
        await w.room.tick()
        assert told(w, 3) == [{"type": "you", "status": "idle"}]  # one note, though the state changed several times
        for message, to in w.transport.sent:
            assert to is None or to in ("teachers", "board") or to.startswith("student:")
            if message["type"] in ("state", "heard", "say", "line", "turn_started"):
                assert to is None  # what others said and the whole queue never go to a student
    run(go())


def test_speaking_out_of_turn_is_told_only_to_that_student():
    async def go():
        w = World()
        await w.hand(1)
        await w.room.tick()
        await w.room.on_audio("student:2", Event("start"))
        await w.room.on_audio("student:2", Event("end", AUDIO, "silence"))
        assert w.transport.to("not_your_turn") == ["student:2"]
    run(go())


def test_when_the_teacher_approves_each_hand_nobody_starts_until_accepted():
    async def go():
        w = World(approval=True)
        await w.hand(1)
        await w.room.tick()
        assert w.room.turns.snapshot()["current"] is None and w.transport.played == []
        assert told(w, 1)[-1]["approval"] is True and told(w, 1)[-1]["status"] == "queued"
        await w.teacher(cmd="accept", student="student:1")
        assert w.room.turns.snapshot()["current"]["student"] == "student:1"
        assert told(w, 1)[-1]["status"] == "speaking"
    run(go())


def test_accepting_a_hand_while_someone_speaks_puts_that_student_next_and_does_not_interrupt():
    async def go():
        w = World(approval=True)
        await w.hand(1), await w.hand(2), await w.hand(3)
        await w.teacher(cmd="accept", student="student:1")
        await w.teacher(cmd="accept", student="student:3")
        snap = w.room.turns.snapshot()
        assert snap["current"]["student"] == "student:1" and snap["queue"][0] == "student:3"
    run(go())


def test_the_teacher_can_say_not_now_and_the_student_is_told():
    async def go():
        w = World(approval=True)
        await w.hand(2)
        await w.teacher(cmd="decline", student="student:2")
        assert w.room.turns.snapshot()["queue"] == []
        assert {"type": "you", "status": "declined"} in told(w, 2)
    run(go())


def test_the_teacher_can_switch_approval_on_and_off_and_the_board_hears_it():
    async def go():
        w = World()
        await w.teacher(cmd="approval", on=True)
        assert w.transport.of("state")[-1]["approval"] is True
        await w.teacher(cmd="approval", on=False)
        assert w.transport.of("state")[-1]["approval"] is False
    run(go())


def test_a_student_cannot_accept_their_own_hand():
    async def go():
        w = World(approval=True)
        await w.hand(1)
        await w.room.on_data("student:1", {"cmd": "accept", "student": "student:1"})
        assert w.room.turns.snapshot()["current"] is None
    run(go())
