"""The AI receptionist: a small, explicit state machine.

Inbound answering only. The receptionist ("Riley") discloses in the first
message that she is an AI assistant and that the call may be recorded.
This state machine is transport-agnostic: real phone calls reach it via
Twilio Media Streams (app/telephony.py + app/speech.py), and the browser
voice test reaches it via the /api/calls endpoints. Neither changes this
logic.

Steps: name -> phone -> service -> problem -> address -> window -> confirm
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

COMPANY = "Summit Air, Plumbing & Electric"
AGENT_NAME = "Riley"

GREETING = (
    f"Thanks for calling {COMPANY}. I'm {AGENT_NAME}, an AI assistant — "
    "I can take your details and book a visit, and a human on our team "
    "reviews every call. This call may be recorded for quality and "
    "booking confirmation. To start, what's your name?"
)

SERVICE_KEYWORDS = {
    # Plumbing first so "water heater" is not swallowed by HVAC's "heater".
    "Plumbing": ["pipe", "leak", "drain", "toilet", "water heater", "faucet",
                 "sewer", "sewage", "plumbing", "sink", "flooding", "flood"],
    "HVAC": ["ac", "a/c", "air conditioning", "furnace", "heater", "heating",
             "heat pump", "thermostat", "hvac", "cooling", "no heat"],
    "Electrical": ["electric", "breaker", "panel", "outlet", "wiring",
                   "lights flicker", "sparking", "power out", "no power"],
}


def booking_windows(now: datetime | None = None) -> list[str]:
    now = now or datetime.now()
    today = now.strftime("%A %b %d")
    tomorrow = (now + timedelta(days=1)).strftime("%A %b %d")
    return [
        f"Today ({today}), 2:00-4:00 PM",
        f"Today ({today}), 4:00-6:00 PM",
        f"Tomorrow ({tomorrow}), 8:00-10:00 AM",
        f"Tomorrow ({tomorrow}), 10:00 AM-12:00 PM",
    ]


def detect_service(text: str) -> str | None:
    t = f" {(text or '').lower()} "
    for service, words in SERVICE_KEYWORDS.items():
        if any(w in t for w in words):
            return service
    return None


def _clean_name(text: str) -> str:
    name = re.sub(r"^(my name is|i am|i'm|this is|it's)\s+", "",
                  text.strip(), flags=re.I)
    return name.strip(" .").title()


def _valid_phone(text: str) -> str | None:
    digits = re.sub(r"\D", "", text)
    if len(digits) < 7:
        return None
    return text.strip()


_SAFETY_REPLIES = [
    (r"gas (smell|leak)|smell(s|ing)? (of )?gas|rotten egg",
     "IMPORTANT: if you smell gas, please leave the house now, don't touch "
     "any switches or flames, and call 911 or your gas utility from outside. "
     "I'll flag this for our team as urgent. "),
    (r"\b(sparking|smoke|burning smell|electrical fire)\b",
     "IMPORTANT: if it's safe, switch off that breaker and keep clear; "
     "call 911 if there's smoke or flame. I'll flag this as urgent. "),
]


def handle_turn(call: dict, text: str) -> str:
    """Public entry: run the state machine, prepending a safety warning
    the first time a gas/fire hazard is mentioned."""
    reply = _handle_turn(call, text)
    if not call.get("safety_notice_given"):
        for pattern, warning in _SAFETY_REPLIES:
            if re.search(pattern, text.lower()):
                call["safety_notice_given"] = True
                return warning + reply
    return reply


def _handle_turn(call: dict, text: str) -> str:
    """Advance the call by one caller message; return Riley's reply.

    Mutates `call` (customer fields + step). Caller transcript and urgency
    are handled by the caller of this function.
    """
    c = call["customer"]
    step = call.get("step", "name")
    text = text.strip()

    # If the caller volunteers the problem early, remember the service guess.
    if not c.get("service"):
        guessed = detect_service(text)
        if guessed and step not in ("service",):
            c["_service_guess"] = guessed

    if step == "name":
        name = _clean_name(text)
        if len(name) < 2:
            return "Sorry, I didn't catch that — could you tell me your name?"
        c["name"] = name
        call["step"] = "phone"
        return (f"Thanks, {name.split()[0]}. What's the best phone number "
                "to reach you on?")

    if step == "phone":
        phone = _valid_phone(text)
        if not phone:
            return ("That number looks too short — could you give me the full "
                    "phone number, including area code?")
        c["phone"] = phone
        guess = c.pop("_service_guess", None)
        if guess:
            c["service"] = guess
            call["step"] = "problem"
            return (f"Got it. Sounds like this is a {guess} issue — "
                    "can you describe what's happening?")
        call["step"] = "service"
        return ("Got it. Is this about heating/cooling (HVAC), plumbing, "
                "electrical, or something else?")

    if step == "service":
        service = detect_service(text)
        if not service:
            if "other" in text.lower():
                service = "Other"
            else:
                return ("Just so I book the right tech — is it HVAC, plumbing, "
                        "electrical, or other?")
        c["service"] = service
        # Caller described the actual problem instead of just naming a
        # service ("I smell gas near the water heater") — don't swallow it.
        if len(text.split()) >= 5:
            c["problem"] = text
            call["step"] = "address"
            return ("Understood — I've noted that. What's the address or area "
                    "where the work is needed?")
        call["step"] = "problem"
        return "Thanks. Can you describe the problem in your own words?"

    if step == "problem":
        if len(text) < 4:
            return "Could you tell me a little more about what's happening?"
        c["problem"] = text
        call["step"] = "address"
        return ("Understood — I've noted that. What's the address or area "
                "where the work is needed?")

    if step == "address":
        if len(text) < 3:
            return "Could you give me the street address or neighbourhood?"
        c["address"] = text
        call["step"] = "window"
        windows = booking_windows()
        call["offered_windows"] = windows
        listing = "\n".join(f"{i}. {w}" for i, w in enumerate(windows, 1))
        return ("Thanks. Here are the next open windows — reply with the "
                f"number that works best:\n{listing}")

    if step == "window":
        windows = call.get("offered_windows") or booking_windows()
        chosen = None
        m = re.search(r"\b([1-4])\b", text)
        if m:
            chosen = windows[int(m.group(1)) - 1]
        else:
            for w in windows:
                if w.lower() in text.lower():
                    chosen = w
                    break
        if not chosen:
            listing = "\n".join(f"{i}. {w}" for i, w in enumerate(windows, 1))
            return f"Please reply with 1, 2, 3 or 4:\n{listing}"
        c["booking_window"] = chosen
        call["step"] = "confirm"
        return (f"Perfect — I'll hold {chosen}. Quick check: {c.get('name')}, "
                f"{c.get('service')} at {c.get('address')}, callback "
                f"{c.get('phone')}. Is that all correct? (yes / no)")

    if step == "confirm":
        if re.search(r"\b(no|wrong|incorrect|change)\b", text.lower()):
            call["step"] = "window"
            windows = call.get("offered_windows") or booking_windows()
            listing = "\n".join(f"{i}. {w}" for i, w in enumerate(windows, 1))
            return ("No problem — let's pick a different window. Reply with "
                    f"the number:\n{listing}")
        call["step"] = "done"
        call["status"] = "booked"
        urgent_note = (
            " Because this looks urgent, I've flagged it for our team to "
            "call you back right away." if call.get("urgency") == "urgent" else ""
        )
        return (f"You're booked for {c.get('booking_window')}. A human on our "
                f"team will review this call and confirm by phone.{urgent_note} "
                "Thanks for calling — is there anything else?")

    # step == done (or anything unexpected)
    return ("Thanks — I've added that note for our team. A human will review "
            "this call and follow up. Goodbye for now!")
