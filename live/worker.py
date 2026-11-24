"""Runs the tutor in one class's LiveKit room: hears every student's microphone, speaks on one audio track, talks to the board with
small JSON messages. Everything about who may speak and what is said lives in live/room.py; this file only connects it to LiveKit.
"""
import asyncio
import json
import logging

import numpy as np
from livekit import rtc

from admin import db
from core import config

from . import tokens
from .listening import Segmenter
from .pipeline import Student
from .room import Classroom
from .transport import CLIENT_TOPIC, SOURCE_RATE, LiveKitTransport

log = logging.getLogger("tutor")
LISTEN_RATE = 16000


def band_for(grade):
    """How simply the tutor explains: Pre-Group to 2, 3 to 5, 6 to 8."""
    return "low" if grade <= 2 else "mid" if grade <= 5 else "high"


def load_roster(class_id):
    """{identity: Student} for everyone enrolled in the class."""
    with db.connect() as conn:
        grade = conn.execute("select grade from classes where id = ?", (class_id,)).fetchone()["grade"]
        rows = conn.execute("select id, first_name, last_name from students where class_id = ?", (class_id,)).fetchall()
    return {f"student:{r['id']}": Student(f"student:{r['id']}", f"{r['first_name']} {r['last_name']}".strip(), band_for(grade)) for r in rows}


def load_test(test_id):
    """The test as the classroom needs it: its questions in order and the identities it is for (None means the whole class)."""
    with db.connect() as conn:
        t = conn.execute("select id, title, scenario from tests where id = ?", (test_id,)).fetchone()
        if not t:
            return None
        questions = [dict(r) for r in conn.execute("select prompt, answer from test_questions where test_id = ? order by position", (test_id,))]
        ids = [f"student:{r['student_id']}" for r in conn.execute("select student_id from test_students where test_id = ?", (test_id,))]
    return {"id": t["id"], "title": t["title"], "scenario": t["scenario"], "questions": questions, "students": set(ids) or None}


def save_result(result):
    """Store one answer for the student's dashboard (the admin portal reads these)."""
    from datetime import datetime
    with db.connect() as conn:
        conn.execute("""insert into assessments (student_id, lesson_id, correct, total, audio_seconds, tokens, taken_at)
                        values (?, ?, ?, ?, ?, ?, ?)""",
                     (int(result["student"].split(":")[1]), result["lesson_id"], result["correct"], result["total"], round(result["audio_seconds"], 1),
                      result["tokens"], datetime.now().isoformat(timespec="seconds")))


async def listen_to(classroom, identity, track):
    """One student's microphone, cut into utterances and handed to the classroom."""
    segmenter = Segmenter(LISTEN_RATE)
    async for frame_event in rtc.AudioStream(track, sample_rate=LISTEN_RATE, num_channels=1):
        for event in segmenter.feed(np.frombuffer(frame_event.frame.data, dtype=np.int16)):
            await classroom.on_audio(identity, event)


async def run_class(class_id, tools, *, open_floor=False, tick=1.0, record=save_result, test=None):
    url = config.livekit()[0]
    room, source = rtc.Room(), rtc.AudioSource(SOURCE_RATE, 1)
    classroom = Classroom(class_id, load_roster(class_id), tools, LiveKitTransport(room, source), record=record, open_floor=open_floor, test=test)
    listeners = {}

    def later(coro):
        task = asyncio.ensure_future(coro)
        task.add_done_callback(lambda t: t.cancelled() or t.exception() is None or log.error("tutor: %r", t.exception()))

    @room.on("participant_connected")
    def _joined(participant):
        later(classroom.on_joined(participant.identity))

    @room.on("participant_disconnected")
    def _left(participant):
        later(classroom.on_left(participant.identity))
        task = listeners.pop(participant.identity, None)
        if task:
            task.cancel()

    @room.on("track_subscribed")
    def _heard(track, publication, participant):
        if track.kind == rtc.TrackKind.KIND_AUDIO and participant.identity.startswith("student:"):
            listeners[participant.identity] = asyncio.ensure_future(listen_to(classroom, participant.identity, track))

    @room.on("data_received")
    def _data(packet):
        if packet.participant and packet.topic == CLIENT_TOPIC:
            try:
                later(classroom.on_data(packet.participant.identity, json.loads(packet.data)))
            except (ValueError, TypeError):
                pass

    gone = asyncio.Event()  # LiveKit gave up reconnecting, or another tutor took this room

    @room.on("disconnected")
    def _gone(reason):
        log.error("tutor left the room: %s", reason)
        gone.set()

    await room.connect(url, tokens.mint("tutor", "tutor", tokens.room_name(class_id)))
    await room.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track("tutor-voice", source),
                                               rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
    for participant in room.remote_participants.values():
        await classroom.on_joined(participant.identity)
    try:
        while not gone.is_set():
            try:
                await classroom.tick()
            except Exception:  # noqa: BLE001  one bad tick (a voice hiccup) must not end the class
                log.exception("tutor tick failed")
            await asyncio.sleep(tick)
        raise ConnectionError("the tutor lost its room")  # the process ends, and the server starts a fresh tutor (live/manager.py)
    finally:
        for task in listeners.values():
            task.cancel()
        await classroom.settle()
        await room.disconnect()
