"""One live class. It joins together the students' microphones, their raised hands, the teacher's buttons, the turn rules
(live/turns.py), the safety checks and the tutor's answer (live/pipeline.py).

The transport (LiveKit in a real class) is passed in, so none of this needs a network to be tested. A transport has:
    await send(message, to=None)   a JSON message; by default to the board and teachers only. to="teachers", "board" or a student's
                                   identity narrows it. Students get only messages addressed to them.
    await play(wav)                queue speech for the classroom speakers
    await stop_audio()             cut whatever is being said, now
    await wait_playout()           return when everything queued has been spoken
"""
import asyncio

from core import safety

from . import pipeline
from .turns import PROMPTING, WAITING, TurnManager

FREE_PRACTICE = "free-practice"
SAMPLE_RATE = 16000
PROMPT_TOKENS = 330  # rough size of the tutor's instructions, for the cost estimate
RETRY_OUTCOMES = {"unsure", "unclear", "english", "stopped", "help", "off"}  # no answer to keep yet: the child may try again
ECHO_MARGIN, MIN_FRESH = 0.4, 0.3  # seconds: the tutor's voice still arriving from the speakers; the shortest answer worth hearing
EARLIER_TRIES = 3  # how many earlier tries on the same question the model is shown


def first_name(name):
    return name.split()[0] if name.strip() else name


