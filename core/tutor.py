"""How to call the tutor model (via Ollama). The corrector's prompt is in prompts.py."""
import json
import os
import random
import re

import requests

from .prompts import SYSTEM_PROMPT, user_message  # the prompt the model was trained with: see prompts.py
from .prompts import TEST_TAGS, settle_tag, split_tag, test_messages

# 127.0.0.1, not "localhost": on Windows "localhost" tries IPv6 first and loses ~2 s on every request.
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")  # change this when you move to a server
BASE_MODEL = "hf.co/unsloth/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M"
TUNED_MODEL = "english-tutor"
# The fine-tuned model only corrects sentences, so classroom talk on the smart board uses the base model.
TEACHER_MODEL = os.getenv("TEACHER_MODEL", BASE_MODEL)
# How long Ollama keeps a model in memory after the last request. Loading it again costs ~12 s on this laptop.
KEEP_ALIVE = os.getenv("MODEL_KEEP_ALIVE", "30m")

# The smart-board teacher reacting to a student's answer. A higher temperature keeps her from sounding repeated.
TEACHER_PROMPT = """You are {name}, a warm, lively English teacher talking to a class of 12 to 14 year olds through a smart board.
Reply in 1 to 3 short spoken sentences, at most 40 words, in plain simple English. No lists, markdown or emojis.
If the student is right, say the rule again in your own words.
If the student is wrong, say so kindly, give the right answer and the reason.
Do not ask a new question; the board shows the next one."""
# A small model keeps opening with "Great job!", so the opening words and the style are picked at random here.
RIGHT_OPENERS = ["Exactly!", "Spot on!", "Yes, well done!", "Brilliant!", "That's right!", "Perfect!", "Nicely done!"]
WRONG_OPENERS = ["Not quite.", "Good try!", "Hmm, close.", "Nice thinking, but not this time.", "Almost!"]
TEACHER_STYLES = [
    "Repeat the student's answer back to them.",
    "Name the grammar rule in a few words.",
    "Mention the student's way of thinking.",
    "Give a quick everyday example of the rule.",
]
EMOJI = re.compile(r"[\U0001F000-\U0001FAFF☀-➿️]")


def warm(model):
    """Load a model into memory now, so the first real request doesn't wait for it."""
    requests.post(f"{OLLAMA_URL}/api/generate", json={"model": model, "keep_alive": KEEP_ALIVE}, timeout=300)


def _chat(messages, model, **options):
    body = {"model": model, "messages": messages, "stream": True, "keep_alive": KEEP_ALIVE, "options": options}
    with requests.post(f"{OLLAMA_URL}/api/chat", json=body, stream=True, timeout=300) as r:
        if not r.ok:
            raise RuntimeError(r.json().get("error", r.text))
        for line in r.iter_lines():
            if line:
                yield json.loads(line)["message"]["content"]


def stream(sentence, model=TUNED_MODEL, temperature=0.2, band="mid"):
    """Yield the tutor's reply to one sentence, piece by piece. band: low, mid or high (how simply to explain)."""
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user_message(sentence, band)}]
    yield from _chat(messages, model, temperature=temperature, num_predict=220)


def teacher_stream(situation, correct, name="Ms. Asha"):
    """Yield the teacher's spoken feedback on what just happened in class (the question, the answer, right or wrong)."""
    opener = random.choice(RIGHT_OPENERS if correct else WRONG_OPENERS)
    situation += (f"\nStyle for this reply: {random.choice(TEACHER_STYLES)}\n"
                  f'Your reply is shown right after the words "{opener}". Continue from there without another greeting.')
    messages = [{"role": "system", "content": TEACHER_PROMPT.format(name=name)}, {"role": "user", "content": situation}]
    yield opener + " "
    head, repeat = "", re.compile(rf"^\s*{re.escape(opener)}\s*", re.I)  # the model often says the opener again
    for chunk in _chat(messages, TEACHER_MODEL, temperature=0.8, num_predict=70):  # 40 words ≈ 55 tokens
        chunk = EMOJI.sub("", chunk)
        if head is None:
            yield chunk
        elif len(head + chunk) > len(opener) + 3:
            yield repeat.sub("", head + chunk)
            head = None
        else:
            head += chunk
    if head:
        yield repeat.sub("", head)
    if correct:
        yield " " + random.choice(["👍", "🌟", "👏"])


def test_stream(question, said, band="mid", scenario="", expected="", earlier=(), temperature=0.2):
    """Yield the tutor's reply to a test answer, piece by piece: a tag ([RIGHT], [FIX], [HELP] or [OFF]) and then what to say.

    The teacher model judges the answer against the question, knowing the situation, the expected answer and its earlier replies.
    If plain facts overrule its tag (prompts.settle_tag), it is stopped at the tag and writes again from the right one, before
    anything is said."""
    messages = test_messages(band, question, said, scenario, expected, earlier)
    pieces, head = _chat(messages, TEACHER_MODEL, temperature=temperature, num_predict=100), ""
    for chunk in pieces:
        head += chunk
        if split_tag(head)[0]:
            break
    tag = split_tag(head)[0]
    if tag in TEST_TAGS and (settled := settle_tag(tag, said, expected)) != tag:
        pieces.close()
        messages.append({"role": "assistant", "content": f"[{settled}]"})  # the model carries on from this start
        pieces, head = _chat(messages, TEACHER_MODEL, temperature=temperature, num_predict=100), f"[{settled}] "
    yield EMOJI.sub("", head)
    for chunk in pieces:
        yield EMOJI.sub("", chunk)


def installed_models():
    return [m["name"] for m in requests.get(f"{OLLAMA_URL}/api/tags", timeout=10).json()["models"]]


def corrector_model():
    """Your fine-tuned model once it is installed, the base model until then."""
    try:
        return TUNED_MODEL + ":latest" if TUNED_MODEL + ":latest" in installed_models() else BASE_MODEL
    except requests.RequestException:
        return BASE_MODEL  # the request itself will then report that Ollama is unreachable
