"""Voice providers. The legacy pipeline (Whisper + Qwen + Piper) is the default and the only one that runs a class.

VOICE_PROVIDER=legacy   (default)
VOICE_PROVIDER=sophon   experimental: connection testing only, see core/providers/sophon.py

Whatever is chosen, every answer still goes through live/pipeline.py (input safety, PII scrubbing, OutputGuard, strict parsing),
and Qwen3 stays the educational engine. A provider only describes a voice engine; it never decides what the tutor says.
"""
import logging
import os

from .legacy import LegacyProvider
from .sophon import SophonProvider

log = logging.getLogger("tutor")
NAMES = ("legacy", "sophon")


def selected():
    """The name in VOICE_PROVIDER. An unknown value is logged and treated as legacy, never guessed."""
    name = os.getenv("VOICE_PROVIDER", "legacy").strip().lower() or "legacy"
    if name not in NAMES:
        log.warning("VOICE_PROVIDER=%r is not one of %s; using legacy.", name, NAMES)
        return "legacy"
    return name


def active():
    """The provider that actually runs speech in class. Sophon cannot do this yet, so choosing it is logged and legacy runs."""
    if selected() == "sophon":
        log.warning("VOICE_PROVIDER=sophon: the Sophon adapter only tests the connection; the legacy pipeline runs the class.")
    return LegacyProvider()


def status():
    """What the admin and the smart board can show: the choice, what actually runs, and the experimental server's health."""
    chosen = selected()
    out = {"selected": chosen, "running": "legacy", "legacy": LegacyProvider().health()}
    if chosen == "sophon":
        out["sophon"] = SophonProvider().health()
    return out
