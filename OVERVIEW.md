# English Tutor: poora project, detail mein

> Yeh file code padh kar likhi gayi hai (README + har module ka docstring/logic). Numbers (lines, files) isi snapshot ke hain.

---

## 1. Project kya hai?

Ek **spoken English tutor** jo school classroom mein chalta hai (Indian school, Pre-Group se Class 8 tak).

- Students apne **phone** se class code daalkar join karte hain, **hand raise** karte hain aur **bolkar** jawab dete hain.
- Tutor ("**Ms. Asha**") classroom ke **speakers** par jawab deta hai, aur **smart board** par conversation dikhti hai.
- Teacher **admin portal** se classes, students, schedule, tests aur reports manage karta hai.
- **Sab kuch local chalta hai**: model (Qwen3-4B via Ollama), speech recognition (Whisper), voice (Piper). Isliye **per-request API cost zero** hai.

Core idea: ek chhota model + bahut saari **safety / validation layers** taaki bachchon ko galat ya unsafe cheez kabhi na bole.

---

## 2. Poora flow (ek student ke jawab ka safar)

```
Student ka phone mic
   -> LiveKit (audio transport)
   -> Segmenter (kab bolna shuru/band hua)
   -> Whisper (speech -> text)
   -> speech_guard (kya transcript pe bharosa kar sakte hain?)
   -> safety.check_input (rude/violence/self-harm/prompt-injection/politics)
   -> safety.scrub (naam, phone, address -> [NAME_1], [PHONE_1]...)
   -> Qwen3-4B on Ollama (correct karta hai / test judge karta hai)
   -> OutputGuard (reply ko line-by-line check karta hai)
   -> Piper (text -> voice)
   -> LiveKit -> classroom speakers + board + teacher screen
```

Dhyan dene wali baat: **speech tab shuru ho jaati hai jab model abhi likh hi raha hota hai** (sentence-by-sentence streaming). Isliye latency kam lagti hai, aur OutputGuard beech mein bhi stop kar sakta hai agar koi line unsafe nikle.

---

## 3. Folder-wise structure

| Path | Kaam |
|---|---|
| `server.py` (216 lines) | FastAPI app. Pages, lesson board ke API, sign-in, admin + live-class APIs mount karta hai. Startup par DB init, first admin banana, aur Whisper/Piper/models ko **warm up** karta hai. |
| `core/` | Tutor ka dimaag, bina web code ke |
| `admin/` | Login, school database, admin portal API, analytics, demo data |
| `live/` | Live class ka poora engine (turns, room, LiveKit, per-class process) |
| `training/` | Fine-tuned corrector model banane ka pipeline |
| `web/` | Saare front-end pages (board, join, admin) |
| `tests/` | 20 test files (pytest) |
| `data/` | `school.db` (SQLite) + `v2/` training data (commit nahi hota) |
| `voice_models/` | Piper voices (auto-download) |
| `Dockerfile` | Ek image jisme Ollama + model + Whisper + Piper + app |

---

## 4. `core/` — tutor ka dimaag

### `prompts.py` (single source of truth)
Prompt ek hi jagah hai taaki **training aur runtime ka prompt kabhi alag na ho** (Modelfile, tutor.py, training data, tests sab yahi use karte hain).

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
- **`TEST_PROMPT`**: test mode ke liye. Model jawab ko **sirf us question ke against** judge karta hai aur reply ek **tag** se shuru karta hai:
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

### `config.py`
`.env` padhta hai. `JWT_SECRET` kam se kam 32 chars, warna server **refuse** karta hai (default key ka chupke se use nahi). `APP_ENV=production` mein dev LiveKit keys reject.

---

## 5. `live/` — live class ka engine

Yeh project ka sabse complex hissa hai.

| File | Kaam |
|---|---|
| `turns.py` (344 lines) | **Kaun bol sakta hai.** Pure logic, koi network nahi. |
| `room.py` | Ek class ka poora logic (`Classroom`): hands, teacher buttons, test questions, mic events |
| `pipeline.py` | Ek jawab shuru se aakhir tak (listen -> safety -> model -> guard -> speak) |
| `listening.py` | Mic stream ko utterances mein todta hai (`Segmenter`) |
| `worker.py` | Classroom ko LiveKit room se jodta hai |
| `transport.py` | LiveKit se audio out / JSON messages in-out |
| `tokens.py` | Role-based LiveKit tokens |
| `child.py` + `manager.py` | **Har class ka tutor alag process** |
| `api.py` | Browser ke join/start/stop endpoints |
| `tools.py` | Asli Whisper + model + Piper ko pipeline ke format mein jodta hai |

