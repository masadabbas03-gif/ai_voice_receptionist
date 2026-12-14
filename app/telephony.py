"""Real phone calls: Twilio voice webhook + Media Streams session.

Product shape (phone-first): a customer dials the business number.
Twilio POSTs to ``/twilio/voice``; we answer with TwiML that speaks
Riley's greeting (AI + recording disclosure, via Twilio's own <Say> so
the disclosure is heard even if our TTS is down) and then opens a
bidirectional Media Stream to ``wss://<PUBLIC_BASE_URL>/twilio/media-stream``.
From there this module owns the call:

    caller audio (mu-law 8 kHz) -> VAD utterance -> STT (Groq Whisper)
    -> transcript + urgency + receptionist state machine
    -> reply text -> TTS -> mu-law media messages back to the caller

Every phone call is written to the same JSON store as browser-test
calls (``source="phone"``), so it lands in the operator console with
transcript, urgency, booking, summary and next action.

Inbound answering only — there is deliberately no outbound-calling
code anywhere in this project. A live Twilio number + minutes are the
client's cost (~$2-15/mo); nothing here needs a paid key to import,
run the console, or pass the tests.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import os
import uuid
from datetime import datetime
from xml.sax.saxutils import escape as xml_escape

from . import speech
from .receptionist import GREETING, handle_turn
from .store import load_calls, save_calls
from .summary import make_summary, next_action
from .urgency import detect_urgency

log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# TwiML for POST /twilio/voice
# ---------------------------------------------------------------------------

def stream_url(public_base_url: str | None = None) -> str:
    """wss:// URL Twilio should stream call audio to."""
    base = (public_base_url or os.environ.get("PUBLIC_BASE_URL", "")).strip()
    base = base.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    elif base and "://" not in base:
        base = "wss://" + base
    return f"{base}/twilio/media-stream" if base else "/twilio/media-stream"


def build_twiml(caller_number: str = "",
                public_base_url: str | None = None) -> str:
    """TwiML: spoken greeting (disclosure) + bidirectional media stream.

    The greeting is spoken by Twilio's <Say> so the AI + recording
    disclosure is guaranteed even if our TTS provider is unavailable.
    ``greeting_spoken=true`` tells the stream session not to repeat it;
    the caller's answer to "what's your name?" is the first utterance
    the session transcribes.
    """
    params = [("greeting_spoken", "true")]
    if caller_number:
        params.append(("from", caller_number))
    param_xml = "".join(
        f'<Parameter name="{xml_escape(name, {chr(34): "&quot;"})}" '
        f'value="{xml_escape(value, {chr(34): "&quot;"})}"/>'
        for name, value in params
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f"<Say>{xml_escape(GREETING)}</Say>"
        "<Connect>"
        f'<Stream url="{xml_escape(stream_url(public_base_url), {chr(34): "&quot;"})}">'
        f"{param_xml}"
        "</Stream>"
        "</Connect>"
        "</Response>"
    )


