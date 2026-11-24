"""Judging a spoken test answer: the facts that overrule the model, the conversation it is given, and the reply as it is spoken."""
import asyncio

import pytest

from core import prompts, safety
from live.pipeline import Student, Tools, answer_test
from core.speech_guard import Heard

EXPECTED = "My brother goes to school by bus."


@pytest.mark.parametrize("text, tag", [("[RIGHT] Well done.", "RIGHT"), (" [fix]  Say it like this.", "FIX"), ("[HELP]", "HELP"), ("[OFF] No.", "OFF")])
def test_the_tag_is_read_from_the_start_of_the_reply(text, tag):
    assert prompts.split_tag(text)[0] == tag


@pytest.mark.parametrize("text, tag", [("", None), ("[", None), ("[RIGH", None), ("Great job!", "invalid"), ("[MAYBE] hmm", "invalid")])
def test_a_reply_without_a_tag_is_waited_for_and_then_refused(text, tag):
    assert prompts.split_tag(text)[0] == tag


def test_words_are_compared_as_they_sound():
    assert prompts.words("Uh, I'd like a burger, please!") == prompts.words("I would like a burger please")
    assert prompts.words("She plays cricket everyday") == prompts.words("She plays cricket every day.")


@pytest.mark.parametrize("tag, said, expected, settled", [
    ("FIX", "she plays cricket everyday", "She plays cricket every day.", "RIGHT"),  # exactly the expected answer
    ("OFF", "My brother goes to school by bus", EXPECTED, "RIGHT"),
    ("RIGHT", "My brother goes to school by the bus", EXPECTED, "FIX"),  # one word away: the mistake the question tests
    ("RIGHT", "My brother go to school by bus", EXPECTED, "FIX"),
    ("RIGHT", "the second one", "She plays cricket every day.", "FIX"),  # does not say the answer
    ("RIGHT", "She plays cricket daily", "She plays cricket every day.", "RIGHT"),  # other words, same meaning: the model decides
    ("RIGHT", "pizza", "", "FIX"),  # a word, not a sentence
    ("HELP", "help", "", "HELP"),
    ("RIGHT", "I would like noodles", "", "RIGHT"),
    ("FIX", "I would like noodles", "", "FIX"),  # without an expected answer the model's judgement stands
])
def test_plain_facts_overrule_the_models_tag_and_nothing_else_does(tag, said, expected, settled):
    assert prompts.settle_tag(tag, said, expected) == settled


def test_earlier_tries_are_real_turns_of_the_conversation():
    messages = prompts.test_messages("low", "What did you do yesterday?", "I played cricket.", scenario="After school",
                                     expected="", earlier=[("What is your name?", "[OFF] Please answer my question.")])
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert "Situation: After school" in messages[1]["content"] and "Question you asked: What did you do yesterday?" in messages[1]["content"]
    assert messages[2]["content"] == "[OFF] Please answer my question." and messages[3]["content"].endswith('"I played cricket."')
    assert "Pre-Group to 2" in messages[1]["content"]


# ---- the spoken reply ----

def reply(text, said="My name is Diya and I want eat pizza", roster=("Diya",)):
    def judge(**asked):
        reply.asked = asked
        yield from [text[i:i + 5] for i in range(0, len(text), 5)]  # the model writes in small pieces
    tools = Tools(listen=None, ask=None, speak=lambda t: b"WAV:" + t.encode(), for_listening=lambda line: line, judge=judge)
    question = {"prompt": "What would you like to eat?", "answer": "", "scenario": "Restaurant", "earlier": []}

    async def go():
        return [e async for e in answer_test(Heard(said, True), Student("student:1", "Diya Sharma", "mid"), list(roster), tools, safety.Strikes(), question)]
    return asyncio.run(go())


def test_each_sentence_is_said_as_soon_as_it_is_written_and_the_done_event_keeps_the_tagged_reply():
    events = reply("[FIX] You could say: I want to eat pizza. You need to before eat.")
    assert [e["text"] for e in events if e["type"] == "line"] == ["You could say:", "I want to eat pizza.", "You need to before eat."]
    assert [e["wav"] for e in events if e["type"] == "speech"] == [b"WAV:You could say:", b"WAV:I want to eat pizza.", b"WAV:You need to before eat."]
    assert events[-1] == {"type": "done", "student": "student:1", "outcome": "corrected", "reply": "[FIX] You could say: I want to eat pizza. You need to before eat.", "mistakes": []}


def test_the_model_never_sees_the_childs_name_but_the_class_hears_it():
    events = reply("[RIGHT] Well done, [NAME_1]. Great answer.")
    assert "Diya" not in reply.asked["said"]
    assert [e["text"] for e in events if e["type"] == "line"][0] == "Well done, Diya."


def test_a_reply_without_a_tag_is_not_said_and_the_question_is_asked_again():
    events = reply("Great job, you are right!")
    assert [e["text"] for e in events if e["type"] == "speech"] == ["Let's try that again. What would you like to eat?"]
    assert events[-1]["outcome"] == "off"


def test_a_rude_word_from_the_model_stops_the_reply():
    events = reply("[OFF] Fine. You idiot, answer me.")
    assert events[-2]["text"] == prompts.STOPPED_LINE and events[-1]["outcome"] == "stopped"
    assert {"type": "stop"} in events


def test_a_long_reply_is_cut_after_a_few_sentences():
    events = reply("[RIGHT] " + " ".join(f"Sentence {i}." for i in range(10)))
    assert len([e for e in events if e["type"] == "line"]) == 4  # MAX_SENTENCES


def test_the_childs_rude_words_never_reach_the_model():
    reply.asked = None
    events = reply("[RIGHT] ok.", said="you are an idiot")
    assert reply.asked is None  # the model was never called
    assert events[-1]["outcome"] == safety.check_input("you are an idiot").kind != "ok"