### Turn rules (`turns.py`)
- 3 modes: **`direct`** (teacher chunta hai), **`hand_raise`** (default), **`round_robin`**.
- Order **server ke counter** se, browser ke time se nahi (do hands same instant par bhi order milta hai).
- Tutor student ko **naam se bulata hai**, uske bolna khatam karne ke baad **10 s countdown** shuru. Awaaz milte hi **40 s** answer window, max **30 s** speech.
- Mic tab tak on nahi hota jab tak student tap na kare.
- Connection tooti to countdown **pause** (chup rehne se alag reason, teacher dono dekhta hai).
- Skipped students teacher ko dikhte hain, **recall** kar sakta hai (next jaata hai par beech mein nahi ghusta).
- Raised hands mein jisne **kam baar bola** woh pehle.
- **Mute / override / cost-stop** sab timers freeze kar deta hai.

### `room.py` ki khaas baatein
- Teacher commands: `mute`, `unmute`, `override`, `skip`, `accept`, `decline`, `approval`, `call`, `recall`, `mode`.
- **Sender ka naam server set karta hai**, to student khud ko teacher bata nahi sakta.
- **Echo handling**: tutor ki awaaz classroom speakers se student ke phone mic mein aa jaati hai. `_fresh()` sirf countdown shuru hone ke *baad* ka audio rakhta hai. `_may_answer()` tutor ke bolte waqt jawab hi nahi leta.
- **Speculative recognition**: 350 ms ruk par Whisper pehle se chala dete hain (pause); agar student phir bola (resume) to cancel. Jawab usually jaldi ready.
- **Test mode**: har student ko test ke sawal ek-ek karke diye jaate hain. Pichhle **3 tries** model ko real conversation turns ki tarah dikhaye jaate hain (taaki woh apni purani baat dobara na bole). Test khatam par "Well done, <name>. You finished the test."
- **Retry outcomes** (`unsure, unclear, english, stopped, help, off`): student ko dobara try milta hai. `corrected/ok` par answer record hota hai aur turn khatam.
- Har answer ka **cost estimate** (audio seconds + tokens) save hota hai.

### `listening.py`
Server par har student ki stream ko `start / pause / resume / end` events mein todta hai. Noise level pehle 300 ms mein **calibrate** hota hai. Pause 350 ms, end 1.5 s silence, max 30 s.

### Process isolation (`child.py`, `manager.py`)
Har class ka tutor **alag process** hai (`python -m live.child --class 2 [--open-floor] [--test 3]`). Ek crash ya slow request puri server ko nahi giraati. Mar jaye to **restart (max 3 baar / 5 min)**. Server band ho to child bhi khud band. Event-loop stall (`watch_lag`) detect hota hai.

### LiveKit tokens (`tokens.py`) — **privacy by design**
| Role | Rights |
|---|---|
| `student` | sirf 1 mic publish; **kisi ko sun nahi sakta** (bachche ek-dusre ka mic na sunein); data bhej sakta hai (hand) |
| `board` | sirf sunta hai (tutor ki awaaz), kuch bhejta nahi |
| `teacher` | sunta hai + room admin (mute/remove) |
| `tutor` | AI: sab sunta hai, bolta hai, room admin |

`LIVEKIT_ROOM_PREFIX`: ek hi LiveKit project share karne wale 2 servers (laptop + school) ko alag prefix chahiye, warna dono ke tutors ek-dusre ko room se nikaal dete hain.

---

## 6. `admin/` — school portal ka backend

### Database (`db.py`, SQLite, ek file `data/school.db`)
`classes`, `students`, `schedule`, `assessments` (correct/total/audio_seconds/tokens/taken_at), `users` (role: admin/teacher), `tests`, `test_questions`, `test_students`. Har class ka 6-character **join code** (`0/O/1/I/L` nahi hote, board se padhna aasaan).

### Auth (`auth.py`)
- Password hash, **JWT** HttpOnly cookie mein, roles `admin` / `teacher`.
- **Login throttle** (password guessing par rok).
- Signup codes (`ADMIN_SIGNUP_CODE` / `TEACHER_SIGNUP_CODE`), khali ho to woh signup off.
- `PageGate`: admin pages bina sign-in ke nahi khulte.
- CLI: `python -m admin.auth create-user --username asha --role teacher`.

### API (`api.py`, 346 lines)
Lessons, classes (create, join code regenerate), students (add/delete), schedule, assessments, **student dashboard**, aur **tests CRUD** (basic / scenario / custom tests, questions, kis student ko assign).

### Analytics (`analytics.py`)
Weekly trend, chapter-wise accuracy, minutes, aur **cost** (voice ~$0.0006/min + tutor ~$0.0002/1k tokens: placeholder rates, env se badal sakte hain).

### `seed.py`
Demo data: Class 4A (Mr. Rao), 6B (Ms. Asha), 8A (Ms. Kapoor), 8 hafte ka history. `python -m admin.seed [--reset]`.

---

## 7. `web/` — front-end

