# English Tutor: poora project, detail mein

> Yeh file code padh kar likhi gayi hai (README + har module ka docstring/logic). Classroom setup (LiveKit, segmenter, turns, admin portal) hata diya gaya hai: ab sirf ek simple smart board hai.

---

## 1. Project kya hai?

Ek **spoken English tutor** smart board ke liye (Pre-Group se Class 8 tak).

- Student **bolkar** (mic) ya **likhkar** (Type instead) ek sentence deta hai.
- Tutor ("**Ms. Asha**") sentence **correct** karta hai, har galti ka reason batata hai, aur board par dikhata + bolta hai.
- **Sab kuch local chalta hai**: model (Qwen3-4B via Ollama), speech recognition (Whisper), voice (Piper). Isliye **per-request API cost zero** hai.

Core idea: ek chhota model + bahut saari **safety / validation layers** taaki bachchon ko galat ya unsafe cheez kabhi na bole.

---

## 2. Poora flow (ek jawab ka safar)

```
Browser mic (MediaRecorder)  ya  typed sentence
   -> POST /api/transcribe: Whisper (speech -> text) + speech_guard (kya transcript pe bharosa hai?)
   -> POST /api/check:
        safety.check_input (rude/violence/self-harm/prompt-injection/politics)
        safety.scrub (naam, phone, address -> [NAME_1], [PHONE_1]...)
        Qwen3-4B on Ollama (correct karta hai)
        OutputGuard (reply ko line-by-line check karta hai)
        Piper (text -> voice)
   -> NDJSON stream -> board par text + awaaz
```

Dhyan dene wali baat: **speech tab shuru ho jaati hai jab model abhi likh hi raha hota hai** (sentence-by-sentence streaming). Isliye latency kam lagti hai, aur OutputGuard beech mein bhi stop kar sakta hai agar koi line unsafe nikle.

---

## 3. Folder-wise structure

| Path | Kaam |
|---|---|
| `server.py` | FastAPI app. Board (`web/`) serve karta hai aur chhoti API deta hai. Startup par Whisper, voices aur models ko **warm up** karta hai. |
| `core/` | Tutor ka dimaag, bina web code ke |
| `core/pipeline.py` | Ek jawab shuru se aakhir tak (safety -> model -> guard -> speak) |
| `core/tools.py` | Asli Whisper + model + Piper ko pipeline ke format mein jodta hai |
| `core/providers/` | Voice provider layer (`legacy` default, `sophon` experimental) |
| `training/` | Fine-tuned corrector model banane ka pipeline |
| `web/` | Board: `index.html`, `board.js`, `board.css` |
| `voice_models/` | Piper voices (auto-download) |
| `Dockerfile` | Ek image jisme Ollama + model + Whisper + Piper + app |

### API (`server.py`)

| Endpoint | Kaam |
|---|---|
| `GET /api/lessons` | `core/lessons.json` |
| `GET /api/status` | Ollama chal raha hai? model installed? voices |
| `POST /api/transcribe` | audio blob -> `{text, trusted, reason}` (Whisper + speech_guard) |
| `POST /api/check` | free-practice sentence correct karo (NDJSON stream: `say`, `text`, `audio`) |
| `POST /api/feedback` | lesson ke `choice` / `fix` jawab ka feedback (teacher ki reaction stream) |
| `POST /api/say` | pehle se likhi line bolna (intro, question, outro) |

---
## 4. `core/` — tutor ka dimaag

### `prompts.py` (single source of truth)
Prompt ek hi jagah hai taaki **training aur runtime ka prompt kabhi alag na ho** (Modelfile, tutor.py, training data sab yahi use karte hain).

- **`SYSTEM_PROMPT`** (corrector): student ka sentence aur grade band milta hai. Model ko is **exact format** mein jawab dena hai:
  ```
  Corrected: <sahi sentence>
  Mistakes:
  - "<galat>" → "<sahi>": <chhota reason>
  Tip: <ek tip>
  ```
  Ya sirf: `No mistakes. Well done!`, `REDIRECT` (off-topic/rude/instruction), `UNCLEAR`, `ENGLISH` (English mein nahi).
