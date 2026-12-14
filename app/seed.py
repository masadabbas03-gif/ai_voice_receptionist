"""Sample calls so the console is not empty on first run.

Every record is clearly labelled SAMPLE and belongs to the fictional
company "Summit Air, Plumbing & Electric". These are invented demo
records — not real customers, not real metrics.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .receptionist import GREETING
from .summary import make_summary, next_action
from .urgency import detect_urgency


def _call(cid, hours_ago, customer, turns, status, reviewed, step="done"):
    created = datetime.now() - timedelta(hours=hours_ago)
    transcript = [{"role": "receptionist", "text": GREETING,
                   "ts": created.isoformat(timespec="seconds")}]
    for i, (role, text) in enumerate(turns):
        transcript.append({
            "role": role, "text": text,
            "ts": (created + timedelta(minutes=i + 1)).isoformat(timespec="seconds"),
        })
    caller_text = " ".join(t for r, t in turns if r == "caller")
    urg = detect_urgency(caller_text)
    call = {
        "id": cid,
        "sample": True,
        "status": status,
        "step": step,
        "reviewed": reviewed,
        "customer": customer,
        "transcript": transcript,
        "urgency": urg["urgency"],
        "urgency_reasons": urg["reasons"],
        "escalation_note": urg["escalation_note"],
        "offered_windows": [],
        "created_at": created.isoformat(timespec="seconds"),
        "updated_at": created.isoformat(timespec="seconds"),
    }
    call["summary"], call["summary_source"] = make_summary(call)
    call["next_action"] = next_action(call)
    return call


def seed_calls() -> list[dict]:
    return [
        _call(
            "sample-001", 3,
            {"name": "Maria Lopez", "phone": "(555) 014-2280",
             "service": "Plumbing",
             "problem": "A pipe burst under the kitchen sink and water is flooding the floor",
             "address": "1428 Elm Street", "booking_window": "Today, 2:00-4:00 PM"},
            [("caller", "Maria Lopez"),
             ("receptionist", "Thanks, Maria. What's the best phone number to reach you on?"),
             ("caller", "555-014-2280"),
             ("receptionist", "Got it. Is this about heating/cooling (HVAC), plumbing, electrical, or something else?"),
             ("caller", "Plumbing — a pipe burst under the kitchen sink and water is flooding the floor"),
             ("receptionist", "Understood — I've noted that. What's the address or area where the work is needed?"),
             ("caller", "1428 Elm Street"),
             ("receptionist", "Thanks. Here are the next open windows — reply with the number that works best."),
             ("caller", "1"),
             ("receptionist", "Perfect — I'll hold that window. Is that all correct?"),
             ("caller", "Yes"),
             ("receptionist", "You're booked. Because this looks urgent, I've flagged it for our team to call you back right away.")],
            status="booked", reviewed=False,
        ),
        _call(
            "sample-002", 6,
            {"name": "James Carter", "phone": "(555) 019-7731",
             "service": "HVAC",
             "problem": "No heat since last night and my elderly mother lives with us",
             "address": "87 Willow Court", "booking_window": "Today, 4:00-6:00 PM"},
            [("caller", "James Carter"),
             ("receptionist", "Thanks, James. What's the best phone number to reach you on?"),
             ("caller", "555 019 7731"),
             ("receptionist", "Got it. Is this about heating/cooling (HVAC), plumbing, electrical, or something else?"),
             ("caller", "HVAC. No heat since last night and my elderly mother lives with us, it's freezing."),
             ("receptionist", "Understood — I've noted that. What's the address or area where the work is needed?"),
             ("caller", "87 Willow Court"),
             ("receptionist", "Thanks. Here are the next open windows — reply with the number that works best."),
             ("caller", "2"),
             ("receptionist", "Perfect — I'll hold that window. Is that all correct?"),
             ("caller", "Yes, correct"),
             ("receptionist", "You're booked. Because this looks urgent, I've flagged it for our team to call you back right away.")],
            status="booked", reviewed=False,
        ),
        _call(
            "sample-003", 26,
            {"name": "Priya Nair", "phone": "(555) 011-9042",
             "service": "Electrical",
             "problem": "Kitchen lights flicker when the microwave runs, breaker tripped twice this week",
             "address": "220 Birchwood Avenue", "booking_window": "Tomorrow, 8:00-10:00 AM"},
            [("caller", "Priya Nair"),
             ("receptionist", "Thanks, Priya. What's the best phone number to reach you on?"),
             ("caller", "555-011-9042"),
             ("receptionist", "Got it. Is this about heating/cooling (HVAC), plumbing, electrical, or something else?"),
             ("caller", "Electrical. Kitchen lights flicker when the microwave runs, breaker tripped twice this week."),
             ("receptionist", "Understood — I've noted that. What's the address or area where the work is needed?"),
             ("caller", "220 Birchwood Avenue"),
             ("receptionist", "Thanks. Here are the next open windows — reply with the number that works best."),
             ("caller", "3"),
             ("receptionist", "Perfect — I'll hold that window. Is that all correct?"),
             ("caller", "Yes"),
             ("receptionist", "You're booked. A human on our team will review this call and confirm by phone.")],
            status="booked", reviewed=True,
        ),
        _call(
            "sample-004", 30,
            {"name": "Tom Becker", "phone": "(555) 017-3315",
             "service": "HVAC",
             "problem": "AC is cooling but making a rattling noise, want it checked before summer",
             "address": "9 Cedar Lane", "booking_window": "Tomorrow, 10:00 AM-12:00 PM"},
            [("caller", "Tom Becker"),
             ("receptionist", "Thanks, Tom. What's the best phone number to reach you on?"),
             ("caller", "5550173315"),
             ("receptionist", "Got it. Is this about heating/cooling (HVAC), plumbing, electrical, or something else?"),
             ("caller", "HVAC — the AC is cooling but making a rattling noise, want it checked before summer."),
             ("receptionist", "Understood — I've noted that. What's the address or area where the work is needed?"),
             ("caller", "9 Cedar Lane"),
             ("receptionist", "Thanks. Here are the next open windows — reply with the number that works best."),
             ("caller", "4"),
             ("receptionist", "Perfect — I'll hold that window. Is that all correct?"),
             ("caller", "Yes"),
             ("receptionist", "You're booked. A human on our team will review this call and confirm by phone.")],
            status="booked", reviewed=True,
        ),
        _call(
            "sample-005", 2,
            {"name": "Angela Ruiz", "phone": "(555) 013-6608",
             "service": "Plumbing",
             "problem": "Slow drain in the bathroom and a drip under the vanity",
             "address": "", "booking_window": ""},
            [("caller", "Angela Ruiz"),
             ("receptionist", "Thanks, Angela. What's the best phone number to reach you on?"),
             ("caller", "555-013-6608"),
             ("receptionist", "Got it. Is this about heating/cooling (HVAC), plumbing, electrical, or something else?"),
             ("caller", "Plumbing, slow drain in the bathroom and a drip under the vanity."),
             ("receptionist", "Understood — I've noted that. What's the address or area where the work is needed?"),
             ("caller", "(caller hung up — simulated)")],
            status="needs_review", reviewed=False, step="address",
        ),
    ]