| Page | Kiske liye |
|---|---|
| `/` (`index.html`) | **Lesson board**: smart board par lessons aur free practice |
| `/class/board.html` | **Live class board**: class chuno, test chuno, "Start tutor" (~20 s mein tutor join) |
| `/join.html` | **Student phone page**: class code, naam, Raise my hand, mic button |
| `/login.html` | Staff sign-in |
| `/admin/` | Overview, `schedule`, `students`, `student` detail, `tests` |

`web/vendor/livekit-client.umd.min.js` **locally rakha hai** (CDN nahi) taaki school ka network outside sites block kare tab bhi class chale. Phones par **mic sirf HTTPS par** milta hai, to testing ke liye `cloudflared tunnel --url http://127.0.0.1:7861`.

---

## 8. `training/` — fine-tuned corrector (optional)

Abhi **base model sab kuch karta hai**. Fine-tuned model sirf sentence correction ka kaam lega.

1. **`corpus.py`**: sentences **parts se bante hain**, har part ka optional `wrong` form hota hai, to galti aur correction **ek saath** bante hain. Labels **construction se sahi**, na koi outside data na model. Real Indian-school mistakes (he/she/it ka -s, doesn't, irregular past, articles...).
2. **`explain.py`**: har mistake rule ka reason **3 grade bands** ke liye alag worded, plus ek tip.
3. **`build.py`**: `train/val/test.jsonl` (default mix: 66% corrected, 14% ok, 11% redirect, 6% unclear, 3% english). Sentences correct wording se split hote hain, to **ek sentence do files mein nahi** jaata.
4. **`finetune.ipynb`**: Colab (T4 GPU) par fine-tune, `english-tutor.Q4_K_M.gguf` export.
5. **`Modelfile`** + `ollama create english-tutor -f Modelfile`. App khud us par switch ho jaata hai.
6. **`evaluate.py`**: `--set handwritten` (60 hand-written sentences, templates se bahar generalize check) / `test` / `val`. Sirf accuracy nahi, **kaise fail hota hai** bhi batata hai.
7. System prompt badle to `python -m training.modelfile`, data dobara build, dobara train.

---

## 9. Tech stack

Python 3.10+ · FastAPI + Uvicorn · SQLite · PyJWT · **Ollama** (Qwen3-4B) · **faster-whisper** (`base.en`) · **Piper TTS** + onnxruntime · **LiveKit** (livekit, livekit-api) · numpy · Docker · pytest.

---

## 10. Setup aur run

1. [Ollama](https://ollama.com) install karo: `ollama pull hf.co/unsloth/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M`
2. `pip install -r requirements.txt`. Pehli baar Whisper `base.en` (~145 MB) aur Piper voices (~63 MB each) download honge.
3. `.env.example` ko `.env` banao: `JWT_SECRET`, `ADMIN_USERNAME/PASSWORD` (pehle start ke baad password hata do), LiveKit URL/key/secret.
4. Optional demo data: `python -m admin.seed`
5. Chalao: `python -m uvicorn server:app --port 7861`

LiveKit: **LiveKit Cloud** (abhi laptop par yahi), ya khud ka server (`livekit-server --dev`, key `devkey`, secret `secret`). Production mein ports 7880 TCP, 7881 TCP, 7882 UDP khule hone chahiye (firewall UDP block kare to TURN on 443).

---

## 11. Production

- `APP_ENV=production` dev keys aur chhote secrets refuse karta hai. HTTPS ke peeche `COOKIE_SECURE=1`.
- Docker: `docker build -t english-tutor .` phir `docker run --env-file .env -p 7860:7860 english-tutor` (port 7860; local run 7861).
- **License**: Piper **GPL-3.0** hai aur har voice ka apna license. Commercial use se pehle dono check karo.

---

## 12. Design ke fayde aur dhyan dene wali baatein

**Achhi baatein**
- Zero API cost, data school ke bahar nahi jaata (PII scrub bhi).
- **Defence in depth**: input filter -> PII scrub -> model -> output guard -> fixed safe lines. Model galat bole to bhi bachche tak nahi pahunchta.
- Chhote model par bharosa nahi: tags code se verify, replies strict-parse, expected-answer se cross-check.
- Pure-logic modules (`turns`, `pipeline`, `room`) transport inject karte hain, to bina network ke test hote hain.
- Har class alag process: fault isolation.

**Limitations / pending**
- Safety word lists "**floor, not ceiling**" hain, school ko extend karni chahiye.
- Cost rates placeholders hain, measure karke badalne hain.
- Fine-tuned corrector abhi optional hai, base model use ho raha hai.
- Git status ke hisaab se project abhi **restructure** ho raha hai (`app.py`, `design/`, `data/*.jsonl` hataye, `core/`, `admin/`, `live/` bane): naye structure ko commit karna baaki hai.