def validate_twilio_signature(url: str, params: dict, signature: str,
                              auth_token: str) -> bool:
    """Twilio webhook signature: HMAC-SHA1(url + sorted k+v), base64.

    Only called when TWILIO_AUTH_TOKEN is configured; without a token
    the endpoints skip validation gracefully (local testing / ngrok).
    """
    if not auth_token or not signature:
        return False
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    digest = hmac.new(auth_token.encode("utf-8"), payload.encode("utf-8"),
                      hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(expected, signature)


# ---------------------------------------------------------------------------
# Call-record helpers (same shape the console already renders)
# ---------------------------------------------------------------------------

def _new_phone_call(caller_number: str, call_sid: str, stream_sid: str) -> dict:
    return {
        "id": f"call-{uuid.uuid4().hex[:8]}",
        "sample": False,
        "source": "phone",
        "status": "in_progress",
        "step": "name",
        "reviewed": False,
        "customer": {"name": "", "phone": caller_number, "service": "",
                     "problem": "", "address": "", "booking_window": ""},
        "caller_number": caller_number,
        "twilio_call_sid": call_sid,
        "stream_sid": stream_sid,
        "telephony_notes": [],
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


def _persist(call: dict) -> None:
    calls = load_calls()
    for i, existing in enumerate(calls):
        if existing["id"] == call["id"]:
            calls[i] = call
            break
    else:
        calls.append(call)
    save_calls(calls)


def _refresh_derived(call: dict) -> None:
    caller_text = " ".join(
        t["text"] for t in call["transcript"] if t["role"] == "caller")
    urg = detect_urgency(caller_text)
    call["urgency"] = urg["urgency"]
    call["urgency_reasons"] = urg["reasons"]
    call["escalation_note"] = urg["escalation_note"]
    if call["status"] != "in_progress":
        call["summary"], call["summary_source"] = make_summary(call)
    call["next_action"] = next_action(call)
    call["updated_at"] = _now()


def finalize_call(call: dict) -> dict:
    """Close out a call: booked stays booked, anything else needs review."""
    if call["status"] == "in_progress":
        call["status"] = "needs_review"
    _refresh_derived(call)
    _persist(call)
    return call


# ---------------------------------------------------------------------------
# Media Streams session
# ---------------------------------------------------------------------------

class MediaStreamSession:
    """One Twilio Media Streams WebSocket = one phone call.

    ``send`` is an async callable taking a JSON-able dict (the FastAPI
    WebSocket's send_json in production, a list-append in tests).
    STT/TTS default to app.speech functions looked up at call time, so
    tests can monkeypatch ``app.speech.transcribe_pcm16`` /
    ``app.speech.synthesize_mulaw`` — no network, no keys.
    """

    def __init__(self, send, stt_fn=None, tts_fn=None):
        self._send = send
        self._stt_fn = stt_fn
        self._tts_fn = tts_fn
        self.call: dict | None = None
        self.stream_sid = ""
        self._segmenter = speech.UtteranceSegmenter()
        self._stt_warned = False

    # -- speech plumbing ----------------------------------------------------

    async def _transcribe(self, pcm: bytes) -> str | None:
        fn = self._stt_fn or speech.transcribe_pcm16
        # STT/TTS may block on network/subprocess: keep the WS loop free.
        return await asyncio.to_thread(fn, pcm)

    async def _speak(self, text: str) -> bool:
        """TTS -> mu-law media frames + a mark. False if TTS unavailable."""
        fn = self._tts_fn or speech.synthesize_mulaw
        mulaw = await asyncio.to_thread(fn, text)
        if not mulaw:
            note = ("TTS unavailable: Riley's reply was recorded in the "
                    "console but not spoken to the caller.")
            log.warning("%s (call %s)", note,
                        self.call["id"] if self.call else "?")
            if self.call is not None and note not in self.call["telephony_notes"]:
                self.call["telephony_notes"].append(note)
                _persist(self.call)
            await self._send_mark("tts-unavailable")
            return False
        for frame in speech.split_frames(mulaw):
            await self._send({
                "event": "media",
                "streamSid": self.stream_sid,
                "media": {"payload": base64.b64encode(frame).decode("ascii")},
            })
        await self._send_mark("reply")
        return True

    async def _send_mark(self, name: str) -> None:
        await self._send({
            "event": "mark",
            "streamSid": self.stream_sid,
            "mark": {"name": name},
        })

    # -- protocol events ------------------------------------------------------

    async def handle_message(self, msg: dict) -> None:
        event = msg.get("event")
        if event == "connected":
            log.info("Twilio media stream connected")
        elif event == "start":
            await self._on_start(msg.get("start") or {})
        elif event == "media":
            await self._on_media(msg.get("media") or {})
        elif event == "mark":
            log.debug("Twilio mark echoed: %s", (msg.get("mark") or {}).get("name"))
        elif event == "stop":
            await self._on_stop()
        else:
            log.debug("Ignoring unknown Twilio stream event: %r", event)

    async def _on_start(self, start: dict) -> None:
        self.stream_sid = start.get("streamSid", "")
        params = start.get("customParameters") or {}
        caller = (params.get("from") or params.get("From")
                  or params.get("caller") or "")
        self.call = _new_phone_call(
            caller_number=caller,
            call_sid=start.get("callSid", ""),
            stream_sid=self.stream_sid,
        )
        _persist(self.call)
        log.info("Phone call %s started (from %s)",
                 self.call["id"], caller or "unknown")
        # In the real flow TwiML <Say> already spoke the greeting; only
        # speak it here when the stream was opened without that step
        # (direct/test connections), so callers never hear it twice.
        if str(params.get("greeting_spoken", "")).lower() != "true":
            await self._speak(GREETING)

    async def _on_media(self, media: dict) -> None:
        if self.call is None:
            return  # media before start: nothing to attach it to
        payload = media.get("payload") or ""
        try:
            mulaw = base64.b64decode(payload)
        except (ValueError, TypeError):
            log.warning("Dropping undecodable media payload")
            return
        utterance = self._segmenter.feed_mulaw(mulaw)
        if utterance:
            await self._on_utterance(utterance)

    async def _on_utterance(self, pcm: bytes) -> None:
        call = self.call
        text = await self._transcribe(pcm)
        if not text:
            # Honest degradation: record that speech arrived but could
            # not be transcribed; never invent caller words.
            note = ("Caller speech received but STT was unavailable or "
                    "returned nothing; utterance not transcribed.")
            log.warning("%s (call %s)", note, call["id"])
            if note not in call["telephony_notes"]:
                call["telephony_notes"].append(note)
            _persist(call)
            if not self._stt_warned:
                self._stt_warned = True
                await self._speak(
                    "Sorry, I'm having trouble hearing you. A human on "
                    "our team will review this call and call you back.")
            return

        call["transcript"].append(
            {"role": "caller", "text": text, "ts": _now()})
        # Urgency must be known before the confirm reply is worded.
        caller_text = " ".join(
            t["text"] for t in call["transcript"] if t["role"] == "caller")
        urg = detect_urgency(caller_text)
        call["urgency"] = urg["urgency"]
        call["urgency_reasons"] = urg["reasons"]
        call["escalation_note"] = urg["escalation_note"]

        reply = handle_turn(call, text)
        call["transcript"].append(
            {"role": "receptionist", "text": reply, "ts": _now()})
        if call["step"] == "done" and call["status"] != "booked":
            call["status"] = "needs_review"
        _refresh_derived(call)
        _persist(call)
        await self._speak(reply)

    async def _on_stop(self) -> None:
        if self.call is None:
            return
        # Caller may have hung up mid-sentence: transcribe what's left.
        leftover = self._segmenter.flush()
        if leftover:
            await self._on_utterance(leftover)
        finalize_call(self.call)
        log.info("Phone call %s finalized as %s",
                 self.call["id"], self.call["status"])

    async def close(self) -> None:
        """WebSocket dropped without a stop event: still finalize."""
        if self.call is not None and self.call["status"] == "in_progress":
            finalize_call(self.call)


# ---------------------------------------------------------------------------
# POST /twilio/status
# ---------------------------------------------------------------------------

def apply_status_callback(call_sid: str, call_status: str) -> dict | None:
    """Mark the matching call completed / needs_review. Returns it or None."""
    if not call_sid:
        return None
    calls = load_calls()
    for call in calls:
        if call.get("twilio_call_sid") != call_sid:
            continue
        call["twilio_status"] = call_status
        if call_status in ("completed", "busy", "no-answer", "failed",
                           "canceled"):
            if call["status"] == "in_progress":
                call["status"] = "needs_review"
            elif call["status"] == "booked":
                pass  # keep booked: console filters/stats rely on it
            elif not call.get("reviewed"):
                call["status"] = "needs_review"
            else:
                call["status"] = "completed"
            _refresh_derived(call)
        call["updated_at"] = _now()
        save_calls(calls)
        return call
    log.info("Status callback for unknown CallSid %s (%s)",
             call_sid, call_status)
    return None
