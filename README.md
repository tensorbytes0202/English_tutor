# English Tutor

A spoken English tutor for a school classroom. Students join from their phones with a class code, raise a hand, answer out loud,
and the tutor replies through the classroom speakers while the board shows the conversation. Teachers run classes, tests and
reports from an admin portal. The model, speech recognition and the voice all run locally, so there is no per-request API cost.

```
phone mic → LiveKit → tutor (Whisper → safety → Qwen3-4B on Ollama → safety → Piper) → LiveKit → classroom speakers + board
```

## Structure

| Path | What it is |
|---|---|
| `server.py` | The web app: pages, the lesson board's API, sign-in, the admin and live-class APIs. Start here. |
| `core/` | The tutor itself, no web code: `config` (.env), `prompts`, `tutor` (model calls), `safety` (PII scrubbing, rude words, unsafe topics), `speech_guard` (is a transcript trustworthy), `voice` (Whisper and Piper), `lessons` + `lessons.json` |
| `admin/` | Sign-in (`auth`), the school database (`db`), the admin portal API, analytics, demo data (`seed`) |
| `live/` | Live classes: turn rules (`turns`), one class's logic (`room`), one answer start to finish (`pipeline`), the LiveKit side (`worker`, `transport`, `tokens`, `listening`), one tutor process per class (`child`, `manager`), its API (`api`) |
| `training/` | Making the fine-tuned corrector: data (`corpus`, `explain`, `build`), `finetune.ipynb` (Colab), `Modelfile`, `evaluate` |
| `web/` | Lesson board (`index.html`), live board (`class/board.html`), student phone page (`join.html`), sign-in, admin portal |
| `data/` | `school.db` (created on first start) and the training data (`v2/`); neither is committed |

## Setup

1. Install [Ollama](https://ollama.com) and the model: `ollama pull hf.co/unsloth/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M`
2. `pip install -r requirements.txt` (Python 3.10+). The first start downloads Whisper `base.en` (~145 MB) and the Piper voices (~63 MB each) into `voice_models/`.
3. Copy `.env.example` to `.env` and fill it in: a `JWT_SECRET`, the first admin (`ADMIN_USERNAME` / `ADMIN_PASSWORD`, remove the password after the first start) and the LiveKit URL, key and secret.
4. Optional: `python -m admin.seed` fills the portal with demo classes and students. More staff: `python -m admin.auth create-user --username asha --role teacher`.

## Run

```
python -m uvicorn server:app --port 7861
```

| Page | For |
|---|---|
| http://127.0.0.1:7861/ | Lesson board on the smart board (lessons and free practice) |
| http://127.0.0.1:7861/class/board.html | Live class: pick the class and a test, press **Start tutor** (it joins in about 20 seconds) |
| http://127.0.0.1:7861/join.html | Students' phones: class code, their name, Raise my hand, then the mic button |
| http://127.0.0.1:7861/admin/ | Classes, schedule, students, tests, reports |

Phones only allow the microphone on HTTPS. For a quick test from phones, open a tunnel and use its link plus `/join.html`:
`cloudflared tunnel --url http://127.0.0.1:7861`

**A turn in a live class:** the tutor calls the student by name, then waits 10 s for them to start; once it hears them they have
40 s, at most 30 s of speech, and a 1.5 s pause ends the answer. The mic only turns on when the student taps it. In a test the
tutor judges each answer against the question (right, fix, help or off topic) and moves on after a right or corrected answer.

## LiveKit

LiveKit carries the audio. The app needs `LIVEKIT_URL`, `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET` in `.env`.

- **LiveKit Cloud** (what this laptop uses): copy the three values from the project's settings. If two servers (say a laptop and the school) share one project, give each a different `LIVEKIT_ROOM_PREFIX`, or their tutors throw each other out of the room.
- **Your own server:** download `livekit-server` from https://github.com/livekit/livekit/releases and run `livekit-server --dev` (key `devkey`, secret `secret`, URL `ws://127.0.0.1:7880`). A real deployment needs a config with your own keys, `wss://` behind HTTPS, and ports 7880 TCP, 7881 TCP and 7882 UDP open (TURN on 443 if the school firewall blocks UDP).

## Production

- `APP_ENV=production` refuses development keys and short secrets; set `COOKIE_SECURE=1` behind HTTPS.
- `docker build -t english-tutor .` builds one image with Ollama, the model, Whisper, Piper and the app (port 7860). Pass the `.env` values with `docker run --env-file .env -p 7860:7860 english-tutor`.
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
