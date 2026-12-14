"""AI Voice Receptionist + Operator Console — FastAPI backend.

Run (from the project root):
    uvicorn app.main:app --reload --port 8000
Then open http://127.0.0.1:8000

Phone-first: customers call the business number; Twilio posts to
/twilio/voice and streams call audio to /twilio/media-stream
(app/telephony.py). The browser console is the operator view plus a
voice *test* mode for Assad — customers never visit a website to
talk to Riley.

Inbound answering only: there is deliberately no outbound-calling code.
The receptionist discloses that it is an AI, and that the call may be
recorded, in its first message.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import speech, telephony
from .receptionist import COMPANY, GREETING, handle_turn
from .store import load_calls, save_calls
from .summary import make_summary, next_action
from .urgency import detect_urgency

log = logging.getLogger(__name__)

app = FastAPI(title="AI Voice Receptionist + Operator Console")
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class MessageIn(BaseModel):
    text: str


class ReviewIn(BaseModel):
    reviewed: bool = True


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _get(calls: list[dict], call_id: str) -> dict:
    for call in calls:
        if call["id"] == call_id:
            return call
    raise HTTPException(status_code=404, detail="Call not found")


def _refresh_derived(call: dict) -> None:
    """Recompute urgency / summary / next action from the transcript."""
    caller_text = " ".join(
        t["text"] for t in call["transcript"] if t["role"] == "caller"
    )
    urg = detect_urgency(caller_text)
    call["urgency"] = urg["urgency"]
    call["urgency_reasons"] = urg["reasons"]
    call["escalation_note"] = urg["escalation_note"]
    if call["status"] != "in_progress":
        call["summary"], call["summary_source"] = make_summary(call)
    call["next_action"] = next_action(call)
    call["updated_at"] = _now()


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "company": COMPANY,
        "mode": "phone-first inbound calls (Twilio Media Streams) "
                "+ browser voice test",
        "stt_provider": speech.stt_provider(),
        "tts_provider": speech.tts_provider(),
        "public_base_url_set": bool(os.environ.get("PUBLIC_BASE_URL", "").strip()),
        "twilio_signature_validation": bool(
            os.environ.get("TWILIO_AUTH_TOKEN", "").strip()),
    }


@app.get("/api/stats")
def stats():
    calls = load_calls()
    return {
        "total": len(calls),
        "urgent": sum(1 for c in calls if c["urgency"] == "urgent"),
        "booked": sum(1 for c in calls if c["status"] == "booked"),
        "needs_review": sum(1 for c in calls if _needs_review(c)),
    }


def _needs_review(call: dict) -> bool:
    return not call.get("reviewed") and call["status"] != "in_progress"


@app.get("/api/calls")
def list_calls(filter: str = "all"):
    calls = load_calls()
    if filter == "urgent":
        calls = [c for c in calls if c["urgency"] == "urgent"]
    elif filter == "booked":
        calls = [c for c in calls if c["status"] == "booked"]
    elif filter == "needs_review":
        calls = [c for c in calls if _needs_review(c)]
    elif filter != "all":
        raise HTTPException(status_code=400, detail="Unknown filter")
    # Newest first, urgent first within the same day is overkill — keep simple.
    return sorted(calls, key=lambda c: c["created_at"], reverse=True)


@app.get("/api/calls/{call_id}")
def get_call(call_id: str):
    return _get(load_calls(), call_id)


@app.post("/api/calls/start")
def start_call():
    calls = load_calls()
    call = {
        "id": f"call-{uuid.uuid4().hex[:8]}",
        "sample": False,
        "source": "browser_test",
        "status": "in_progress",
        "step": "name",
        "reviewed": False,
        "customer": {"name": "", "phone": "", "service": "", "problem": "",
                     "address": "", "booking_window": ""},
        "transcript": [{"role": "receptionist", "text": GREETING, "ts": _now()}],
        "urgency": "normal",
        "urgency_reasons": [],
        "escalation_note": "",
        "offered_windows": [],
        "summary": "",
        "summary_source": "",
        "next_action": "Call is still in progress.",
        "created_at": _now(),
        "updated_at": _now(),
    }
    calls.append(call)
    save_calls(calls)
    return call


@app.post("/api/calls/{call_id}/message")
def caller_message(call_id: str, body: MessageIn):
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Message is empty")
    calls = load_calls()
    call = _get(calls, call_id)
    call["transcript"].append({"role": "caller", "text": text, "ts": _now()})
    # Urgency must be known before the confirm reply is worded.
    caller_text = " ".join(
        t["text"] for t in call["transcript"] if t["role"] == "caller"
    )
    call.update({k: v for k, v in detect_urgency(caller_text).items()
                 if k in ("urgency", "escalation_note")})
    call["urgency_reasons"] = detect_urgency(caller_text)["reasons"]

    reply = handle_turn(call, text)
    call["transcript"].append(
        {"role": "receptionist", "text": reply, "ts": _now()})

    if call["step"] == "done" and call["status"] == "booked":
        pass  # status already set by the state machine
    elif call["step"] == "done":
        call["status"] = "needs_review"
    _refresh_derived(call)
    save_calls(calls)
    return {"reply": reply, "call": call}


@app.post("/api/calls/{call_id}/review")
def mark_reviewed(call_id: str, body: ReviewIn):
    calls = load_calls()
    call = _get(calls, call_id)
    call["reviewed"] = body.reviewed
    if body.reviewed and call["status"] == "needs_review":
        call["status"] = "completed"
    _refresh_derived(call)
    save_calls(calls)
    return call


@app.post("/api/calls/{call_id}/summary")
def regenerate_summary(call_id: str):
    calls = load_calls()
    call = _get(calls, call_id)
    call["summary"], call["summary_source"] = make_summary(call)
    call["next_action"] = next_action(call)
    call["updated_at"] = _now()
    save_calls(calls)
    return call


# ---------------------------------------------------------------------------
# Real phone calls (Twilio). Inbound only — no outbound calling anywhere.
# ---------------------------------------------------------------------------

async def _twilio_form(request: Request) -> dict:
    """Parse Twilio's form POST; validate signature if a token is set.

    Signature validation is optional: with TWILIO_AUTH_TOKEN unset it is
    skipped gracefully (local/ngrok testing). With it set, a missing or
    wrong X-Twilio-Signature is rejected. Note the signed URL must match
    what Twilio called — behind a proxy, PUBLIC_BASE_URL should be the
    public https origin so the reconstructed URL matches.
    """
    # Twilio posts application/x-www-form-urlencoded; parse it with the
    # stdlib so we don't need the python-multipart package.
    from urllib.parse import parse_qs

    body = (await request.body()).decode("utf-8", "replace")
    params = {k: v[0] for k, v in parse_qs(body).items() if v}
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
    if auth_token:
        public = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
        url = (f"{public}{request.url.path}" if public
               else str(request.url))
        signature = request.headers.get("x-twilio-signature", "")
        if not telephony.validate_twilio_signature(
                url, params, signature, auth_token):
            log.warning("Rejected Twilio webhook with bad signature: %s",
                        request.url.path)
            raise HTTPException(status_code=403,
                                detail="Invalid Twilio signature")
    return params


@app.post("/twilio/voice")
async def twilio_voice(request: Request):
    """Twilio voice webhook: greeting disclosure + open media stream."""
    params = await _twilio_form(request)
    public = os.environ.get("PUBLIC_BASE_URL", "").strip()
    if not public:
        # Local/dev fallback: stream back to wherever this request landed.
        public = str(request.base_url).rstrip("/")
        log.warning("PUBLIC_BASE_URL not set; TwiML stream URL derived "
                    "from request host (%s). Set PUBLIC_BASE_URL for a "
                    "real number.", public)
    twiml = telephony.build_twiml(
        caller_number=params.get("From", ""), public_base_url=public)
    return Response(content=twiml, media_type="text/xml")


@app.websocket("/twilio/media-stream")
async def twilio_media_stream(websocket: WebSocket):
    """Twilio Media Streams: bidirectional call audio (mu-law 8 kHz)."""
    await websocket.accept()
    session = telephony.MediaStreamSession(send=websocket.send_json)
    try:
        while True:
            msg = await websocket.receive_json()
            await session.handle_message(msg)
            if msg.get("event") == "stop":
                break
    except WebSocketDisconnect:
        log.info("Twilio media stream disconnected")
    finally:
        await session.close()


@app.post("/twilio/status")
async def twilio_status(request: Request):
    """Twilio call-status callback: mark completed / needs_review."""
    params = await _twilio_form(request)
    telephony.apply_status_callback(
        call_sid=params.get("CallSid", ""),
        call_status=params.get("CallStatus", ""))
    return {"ok": True}
