"""LiveKit as the classroom's transport: tutor speech out to the speakers, JSON messages in and out of the room.

Students publish a microphone each; the tutor subscribes to those, speaks back on one audio track that the classroom display plays,
and talks to the board and the teacher with small JSON messages. Needs a running LiveKit server (see README).
"""
import asyncio
import io
import json
import wave

import numpy as np
from livekit import rtc

FRAME_MS = 10
TOPIC = "tutor"  # messages from the tutor to the room
CLIENT_TOPIC = "class"  # messages from students (a raised hand) and teachers (buttons) to the tutor
GROUPS = {"teachers": "teacher:", "board": "board:"}
SOURCE_RATE = 22050  # the Piper voices' own rate, so speech needs no conversion on the way out


def wav_chunks(wav, rate):
    """WAV bytes -> mono int16 arrays of 10 ms each at `rate`. Broken or empty audio gives nothing."""
    try:
        with wave.open(io.BytesIO(wav)) as w:
            width, channels, source_rate, raw = w.getsampwidth(), w.getnchannels(), w.getframerate(), w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        return
    if width != 2:
        raise ValueError("only 16-bit audio is supported")
    samples = np.frombuffer(raw, dtype=np.int16)
    if channels > 1:
        samples = samples.reshape(-1, channels).astype(np.int32).mean(axis=1).astype(np.int16)
    if not len(samples):
        return
    if source_rate != rate:
        positions = np.linspace(0, len(samples) - 1, int(round(len(samples) * rate / source_rate)))
        samples = np.interp(positions, np.arange(len(samples)), samples).astype(np.int16)
    size = rate * FRAME_MS // 1000
    for start in range(0, len(samples), size):
        piece = samples[start:start + size]
        yield np.pad(piece, (0, size - len(piece))) if len(piece) < size else piece


class LiveKitTransport:
    """Messages go only where they belong: by default to the teachers and the board, never to every student's device (a child must not
    see another child's sentence). A student gets a message of their own only when it is addressed to them."""

    def __init__(self, room, source):
        self.room, self.source = room, source
        self._speech, self._player = asyncio.Queue(), None

    def _who(self, to):
        """The identities in the room that `to` names: None is the board and the teachers, "teachers" or "board" one kind of them,
        and an identity or a list of identities is those people, if they are here."""
        here = [p.identity for p in self.room.remote_participants.values()]
        if to is None:
            return [i for i in here if i.startswith(("teacher:", "board:"))]
        if to in GROUPS:
            return [i for i in here if i.startswith(GROUPS[to])]
        return [i for i in here if i in ([to] if isinstance(to, str) else to)]

    async def send(self, message, to=None):
        targets = self._who(to)
        if not targets:
            return  # nobody to tell; an empty list would otherwise mean "everyone"
        await self.room.local_participant.publish_data(json.dumps(message).encode(), reliable=True, topic=TOPIC, destination_identities=targets)

    async def play(self, wav):
        """Queue speech and return at once, so the next sentence can be made while this one is being spoken."""
        if self._player is None or self._player.done():
            self._player = asyncio.ensure_future(self._play_queue())
        await self._speech.put(wav)

    async def _play_queue(self):
        while True:
            wav = await self._speech.get()
            try:
                for chunk in wav_chunks(wav, self.source.sample_rate):
                    await self.source.capture_frame(rtc.AudioFrame(chunk.tobytes(), self.source.sample_rate, 1, len(chunk)))
            finally:
                self._speech.task_done()

    async def stop_audio(self):
        while not self._speech.empty():
            self._speech.get_nowait()
            self._speech.task_done()
        if self._player and not self._player.done():
            self._player.cancel()  # also drops the sentence being fed to the speakers
        self.source.clear_queue()

    async def wait_playout(self):
        await self._speech.join()
        await self.source.wait_for_playout()
