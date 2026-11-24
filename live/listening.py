"""Cuts a student's microphone stream into utterances: when they start, pause, speak again, and finish.

This mirrors what the smart board did in the browser, now on the server where every student's stream arrives:
- a "pause" fires after `early_ms` of quiet. The caller can start recognising what was said so far, and throw that away if the
  student carries on (a "resume"), so a thinking pause never cuts anyone off but the answer is usually ready sooner;
- the "end" fires after `silence_ms` of quiet.
The loudness limit adapts to the room: the first `calibrate_ms` of the stream measure the background noise.
"""
from dataclasses import dataclass

import numpy as np

FRAME_MS = 10


@dataclass
class Event:
    kind: str  # start, pause, resume or end
    audio: np.ndarray | None = None  # float32 mono, for pause and end
    reason: str = ""  # for end: silence or max


class Segmenter:
    def __init__(self, rate=16000, *, min_level=0.02, noise_factor=2.5, calibrate_ms=300, early_ms=350, silence_ms=1500,
                 min_speech_ms=120, max_ms=30000, preroll_ms=300):  # 120 ms: a quick "yes" or "no" is about that short
        self.rate, self.frame = rate, rate * FRAME_MS // 1000
        self.min_level, self.noise_factor = min_level, noise_factor
        self.calibrate_frames, self.early, self.silence = calibrate_ms // FRAME_MS, early_ms // FRAME_MS, silence_ms // FRAME_MS
        self.min_speech, self.max_frames, self.preroll = min_speech_ms // FRAME_MS, max_ms // FRAME_MS, preroll_ms // FRAME_MS
        self.pending = np.zeros(0, dtype=np.float32)
        self.calibration, self.floor = [], 0.0
        self.recent = []  # the last few frames, kept so the start of a word is not lost
        self.voiced, self.speaking = 0, False
        self.quiet, self.paused, self.frames = 0, False, []

    def feed(self, samples):
        """Add audio (float32 in -1..1, or int16). Returns the events that happened, in order."""
        samples = np.asarray(samples)
        if samples.dtype == np.int16:
            samples = samples.astype(np.float32) / 32768.0
        self.pending = np.concatenate([self.pending, samples.astype(np.float32)])
        events = []
        while len(self.pending) >= self.frame:
            frame, self.pending = self.pending[:self.frame], self.pending[self.frame:]
            events += self._frame(frame)
        return events

    @property
    def threshold(self):
        return max(self.min_level, self.floor * self.noise_factor)

    def _frame(self, frame):
        level = float(np.sqrt(np.mean(frame * frame)))
        if len(self.calibration) < self.calibrate_frames:  # learning how noisy the room is: no events yet
            self.calibration.append(level)
            self.recent = (self.recent + [frame])[-self.preroll:]
            if len(self.calibration) == self.calibrate_frames:
                self.floor = float(np.median(self.calibration))
            return []
        loud = level > self.threshold
        if not self.speaking:
            return self._listen_for_speech(frame, level, loud)
        return self._follow_speech(frame, loud)

    def _listen_for_speech(self, frame, level, loud):
        if not loud:
            self.floor = 0.98 * self.floor + 0.02 * level  # follow slow changes in the room
        self.voiced = self.voiced + 1 if loud else max(0, self.voiced - 1)
        self.recent = (self.recent + [frame])[-(self.preroll + self.min_speech):]
        if self.voiced < self.min_speech:
            return []
        self.speaking, self.quiet, self.paused = True, 0, False
        self.frames = list(self.recent)  # includes the lead-in
        return [Event("start")]

    def _follow_speech(self, frame, loud):
        self.frames.append(frame)
        events = []
        if loud:
            self.quiet = 0
            if self.paused:
                self.paused = False
                events.append(Event("resume"))
        else:
            self.quiet += 1
            if self.quiet >= self.early and not self.paused and self.quiet < self.silence:
                self.paused = True
                events.append(Event("pause", self._audio()))
        if self.quiet >= self.silence:
            events.append(Event("end", self._audio(), "silence"))
            self._reset()
        elif len(self.frames) - len(self.recent) >= self.max_frames:
            events.append(Event("end", self._audio(), "max"))
            self._reset()
        return events

    def _audio(self):
        return np.concatenate(self.frames) if self.frames else np.zeros(0, dtype=np.float32)

    def _reset(self):
        self.speaking, self.voiced, self.quiet, self.paused, self.frames, self.recent = False, 0, 0, False, [], []
