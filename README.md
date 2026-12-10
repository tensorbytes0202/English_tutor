# English Tutor

A spoken English tutor for a smart board. A student says or types a sentence, the tutor corrects it and explains each mistake, and the
board shows it and speaks it aloud. The model, speech recognition and the voice all run locally, so there is no per-request API cost.

```
browser mic → Whisper → safety → Qwen3-4B on Ollama → safety → Piper → board (text + speech)
```

## Structure

| Path | What it is |
|---|---|
| `server.py` | The web app: serves the board and its small API (transcribe, check, feedback, say, lessons, status). Start here. |
| `core/` | The tutor itself, no web code: `config` (.env), `prompts`, `tutor` (model calls), `safety` (PII scrubbing, rude words, unsafe topics), `speech_guard` (is a transcript trustworthy), `voice` (Whisper and Piper), `pipeline` (one answer start to finish), `tools` (connects the real Whisper, model and Piper to the pipeline), `lessons` + `lessons.json`, `providers/` (voice engine choice) |
| `training/` | Making the fine-tuned corrector: data (`corpus`, `explain`, `build`), `finetune.ipynb` (Colab), `Modelfile`, `evaluate` |
| `web/` | The board: `index.html`, `board.js`, `board.css` |
| `voice_models/` | Piper voices (downloaded on first use) |

## Setup

1. Install [Ollama](https://ollama.com) and the model: `ollama pull hf.co/unsloth/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M`
2. `pip install -r requirements.txt` (Python 3.10+). The first start downloads Whisper `base.en` (~145 MB) and the Piper voices (~63 MB each) into `voice_models/`.
3. Optional: copy `.env.example` to `.env`. It only holds the voice-engine settings.

## Run

```
python -m uvicorn server:app --port 7860
```

Open http://localhost:7860 (add `?debug` to see latency). Ollama must be running. On start the server loads Whisper, the voices and the
models in the background, so the first reply can be slow. Browsers only allow the microphone on `localhost` or HTTPS.

## Production

- `docker build -t english-tutor .` builds one image with Ollama, the model, Whisper, Piper and the app (port 7860). Run it with `docker run -p 7860:7860 english-tutor`.
- Piper is GPL-3.0 and each voice has its own licence: check both before commercial use.

## Lessons

Lessons live in `core/lessons.json`. Each has a `visual` (the sentence diagram on the board) and `steps` of three kinds:

| `type` | The student… | Graded by |
|---|---|---|
| `choice` | picks A–D (says it or taps it) | `answer`, the index of the right option |
| `fix` | says the `wrong` sentence correctly | `answers`, the accepted sentences |
| `speak` | answers an open question in their own words | the corrector model |

## The fine-tuned corrector (optional)

The base model does everything today. A fine-tuned corrector can take over checking sentences:

1. `python -m training.build` writes `data/v2/train.jsonl`, `val.jsonl` and `test.jsonl` (synthetic sentences with real Indian-school mistakes, labelled by construction).
2. Open `training/finetune.ipynb` in Colab (T4 GPU), upload `train.jsonl` and `val.jsonl`, run all. It exports `english-tutor.Q4_K_M.gguf`.
3. Put the GGUF in `training/`, then `cd training` and `ollama create english-tutor -f Modelfile`. The app switches to it by itself.
4. `python -m training.evaluate --model english-tutor --set handwritten` shows how it does on sentences written by hand.

The system prompt lives in `core/prompts.py`; after changing it run `python -m training.modelfile`, rebuild the data and retrain.
