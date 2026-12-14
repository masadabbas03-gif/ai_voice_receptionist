# Real Phone Calls — Telephony Deployment Guide

How the AI Voice Receptionist ("Riley") answers **real inbound phone
calls** for a US home-services business (HVAC / plumbing / electrical),
and how to set up a client pilot safely.

> **The product is phone calls, not a website.** A customer dials the
> business's phone number and talks to Riley by voice. Customers never
> visit a website, never open the operator console, and never see the
> browser simulator. The console is for the business's team (operator
> review), and the browser voice/text simulator is **test-only** — it is
> how we check the conversation before a real number is involved.

> **Status, honestly:** as of writing, no live phone number has been
> tested with this system. This guide documents the fixed interface
> contract the telephony code implements (endpoints and environment
> variables below). A browser test is **not** a phone test — the first
> real call on a real number is still a required step (see the test-call
> checklist in §2.7).

**Commercial shape (for context):** $299 for a 14-day paid pilot, credited
to month one, then $399–$599/month. The live phone number and call
minutes are the **client's cost** (typically ~$2–15/month at pilot
volume — see §3), never Assad's. Inbound answering only: there is no
outbound cold calling anywhere in this product.

---

## 1. Architecture

```
  Customer (homeowner)
        │  dials the business number on a normal phone
        ▼
  Business phone number
    ├─ client's existing number, conditionally forwarded
    │    (after-hours / no-answer / busy)  ── lowest-risk pilot, §2.4
    └─ or a new number bought for the pilot
        │
        ▼
  Twilio Voice  (primary provider; alternatives in §1.3)
        │  POST /twilio/voice          ← "a call comes in" webhook
        ▼
  This FastAPI server  (public HTTPS)
        │  replies with TwiML: spoken greeting (AI + recording
        │  disclosure) + <Connect><Stream> to the media WebSocket
        ▼
  WebSocket /twilio/media-stream       ← Twilio Media Streams
        │  live call audio, both directions
        ├─► STT: Groq Whisper (free tier)      caller speech → text
        ├─► Riley state machine                intake / urgency / booking
        │     (app/receptionist.py — same logic as the simulator)
        └─► TTS: edge-tts or Piper (free)      Riley's reply → speech
        │
        ▼
  Operator console  (operator-only web UI)
        every call: transcript, urgency + reasons, booking,
        AI summary, next action → a human reviews every call
```

Key points:

- **Customers only ever use a phone.** No app, no website, no link.
- **The console is operator-only.** It shows call records for the
  business's team to review, call back, and dispatch. It must sit behind
  a login before real client data is exposed (see §4.5 and §6).
- **The simulator is test-only.** It exercises the same Riley state
  machine (`name → phone → service → problem → address → window →
  confirm`) without a phone line. Passing simulator tests does not prove
  audio quality, latency, or phone-network behaviour.
- **Inbound only.** Riley answers calls that come in. The system does not
  dial out, does not cold-call, and does not call leads back on its own —
  callbacks are made by humans from the console's next-action notes.
- **Every call is reviewed by a human.** Riley takes details and holds a
  booking window; the business confirms by phone. Urgent calls are
  flagged with reasons so a human can prioritise the callback.

### 1.1 Interface contract (fixed)

| Method | Path | Purpose |
|---|---|---|
| POST | `/twilio/voice` | Twilio voice webhook. Returns TwiML: greeting with AI + recording disclosure, then `<Connect><Stream>` pointing at the media WebSocket. |
| WebSocket | `/twilio/media-stream` | Twilio Media Streams: bidirectional call audio. Server transcribes caller speech (STT), runs Riley, and streams spoken replies back (TTS). |
| POST | `/twilio/status` | Twilio status callback: call lifecycle events (ringing / in-progress / completed / failed / no-answer / busy) recorded against the call. |

Environment variables (set on the server, never committed to git):

| Variable | Meaning |
|---|---|
| `PUBLIC_BASE_URL` | Public HTTPS base URL of this server, e.g. `https://receptionist.example.com`. Used to build the webhook and `wss://…/twilio/media-stream` URLs Twilio connects to. No trailing path. |
| `TWILIO_ACCOUNT_SID` | Twilio account identifier for the account that owns the number. |
| `TWILIO_AUTH_TOKEN` | Twilio auth token — a **secret**. Used to validate that webhook requests really come from Twilio. Never share it (see §5). |
| `GROQ_API_KEY` | Groq API key (free tier). Used for Whisper speech-to-text and, optionally, AI summaries. A secret; never commit or share it. |
| `STT_PROVIDER` | `groq` (Groq Whisper free tier) or `none` (speech-to-text disabled — simulator/testing only, not usable for real calls). |
| `TTS_PROVIDER` | `edge` (edge-tts), `piper` (local Piper voices), or `none` (no spoken replies — testing only). |

