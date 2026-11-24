"""A test given in a live class: the tutor asks a student the test's questions on their own turns and judges each answer against
its question (the judge model is faked here; tests/test_prompts.py covers the rules around it)."""
import numpy as np

from live.turns import PROMPTING, SPEAKING, WAITING
from live.listening import Event
from core.speech_guard import Heard
from test_classroom import World, run

QUESTIONS = [{"prompt": "What would you like to eat?", "answer": ""}, {"prompt": "Do you want a drink?", "answer": "Yes, I want a drink."}]


def a_test_world(replies=("[RIGHT] Well done.",), **options):
    """A class with a test for Diya only. The judge gives `replies` in turn and remembers what it was asked."""
    w = World(test={"id": 5, "title": "Restaurant", "scenario": "You are at a restaurant.", "questions": QUESTIONS, "students": {"student:1"}},
              **options)
    w.judged, replies = [], list(replies)

    def judge(**asked):
        w.judged.append(asked)
        yield from replies.pop(0) if len(replies) > 1 else replies[0]
    w.room.tools.judge = judge
    return w


async def turn(w, who=1):
    await w.hand(who)
    await w.room.tick()
    await w.speak(who)


def test_a_student_in_the_test_hears_the_scenario_and_the_first_question_on_their_turn():
    async def go():
        w = a_test_world()
        await w.hand(1)
        await w.room.tick()
        said = w.transport.played[0].decode()
        assert said.startswith("WAV:Diya, your turn. Here is the situation. You are at a restaurant.") and said.endswith("Question 1. What would you like to eat?")
        asked = w.transport.of("question")
        assert [(q["n"], q["of"], q["text"]) for q in asked] == [(1, 2, "What would you like to eat?")] * 2
        assert w.transport.to("question") == [None, "student:1"]  # the board, and the student's own phone only
    run(go())


def test_the_judge_is_given_the_question_the_situation_and_the_expected_answer():
    async def go():
        w = a_test_world()
        await turn(w)
        await turn(w)
        first, second = w.judged
        assert (first["question"], first["scenario"], first["expected"], first["said"]) == ("What would you like to eat?", "You are at a restaurant.", "", "She go to school")
        assert (second["question"], second["expected"]) == ("Do you want a drink?", "Yes, I want a drink.")
        assert w.asked == []  # the grammar corrector, which never sees the question, is not used for test answers
    run(go())


def test_a_right_answer_counts_and_the_next_question_comes_without_the_scenario():
    async def go():
        w = a_test_world()
        await turn(w)
        assert w.recorded[0]["lesson_id"] == "test-5" and w.recorded[0]["correct"] == 1
        assert [m["text"] for m in w.transport.of("line")] == ["Well done."]
        await w.hand(1)
        await w.room.tick()
        assert b"WAV:Diya, your turn. Question 2. Do you want a drink?" in w.transport.played
    run(go())


def test_a_fixed_answer_counts_as_wrong_and_moves_on():
    async def go():
        w = a_test_world(["[FIX] You could say: I would like rice."])
        await turn(w)
        assert w.recorded[0]["correct"] == 0 and w.room._question("student:1")[0] == 1
        assert w.room.turns.turn is None  # the turn is over
    run(go())


def test_an_answer_off_the_question_keeps_the_question_and_the_model_sees_its_earlier_reply_on_the_next_try():
    async def go():
        w = a_test_world(["[OFF] That does not answer my question. What would you like to eat?", "[RIGHT] Well done."])
        await turn(w)
        assert w.recorded == [] and w.room._question("student:1")[0] == 0
        assert w.room.turns.turn.state == WAITING  # the same student tries again, with a fresh countdown
        await w.speak(1)
        assert w.judged[1]["earlier"] == [("She go to school", "[OFF] That does not answer my question. What would you like to eat?")]
        assert w.room._question("student:1")[0] == 1 and w.room._tries["student:1"] == []  # answered: the history is cleared
    run(go())


def test_finishing_the_last_question_ends_the_test_and_practice_goes_on_as_usual():
    async def go():
        w = a_test_world()
        await turn(w)
        await turn(w)
        assert w.transport.of("test_done")[0]["name"] == "Diya" and b"finished the test" in w.transport.played[-1]
        await turn(w)
        assert w.recorded[-1]["lesson_id"] == "free-practice" and len(w.judged) == 2
    run(go())


