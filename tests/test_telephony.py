"""Telephony tests: TwiML, mu-law, VAD, fake Twilio Media Stream.

STT/TTS are mocked — NO real network, NO real keys, NO live number.
Run from the project root (needs httpx for TestClient):
    python -m tests.test_telephony
"""
import base64
import hashlib
import hmac
import math
import os
import struct
import tempfile

os.environ["VOICE_CONSOLE_DATA"] = os.path.join(
    tempfile.mkdtemp(), "calls.json")
for var in ("GROQ_API_KEY", "TWILIO_AUTH_TOKEN", "PUBLIC_BASE_URL",
            "STT_PROVIDER", "TTS_PROVIDER"):
    os.environ.pop(var, None)

from fastapi.testclient import TestClient  # noqa: E402

from app import speech, telephony  # noqa: E402
from app.main import app  # noqa: E402
from app.receptionist import GREETING  # noqa: E402

client = TestClient(app)
CHECKS = 0


def check(name, condition):
    global CHECKS
    CHECKS += 1
    print(("PASS" if condition else "FAIL"), "-", name)
    assert condition, name


def fake_utterance_mulaw(seconds_loud=0.6, seconds_silence=1.0):
    """Loud tone then silence, as 20 ms mu-law frames (Twilio-shaped)."""
    loud = [int(8000 * math.sin(2 * math.pi * 220 * i / 8000))
            for i in range(int(8000 * seconds_loud))]
    quiet = [0] * int(8000 * seconds_silence)
    pcm = struct.pack(f"<{len(loud + quiet)}h", *(loud + quiet))
    return speech.split_frames(speech.pcm16_to_mulaw(pcm))


def send_utterance(ws):
    for frame in fake_utterance_mulaw():
        ws.send_json({"event": "media", "streamSid": "MZ-test",
                      "media": {"payload":
                                base64.b64encode(frame).decode()}})


def receive_speech(ws):
    """Mock TTS returns 320 mu-law bytes = 2 media frames + 1 mark."""
    msgs = [ws.receive_json() for _ in range(3)]
    assert [m["event"] for m in msgs] == ["media", "media", "mark"], msgs
    payload = b"".join(base64.b64decode(m["media"]["payload"])
                       for m in msgs[:2])
    return payload


