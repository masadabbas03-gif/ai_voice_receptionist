"""Pluggable speech-to-text / text-to-speech for real phone calls.

Phone audio (Twilio Media Streams) is G.711 mu-law, 8 kHz, mono.
Everything here is free / open-source and optional:

- STT: Groq Whisper (``whisper-large-v3-turbo``, free tier) when
  ``GROQ_API_KEY`` is set. ``STT_PROVIDER=groq|none`` overrides;
  default is ``groq`` if a key exists, else ``none``.
- TTS: ``edge-tts`` (free, no key) when importable, or a locally
  installed Piper CLI when ``TTS_PROVIDER=piper`` and ``PIPER_MODEL``
  points at a voice model. ``TTS_PROVIDER=edge|piper|none``;
  default is ``edge`` if importable, else ``none``.

No key or package is required to import this module or run the tests:
every network / subprocess call sits behind a function that returns
``None`` on any failure instead of raising, so a call is still
recorded in the operator console even if speech is unavailable.

Note on edge-tts: it streams MP3. Converting MP3 -> 8 kHz PCM needs
``ffmpeg`` on PATH (free, https://ffmpeg.org). Without ffmpeg, edge
TTS degrades to ``None`` and the telephony layer logs it honestly
rather than pretending Riley spoke. Piper outputs raw PCM directly
and needs no ffmpeg.
"""
from __future__ import annotations

import io
import logging
import math
import os
import shutil
import struct
import subprocess
import wave

log = logging.getLogger(__name__)

SAMPLE_RATE = 8000  # Twilio Media Streams: mu-law 8 kHz mono
GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_STT_MODEL = os.environ.get("GROQ_STT_MODEL", "whisper-large-v3-turbo")
EDGE_VOICE = os.environ.get("EDGE_TTS_VOICE", "en-US-AriaNeural")


# ---------------------------------------------------------------------------
# Provider selection (read env at call time so tests can flip it)
# ---------------------------------------------------------------------------

def stt_provider() -> str:
    choice = os.environ.get("STT_PROVIDER", "").strip().lower()
    if choice in ("groq", "none"):
        return choice
    return "groq" if os.environ.get("GROQ_API_KEY", "").strip() else "none"


def tts_provider() -> str:
    choice = os.environ.get("TTS_PROVIDER", "").strip().lower()
    if choice in ("edge", "piper", "none"):
        return choice
    try:
        import edge_tts  # noqa: F401
        return "edge"
    except ImportError:
        return "none"


# ---------------------------------------------------------------------------
# G.711 mu-law <-> PCM16 (pure Python; audioop was removed in Python 3.13)
# ---------------------------------------------------------------------------

_MULAW_BIAS = 0x84  # 132
_MULAW_CLIP = 32635


def _mulaw_decode_byte(code: int) -> int:
    code = ~code & 0xFF
    sign = code & 0x80
    exponent = (code >> 4) & 0x07
    mantissa = code & 0x0F
    sample = ((mantissa << 3) + _MULAW_BIAS) << exponent
    sample -= _MULAW_BIAS
    return -sample if sign else sample


# Precomputed exact G.711 decode table (256 entries).
_DECODE_TABLE = [_mulaw_decode_byte(i) for i in range(256)]


def _mulaw_encode_sample(sample: int) -> int:
    if sample < 0:
        sign = 0x80
        sample = -sample
    else:
        sign = 0
    sample = min(sample, _MULAW_CLIP) + _MULAW_BIAS
    exponent = 7
    mask = 0x4000
    while exponent > 0 and not (sample & mask):
        exponent -= 1
        mask >>= 1
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return (~(sign | (exponent << 4) | mantissa)) & 0xFF


def mulaw_to_pcm16(data: bytes) -> bytes:
    """Decode mu-law bytes to little-endian PCM16 bytes."""
    return struct.pack(f"<{len(data)}h", *(_DECODE_TABLE[b] for b in data))


def pcm16_to_mulaw(data: bytes) -> bytes:
    """Encode little-endian PCM16 bytes to mu-law bytes."""
    count = len(data) // 2
    samples = struct.unpack(f"<{count}h", data[: count * 2])
    return bytes(_mulaw_encode_sample(s) for s in samples)


