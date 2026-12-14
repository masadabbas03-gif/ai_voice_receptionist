"""Rule-based urgency detection for home-services calls.

Deliberately transparent: every flag carries the reason that triggered it,
so an operator can see *why* a call was marked urgent. No ML model, no
external service — this works fully offline.
"""
from __future__ import annotations

import re

# (regex, reason, safety-critical?)
_RULES: list[tuple[str, str, bool]] = [
    (r"\bgas (smell|leak)|smell(s|ing)? (of )?gas|rotten egg",
     "Possible gas leak reported", True),
    (r"\b(spark(s|ing)?|smoke|burning smell|electrical fire|fire)\b",
     "Possible electrical fire / sparking reported", True),
    (r"\b(burst pipe|pipe burst|flooding|flooded|water (is )?(pouring|gushing|everywhere)|sewage backup|sewer backup)\b",
     "Active flooding / burst pipe / sewage backup", True),
    (r"\bno heat\b|heater (is )?(out|not working|broken|dead)|furnace (is )?(out|not working|broken|dead)",
     "No heat in the home", False),
    (r"\bno (ac|a/c|air conditioning|cooling)\b|ac (is )?(out|not working|broken|dead|not cooling)|not cooling",
     "No cooling in the home", False),
    (r"\b(8[5-9]|9[0-9]|10[0-9])\s*(degrees|°|f\b)|very hot inside|extremely hot", "Extreme indoor temperature reported", False),
    (r"\bno (hot )?water\b|water heater (is )?(leaking|burst|not working)",
     "No water / water-heater failure", False),
    (r"\b(power (is )?out|no power|breaker keeps tripping|panel (is )?buzzing)\b",
     "Power outage / panel problem at the home", False),
    (r"\b(baby|infant|newborn|elderly|senior|grandmother|grandfather|pregnant|asthma|medical (device|equipment)|oxygen)\b",
     "Vulnerable person in the home (baby / elderly / medical need)", False),
    (r"\b(emergency|urgent|asap|right away|immediately)\b",
     "Caller described it as an emergency", False),
]

_SAFETY_NOTES = {
    "Possible gas leak reported":
        "SAFETY: Tell the caller to leave the house now, avoid switches/flames, "
        "and call 911 or the gas utility from outside. Do not send a tech in until cleared.",
    "Possible electrical fire / sparking reported":
        "SAFETY: Tell the caller to switch off the breaker if safe, keep clear, "
        "and call 911 if there is smoke or flame.",
    "Active flooding / burst pipe / sewage backup":
        "ESCALATE NOW: Tell the caller to shut off the main water valve if they can, "
        "then dispatch the on-call tech immediately.",
}


def detect_urgency(text: str) -> dict:
    """Return {urgency, reasons, escalation_note} for caller text so far."""
    t = (text or "").lower()
    reasons: list[str] = []
    safety = False
    for pattern, reason, is_safety in _RULES:
        if re.search(pattern, t):
            reasons.append(reason)
            safety = safety or is_safety

    vulnerable = any("Vulnerable person" in r for r in reasons)
    no_heat_or_cool = any(r.startswith(("No heat", "No cooling")) for r in reasons)
    hard_problem = [r for r in reasons
                    if not r.startswith(("Vulnerable", "Caller described"))]

    urgent = bool(
        safety
        or (no_heat_or_cool and vulnerable)
        or len(hard_problem) >= 1 and vulnerable
        or len(hard_problem) >= 2
        or (hard_problem and "Caller described it as an emergency" in reasons)
        # A single hard failure (no heat, no water, flooding...) is urgent
        # for a home-services dispatcher even without extra signals.
        or len(hard_problem) == 1
    )

    escalation = ""
    if urgent:
        notes = [_SAFETY_NOTES[r] for r in reasons if r in _SAFETY_NOTES]
        escalation = " ".join(notes) if notes else (
            "ESCALATE: Flagged urgent — operator should call the customer back "
            "first and offer the earliest available slot."
        )
    return {
        "urgency": "urgent" if urgent else "normal",
        "reasons": reasons,
        "escalation_note": escalation,
    }