If `STT_PROVIDER=none` or `TTS_PROVIDER=none`, real callers cannot have a
voice conversation. Those settings exist for local testing and must not
be used for a live pilot.

Optional extras the speech layer also reads: `PIPER_MODEL` (path to a
Piper voice model, required when `TTS_PROVIDER=piper`), `GROQ_STT_MODEL`
and `EDGE_TTS_VOICE` (model/voice overrides). Note that edge-tts produces
MP3, so converting it to phone audio needs **ffmpeg** (free) installed on
the server; Piper outputs raw audio directly and needs no ffmpeg. Test
the chosen combination on a real call before go-live (§2.7).

### 1.2 What happens on a call, step by step

1. Customer dials the business number (or the forwarded pilot number).
2. Twilio receives the call and POSTs to `PUBLIC_BASE_URL/twilio/voice`.
3. The server creates a call record and returns TwiML. Riley speaks the
   greeting, which **discloses that she is an AI assistant and that the
   call is recorded/transcribed for the team to review** (exact wording
   agreed with the client in writing — §4.1, §5).
4. `<Connect><Stream>` opens the media WebSocket; from here the
   conversation is live audio: caller speech → Groq Whisper → text →
   Riley state machine → reply text → TTS → caller.
5. Urgency rules run on everything the caller says. Gas/fire hazards
   trigger the safety script immediately (§4.4); urgent cases are
   flagged with reasons.
6. Riley collects name, callback number, service, problem, address/area,
   offers booking windows, reads the booking back, and confirms.
7. Twilio POSTs lifecycle updates to `/twilio/status`.
8. The finished call appears in the operator console with transcript,
   urgency, booking, AI summary, and next action. A human reviews it and
   calls the customer back to confirm/dispatch.

### 1.3 Alternatives to Twilio (brief)

Twilio is the primary provider for this deployment. Two common
alternatives offer the same shape — a voice webhook that answers with
instructions, plus a WebSocket for live media:

- **Vonage (Voice API):** an "answer URL" webhook returns an NCCO
  (their equivalent of TwiML); a `connect` action with a WebSocket
  endpoint streams call audio to/from your server. Event webhooks cover
  call status.
- **Telnyx (Call Control / TeXML):** TeXML is TwiML-like, including a
  media-streaming verb over WebSocket; alternatively their Call Control
  API drives the call via commands and webhooks.

Switching providers means re-implementing the three endpoints above in
that provider's dialect — Riley, urgency, summaries, and the console do
not change. Do not promise a client a provider switch as a same-day
change; it is a small but real integration task, and pricing/number
availability must be checked on that provider's current pricing page.

---

## 2. Step-by-step client pilot setup

### 2.1 Prerequisites

Before touching any account:

- [ ] Client has said yes to the paid pilot in writing (email is fine):
      scope (inbound answering only), pilot price/credit, monthly price
      after the pilot, and who pays for the number/minutes (the client).
- [ ] Agreed answering scope: which hours Riley answers (e.g. after-hours
      only, overflow/no-answer, or 24/7), which services, service area,
      and what booking windows she may offer.
- [ ] Agreed greeting wording, including AI disclosure and recording
      disclosure (§4.1), approved by the client in writing.
- [ ] A named human at the business who reviews the console and owns
      urgent callbacks, with an agreed callback expectation (e.g. urgent
      flagged calls called back first thing / within an agreed window).
      Do not promise response times the business has not agreed to.
- [ ] Emergency wording agreed (§4.4): gas/fire safety script and
      "call 911" direction.
- [ ] A place to run the server with public HTTPS/WSS (§2.5) and someone
      responsible for keeping it up during the pilot.

Do **not** create accounts, buy numbers, or spend money before the client
has said yes (see §5).

### 2.2 Create the Twilio account — whose name, whose payment?

The number and minutes are the client's cost, so payment must be the
client's. Two ownership shapes:

**Option A — client-owned account (recommended).**
The client creates the Twilio account in their business's name, with
their payment method, and gives Assad delegated access (a sub-user /
team member invite) to configure the number and webhooks — or shares
their screen while Assad guides the clicks.

