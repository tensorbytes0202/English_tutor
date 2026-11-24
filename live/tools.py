"""The real recogniser, model and voice, in the shape the pipeline expects."""
from core import tutor, voice

from .pipeline import Tools


def real_tools(model, voice_name="US female"):
    """voice_name None (or unknown) means text only: the pipeline still runs, but nothing is spoken."""
    speaker = voice.VOICES.get(voice_name)
    return Tools(listen=voice.listen,
                 ask=lambda sentence, band: tutor.stream(sentence, model, band=band),
                 speak=(lambda text: voice.say(text, speaker)) if speaker else (lambda text: b""),
                 for_listening=lambda line: voice.for_listening(line, brief=True),
                 judge=tutor.test_stream)