def main():
    # --- Greeting disclosure -------------------------------------------
    check("greeting discloses AI", "AI assistant" in GREETING)
    check("greeting discloses recording", "may be recorded" in GREETING)

    # --- mu-law round-trip (pure Python, no audioop) --------------------
    samples = [0, 100, -100, 1000, -1000, 8000, -8000, 30000, -30000]
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    mulaw = speech.pcm16_to_mulaw(pcm)
    back = speech.mulaw_to_pcm16(mulaw)
    check("mulaw encode->decode->encode is stable",
          speech.pcm16_to_mulaw(back) == mulaw)
    decoded = speech.pcm16_samples(back)
    check("mulaw round-trip keeps sign + rough magnitude",
          all((d == 0) == (s == 0) or abs(d) < 200
              for d, s in zip(decoded, samples))
          and abs(decoded[6] - samples[6]) < 600)
    check("resample 22050->8000 shrinks PCM",
          len(speech.resample_pcm16(b"\x01\x00" * 22050, 22050)) < 22050 * 2)
    check("wav wrapper has RIFF header",
          speech.pcm16_to_wav(pcm)[:4] == b"RIFF")

    # --- VAD / utterance segmentation -----------------------------------
    seg = speech.UtteranceSegmenter(silence_ms=800)
    frames = fake_utterance_mulaw()
    flushed = None
    for frame in frames:
        flushed = seg.feed_mulaw(frame) or flushed
    check("VAD flushes utterance after ~800ms silence",
          flushed is not None and len(flushed) > 8000)
    seg2 = speech.UtteranceSegmenter()
    silence_only = [seg2.feed_mulaw(f)
                    for f in fake_utterance_mulaw(0.0, 1.0)]
    check("VAD ignores pure silence", all(u is None for u in silence_only))

    # --- Provider defaults with no keys ---------------------------------
    check("STT defaults to none without Groq key",
          speech.stt_provider() == "none")
    check("transcribe degrades to None (no key, no crash)",
          speech.transcribe_pcm16(pcm) is None)
    os.environ["TTS_PROVIDER"] = "none"
    check("synthesize degrades to None when TTS off",
          speech.synthesize_mulaw("hello") is None)
    os.environ.pop("TTS_PROVIDER", None)

    # --- TwiML ------------------------------------------------------------
    os.environ["PUBLIC_BASE_URL"] = "https://example.test"
    r = client.post("/twilio/voice", data={"From": "+15550101234",
                                            "CallSid": "CA-test-1"})
    check("POST /twilio/voice returns 200 XML",
          r.status_code == 200 and "xml" in r.headers["content-type"])
    check("TwiML speaks greeting with AI + recording disclosure",
          "AI assistant" in r.text and "may be recorded" in r.text)
    check("TwiML opens wss media stream at PUBLIC_BASE_URL",
          'url="wss://example.test/twilio/media-stream"' in r.text
          and "<Connect>" in r.text and "<Stream" in r.text)
    check("TwiML passes caller number + greeting_spoken to stream",
          'name="from" value="+15550101234"' in r.text
          and 'name="greeting_spoken" value="true"' in r.text)

    # --- Signature validation (only when token configured) ---------------
    params = {"From": "+15550101234", "CallSid": "CA-test-1"}
    url = "https://example.test/twilio/voice"
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    good_sig = base64.b64encode(hmac.new(
        b"test-token", payload.encode(), hashlib.sha1).digest()).decode()
    check("signature validator accepts correct HMAC",
          telephony.validate_twilio_signature(url, params, good_sig,
                                             "test-token"))
    check("signature validator rejects wrong HMAC",
          not telephony.validate_twilio_signature(url, params, "bogus",
                                                 "test-token"))
    os.environ["TWILIO_AUTH_TOKEN"] = "test-token"
    check("webhook rejects missing signature when token set",
          client.post("/twilio/voice", data=params).status_code == 403)
    check("webhook accepts valid signature when token set",
          client.post("/twilio/voice", data=params,
                      headers={"X-Twilio-Signature": good_sig}
                      ).status_code == 200)
    os.environ.pop("TWILIO_AUTH_TOKEN", None)
    check("webhook skips validation gracefully without token",
          client.post("/twilio/voice", data=params).status_code == 200)

    # --- Health mode ------------------------------------------------------
    health = client.get("/api/health").json()
    check("health reports phone-first + browser voice test",
          health["ok"] and "phone-first" in health["mode"]
          and "browser voice test" in health["mode"])

    # --- Full fake phone call over the media stream -----------------------
    spoken = []
    caller_lines = iter([
        "Sara Khan",
        "555-010-1234",
        "Plumbing",
        "A pipe burst and the bathroom is flooding, "
        "we have a baby at home and it is not cooling, 90 degrees",
        "44 Rosewood Drive",
        "1",
        "yes",
    ])
    speech.synthesize_mulaw = lambda text: (spoken.append(text),
                                            b"\xff" * 320)[1]
    speech.transcribe_pcm16 = lambda pcm_bytes: next(caller_lines)

    with client.websocket_connect("/twilio/media-stream") as ws:
        ws.send_json({"event": "connected", "protocol": "Call",
                      "version": "1.0.0"})
        ws.send_json({"event": "start", "streamSid": "MZ-test",
                      "start": {"streamSid": "MZ-test",
                                "callSid": "CA-test-1",
                                "customParameters":
                                    {"from": "+15550101234"}}})
        greeting_audio = receive_speech(ws)
        check("start -> greeting media sent (mock TTS)",
              len(greeting_audio) == 320 and spoken[0] == GREETING)
        for _ in range(7):
            send_utterance(ws)
            receive_speech(ws)  # Riley's reply each turn
        ws.send_json({"event": "stop", "streamSid": "MZ-test",
                      "stop": {"callSid": "CA-test-1"}})

    calls = client.get("/api/calls").json()
    phone = [c for c in calls if c.get("twilio_call_sid") == "CA-test-1"]
    check("phone call landed in operator console store", len(phone) == 1)
    call = phone[0]
    check("call source is phone, caller number kept",
          call["source"] == "phone"
          and call["caller_number"] == "+15550101234")
    check("caller transcript recorded from mock STT",
          any(t["role"] == "caller" and "Sara Khan" in t["text"]
              for t in call["transcript"]))
    check("urgency flagged (flooding/baby/not cooling/90 degrees)",
          call["urgency"] == "urgent" and bool(call["urgency_reasons"]))
    check("booking captured over the phone flow",
          call["status"] == "booked"
          and bool(call["customer"]["booking_window"]))
    check("summary + next action present after stop",
          bool(call["summary"]) and bool(call["next_action"]))
    check("Riley replies were spoken via TTS each turn",
          len(spoken) == 8)  # greeting + 7 replies

    # --- Status callback ---------------------------------------------------
    r = client.post("/twilio/status",
                    data={"CallSid": "CA-test-1", "CallStatus": "completed"})
    check("status callback accepted", r.status_code == 200)
    call = client.get(f"/api/calls/{call['id']}").json()
    check("status callback keeps booked + records twilio_status",
          call["status"] == "booked"
          and call["twilio_status"] == "completed")
    check("status callback for unknown CallSid is a no-op 200",
          client.post("/twilio/status",
                      data={"CallSid": "CA-unknown",
                            "CallStatus": "completed"}).status_code == 200)

    # --- Degradation: STT + TTS unavailable --------------------------------
    speech.synthesize_mulaw = lambda text: None
    speech.transcribe_pcm16 = lambda pcm_bytes: None
    with client.websocket_connect("/twilio/media-stream") as ws:
        ws.send_json({"event": "start", "streamSid": "MZ-test-2",
                      "start": {"streamSid": "MZ-test-2",
                                "callSid": "CA-test-2",
                                "customParameters":
                                    {"from": "+15559998888",
                                     "greeting_spoken": "true"}}})
        send_utterance(ws)
        mark = ws.receive_json()  # apology attempt -> TTS down -> mark
        check("STT/TTS down: no crash, mark sent instead of audio",
              mark["event"] == "mark")
        ws.send_json({"event": "stop", "streamSid": "MZ-test-2",
                      "stop": {"callSid": "CA-test-2"}})
    calls = client.get("/api/calls").json()
    degraded = [c for c in calls if c.get("twilio_call_sid") == "CA-test-2"][0]
    check("degraded call still recorded, needs_review, honest notes",
          degraded["status"] == "needs_review"
          and any("STT was unavailable" in n
                  for n in degraded["telephony_notes"])
          and any("TTS unavailable" in n
                  for n in degraded["telephony_notes"]))
    check("degraded call still gets a summary after stop",
          bool(degraded["summary"]))
    check("no caller words invented when STT is down",
          not any(t["role"] == "caller" for t in degraded["transcript"]))

    print(f"\nAll {CHECKS} telephony checks passed.")


if __name__ == "__main__":
    main()
