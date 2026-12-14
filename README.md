# AI Voice Receptionist + Operator Console

An AI voice receptionist for home-services companies (HVAC / plumbing /
electrical), built around a fictional sample company, **Summit Air,
Plumbing & Electric**.

**This is not a website chatbot.** The customer dials the company's real
phone number and Riley answers by voice through Twilio (see
[TELEPHONY.md](TELEPHONY.md)). The browser page in this repo is only a
test console for the owner/operator — customers never visit it.

**Riley, the receptionist, is an AI assistant and says so in her first
message.** She answers **inbound calls only** — there is no outbound
calling anywhere in this code. Every call lands in the operator console
for a human to review.

> Status: browser voice test verified (Riley hears the caller and replies
> by voice, urgent case flags correctly). The Twilio telephony layer is
> built and covered by simulated-call tests, but no live phone number has
> been tested yet — that happens when a client starts a pilot, and the
> number/minutes are the client's cost (~$2–15/month).

## What it does

- **Real inbound phone calls (Twilio)** — `POST /twilio/voice` greets with
  AI + recording disclosure, then streams live call audio over a
  WebSocket: speech-to-text → Riley → text-to-speech.
- **Browser voice/text test mode** — talk to Riley from the console mic,
  or type as the caller; Riley collects name,
  phone, service type (HVAC / plumbing / electrical / other), problem
  description, address/area, and a booking window (offers 4 windows,
  caller picks one, Riley reads it back for confirmation).
- **Urgency detection** — transparent keyword rules (burst pipe/flooding,
  gas smell, sparking, no heat / no cooling, no water, baby/elderly/
  medical need at home, …). Each urgent call shows *why* it was flagged
  plus an escalation note (gas/electrical cases include safety wording).
- **Operator console** — call list with filters (All / Urgent / Booked /
  Needs review), stats, call detail with transcript, booking, urgency
  reasons, AI summary, next action, and mark-reviewed.
- **AI summary, with offline fallback** — if `GROQ_API_KEY` is set, the
  summary is written by Groq (free tier). With no key — or if the request
  fails — a rule-based summary is generated locally. **No key is required
  and the app never crashes for lack of one.**
- **Sample data** — first run seeds 5 clearly labelled `SAMPLE` calls so
  the console isn't empty. They are invented demo records for the
  fictional company, not real customers.

## Why FastAPI + plain HTML/JS (not Streamlit)

One process to run, one command, and the same backend sits behind the
real Twilio phone layer and the browser voice test without duplicating
the intake logic. Streamlit would be quicker for a dashboard
but awkward as an API for a voice agent.

## Run it (Windows, VS Code)

1. Open this folder in VS Code (`File → Open Folder…`).
2. Open the terminal: `` Ctrl+` ``
3. Create and activate a virtual environment:

   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   ```

   If PowerShell blocks the activation script, run once:
   `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` — or use the
   Command Prompt terminal instead and run `.venv\Scripts\activate.bat`.

4. Install dependencies (free/open-source only):

   ```powershell
   pip install -r requirements.txt
   ```

5. Start the server:

   ```powershell
   uvicorn app.main:app --reload --port 8000
   ```

6. Open **http://127.0.0.1:8000** in your browser.
   Click **Start voice test** and talk to Riley, or start a simulated
   call and type as the caller, e.g.
   `Maria Lopez` → `555-014-2280` → `Plumbing` →
   `A pipe burst and the kitchen is flooding` → `1428 Elm Street` →
   `1` → `yes`. Watch it appear in the list as URGENT + BOOKED.

Stop the server with `Ctrl+C`.

### Optional: Groq summaries

Copy `.env.example` to `.env`, paste your own free Groq API key, then in
the same terminal before starting uvicorn:

```powershell
$env:GROQ_API_KEY = "your-key-here"
uvicorn app.main:app --reload --port 8000
```

Never commit `.env` or a real key (`.gitignore` already excludes it).

## Run the tests

```powershell
pip install httpx
python -m tests.test_flow
python -m tests.test_telephony
```

This exercises seeding, filters, urgency rules, a full urgent intake, a
normal intake, mark-reviewed, and the offline summary fallback — against
a throwaway data file, so your demo data is untouched.

