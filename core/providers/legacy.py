"""The existing pipeline, described as a provider. It only reports; the real work stays in core/voice.py and core/tutor.py."""
import requests

from core import tutor


class LegacyProvider:
    name = "legacy"
    description = "Whisper + Qwen3-4B (Ollama) + Piper"

    def health(self):
        try:
            models = tutor.installed_models()
        except requests.RequestException as err:
            return {"ok": False, "detail": f"Ollama is not reachable ({err}). Open the Ollama app."}
        ready = tutor.TEACHER_MODEL in models
        return {"ok": ready, "detail": "ready" if ready else f"model {tutor.TEACHER_MODEL} is not installed (ollama pull it)"}
