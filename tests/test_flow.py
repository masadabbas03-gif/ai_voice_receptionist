"""End-to-end test of the intake flow, using only the standard library.

Run from the project root (server must NOT need to be running — this uses
FastAPI's TestClient, which needs `httpx`: pip install httpx):
    python -m tests.test_flow
Or simply run the server and use the simulator in the browser.
"""
import os
import tempfile

# Use a throwaway data file so tests never touch demo data.
os.environ["VOICE_CONSOLE_DATA"] = os.path.join(
    tempfile.mkdtemp(), "calls.json")
os.environ.pop("GROQ_API_KEY", None)  # prove the offline fallback works

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.urgency import detect_urgency  # noqa: E402

client = TestClient(app)


def check(name, condition):
    print(("PASS" if condition else "FAIL"), "-", name)
    assert condition, name


def main():
    # Seed data + filters
    calls = client.get("/api/calls").json()
    check("5 labelled SAMPLE calls seeded",
          len(calls) == 5 and all(c["sample"] for c in calls))
    check("urgent filter finds the burst-pipe + no-heat samples",
          len(client.get("/api/calls?filter=urgent").json()) == 2)
    check("needs-review filter works",
          len(client.get("/api/calls?filter=needs_review").json()) == 3)

    # Urgency rules
    check("gas smell is urgent + safety note",
          detect_urgency("I smell gas in the kitchen")["urgency"] == "urgent"
          and "911" in detect_urgency("I smell gas")["escalation_note"])
    check("rattling AC is normal",
          detect_urgency("AC rattles a bit")["urgency"] == "normal")

    # Full simulated intake, urgent case
    call = client.post("/api/calls/start").json()
    check("greeting discloses AI",
          "AI assistant" in call["transcript"][0]["text"])
    cid = call["id"]
    for text in ["Sara Khan", "555-010-1234", "Plumbing",
                 "A pipe burst and the bathroom is flooding, we have a baby at home",
                 "44 Rosewood Drive", "1", "yes"]:
        r = client.post(f"/api/calls/{cid}/message", json={"text": text})
        assert r.status_code == 200, r.text
    final = r.json()["call"]
    check("call booked", final["status"] == "booked")
    check("urgency flagged urgent", final["urgency"] == "urgent")
    check("booking window captured", bool(final["customer"]["booking_window"]))
    check("offline rule-based summary generated",
          bool(final["summary"]) and "rule-based" in final["summary_source"])
    check("next action present", bool(final["next_action"]))

    # Mark reviewed
    r = client.post(f"/api/calls/{cid}/review", json={"reviewed": True})
    check("mark-reviewed works", r.json()["reviewed"] is True)

    # Normal case stays normal
    call2 = client.post("/api/calls/start").json()
    for text in ["Ali Raza", "5550109999", "HVAC",
                 "AC makes a rattling noise but still cools",
                 "12 Canal Road", "3", "yes"]:
        r = client.post(f"/api/calls/{call2['id']}/message",
                        json={"text": text})
    check("normal call booked + normal urgency",
          r.json()["call"]["status"] == "booked"
          and r.json()["call"]["urgency"] == "normal")

    # Regression: caller describes the problem when asked for the service,
    # and a gas smell must trigger an immediate safety reply.
    call3 = client.post("/api/calls/start").json()
    replies = []
    for text in ["Dan Whitfield", "555-016-4470",
                 "I smell gas near the water heater",
                 "310 Pine Street", "1", "yes"]:
        r = client.post(f"/api/calls/{call3['id']}/message",
                        json={"text": text})
        replies.append(r.json()["reply"])
    final3 = r.json()["call"]
    check("gas smell gets immediate safety reply",
          any("leave the house" in x for x in replies))
    check("volunteered problem not swallowed as service answer",
          final3["status"] == "booked"
          and "gas" in final3["customer"]["problem"]
          and final3["customer"]["address"] == "310 Pine Street")

    check("health endpoint", client.get("/api/health").json()["ok"] is True)
    check("console page served", "AI Receptionist" in client.get("/").text)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