def test_a_student_who_is_not_in_the_test_practises_as_usual():
    async def go():
        w = a_test_world()
        await w.hand(2)
        await w.room.tick()
        assert w.transport.played == [b"WAV:Kabir, your turn."] and w.transport.of("question") == []
        await w.speak(2)
        assert w.recorded[0]["lesson_id"] == "free-practice" and w.judged == []
    run(go())


def test_a_test_with_no_chosen_students_is_for_the_whole_class():
    async def go():
        w = a_test_world()
        w.room.test["students"] = None
        await w.hand(3)
        await w.room.tick()
        assert b"Question 1" in w.transport.played[0]
    run(go())


def test_an_answer_that_could_not_be_used_does_not_use_up_a_question():
    async def go():
        w = a_test_world(heard=Heard("", False, "silence"))
        await turn(w)
        assert w.room._question("student:1")[0] == 0 and w.judged == []
    run(go())


# ---- listening only while the tutor waits for the answer ----

def test_the_tutors_own_voice_while_it_calls_the_student_is_not_taken_as_their_answer():
    async def go():
        w = a_test_world()
        await w.hand(1)
        await w.room._emit(w.room.turns.start_next())
        assert w.room.turns.turn.state == PROMPTING
        await w.room.on_audio("student:1", Event("start"))
        await w.room.on_audio("student:1", Event("end", np.zeros(16000, dtype=np.float32), "silence"))
        await w.room.settle()
        assert w.listened == 0 and w.transport.of("not_your_turn") == []
    run(go())


def test_speech_while_the_tutor_answers_is_ignored_without_telling_the_student_it_is_not_their_turn():
    async def go():
        w = a_test_world()
        w.gate = __import__("threading").Event()  # hold the judge, so the tutor is still answering
        w.room.tools.judge = lambda **asked: (w.gate.wait(5), (yield "[RIGHT] Good."))
        await w.hand(1)
        await w.room.tick()
        await w.room.on_audio("student:1", Event("start"))
        await w.room.on_audio("student:1", Event("end", np.zeros(16000, dtype=np.float32), "silence"))
        for _ in range(50):
            await __import__("asyncio").sleep(0.01)
            if w.room.turns.turn.state == SPEAKING:
                break
        await w.room.on_audio("student:1", Event("end", np.zeros(16000, dtype=np.float32), "silence"))
        w.gate.set()
        await w.room.settle()
        assert w.listened == 1 and w.transport.of("not_your_turn") == []
    run(go())


def test_speech_that_began_during_the_tutors_question_is_cut_to_what_came_after_it():
    async def go():
        w = a_test_world()
        heard_lengths = []
        w.room.tools.listen = lambda audio: (heard_lengths.append(len(audio)), Heard("I would like rice", True))[1]
        await w.hand(1)
        await w.room._emit(w.room.turns.start_next())
        await w.room.on_audio("student:1", Event("start"))  # the phone hears the tutor asking
        w.clock.now += 3
        await w.room._emit(w.room.turns.prompt_finished())  # the countdown starts
        w.clock.now += 2.4  # the student answers right away, in the same breath of sound
        await w.room.on_audio("student:1", Event("end", np.zeros(16000 * 6, dtype=np.float32), "silence"))
        await w.room.settle()
        assert heard_lengths == [round((2.4 - 0.4) * 16000)]  # only what came after the countdown began (less the echo margin)
    run(go())


def test_the_students_phone_is_told_how_long_they_have_and_the_forty_seconds_once_they_speak():
    async def go():
        w = a_test_world()
        await w.hand(1)
        await w.room.tick()
        mine = lambda: [m for m, to in w.transport.sent if to == "student:1" and m["type"] == "you"]  # noqa: E731
        assert mine()[-1] == {"type": "you", "status": "speaking", "phase": "waiting", "remaining": w.room.turns.ttl}
        await w.room.on_audio("student:1", Event("start"))
        assert mine()[-1]["remaining"] == 40
    run(go())
