"""Call summary generation.

- If GROQ_API_KEY is set in the environment, ask Groq (free tier) for a
  short summary using only the Python standard library (urllib) — no
  extra package needed.
- If the key is missing, or the request fails for any reason, fall back
  to a deterministic rule-based summary. The app never crashes and never
  needs a key to run.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "llama-3.3-70b-versatile"


def rule_based_summary(call: dict) -> str:
    c = call.get("customer", {})
    parts = []
    who = c.get("name") or "Caller"
    service = c.get("service") or "home service"
    problem = c.get("problem") or "did not finish describing the problem"
    parts.append(f"{who} called about {service}: {problem.rstrip('.')}.")
    if c.get("address"):
        parts.append(f"Location: {c['address']}.")
    if c.get("phone"):
        parts.append(f"Callback number: {c['phone']}.")
    if call.get("urgency") == "urgent":
        reasons = "; ".join(call.get("urgency_reasons") or []) or "flagged urgent"
        parts.append(f"URGENT — {reasons}.")
    if c.get("booking_window"):
        parts.append(f"Booked window: {c['booking_window']}.")
    else:
        parts.append("No booking window confirmed yet.")
    return " ".join(parts)


def next_action(call: dict) -> str:
    c = call.get("customer", {})
    if call.get("status") == "in_progress":
        return "Call is still in progress in the simulator."
    if call.get("urgency") == "urgent" and not call.get("reviewed"):
        return "Operator: call this customer back first (urgent), confirm a tech is dispatched."
    if call.get("status") == "booked":
        return "Send confirmation, assign a tech, and arrive inside the booked window."
    if not c.get("booking_window"):
        return "Operator: call back to finish booking (no window was confirmed)."
    return "Operator: review the transcript and close the call."


def _groq_summary(call: dict, api_key: str) -> str:
    transcript = "\n".join(
        f"{t['role']}: {t['text']}" for t in call.get("transcript", [])
    )
    payload = {
        "model": os.environ.get("GROQ_MODEL", DEFAULT_MODEL),
        "temperature": 0.2,
        "messages": [
            {"role": "system",
             "content": "You summarise home-services phone calls for a dispatcher. "
                        "Write 2-3 plain sentences: who called, the problem, urgency, "
                        "and the booked window if any. Do not invent details."},
            {"role": "user", "content": transcript[:6000]},
        ],
    }
    req = urllib.request.Request(
        GROQ_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()


def make_summary(call: dict) -> tuple[str, str]:
    """Return (summary, source) where source is 'groq' or 'rule-based'."""
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if api_key:
        try:
            text = _groq_summary(call, api_key)
            if text:
                return text, "groq"
        except (urllib.error.URLError, KeyError, IndexError, ValueError, OSError):
            pass  # fall through to the offline summary — never crash
    return rule_based_summary(call), "rule-based (offline)"
