# One container: Ollama serving the tutor model, Whisper and Piper, and the web app. LiveKit runs outside (LiveKit Cloud or
# your own server): set LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET and JWT_SECRET when you start the container.
FROM ollama/ollama:0.40.6

RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv \
    && rm -rf /var/lib/apt/lists/* \
    && (userdel -r ubuntu 2>/dev/null || true) && useradd -m -u 1000 user

USER user
ENV HOME=/home/user PATH=/home/user/venv/bin:$PATH OLLAMA_KEEP_ALIVE=-1
WORKDIR /home/user/app

COPY --chown=user requirements.txt .
RUN python3 -m venv /home/user/venv && pip install --no-cache-dir -r requirements.txt

# The base model does all the talking. The fine-tuned corrector (training/Modelfile) is added once it exists.
ARG MODEL_SOURCE=hf.co/unsloth/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M
RUN ollama serve > /tmp/ollama.log 2>&1 & \
    until ollama list > /dev/null 2>&1; do sleep 1; done \
    && ollama pull "$MODEL_SOURCE"

# Download Whisper and the Piper voices into the image, so the first class does not wait for them.
COPY --chown=user core ./core
RUN python3 -c "from core import voice; voice.warmup()"

COPY --chown=user server.py ./
COPY --chown=user admin ./admin
COPY --chown=user live ./live
COPY --chown=user web ./web
EXPOSE 7860
ENTRYPOINT []
CMD ollama serve > /tmp/ollama.log 2>&1 & \
    until ollama list > /dev/null 2>&1; do sleep 1; done; \
    exec python3 -m uvicorn server:app --host 0.0.0.0 --port 7860
