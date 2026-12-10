"""One student's answer, start to finish: recognise it, decide whether to trust it, keep it safe, ask the model, check the reply
line by line, and say it. Everything outside (the recogniser, the model, the voice) is passed in, so this can be tested without them.

respond() yields events (dicts): heard, speech (text and a WAV to play), line (text for the board), stop (cut the audio now),
alert (tell the teacher), and a final done with the outcome.
"""
import asyncio
import random
import re
import threading
from contextlib import aclosing
from dataclasses import dataclass
from typing import Callable

from core import prompts, safety


@dataclass
class Student:
    id: str
    name: str
    band: str = "mid"  # low, mid or high: how simply the tutor explains


@dataclass
class Tools:
    listen: Callable  # audio -> speech_guard.Heard                       (blocking)
    ask: Callable  # (sentence, band) -> pieces of the model's reply       (blocking iterator)
    speak: Callable  # text -> WAV bytes                                   (blocking)
    for_listening: Callable  # a reply line -> what to say aloud ("" for nothing)
    timeout: float = 45.0  # seconds to wait for the model's next piece before giving up
    judge: Callable = None  # (question, said, band, scenario, expected, earlier) -> pieces of a tagged reply (blocking iterator)


async def _in_thread(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


async def _iterate(timeout, fn, *args):
    """Run a blocking generator in a thread and hand its pieces to async code as they arrive. Stops the generator if we stop early."""
    loop, queue, halt, end = asyncio.get_running_loop(), asyncio.Queue(), threading.Event(), object()

    def pump():
        try:
            pieces = fn(*args)
            for piece in pieces:
                loop.call_soon_threadsafe(queue.put_nowait, piece)
                if halt.is_set():
                    pieces.close()
                    break
        except Exception as err:  # noqa: BLE001  handed to the async side, which decides what to say
            loop.call_soon_threadsafe(queue.put_nowait, err)
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, end)

    work = loop.run_in_executor(None, pump)
    try:
        while (item := await asyncio.wait_for(queue.get(), timeout)) is not end:
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        halt.set()
        if not work.done():
            asyncio.ensure_future(work)  # the thread ends by itself once the model stops


def _plain(text):
    return " ".join(re.sub(r"[^a-z0-9\[\]_' ]", " ", text.lower()).split())


def _done(student, outcome, **extra):
    return {"type": "done", "student": student.id, "outcome": outcome, **extra}


async def _say(tools, text, kind):
    return {"type": "speech", "text": text, "kind": kind, "wav": await _in_thread(tools.speak, text)}


async def respond(audio, student, roster, tools, strikes):
    """Listen to a recording, then answer it."""
    async for event in answer(await _in_thread(tools.listen, audio), student, roster, tools, strikes):
        yield event


async def _screen(heard, student, tools, strikes):
    """Silence, a guess, or something unsafe never reaches the model. Ends with a "done" event when the answer stops here."""
    if heard.reason == "silence":
        yield _done(student, "silence")
        return
    yield {"type": "heard", "student": student.id, "text": heard.text, "trusted": heard.trusted}
    if not heard.trusted:  # a guess is not corrected: the child is shown what was heard and asked again
        yield await _say(tools, prompts.SAFE_LINES["unclear"], "safe")
        yield _done(student, "unsure", reason=heard.reason)
        return
    verdict = safety.check_input(heard.text)
    if verdict.kind != "ok":
        if verdict.alert:
            yield {"type": "alert", "student": student.id, "reason": verdict.alert}
        elif verdict.kind == "redirect" and strikes.add(student.id):
            yield {"type": "alert", "student": student.id, "reason": "repeated"}
        yield await _say(tools, prompts.SAFE_LINES[verdict.kind], "safe")
        yield _done(student, verdict.kind, reason=verdict.reason)


async def answer_test(heard, student, roster, tools, strikes, question):
    """Answer what was heard as a reply to a test question: {"prompt", "answer" (expected, may be ""), "scenario", "earlier"}.
    The model judges it against the question and starts with a tag (prompts.TEST_TAGS); the rest is said sentence by sentence
    while it is still being written. The done event carries the tagged reply, so the next try on this question can see it."""
    ended = False
    async for event in _screen(heard, student, tools, strikes):
        ended = event["type"] == "done"
        yield event
    if ended:
        return
    clean, hidden = safety.scrub(heard.text, roster)  # the model never sees names, numbers or addresses
    ask = lambda: tools.judge(question=question["prompt"], said=clean, band=student.band, scenario=question.get("scenario", ""),  # noqa: E731
                              expected=question.get("answer", ""), earlier=question.get("earlier", ()))
    tag, buffer, spoken, unsafe = None, "", [], False
    try:
        async with aclosing(_iterate(tools.timeout, ask)) as pieces:
            async for piece in pieces:
                buffer += piece
                if tag is None:
                    tag, rest = prompts.split_tag(buffer)
                    if tag is None:
                        continue  # the tag is still coming
                    if tag == "invalid":
                        break
                    buffer = rest
                *sentences, buffer = _SENTENCE_END.split(buffer)
                for sentence in sentences:
                    async for event in _test_line(tools, sentence, hidden, spoken):
                        yield event
                    unsafe = bool(spoken) and spoken[-1] is None
                    if unsafe or len(spoken) >= MAX_SENTENCES:
                        break
                if unsafe or len(spoken) >= MAX_SENTENCES:
                    break  # leaving the block also tells the model to stop writing
        if tag not in prompts.TEST_TAGS:  # not in the format: ask the same question again, in our own words
            yield await _say(tools, f"Let's try that again. {question['prompt']}", "safe")
            yield _done(student, "off", reply="")
            return
        if not unsafe and len(spoken) < MAX_SENTENCES:
            async for event in _test_line(tools, buffer, hidden, spoken):
                yield event
            unsafe = bool(spoken) and spoken[-1] is None
    except Exception:  # noqa: BLE001  the model is down or crashed: say so kindly instead of going quiet
        yield {"type": "stop"}
        yield await _say(tools, prompts.ERROR_LINE, "safe")
        yield _done(student, "error")
        return
    if unsafe:
        yield {"type": "stop"}
        yield await _say(tools, prompts.STOPPED_LINE, "safe")
        yield _done(student, "stopped")
        return
    yield _done(student, prompts.TEST_TAGS[tag], reply=f"[{tag}] {' '.join(spoken)}", mistakes=[])