- **`parse_reply`**: reply ko strict parse karta hai. Format se zara bhi hata to `invalid`, aur invalid reply **bolkar sunaya nahi jaata**.
- **`SAFE_LINES`**: `redirect / unclear / english` ke liye **fixed lines** jo model nahi likhta, to student inhe steer nahi kar sakta.
- **Grade bands**: `low` = Pre-Group to 2, `mid` = 3 to 5, `high` = 6 to 8. Explanation ki simplicity isse decide hoti hai.
- **`TEST_PROMPT`**: test mode ke liye (abhi board se use nahi hota, classroom hatne ke baad bacha hua). Model jawab ko **sirf us question ke against** judge karta hai aur reply ek **tag** se shuru karta hai:
  - `[RIGHT]` poora sahi sentence
  - `[FIX]` galat / adhura / sirf 1-2 words / "second one" bol diya
  - `[HELP]` madad maangi ya "don't know"
  - `[OFF]` jawab dene ki koshish hi nahi ki
- **`settle_tag`**: model ke tag ko **plain facts** se override karta hai (jaise expected answer se exactly match = RIGHT; sirf 1 word ka farak ya 60% se kam overlap = RIGHT nahi ho sakta; 3 words se chhota = FIX). Yani chhota model galti kare to code sambhal leta hai.
- Contractions normalize (`don't` = `do not`), fillers (`um`, `uh`) hataye jaate hain.
- Fixed praise/retry lines (`"Perfect sentence! Well done."` etc.) jo model ke pehle akshar dekhte hi bol di jaati hain.

### `tutor.py` (Ollama se baat)
- **Base model**: `Qwen3-4B-Instruct-2507` (GGUF Q4_K_M). **Tuned model**: `english-tutor` (agar installed ho to automatically switch).
- `stream()` corrector reply deta hai, `teacher_stream()` smart-board teacher ki feedback, `test_stream()` test judging.
- `teacher_stream`: chhota model har baar "Great job!" bolta hai, isliye **opener aur style random** chune jaate hain (`"Exactly!"`, `"Spot on!"`...).
- `test_stream`: agar `settle_tag` tag badal de, to model ko beech mein rok kar **sahi tag se dobara likhwaya** jaata hai, bolne se pehle.
- `KEEP_ALIVE=30m` (model dobara load hone mein ~12 s lagte hain).
- `127.0.0.1` use hota hai, `localhost` nahi: Windows par IPv6 try karke har request par ~2 s waste hota tha.

### `safety.py` (353 lines) — bachchon ke liye safety, 3 steps, bina model ke (milliseconds)
1. **`check_input`** (model se *pehle*):
   - Rude words (English + **Hindi/Hinglish Roman**, jaise madarchod, bhosdike; spelling variants ke liye **regex stems**), leetspeak (`@`, `$`, `0`...) handle hota hai.
   - **Self-harm** aur **violence** par `alert` bhi teacher ko jaata hai.
   - **Prompt injection** ("ignore instructions", "system prompt", "pretend you are", "do my homework").
   - Politics/religion/caste, non-English script, Hinglish (Hindi words ka ratio), filler-only / adhura sentence.
   - Zaroori: **normal learner galtiyan** ("I am go to market") kabhi block nahi hoti. Yahi to tutor ka kaam hai.
2. **`scrub` / `restore`** (PII): naam, phone numbers (spoken digits jaise "double nine" bhi), address, email, ID ko `[NAME_1]`, `[PHONE_1]`, `[PLACE_1]` se badal deta hai. **Model ko kabhi asli naam/number nahi dikhta**, reply mein wapas restore hota hai. Class roster ke naam bhi pehchane jaate hain.
3. **`OutputGuard`**: model ka reply **ek ek line** check hota hai:
   - Rude words, bahut lamba, format galat, placeholder badle gaye.
   - **Invented mistake**: agar "wrong" phrase student ke sentence mein hi nahi hai, ya "right" corrected mein nahi, ya wrong == right, to block.
   - Kuch bhi block hua to bolna band, fixed safe line.
