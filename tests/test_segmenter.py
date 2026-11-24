import numpy as np
import pytest

from live.listening import Segmenter

RATE = 16000


def tone(seconds, level=0.2):
    t = np.arange(int(seconds * RATE)) / RATE
    return (level * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def quiet(seconds, level=0.0):
    rng = np.random.default_rng(1)
    return (level * rng.standard_normal(int(seconds * RATE))).astype(np.float32)


def run(parts, chunk=160, **options):
    """Feed audio in chunks (10 ms by default) and collect (event kind, seconds into the audio when it happened)."""
    seg, out, fed = Segmenter(RATE, **options), [], 0
    audio = np.concatenate(parts)
    for i in range(0, len(audio), chunk):
        fed = min(len(audio), i + chunk)
        for event in seg.feed(audio[i:fed]):
            out.append((event.kind, round(fed / RATE, 2), event))
    return out


def kinds(events):
    return [k for k, _, _ in events]


def test_a_sentence_followed_by_silence_gives_start_pause_end():
    events = run([quiet(0.5), tone(1.0), quiet(1.5)])
    assert kinds(events) == ["start", "pause", "end"]


def test_the_pause_comes_after_350_ms_of_quiet_and_the_end_after_1500_ms():
    events = run([quiet(0.5), tone(1.0), quiet(2.0)])
    by_kind = {k: t for k, t, _ in events}
    assert by_kind["start"] == pytest.approx(0.5 + 0.12, abs=0.03)  # speech is confirmed after 120 ms
    assert by_kind["pause"] == pytest.approx(1.5 + 0.35, abs=0.03)
    assert by_kind["end"] == pytest.approx(1.5 + 1.5, abs=0.03)


def test_one_utterance_stops_at_30_seconds():
    events = run([quiet(0.3), tone(31.0)])
    end = [e for k, _, e in events if k == "end"][0]
    assert end.reason == "max" and 29.5 < len(end.audio) / RATE < 30.6


def test_the_pause_carries_the_audio_so_far_and_the_end_carries_all_of_it():
    events = run([quiet(0.5), tone(1.0), quiet(1.5)])
    pause, end = [e for k, _, e in events if k in ("pause", "end")]
    assert 1.2 < len(pause.audio) / RATE < 1.7 and len(end.audio) > len(pause.audio)
    assert end.audio.dtype == np.float32 and np.abs(end.audio).max() > 0.1


def test_speaking_again_after_a_short_pause_cancels_the_early_attempt():
    events = run([quiet(0.3), tone(0.8), quiet(0.5), tone(0.8), quiet(1.5)])
    assert kinds(events) == ["start", "pause", "resume", "pause", "end"]
    end = events[-1][2]
    assert len(end.audio) / RATE > 2.0  # both halves are in the final audio


def test_a_click_is_not_speech():
    assert kinds(run([quiet(0.5), tone(0.05), quiet(2.0)])) == []


def test_steady_background_noise_is_not_speech():
    noise = quiet(4.0, level=0.03)
    assert kinds(run([noise])) == []


def test_speech_louder_than_the_noise_is_found_in_a_noisy_room():
    events = run([quiet(0.6, 0.02), tone(1.0, 0.3) + quiet(1.0, 0.02), quiet(1.5, 0.02)])
    assert kinds(events) == ["start", "pause", "end"]


def test_a_very_long_answer_is_cut_at_the_limit():
    events = run([quiet(0.3), tone(7.0)], max_ms=5000)
    assert any(k == "end" and e.reason == "max" for k, _, e in events)


def test_the_chunk_size_does_not_change_the_result():
    parts = [quiet(0.4), tone(0.9), quiet(0.2), tone(0.6), quiet(1.5)]
    results = {size: [(k, t) for k, t, _ in run(parts, chunk=size)] for size in (80, 160, 480, 1600)}
    assert [k for k, _ in results[80]] == [k for k, _ in results[1600]] == [k for k, _ in results[480]]
    for size in (160, 480, 1600):
        for (_, a), (_, b) in zip(results[80], results[size]):
            assert abs(a - b) <= size / RATE + 0.01


def test_two_answers_in_a_row_are_two_utterances():
    events = run([quiet(0.3), tone(0.8), quiet(1.8), tone(0.8), quiet(1.8)])
    assert kinds(events).count("end") == 2


def test_the_start_includes_a_little_audio_from_before_so_the_first_word_is_not_clipped():
    events = run([quiet(0.5), tone(1.0), quiet(1.5)])
    end = [e for k, _, e in events if k == "end"][0]
    assert len(end.audio) / RATE >= 1.0 + 0.2


def test_the_wait_for_silence_can_be_changed():
    events = run([quiet(0.3), tone(1.0), quiet(1.0)], silence_ms=200, early_ms=100)
    assert kinds(events) == ["start", "pause", "end"] and events[-1][1] == pytest.approx(1.3 + 0.2, abs=0.03)


def test_int16_audio_is_accepted():
    seg = Segmenter(RATE)
    pcm = (np.concatenate([quiet(0.3), tone(1.0), quiet(1.5)]) * 32767).astype(np.int16)
    found = [e.kind for i in range(0, len(pcm), 160) for e in seg.feed(pcm[i:i + 160])]
    assert found == ["start", "pause", "end"]


def test_a_quick_yes_is_heard_but_a_click_is_not():
    assert "start" in kinds(run([quiet(0.5), tone(0.15), quiet(2.0)]))
    assert kinds(run([quiet(0.5), tone(0.08), quiet(2.0)])) == []