class Classroom:
    def __init__(self, class_id, students, tools, transport, *, turns=None, record=None, strikes=None, open_floor=False, approval=False, connected=(),
                 test=None):
        """students: {identity: pipeline.Student}. record(result dict) is called for every answer that counts.
        test: {"id", "title", "scenario", "questions": [{"prompt", "answer"}], "students": {identity} or None for everyone}; its
        students are asked its questions one by one, on their own turns."""
        self.class_id, self.students, self.tools, self.transport = class_id, students, tools, transport
        self.test, self._asked, self._tries = test, {}, {}  # questions each student finished; their tries on the current one
        self._waiting_since, self._began = {}, {}  # when each student's countdown began; when their current utterance began
        self.turns = turns or TurnManager()
        self.record, self.strikes, self.open_floor = record or (lambda result: None), strikes or safety.Strikes(), open_floor
        self.approval = approval  # on: a raised hand waits until the teacher accepts it
        self._told = {}  # what each student's own screen was last told
        self.names = [s.name for s in students.values()]
        self._tasks, self._spec, self._lock, self._prompted = set(), {}, asyncio.Lock(), None
        for identity in students:
            self.turns.join(identity)
            if identity not in connected:
                self.turns.disconnect(identity)

    # ---- people coming and going ----

    async def on_joined(self, identity):
        if identity in self.students:
            self._told.pop(identity, None)  # a student who comes back is told where they stand
            await self._emit(self.turns.connect(identity))

    async def on_left(self, identity):
        if identity in self.students:
            await self._emit(self.turns.disconnect(identity))

    # ---- messages from the room ----

    async def on_data(self, sender, message):
        """Hands from students, buttons from the teacher. The sender's name is set by the server, so a student cannot pose as a teacher."""
        cmd = message.get("cmd")
        if cmd == "hand" and sender in self.students:
            await self._emit(self.turns.raise_hand(sender) if message.get("up") else self.turns.lower_hand(sender))
        elif sender.startswith("teacher:"):
            await self._teacher(cmd, message)

    async def _teacher(self, cmd, message):
        who = message.get("student")
        if cmd in ("mute", "override"):
            await self._emit(self.turns.freeze(cmd))
            await self.transport.stop_audio()
            if cmd == "override":
                for task in list(self._tasks):
                    task.cancel()
        elif cmd in ("unmute", "resume"):
            await self._emit(self.turns.unfreeze())
        elif cmd == "skip":
            await self._emit(self.turns.skip_current())
        elif cmd == "accept" and who in self.students:  # the teacher says yes to a raised hand
            await self._emit(self.turns.call(who) if self.turns.turn is None else self.turns.recall(who))
        elif cmd == "decline" and who in self.students:
            await self._emit(self.turns.lower_hand(who))
            self._told[who] = {"status": "declined"}
            await self.transport.send({"type": "you", "status": "declined"}, to=who)
        elif cmd == "approval":
            self.approval = bool(message.get("on"))
            await self._state()
        elif cmd == "call" and who in self.students:
            await self._emit(self.turns.call(who, force=bool(message.get("force"))))
        elif cmd == "recall" and who in self.students:
            await self._emit(self.turns.recall(who))
        elif cmd == "mode":
            try:
                self.turns.set_mode(message.get("mode"))
            except ValueError:
                return
            await self._state()

    # ---- the clock ----

    async def tick(self):
        """Call about once a second: time-outs, starting the next turn, and calling the student by name."""
        await self._emit(self.turns.tick())
        if self.turns.turn is None and self.turns.frozen_at is None and not self.approval:
            await self._emit(self.turns.start_next())
        turn = self.turns.turn
        if turn and turn.state == PROMPTING and self._prompted is not turn:  # each turn is announced once, even for the same student again
            self._prompted = turn
            await self._prompt(turn.student)

    def _question(self, identity):
        """(index, {"prompt", "answer"}) of the test question this student is on, or None when there is no test, they are not in it,
        or they finished it."""
        test = self.test
        if not test or (test["students"] is not None and identity not in test["students"]):
            return None
        done = self._asked.get(identity, 0)
        return (done, test["questions"][done]) if done < len(test["questions"]) else None

    async def _prompt(self, identity):
        name, question = first_name(self.students[identity].name), self._question(identity)
        words = f"{name}, your turn."
        if question:
            index, text = question[0], question[1]["prompt"]
            if index == 0 and self.test["scenario"]:
                words += f" Here is the situation. {self.test['scenario']}"
            words += f" Question {index + 1}. {text}"
            shown = {"type": "question", "student": identity, "n": index + 1, "of": len(self.test["questions"]), "text": text,
                     "scenario": self.test["scenario"] if index == 0 else ""}
            await self.transport.send({**shown, "name": name})
            await self.transport.send(shown, to=identity)
        wav = await asyncio.get_running_loop().run_in_executor(None, self.tools.speak, words)
        await self.transport.play(wav)
        await self.transport.wait_playout()
        await self._emit(self.turns.prompt_finished())  # the countdown starts when the tutor has finished speaking

    # ---- a student's microphone ----

    def _may_answer(self, identity):
        """Only the student whose turn it is, and only while the tutor waits for them: not while it calls them or answers them,
        when their phone can hear the tutor's own voice from the classroom speakers."""
        turn = self.turns.turn
        return self.turns.frozen_at is None and (turn.student == identity and turn.state == WAITING if turn else self.open_floor)

    def _fresh(self, identity, audio):
        """The part of an utterance said after the student's countdown began. What came before is the tutor's voice from the speakers
        (or the student talking over it). None when too little is left to be an answer."""
        since, began = self._waiting_since.get(identity), self._began.get(identity)
        if since is None or began is None or began >= since:
            return audio
        keep = round((self.turns.clock() - since - ECHO_MARGIN) * SAMPLE_RATE)
        return audio[-keep:] if keep >= MIN_FRESH * SAMPLE_RATE else None

    async def on_audio(self, identity, event):
        """Events from live.listening.Segmenter for one student's microphone."""
        if identity not in self.students:
            return
        if event.kind == "start":
            self._began[identity] = self.turns.clock()
        if event.kind in ("start", "pause", "resume"):  # signs of speech: the student whose turn it is now has time to finish
            await self._emit(self.turns.voice_detected(identity))
        if event.kind == "pause" and self._may_answer(identity) and (audio := self._fresh(identity, event.audio)) is not None:
            self._cancel_early(identity)
            self._spec[identity] = asyncio.get_running_loop().run_in_executor(None, self.tools.listen, audio)
        elif event.kind == "resume":
            self._cancel_early(identity)
        elif event.kind == "end":
            early, audio = self._spec.pop(identity, None), self._fresh(identity, event.audio)
            if self._may_answer(identity) and audio is not None:
                self._spawn(self._answer(identity, audio, early))
                return
            if early:
                early.cancel()
            turn = self.turns.turn
            if turn and turn.student != identity and self.turns.frozen_at is None:
                await self.transport.send({"type": "not_your_turn", "student": identity}, to=identity)

    def _cancel_early(self, identity):
        early = self._spec.pop(identity, None)
        if early:
            early.cancel()

    def _spawn(self, coro):
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def settle(self):
        """Wait for answers in progress (used by tests and when closing the class)."""
        await asyncio.gather(*list(self._tasks), return_exceptions=True)

    # ---- the answer ----

    async def _answer(self, identity, audio, early):
        student, lines = self.students[identity], []
        async with self._lock:
            try:
                heard = await (early if early else asyncio.get_running_loop().run_in_executor(None, self.tools.listen, audio))
                if not self._may_answer(identity):  # muted or moved on while we were recognising
                    return
                await self._emit(self.turns.transcript(identity, heard.text))
                question = self._question(identity)
                flow = (pipeline.answer_test(heard, student, self.names, self.tools, self.strikes,
                                             {**question[1], "scenario": self.test["scenario"], "earlier": self._tries.get(identity, [])[-EARLIER_TRIES:]})
                        if question else pipeline.answer(heard, student, self.names, self.tools, self.strikes))
                async for e in flow:
                    if e["type"] == "line":
                        lines.append(e["text"])
                    await self._dispatch(identity, student, e, heard, len(audio) / SAMPLE_RATE, lines)
            except asyncio.CancelledError:
                await self.transport.stop_audio()
                raise

    async def _dispatch(self, identity, student, e, heard, seconds, lines):
        name, kind = first_name(student.name), e["type"]
        if kind == "heard":
            await self.transport.send({"type": "heard", "student": identity, "name": name, "text": e["text"], "trusted": e["trusted"]})
        elif kind == "speech":
            if e["wav"]:
                await self.transport.play(e["wav"])
            await self.transport.send({"type": "say", "student": identity, "text": e["text"], "kind": e["kind"]})
        elif kind == "line":
            await self.transport.send({"type": "line", "student": identity, "text": e["text"]})
        elif kind == "stop":
            await self.transport.stop_audio()
        elif kind == "alert":
            await self.transport.send({"type": "alert", "student": identity, "name": name, "reason": e["reason"]}, to="teachers")
        elif kind == "done":
            await self.transport.send({"type": "done", "student": identity, "outcome": e["outcome"], "mistakes": e.get("mistakes", [])})
            await self._finish(identity, e, heard, seconds, lines)

    async def _finish(self, identity, e, heard, seconds, lines):
        outcome, question = e["outcome"], self._question(identity)
        if outcome in ("corrected", "ok"):
            tokens = PROMPT_TOKENS + (len(heard.text) + sum(len(line) for line in lines)) // 4  # an estimate: the real count is not returned
            self.record({"student": identity, "lesson_id": f"test-{self.test['id']}" if question else FREE_PRACTICE, "correct": int(outcome == "ok"),
                         "total": 1, "audio_seconds": seconds, "tokens": tokens})
            if question:
                self._asked[identity], self._tries[identity] = question[0] + 1, []
                if self._asked[identity] == len(self.test["questions"]):
                    await self._finished_test(identity)
        elif question and e.get("reply"):
            self._tries.setdefault(identity, []).append((heard.text, e["reply"]))  # the model sees this on the next try
        turn = self.turns.turn
        if not turn or turn.student != identity:
            return
        if outcome in RETRY_OUTCOMES:
            await self.transport.wait_playout()  # the new countdown starts once the tutor has finished speaking
            await self._emit(self.turns.reopen())
        elif outcome != "silence" and outcome != "error":
            await self._emit(self.turns.finish_turn())

    async def _finished_test(self, identity):
        name = first_name(self.students[identity].name)
        await self.transport.send({"type": "test_done", "student": identity, "name": name})
        await self.transport.send({"type": "test_done", "student": identity, "name": name}, to=identity)
        wav = await asyncio.get_running_loop().run_in_executor(None, self.tools.speak, f"Well done, {name}. You finished the test.")
        await self.transport.play(wav)

    # ---- telling the room ----

    async def _emit(self, events):
        for event in events:
            if event["type"] == "waiting":
                self._waiting_since[event["student"]] = self.turns.clock()
            await self.transport.send(event)
        if events:
            await self._state()

    async def _state(self):
        snap, names = self.turns.snapshot(), {i: first_name(s.name) for i, s in self.students.items()}
        who = lambda i: {"id": i, "name": names.get(i, i)}  # noqa: E731
        current = snap["current"]
        await self.transport.send({
            "type": "state", "mode": snap["mode"], "frozen": snap["frozen"], "approval": self.approval, "open_floor": self.open_floor,
            "current": {**current, **who(current["student"])} if current else None,
            "queue": [who(i) for i in snap["queue"]], "skipped": [{**who(s["student"]), "reason": s["reason"]} for s in snap["skipped"]],
            "away": [who(i) for i in snap["away"]],
            "roster": [{**who(i), "here": i not in snap["away"]} for i in self.students],
        })
        await self._tell_students(snap)

    def _status(self, identity, snap):
        """Where one student stands, in words their own screen can show."""
        current = snap["current"]
        if current and current["student"] == identity:  # remaining: seconds left to start (or finish) the answer
            return {"status": "speaking", "phase": current["state"], "remaining": round(current["remaining"]) if current["remaining"] is not None else None}
        if identity in snap["queue"]:
            return {"status": "queued", "position": snap["queue"].index(identity) + 1, "busy": current is not None, "approval": self.approval}
        if snap["frozen"]:
            return {"status": "paused"}
        skipped = next((x for x in snap["skipped"] if x["student"] == identity), None)
        if skipped:
            return {"status": "skipped", "reason": skipped["reason"]}
        return {"status": "open" if self.open_floor and current is None else "idle"}

    async def _tell_students(self, snap):
        """Each student's own screen is told only about that student, and only when it changes."""
        for identity in self.students:
            if identity in snap["away"]:
                self._told.pop(identity, None)
                continue
            status = self._status(identity, snap)
            if self._told.get(identity) != status:
                self._told[identity] = status
                await self.transport.send({"type": "you", **status}, to=identity)