- ✅ The client keeps their number and call history if they ever leave;
  no number-porting fight, no hostage situation.
- ✅ Billing is transparent: the client sees the ~$2–15/month directly.
- ✅ Assad never holds the client's money or main credentials.
- ⚠️ Slightly more setup friction: the client must do the signup and
  payment step themselves.

**Option B — Assad-managed account, client reimburses.**
Assad creates/manages the account and bills the client for usage.

- ✅ Faster setup; one account across clients (use a separate Twilio
  subaccount per client if this route is ever taken).
- ⚠️ The number legally sits in Assad's account. If the relationship
  ends, the client may lose a number their customers know.
- ⚠️ Assad carries the payment risk and the admin of passing costs
  through — against the zero-budget rule if a client pays late.

**Recommendation: Option A.** It matches "client pays number/minutes",
keeps the client's number theirs, and removes credential-sharing: the
client invites Assad as a team member instead of handing over a password.
Whichever option is chosen, write it down in the pilot agreement,
including what happens to the number when the pilot ends.

Separately: Assad may create **his own** Twilio account for learning and
testing **only when a client has said yes** (§5) — never before, and
never with a client's payment details.

### 2.3 Buy/assign the number

In the Twilio Console (client's account, Option A):

1. Phone Numbers → Buy a number. Choose a local number in the client's
   service area if available (customers trust local area codes), with
   **Voice** capability.
2. Confirm the monthly rental shown at purchase time — verify current
   pricing on Twilio's pricing page before quoting the client (§3).
3. Note the number in the pilot record. This is the number Riley answers.

A brand-new number is the safest pilot target: no existing customer
traffic is disturbed while testing.

### 2.4 Or forward the existing business number (lowest-risk pilot)

Instead of advertising a new number, forward the client's existing
business number to the Twilio pilot number **conditionally**:

- **After-hours forwarding** — calls outside business hours go to Riley;
  daytime calls ring the team as usual.
- **No-answer / busy forwarding** — calls the team doesn't pick up
  (e.g. after a set number of rings) roll to Riley instead of voicemail.

This is the lowest-risk pilot because the client's advertised number
never changes, daytime behaviour is untouched, and rollback is simply
turning forwarding off (§2.8). Conditional forwarding is set with the
client's existing phone carrier/PBX — the exact codes/menus vary by
carrier, so the client (account holder) makes this change, guided by
Assad. Test the forwarding with a real call before go-live; carriers
sometimes need a few minutes to apply it.

Do not port the client's main number to Twilio for a 14-day pilot.
Porting is slow to reverse and unnecessary to prove value.

### 2.5 Deploy the server with public HTTPS/WSS

Twilio must reach the server from the internet: HTTPS for the webhooks,
WSS (secure WebSocket) for media streaming. `http://127.0.0.1:8000` on a
laptop is not reachable by Twilio.

Honest options, cheapest first:

| Option | Cost shape | Fit |
|---|---|---|
| Client's existing server / office machine with a public address | No new hosting cost if it already exists | Fine if it is always on, backed up, and someone maintains it. Rare in small home-services businesses — ask, don't assume. |
| Low-cost VPS (small Linux instance) | Small monthly fee, paid by the client or passed through at cost — get a current quote from the provider; do not quote a remembered price | **Recommended for a real pilot.** Always on, stable URL, proper TLS certificate (e.g. Let's Encrypt, free). |
| Tunnel from a laptop (e.g. ngrok / Cloudflare Tunnel free tiers) | Free tiers exist with limits; URLs may change between restarts on free plans | **Testing only.** Good for the first test call from Assad's own phone. Not acceptable for a client pilot: laptop sleeps, home internet drops, URL changes break the webhook. |

Whichever option: the server needs a stable domain/subdomain, a valid
TLS certificate, and process supervision (restart on crash/reboot). The
operator console on the same server must be behind a login before real
calls arrive (§4.5, §6) — the telephony webhooks are public by design,
the console is not.

### 2.6 Configure environment and Twilio webhooks

1. Set the environment variables from §1.1 on the server (hosting
   provider's env/secret settings, or a `.env` file that is **not**
   committed to git):
   - `PUBLIC_BASE_URL=https://<your-domain>`
   - `TWILIO_ACCOUNT_SID=…` and `TWILIO_AUTH_TOKEN=…` from the client's
     Twilio account (entered by the client, or by Assad via delegated
     access — never sent over chat/email, §5)
   - `GROQ_API_KEY=…` (Assad's free-tier key for the pilot, or the
     client's own free key — agree which; see limits in §3)
   - `STT_PROVIDER=groq`
   - `TTS_PROVIDER=edge` or `piper`
2. Restart the server and confirm `GET PUBLIC_BASE_URL/api/health`
   responds.
3. In Twilio Console → Phone Numbers → the pilot number → Voice
   configuration:
   - **A call comes in:** Webhook, `POST`
     `PUBLIC_BASE_URL/twilio/voice`
   - **Call status changes:** `POST` `PUBLIC_BASE_URL/twilio/status`
4. Save. Twilio will now POST every inbound call to the server, which
   answers with the greeting + media stream.

### 2.7 Test-call checklist (before any customer hears Riley)

Call the pilot number from a real phone (Assad's own first, then the
client's). Do not skip steps; a browser/simulator pass does not replace
this.

- [ ] Call connects; greeting is heard clearly and **discloses AI +
      recording** in the agreed wording.
- [ ] Riley understands spoken answers (name, phone number read aloud,
      service, problem, address) without repeated failures. Test in a
      noisy environment and with a second speaker/accent if possible.
- [ ] Booking flow completes: windows offered by voice, choice
      understood, details read back, confirmation spoken.
- [ ] The call appears in the operator console with correct transcript,
      booking, AI summary, and next action.
- [ ] **Urgent case:** describe a burst pipe / flooding — call is flagged
      URGENT with reasons, and the agreed urgent-callback process works.
- [ ] **Safety case:** mention smelling gas — Riley gives the safety
      script (leave the house, don't touch switches, call 911 / gas
      utility from outside) before continuing intake.
- [ ] Status callback works: completed call shows its final status;
      a hung-up-mid-call test does not leave a stuck "in progress" record
      with no explanation.
- [ ] Forwarding test (if using §2.4): call the client's main number
      after-hours / let it ring out — Riley answers; call during hours —
      the team answers as before.
- [ ] Client (or their named reviewer) opens the console, reviews a test
      call, and marks it reviewed.
- [ ] Rollback rehearsed once: forwarding off / webhook removed, main
      number behaves exactly as before (§2.8).

Only after this checklist passes does the pilot go live for real
customers, starting with the agreed hours (after-hours/no-answer first
is the sensible default).

### 2.8 Go-live and rollback

**Go-live:** enable conditional forwarding (or publish the pilot number)
for the agreed hours; tell the client's team where the console is, who
reviews it, and how urgent flags are handled. Review the first days'
calls together — transcripts will show exactly where Riley misunderstands
real callers, and wording/keyword fixes come from that evidence.

**Rollback (any time, minutes):**

1. Turn off conditional forwarding on the client's main number, **or**
   remove/point away the voice webhook on the Twilio number.
2. Confirm with a test call that the main number rings the team /
   voicemail exactly as before.
3. The Twilio number can stay rented until the pilot decision, or be
   released in the client's account to stop the monthly rental.
4. Call records already in the console stay available for review/export
   per the pilot agreement and retention policy (§4.5).

Rollback never requires porting anything back — that is the point of the
forwarding approach.

---

## 3. Costs — who pays what

All telephony figures below are **approximate US pricing ranges to verify
on Twilio's current pricing page before quoting a client**. Prices change,
vary by number type and country, and taxes/fees may apply. Nothing here
is a quote.

| Item | Approximate cost | Who pays |
|---|---|---|
| Twilio phone number rental (US local) | Roughly **$1–2/month** per number — verify current pricing | Client |
| Inbound call minutes | Roughly **under 1–2 cents/minute** for US inbound — verify current pricing | Client |
| Media streaming (Twilio Media Streams) | Small per-minute charge on top of the call minute — verify current pricing | Client |
| **Typical pilot total** | **~$2–15/month** at pilot call volume (number + minutes + streaming) | **Client** |
| Speech-to-text: Groq Whisper | Free tier available; rate/usage limits apply and can change — check Groq's current free-tier limits | $0 while within free tier |
| Text-to-speech: edge-tts | Free to use; it relies on an unofficial Microsoft endpoint, so availability/terms can change without notice — not a guaranteed service | $0, with reliability caveat |
| Text-to-speech: Piper | Free/open-source, runs locally on the server; needs a voice model download and modest CPU | $0 |
| AI summary: Groq (optional) | Free tier; rule-based offline summary works with no key at all | $0 while within free tier |
| Server hosting (§2.5) | $0 if client already has a suitable server; otherwise a small monthly VPS fee at current provider pricing — quote from a live price check, not memory | Client (or passed through at cost, agreed in writing) |
| **Assad's service** | **$299 for the 14-day paid pilot, credited to month one; then $399–$599/month** | Client pays Assad |

Honest limits of "free":

- **Groq free tier** has request/rate limits. A busy day (storm damage,
  heat wave — exactly when HVAC/plumbing phones ring most) can hit them.
  Agree in advance what happens then: calls still recorded for human
  review, degraded transcription, or a paid tier the client funds.
  Never silently put usage on Assad's card — there is no card; budget is
  zero.
- **edge-tts** is free but unofficial. If it breaks or its terms change,
  Piper (local, open-source) is the fallback; voice quality differs.
  Test the chosen voice on a real phone call, not laptop speakers.
- Free tiers have no uptime guarantee. The pilot agreement should say so
  plainly.

**Not included** in Assad's pilot/monthly price unless separately agreed
in writing: Twilio number/minutes/streaming charges, server hosting,
calendar/dispatch-system integration (ServiceTitan, Housecall Pro,
etc.), SMS confirmations/reminders, outbound calling of any kind,
additional numbers/locations/languages, and custom reporting. Booking
windows are illustrative until wired to the client's real
calendar/dispatch (§6).

---

## 4. Compliance and safety

> This section is practical guidance, not legal advice. The client is
> responsible for confirming the rules that apply to their business and
> state, ideally with their own legal counsel, before go-live.

### 4.1 AI disclosure

Riley's greeting must say, in plain words, that the caller is speaking
with an **AI assistant**, that a human reviews every call, and (see
§4.2) that the call is recorded/transcribed. Example shape — final
wording agreed with the client in writing (§5):

> "Thanks for calling [Business]. I'm Riley, an AI assistant. This call
> is recorded and transcribed so our team can review it. I can take your
> details and book a visit — a human on our team reviews every call and
> confirms by phone. To start, what's your name?"

Never let Riley claim to be human, and never remove the disclosure to
"sound more natural". If a caller asks for a human, Riley should take a
message/callback number and flag the call for the team rather than
arguing.

### 4.2 Recording consent

US call-recording law is state-by-state:

- **One-party consent states:** one participant (the business) consenting
  is enough to record.
- **All-party (often called two-party) consent states:** everyone on the
  call must consent. States commonly listed in this category include
  **California, Florida, and Illinois**, among others — this list is not
  exhaustive and laws change.

Practical approach for the pilot: **disclose recording in the greeting,
every call, in every state**, and let a caller who objects hang up or ask
for a human callback. The client must confirm their state's rule (and
the rule for any state their customers call from) before go-live; that
confirmation is the client's responsibility and should be recorded in
the pilot agreement. When in doubt, the client asks their lawyer — not
Assad, and not this document.

### 4.3 Inbound only — no outbound cold calls

Riley answers inbound calls to the business's number. The system does
not place outbound calls: no cold calling, no lead follow-up dialling,
no robocalls. This keeps the product clear of outbound telemarketing
rules (e.g. TCPA consent requirements for automated calls) and matches
what was sold. If outbound reminders/confirmations are ever wanted,
that is a separate feature needing its own consent analysis and written
agreement — do not bolt it onto the pilot.

### 4.4 Emergency handling

Riley is an intake assistant, not emergency services:

- **Gas smell / suspected leak:** safety script first — leave the house,
  don't touch switches or flames, call **911** or the gas utility from
  outside — then flag urgent for the team.
- **Sparking / smoke / burning smell / electrical fire:** keep clear,
  switch off the breaker only if safe, call **911** if there is smoke or
  flame — then flag urgent.
- **Fire, medical emergency, or danger to life:** direct the caller to
  hang up and call **911** immediately.
- Urgent-but-not-emergency cases (burst pipe/flooding, no heat in
  freezing weather, no water, baby/elderly/medical needs at home) are
  flagged URGENT with reasons for priority human callback.

Agree the exact emergency wording and the urgent-callback process with
the client before go-live, and test both (§2.7). Riley must never give
repair instructions beyond the agreed safety script.

### 4.5 Data handling

- Call records (transcript, name, phone, address, problem, booking,
  summary) are currently stored **locally in a JSON file**
  (`data/calls.json`) on the server. That is fine for a demo and a
  tightly controlled pilot; it is **not** a production data store.
- Before real client data at any scale: console login/authentication,
  a proper database with backups, access limited to the client's team,
  and a written retention policy (how long transcripts are kept, who can
  export/delete them, what happens at pilot end).
- Treat transcripts as the client's customer data: no using them for
  demos, marketing, or training without the client's written permission;
  sample/demo records in this repo are fictional and labelled `SAMPLE`.
- Secrets (`TWILIO_AUTH_TOKEN`, `GROQ_API_KEY`) live only in server
  environment settings — never in git, chat, email, or screenshots.
- Audio/transcription passes through Twilio and Groq; the client should
  understand those processors are involved, as with any cloud phone/AI
  service.

### 4.6 Human review of every call

Every call lands in the console for human review — booked, urgent, or
incomplete. The business confirms bookings by phone; Riley's held window
is not a dispatch guarantee. If nobody at the business is reviewing the
console, the pilot must not go live: an unreviewed urgent call is worse
than voicemail, because the customer believes help is coming.

---

## 5. What Assad must do himself

These steps are Assad's personally — they are not delegated to any AI
assistant or tool:

1. **Create his own Twilio account only when a client says yes.** Not
   before, not "to be ready". Zero budget means no number rental or
   usage charges sitting on Assad while there is no client. The client's
   number/minutes are bought in the client's account (§2.2, Option A).
2. **Never share credentials or API keys with anyone** — including AI
   assistants. No Twilio auth token, no Groq key, no passwords in chat,
   email, screenshots, or git. If a key is ever exposed, rotate it
   immediately. Clients likewise never hand Assad their password; they
   use team-member invites / delegated access.
3. **Client pays number/minutes (and hosting, if any).** Put it in the
   written pilot agreement before setup. Assad does not front telephony
   costs hoping to be reimbursed.
4. **Test with his own phone first.** First real call to the pilot number
   is Assad's, running the §2.7 checklist, before the client tests and
   long before customers hear Riley.
5. **Get the client's written OK** on: greeting wording (AI + recording
   disclosure), emergency wording, answering hours/scope, booking
   windows Riley may offer, urgent-callback process, who reviews the
   console, number ownership (§2.2), and what happens to the number and
   call data when the pilot ends.

---

## 6. Honest current limits

Read these before selling or deploying. None of them are hidden from the
client; several are exactly what the 14-day pilot is designed to surface.

- **No live number tested yet.** The telephony path (Twilio webhook →
  media stream → STT → Riley → TTS) has not carried a real customer
  call. Latency, audio quality, interruptions/barge-in, and phone-network
  quirks are unproven until the §2.7 test calls pass.
- **Browser test ≠ phone test.** The simulator (text or browser voice)
  proves conversation logic only. It says nothing about call audio,
  accents over a phone line, background noise, or Twilio configuration.
- **Keyword urgency can miss phrasing.** Urgency detection is transparent
  keyword rules with reasons shown. Unusual wording can slip past it —
  which is why every call is human-reviewed and urgent flags are an aid,
  not a guarantee.
- **Speech recognition will make mistakes.** Names, addresses, and phone
  numbers spoken over a phone line are exactly where STT errs. Riley
  reads details back for confirmation; the human reviewer still checks
  the transcript before dispatching anyone.
- **Booking windows are illustrative.** Offered windows are generated
  slots (today/tomorrow), not connected to the client's calendar or
  dispatch system. Until that integration exists, a human confirms every
  booking by phone — say so to the client and in the greeting flow.
- **No authentication on the console yet.** Do not expose the console to
  the public internet as-is. A login (and ideally per-user accounts)
  must be in place before real client calls arrive; until then, restrict
  access (e.g. private network / IP allowlist) and treat the URL as
  sensitive.
- **JSON-file storage.** `data/calls.json` is simple and inspectable, but
  it is not built for concurrent multi-user access, large volumes, or
  audit requirements. A proper database is required before scale (§4.5).
- **Free-tier dependencies.** Groq free-tier limits and edge-tts's
  unofficial status (§3) mean the pilot runs on best-effort services.
  Piper removes the TTS dependency; STT limits need the agreed fallback.
- **One business profile.** Company name, services, and windows are
  configured for the demo company (Summit Air, Plumbing & Electric) and
  must be set per client before go-live; multi-location/multi-trade
  routing is not built.
- **No outbound anything.** No callback dialling, no SMS confirmations,
  no reminders — humans do follow-up from the console (§4.3).

---

*Companion documents: `README.md` (run the console/simulator locally),
`app/receptionist.py` (Riley's state machine and safety replies),
`app/urgency.py` (urgency rules). Pricing and provider features change —
verify on the provider's current pricing/docs pages before quoting or
configuring.*