- **`Strikes`**: 5 minute mein 3 safe-line fallback to teacher ko alert.

### `speech_guard.py`
Whisper ek language model hai: chup mein "Thank you for watching" bana deta hai, loop mein repeat karta hai, mumble par guess karta hai. Yeh module decide karta hai ki transcript par **bharosa** karein ya nahi (log-prob, no_speech_prob, compression ratio, short clip). Shak ho to student ko **"I heard: ..."** dikhakar dobara bolne ko kaha jaata hai, galat guess ko correct nahi kiya jaata.

### `voice.py`
- **STT**: faster-whisper `base.en` on CPU (`small.en` accents ke liye better par slow).
- **TTS**: Piper, voices: `US female` (lessac), `US male` (ryan), `UK female` (alba). Pehli baar HuggingFace se download.
- Whisper ko ek grammatically-galat example prompt diya jaata hai taaki woh sahi karne ke bajaye **jo bola wahi likhe**.
- `speak_stream`: text chunks ko sentence-by-sentence audio mein badalta hai.
- `for_listening`: reply ko bolne layak banata hai (jaise `"wrong" → "right"` ko "say X instead of Y").

### `lessons.json` + `lessons.py`
3 lessons: **Present simple (he/she/it)**, **Past simple**, **A or an?**. Har lesson mein `visual` (board par sentence diagram), `intro`, aur steps. Step types:

| type | Student kya karta hai | Grading |
|---|---|---|
| `choice` | A–D chunta hai (bolkar ya tap) | `answer` index |
| `fix` | galat sentence ko sahi bolta hai | `answers` accepted list |
| `speak` | apne words mein open jawab | corrector model |

### `providers/` (naya, experimental Sophon ke liye)
Purani pipeline ko chheda nahi gaya.

