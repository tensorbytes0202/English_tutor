import io
import wave

import numpy as np
import pytest

from live.transport import wav_chunks


def make_wav(samples, rate=22050, channels=1):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.asarray(samples, dtype=np.int16).tobytes())
    return buf.getvalue()


def test_a_wav_is_cut_into_10_ms_pieces_at_the_wanted_rate():
    wav = make_wav(np.zeros(22050), rate=22050)  # one second
    chunks = list(wav_chunks(wav, 22050))
    assert len(chunks) == 101 and all(len(c) == 220 for c in chunks)  # 100 full pieces and one padded


def test_a_different_rate_is_converted_and_keeps_the_duration():
    wav = make_wav(np.zeros(22050), rate=22050)
    out = np.concatenate(list(wav_chunks(wav, 48000)))
    assert abs(len(out) - 48000) <= 2 and out.dtype == np.int16


def test_the_sound_survives_the_conversion():
    tone = (8000 * np.sin(2 * np.pi * 440 * np.arange(22050) / 22050)).astype(np.int16)
    out = np.concatenate(list(wav_chunks(make_wav(tone), 24000)))
    assert 5500 < np.abs(out).max() < 8500


def test_stereo_is_mixed_down_to_one_channel():
    left, right = np.full(2205, 4000, dtype=np.int16), np.full(2205, -4000, dtype=np.int16)
    out = np.concatenate(list(wav_chunks(make_wav(np.column_stack([left, right]).ravel(), channels=2), 22050)))
    assert np.abs(out).max() <= 1


def test_the_last_piece_is_padded_to_a_full_frame():
    chunks = list(wav_chunks(make_wav(np.ones(250)), 22050))
    assert [len(c) for c in chunks] == [220, 220]


def test_empty_or_broken_audio_gives_nothing_instead_of_an_error():
    assert list(wav_chunks(b"", 22050)) == [] and list(wav_chunks(b"not a wav", 22050)) == []


def test_only_16_bit_audio_is_accepted():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(1), w.setframerate(8000), w.writeframes(b"\x80" * 80)
    with pytest.raises(ValueError):
        list(wav_chunks(buf.getvalue(), 22050))


# ---- who gets a message ----

class FakeRoom:
    def __init__(self, identities):
        self.remote_participants = {i: type("P", (), {"identity": i})() for i in identities}
        self.published = []
        self.local_participant = self

    async def publish_data(self, payload, reliable, topic, destination_identities):
        self.published.append(destination_identities)


class FakeSource:
    sample_rate = 22050


def transport(*identities):
    from live.transport import LiveKitTransport
    room = FakeRoom(identities)
    return LiveKitTransport(room, FakeSource()), room


def send(t, **kw):
    import asyncio
    asyncio.run(t.send({"type": "x"}, **kw))


def test_a_message_without_an_address_goes_to_the_board_and_teachers_never_to_students():
    t, room = transport("student:1", "student:2", "teacher:asha", "board:1", "tutor")
    send(t)
    assert room.published == [["teacher:asha", "board:1"]]


def test_a_message_can_be_addressed_to_one_student():
    t, room = transport("student:1", "student:2", "teacher:asha")
    send(t, to="student:2")
    assert room.published == [["student:2"]]


def test_a_message_for_someone_who_is_not_here_is_dropped_not_sent_to_everyone():
    t, room = transport("student:1")
    send(t)  # no board or teacher: an empty list would have meant everybody
    send(t, to="student:9")
    send(t, to="teachers")
    assert room.published == []