_SENTENCE_END = re.compile(r"(?<=[.!?:;])\s+")  # a colon too: "You could say: ..." starts speaking sooner
MAX_SENTENCES = 4  # a test reply is a few short spoken sentences; anything after this is not said


async def _test_line(tools, sentence, hidden, spoken):
    """Say one sentence of a test reply. A sentence with a rude word is not said: None is added to `spoken` to mark it."""
    sentence = safety.restore(sentence.strip(), hidden)
    if not sentence:
        return
    if safety.rude_words(sentence):
        spoken.append(None)
        return
    spoken.append(sentence)
    yield {"type": "line", "text": sentence}
    yield await _say(tools, tools.for_listening(sentence) or sentence, "line")


async def answer(heard, student, roster, tools, strikes):
    """Answer what was heard (a speech_guard.Heard). Typed sentences use this directly."""
    ended = False
    async for event in _screen(heard, student, tools, strikes):
        ended = event["type"] == "done"
        yield event
    if ended:
        return

    clean, hidden = safety.scrub(heard.text, roster)  # the model never sees names, numbers or addresses
    guard, buffer, started, spoke_something, same = safety.OutputGuard(clean), "", False, False, False
    try:
        async with aclosing(_iterate(tools.timeout, tools.ask, clean, student.band)) as pieces:
            async for piece in pieces:
                buffer += piece
                if not started and len(buffer.strip()) >= 2:
                    started = True
                    first = buffer.strip()[:2].upper()
                    if first in ("NO", "CO"):  # "No mistakes" or "Corrected": react now, before the rest is written
                        yield await _say(tools, random.choice(prompts.PRAISE if first == "NO" else prompts.RETRY), "reaction")
                        spoke_something = True
                while "\n" in buffer and not guard.blocked:
                    line, buffer = buffer.split("\n", 1)
                    for event in await _line(tools, guard, line, hidden, clean):
                        if event["type"] == "same":  # the "correction" is the sentence the child said: nothing was wrong
                            same = True
                            break
                        spoke_something = spoke_something or event["type"] == "speech"
                        yield event
                    if same:
                        break
                if guard.blocked or same:
                    break  # leaving the block also tells the model to stop writing
        if not guard.blocked and not same and buffer.strip():
            for event in await _line(tools, guard, buffer, hidden, clean):
                same = same or event["type"] == "same"
                if event["type"] != "same":
                    yield event
        final = guard.finish() if not same else None
    except Exception:  # noqa: BLE001  the model is down or crashed: say so kindly instead of going quiet
        yield {"type": "stop"}
        yield await _say(tools, prompts.ERROR_LINE, "safe")
        yield _done(student, "error")
        return

    if same:
        yield {"type": "line", "text": prompts.OK_REPLY}
        yield await _say(tools, random.choice(prompts.PRAISE), "line")
        yield _done(student, "ok", mistakes=[])
        return

    if guard.blocked or not final.allow:
        if spoke_something:
            yield {"type": "stop"}
        if strikes.add(student.id):
            yield {"type": "alert", "student": student.id, "reason": "repeated"}
        yield await _say(tools, prompts.STOPPED_LINE, "safe")
        yield _done(student, "stopped", reason=guard.blocked or final.reason)
        return

    reply = prompts.parse_reply("\n".join(guard.lines))
    if reply.kind in prompts.SAFE_LINES:
        if reply.kind == "redirect" and strikes.add(student.id):
            yield {"type": "alert", "student": student.id, "reason": "repeated"}
        yield await _say(tools, prompts.SAFE_LINES[reply.kind], "safe")
        yield _done(student, reply.kind)
        return
    mistakes = [[safety.restore(w, hidden), safety.restore(r, hidden)] for w, r, _ in reply.mistakes]
    yield _done(student, reply.kind, mistakes=mistakes)


async def _line(tools, guard, line, hidden, said):
    """Check one line of the reply. Returns the events for it, or none if it was stopped."""
    if not line.strip():
        return []
    if not guard.feed(line).allow:
        return []
    if line.startswith("Corrected: ") and _plain(line[len("Corrected: "):]) == _plain(said):
        return [{"type": "same"}]
    if line.strip().upper() in prompts.CONTROL_WORDS:
        return []  # a one-word reply: the fixed line is spoken at the end
    shown = safety.restore(line.strip(), hidden)
    events = [{"type": "line", "text": shown}]
    if line.strip() != prompts.OK_REPLY:
        aloud = tools.for_listening(shown).strip()
        if aloud:
            events.append(await _say(tools, aloud, "line"))
    return events
