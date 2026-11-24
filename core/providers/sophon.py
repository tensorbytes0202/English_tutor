"""EXPERIMENTAL. Sophon-Realtime (https://github.com/adventists-ai/sophon-realtime) connection testing only.

Verified from its READMEs (not by running it): it is a speech-to-speech model served through vLLM-Omni, with a full-duplex
WebSocket at /v1/realtime and POST /v1/chat/completions (audio in, text + audio out). The 32B builds need one 80 GB NVIDIA GPU,
so it cannot run on this laptop. Its READMEs document no health route and no auth scheme for a self-hosted server.

So this adapter does three things and nothing more: check that a server answers on SOPHON_URL, say clearly why not when it does
not, and never raise into the classroom. It has no transcribe or speak method on purpose: nothing here has been verified with
the real model, and a class is never run through it. When it is, answers must still pass live/pipeline.py.

    SOPHON_URL        e.g. http://gpu-box:8000   (empty: not configured)
    SOPHON_API_KEY    sent as a Bearer token if set (the self-hosted auth scheme is undocumented)
    SOPHON_TIMEOUT    seconds, default 3
"""
import os
from urllib.parse import urlparse

import requests

PROBES = ("/health", "/v1/models")  # neither is documented by Sophon; vLLM servers usually serve one of them. Labelled as probes.


def settings():
    return {"url": os.getenv("SOPHON_URL", "").strip().rstrip("/"), "key": os.getenv("SOPHON_API_KEY", ""),
            "timeout": float(os.getenv("SOPHON_TIMEOUT", "3"))}


class SophonProvider:
    name = "sophon"
    description = "Sophon-Realtime (experimental, connection test only)"

    def health(self):
        cfg = settings()
        if not cfg["url"]:
            return {"ok": False, "configured": False, "detail": "SOPHON_URL is not set. Sophon needs a separate GPU server (80 GB for 32B)."}
        if urlparse(cfg["url"]).scheme not in ("http", "https"):
            return {"ok": False, "configured": True, "detail": "SOPHON_URL must start with http:// or https://."}
        headers = {"Authorization": f"Bearer {cfg['key']}"} if cfg["key"] else {}
        last = ""
        for path in PROBES:
            try:
                r = requests.get(cfg["url"] + path, headers=headers, timeout=cfg["timeout"])
            except requests.RequestException as err:
                return {"ok": False, "configured": True, "detail": f"Cannot reach the Sophon server at {cfg['url']}: {type(err).__name__}."}
            if r.ok:
                return {"ok": True, "configured": True, "detail": f"server answered {path}. This does not prove inference works; "
                        "that has not been verified with the real model."}
            last = f"{path} returned HTTP {r.status_code}"
        return {"ok": False, "configured": True, "detail": f"A server is there but no probe passed ({last}). It may need a key or may not be Sophon."}