- **`__init__.py`**: `VOICE_PROVIDER` env se choice (`legacy` default, `sophon`). Galat value par warning log hoti hai aur legacy chalta hai. `active()` hamesha legacy deta hai; `sophon` chuna ho to bhi log hota hai ki class legacy se chal rahi hai. `status()` choice, jo asal mein chal raha hai, aur health report karta hai.
- **`legacy.py`**: Whisper + Qwen + Piper ka sirf health report (Ollama chal raha hai aur model installed hai ya nahi). Kaam wahi `voice.py` / `tutor.py` karte hain.
- **`sophon.py`**: [Sophon-Realtime](https://github.com/adventists-ai/sophon-realtime) ka **sirf connection test**.
  - `SOPHON_URL` khali ho, URL galat ho, server na mile, ya key chahiye ho: har case ka saaf message, exception bahar nahi jaata.
  - `SOPHON_API_KEY` Bearer token ki tarah jaati hai aur response mein kabhi wapas nahi aati.
  - `/health` aur `/v1/models` try hote hain. **Ye dono Sophon ne document nahi kiye, sirf probes hain.** OK aaye to bhi message kehta hai ki inference verify nahi hua.
  - Is mein transcribe/speak method jaan-boojhkar nahi hai.
- **Sophon kyun nahi chalega yahan:** 32B model ko 80 GB NVIDIA GPU chahiye (4B variants ko 24-32 GB). Intel Arc laptop par nahi chalega.
- Safety, PII scrub, OutputGuard aur turn management Sophon ke raste se bypass nahi hote. Qwen3 hi educational engine rehta hai.

### `config.py`
Sirf `.env` load karta hai (asli environment variables jeet'te hain).

---

## 5. `web/` — front-end

Sirf ek page: `/` (`index.html` + `board.js` + `board.css`). Isme lessons, free practice, mic button, "Type instead", repeat, sound on/off, aur full screen hai. Mic sirf `localhost` ya HTTPS par milta hai.

---

## 6. `training/` — fine-tuned corrector (optional)

Abhi **base model sab kuch karta hai**. Fine-tuned model sirf sentence correction ka kaam lega.

1. **`corpus.py`**: sentences **parts se bante hain**, har part ka optional `wrong` form hota hai, to galti aur correction **ek saath** bante hain. Labels **construction se sahi**, na koi outside data na model. Real Indian-school mistakes (he/she/it ka -s, doesn't, irregular past, articles...).
2. **`explain.py`**: har mistake rule ka reason **3 grade bands** ke liye alag worded, plus ek tip.
3. **`build.py`**: `train/val/test.jsonl` (default mix: 66% corrected, 14% ok, 11% redirect, 6% unclear, 3% english). Sentences correct wording se split hote hain, to **ek sentence do files mein nahi** jaata.
4. **`finetune.ipynb`**: Colab (T4 GPU) par fine-tune, `english-tutor.Q4_K_M.gguf` export.
5. **`Modelfile`** + `ollama create english-tutor -f Modelfile`. App khud us par switch ho jaata hai.
6. **`evaluate.py`**: `--set handwritten` (60 hand-written sentences, templates se bahar generalize check) / `test` / `val`. Sirf accuracy nahi, **kaise fail hota hai** bhi batata hai.
7. System prompt badle to `python -m training.modelfile`, data dobara build, dobara train.

---

## 7. Tech stack

Python 3.10+ · FastAPI + Uvicorn · **Ollama** (Qwen3-4B) · **faster-whisper** (`base.en`) · **Piper TTS** + onnxruntime · numpy · Docker.

---

## 8. Setup aur run

1. [Ollama](https://ollama.com) install karo: `ollama pull hf.co/unsloth/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M`
2. `pip install -r requirements.txt`. Pehli baar Whisper `base.en` (~145 MB) aur Piper voices (~63 MB each) download honge.
3. Optional: `.env.example` ko `.env` banao (sirf `VOICE_PROVIDER`, `SOPHON_URL`, `SOPHON_API_KEY`, `SOPHON_TIMEOUT`). Sophon sirf experimental hai, inke bina sab pehle jaisa chalta hai.
4. Chalao: `python -m uvicorn server:app --port 7860`, phir http://localhost:7860 kholo.

Docker: `docker build -t english-tutor .` phir `docker run -p 7860:7860 english-tutor`. **License**: Piper **GPL-3.0** hai aur har voice ka apna license. Commercial use se pehle dono check karo.

---

## 9. Design ke fayde aur dhyan dene wali baatein

**Achhi baatein**
- Zero API cost, data bahar nahi jaata (PII scrub bhi).
- **Defence in depth**: input filter -> PII scrub -> model -> output guard -> fixed safe lines. Model galat bole to bhi bachche tak nahi pahunchta.
- Chhote model par bharosa nahi: tags code se verify, replies strict-parse, expected-answer se cross-check.
- `pipeline` pure logic hai (tools inject hote hain), to model/Whisper/Piper ke bina chalaya ja sakta hai.

**Limitations / pending**
- Safety word lists "**floor, not ceiling**" hain, school ko extend karni chahiye.
- Fine-tuned corrector abhi optional hai, base model use ho raha hai.
- Sophon sirf connection test hai, real model se kabhi verify nahi hua.
- Koi automated test nahi bacha (tests folder hata diya gaya).

---

## 10. Current state (branch status)

Branch: `feature/sophon-experimental-ui-refresh`. LiveKit, segmenter, turns, per-class processes, sign-in, database aur admin portal hata diye gaye hain. Aage ka real-time layer user khud set up karega: `/api/transcribe` (input side) ya `pipeline.answer` (answer side) par plug ho sakta hai.

**Working:** Whisper + Qwen + Piper board (lessons aur free practice).
**Experimental:** Sophon connection check (`core/providers/sophon.py`).