def pcm16_samples(data: bytes) -> list[int]:
    count = len(data) // 2
    return list(struct.unpack(f"<{count}h", data[: count * 2]))


def resample_pcm16(data: bytes, src_rate: int, dst_rate: int = SAMPLE_RATE) -> bytes:
    """Linear-interpolation resample of mono PCM16. Good enough for speech."""
    if src_rate == dst_rate or not data:
        return data
    samples = pcm16_samples(data)
    if not samples:
        return b""
    out_len = max(1, int(len(samples) * dst_rate / src_rate))
    ratio = src_rate / dst_rate
    out = []
    for i in range(out_len):
        pos = i * ratio
        idx = int(pos)
        frac = pos - idx
        a = samples[idx]
        b = samples[idx + 1] if idx + 1 < len(samples) else a
        out.append(int(a + (b - a) * frac))
    return struct.pack(f"<{len(out)}h", *out)


def pcm16_to_wav(data: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Wrap mono PCM16 in a WAV container (what Whisper APIs accept)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(data)
    return buf.getvalue()


def split_frames(data: bytes, frame_bytes: int = 160) -> list[bytes]:
    """Split mu-law audio into 20 ms frames (160 bytes at 8 kHz)."""
    return [data[i:i + frame_bytes] for i in range(0, len(data), frame_bytes)]


# ---------------------------------------------------------------------------
# Voice-activity detection / utterance segmentation
# ---------------------------------------------------------------------------

class UtteranceSegmenter:
    """Energy-based VAD over 8 kHz PCM16.

    Feed caller audio (mu-law or PCM16); when speech has been heard and
    then ~``silence_ms`` of quiet follows, the buffered utterance is
    returned as PCM16 bytes. Returns ``None`` while still collecting.
    A hard cap (``max_seconds``) flushes very long utterances so a
    caller who never pauses still gets transcribed.
    """

    def __init__(self, silence_ms: int = 800, threshold_rms: float = 500.0,
                 min_speech_ms: int = 200, max_seconds: float = 30.0,
                 sample_rate: int = SAMPLE_RATE):
        self.silence_ms = silence_ms
        self.threshold_rms = threshold_rms
        self.min_speech_ms = min_speech_ms
        self.max_samples = int(max_seconds * sample_rate)
        self.sample_rate = sample_rate
        self._buffer = bytearray()
        self._speech_samples = 0
        self._silence_samples = 0
        self._heard_speech = False

    @staticmethod
    def _rms(samples: list[int]) -> float:
        if not samples:
            return 0.0
        return math.sqrt(sum(s * s for s in samples) / len(samples))

    def feed_mulaw(self, data: bytes) -> bytes | None:
        return self.feed_pcm16(mulaw_to_pcm16(data))

    def feed_pcm16(self, data: bytes) -> bytes | None:
        if not data:
            return None
        samples = pcm16_samples(data)
        loud = self._rms(samples) >= self.threshold_rms
        if loud:
            self._heard_speech = True
            self._speech_samples += len(samples)
            self._silence_samples = 0
            self._buffer.extend(data)
        elif self._heard_speech:
            self._silence_samples += len(samples)
            self._buffer.extend(data)  # keep trailing pause; Whisper copes
        # else: leading silence before any speech — drop it.

        if not self._heard_speech:
            return None
        silence_needed = self.silence_ms * self.sample_rate // 1000
        min_speech = self.min_speech_ms * self.sample_rate // 1000
        buffered_samples = len(self._buffer) // 2
        if (self._silence_samples >= silence_needed
                and self._speech_samples >= min_speech):
            return self.flush()
        if buffered_samples >= self.max_samples:
            return self.flush()
        return None

    def flush(self) -> bytes | None:
        """Return any buffered speech (e.g. when the caller hangs up)."""
        if not self._heard_speech or not self._buffer:
            self._reset()
            return None
        utterance = bytes(self._buffer)
        self._reset()
        return utterance

    def _reset(self) -> None:
        self._buffer = bytearray()
        self._speech_samples = 0
        self._silence_samples = 0
        self._heard_speech = False


# ---------------------------------------------------------------------------
# Speech-to-text (Groq Whisper, free tier)
# ---------------------------------------------------------------------------

def _groq_transcribe(wav_bytes: bytes, api_key: str) -> str:
    """One Groq Whisper request. Separate function so tests can mock it."""
    import httpx  # local import: app must import without httpx installed

    resp = httpx.post(
        GROQ_STT_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        files={"file": ("utterance.wav", wav_bytes, "audio/wav")},
        data={"model": GROQ_STT_MODEL, "response_format": "json"},
        timeout=30.0,
    )
    resp.raise_for_status()
    return (resp.json().get("text") or "").strip()


def transcribe_pcm16(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> str | None:
    """Transcribe one utterance. ``None`` = STT unavailable / failed."""
    if stt_provider() != "groq":
        log.info("STT unavailable (provider=%s); utterance not transcribed",
                 stt_provider())
        return None
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        log.warning("STT_PROVIDER=groq but GROQ_API_KEY is not set")
        return None
    try:
        return _groq_transcribe(pcm16_to_wav(pcm, sample_rate), api_key) or None
    except Exception as exc:  # network, HTTP, bad JSON — never crash a call
        log.warning("Groq Whisper transcription failed: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Text-to-speech -> mu-law 8 kHz bytes ready for Twilio media messages
# ---------------------------------------------------------------------------

def _edge_tts_mp3(text: str) -> bytes:
    """Synthesize MP3 with edge-tts (free, no key). Mockable in tests."""
    import asyncio

    import edge_tts

    async def _collect() -> bytes:
        chunks = []
        communicate = edge_tts.Communicate(text, EDGE_VOICE)
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio":
                chunks.append(chunk["data"])
        return b"".join(chunks)

    return asyncio.run(_collect())


def _mp3_to_pcm16_8k(mp3: bytes) -> bytes | None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        log.warning("edge-tts produced MP3 but ffmpeg is not on PATH; "
                    "cannot convert to phone audio. Install ffmpeg (free) "
                    "or use TTS_PROVIDER=piper.")
        return None
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-i", "pipe:0",
         "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "pipe:1"],
        input=mp3, capture_output=True, timeout=30,
    )
    if proc.returncode != 0 or not proc.stdout:
        log.warning("ffmpeg MP3->PCM conversion failed: %s",
                    proc.stderr.decode("utf-8", "replace")[:300])
        return None
    return proc.stdout


def _piper_pcm16(text: str) -> tuple[bytes, int] | None:
    """Synthesize raw PCM with a local Piper CLI + voice model."""
    model = os.environ.get("PIPER_MODEL", "").strip()
    binary = os.environ.get("PIPER_BINARY", "piper").strip() or "piper"
    if not model:
        log.warning("TTS_PROVIDER=piper but PIPER_MODEL is not set")
        return None
    if not shutil.which(binary):
        log.warning("Piper binary %r not found on PATH", binary)
        return None
    proc = subprocess.run(
        [binary, "--model", model, "--output_raw"],
        input=text.encode("utf-8"), capture_output=True, timeout=30,
    )
    if proc.returncode != 0 or not proc.stdout:
        log.warning("Piper synthesis failed: %s",
                    proc.stderr.decode("utf-8", "replace")[:300])
        return None
    rate = int(os.environ.get("PIPER_SAMPLE_RATE", "22050"))
    return proc.stdout, rate


def synthesize_mulaw(text: str) -> bytes | None:
    """Speak ``text`` as mu-law 8 kHz bytes. ``None`` = TTS unavailable."""
    text = (text or "").strip()
    if not text:
        return None
    provider = tts_provider()
    try:
        if provider == "edge":
            mp3 = _edge_tts_mp3(text)
            pcm = _mp3_to_pcm16_8k(mp3) if mp3 else None
            return pcm16_to_mulaw(pcm) if pcm else None
        if provider == "piper":
            result = _piper_pcm16(text)
            if not result:
                return None
            pcm, rate = result
            return pcm16_to_mulaw(resample_pcm16(pcm, rate))
    except Exception as exc:  # missing package, network, subprocess...
        log.warning("TTS (%s) failed: %s", provider, exc)
        return None
    log.info("TTS unavailable (provider=%s); reply not spoken", provider)
    return None