## Project structure

```
voice-receptionist-console/
├── app/
│   ├── main.py          # FastAPI routes (API + serves the console)
│   ├── receptionist.py  # Riley: intake state machine + booking windows
│   ├── urgency.py       # urgency rules + escalation notes
│   ├── summary.py       # Groq summary (optional) + offline fallback
│   ├── telephony.py     # Twilio real-call layer (TwiML + media stream)
│   ├── speech.py        # speech-to-text / text-to-speech providers
│   ├── store.py         # JSON-file storage (data/calls.json)
│   ├── seed.py          # 5 labelled SAMPLE calls
│   └── static/          # operator console UI (HTML/CSS/vanilla JS)
├── tests/               # test_flow.py + test_telephony.py (36 checks)
├── data/                # calls.json is created here on first run
├── requirements.txt
├── .env.example
└── README.md
```

Delete `data/calls.json` to reset back to the 5 sample calls.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | liveness + mode |
| GET | `/api/stats` | total / urgent / booked / needs-review counts |
| GET | `/api/calls?filter=all\|urgent\|booked\|needs_review` | call list |
| GET | `/api/calls/{id}` | call detail |
| POST | `/api/calls/start` | start a simulated inbound call |
| POST | `/api/calls/{id}/message` | one caller turn: `{"text": "..."}` |
| POST | `/api/calls/{id}/review` | mark reviewed: `{"reviewed": true}` |
| POST | `/api/calls/{id}/summary` | regenerate summary |

## Architecture notes

- Intake is an explicit state machine
  (`name → phone → service → problem → address → window → confirm`),
  not an LLM free-for-all — predictable, testable, and it works offline.
  The LLM (Groq, optional) is used only for the summary text.
- Urgency is rule-based with reasons shown to the operator, so a human
  can always see and override the judgement.
- Storage is a single JSON file — zero setup, easy to inspect. Swap
  `app/store.py` for SQLite/Postgres when a real client needs multi-user
  access; nothing else changes.
- Voice turns (Twilio stream or browser mic) become the same intake
  messages the text simulator uses, and Riley's reply is spoken by TTS —
  one brain, three doors in.

## Honest limitations

- **The telephony layer is built but no live number has been tested
  yet.** Customers will dial a real business number (see
  [TELEPHONY.md](TELEPHONY.md)); the browser voice/text simulator is
  test-only. A live number + call minutes are a **client cost**
  (~$2–15/month at pilot scale) — not something to pay for out of
  pocket during a demo, and no Twilio account should be created until a
  client says yes.
- Phone speech uses free tiers (Groq Whisper STT, edge-tts/Piper TTS);
  edge-tts needs ffmpeg on the host. No barge-in yet — the caller pauses
  ~800 ms and Riley replies.
- Booking windows are illustrative (today/tomorrow slots), not connected
  to a real calendar or dispatch system (e.g. ServiceTitan/Housecall Pro).
- No authentication — do not expose this console to the public internet
  as-is. Run it locally or behind a login before any client deployment.
- Urgency rules are keyword-based; they can miss unusual phrasing. That
  is why every call is queued for human review and urgent flags show
  their reasons.
- Sample calls are fictional. There are no real customers, metrics, or
  testimonials in this project.

## Real phone calls (telephony)

The product is **real inbound phone calls**: a customer dials the
business's number and talks to Riley by voice — customers never visit a
website. The browser voice/text simulator in this repo is **test-only**
(it checks the conversation logic before a real number is involved), and
the operator console is for the business's team to review every call.

The telephony layer connects a Twilio number to this server:
`POST /twilio/voice` (TwiML greeting with AI + recording disclosure, then
`<Connect><Stream>`), WebSocket `/twilio/media-stream` (live call audio:
Groq Whisper speech-to-text → Riley → edge-tts/Piper speech), and
`POST /twilio/status` (call lifecycle). The live number and minutes are
the **client's cost** (~$2–15/month at pilot volume); inbound answering
only, no outbound cold calling.

Full deployment guide — architecture, client pilot setup (forwarding the
existing business number is the lowest-risk start), costs, recording
consent, emergency handling, test-call checklist, and honest limits:
**[TELEPHONY.md](TELEPHONY.md)**.
