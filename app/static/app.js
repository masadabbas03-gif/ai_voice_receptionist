"use strict";
/* Riley AI Receptionist — Operator Console
   API: /api/stats, /api/calls?filter=, /api/calls/{id},
        POST /api/calls/start, /{id}/message, /{id}/review, /{id}/summary
   Voice test UI (voice.js) injects into #voice-test-slot separately. */

const $ = (id) => document.getElementById(id);

/* Honest estimate only: booked jobs x sample average job value.
   Labelled as an estimate everywhere it is shown — never real revenue. */
const SAMPLE_AVG_JOB_VALUE = 485;

let currentFilter = "all";
let selectedId = null;
let simCallId = null;
let sending = false;

const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, options) {
  const res = await fetch(path, options);
  if (!res.ok) throw new Error(`${path} -> ${res.status}`);
  return res.json();
}

/* Source badge, defensive: sample data, real phone calls (source="phone"
   when the telephony layer provides it), otherwise a test/simulator call. */
function sourceBadge(call) {
  if (call.sample) return '<span class="badge sample">SAMPLE</span>';
  const src = String(call.source || "").toLowerCase();
  if (src === "phone" || src === "telephony" || src === "twilio" || src === "inbound")
    return '<span class="badge phone">PHONE</span>';
  if (src && !/(test|simulator|browser)/.test(src))
    return `<span class="badge test">${esc(src.toUpperCase())}</span>`;
  return '<span class="badge test">TEST</span>';
}

function badges(call) {
  const urgency = String(call.urgency || "normal").toLowerCase();
  const status = String(call.status || "in_progress").toLowerCase();
  let html = sourceBadge(call);
  html += `<span class="badge ${esc(urgency)}">${esc(urgency.toUpperCase())}</span>`;
  html += `<span class="badge ${esc(status)}">${esc(status.replace(/_/g, " ").toUpperCase())}</span>`;
  if (call.reviewed) html += '<span class="badge reviewed">REVIEWED</span>';
  return html;
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString([], {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
  });
}

function fmtClock(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

/* Caller number may arrive under several names from a telephony layer. */
function callerNumber(call) {
  return call.caller_number || call.caller_phone || call.from_number ||
         call.from || (call.customer && call.customer.phone) || "";
}

/* ---------------- KPI header ---------------- */
async function loadStats() {
  const s = await api("/api/stats");
  const booked = Number(s.booked) || 0;
  const estValue = booked * SAMPLE_AVG_JOB_VALUE;
  $("stats").innerHTML = [
    { cls: "answered", n: s.total ?? 0, label: "Answered", sub: "calls Riley picked up" },
    { cls: "booked", n: booked, label: "Booked", sub: "jobs on the calendar" },
    { cls: "urgent", n: s.urgent ?? 0, label: "Urgent", sub: "flagged for a human" },
    { cls: "review", n: s.needs_review ?? 0, label: "Needs review", sub: "waiting on the operator" },
    {
      cls: "value",
      n: "$" + estValue.toLocaleString("en-US"),
      label: "Est. value recovered",
      sub: `estimate only · booked × sample avg job $${SAMPLE_AVG_JOB_VALUE}`,
    },
  ].map((k) => `
    <div class="stat ${k.cls}">
      <b>${esc(k.n)}</b>
      <span class="stat-label">${esc(k.label)}</span>
      <span class="stat-sub">${esc(k.sub)}</span>
    </div>`).join("");
}

/* ---------------- Call queue ---------------- */
async function loadCalls() {
  const calls = await api(`/api/calls?filter=${encodeURIComponent(currentFilter)}`);
  $("call-list").innerHTML = calls.length ? calls.map((c) => {
    const cust = c.customer || {};
    const urgent = String(c.urgency || "").toLowerCase() === "urgent";
    return `
    <li data-id="${esc(c.id)}" tabindex="0" role="button"
        aria-pressed="${c.id === selectedId}"
        aria-label="Open call from ${esc(cust.name || "unknown caller")}"
        class="${c.id === selectedId ? "selected" : ""}${urgent ? " is-urgent" : ""}">
      <div class="call-top">
        <span class="call-name">${esc(cust.name || "Unknown caller")}</span>
        <span class="call-time">${esc(fmtTime(c.created_at))}</span>
      </div>
      <div class="call-badges">${badges(c)}</div>
      <div class="call-meta"><span class="svc">${esc(cust.service || "Service not captured yet")}</span>
        · ${esc(cust.booking_window || "no booking window yet")}</div>
      ${cust.problem ? `<div class="call-problem">${esc(cust.problem)}</div>` : ""}
    </li>`;
  }).join("")
    : '<li class="empty">No calls in this filter yet. Real phone calls and test calls will appear here.</li>';

  document.querySelectorAll("#call-list li[data-id]").forEach((li) => {
    li.addEventListener("click", () => showDetail(li.dataset.id));
    li.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        showDetail(li.dataset.id);
      }
    });
  });
}

/* ---------------- Inspector ---------------- */
async function showDetail(id) {
  selectedId = id;
  let c;
  try {
    c = await api(`/api/calls/${encodeURIComponent(id)}`);
  } catch (err) {
    $("detail").innerHTML =
      `<div class="empty-state"><h2>Call inspector</h2>
       <p class="error-note">Could not load this call (${esc(err.message)}). Try selecting it again.</p></div>`;
    return;
  }
  const cust = c.customer || {};
  const reasons = Array.isArray(c.urgency_reasons) ? c.urgency_reasons : [];
  const transcript = Array.isArray(c.transcript) ? c.transcript : [];
  const booked = String(c.status || "").toLowerCase() === "booked" || Boolean(cust.booking_window);
  const phone = callerNumber(c);

  $("detail").innerHTML = `
    <div class="detail-head">
      <div>
        <h2>${esc(cust.name || "Unknown caller")}</h2>
        <div class="detail-badges">${badges(c)}</div>
      </div>
      <div class="detail-time">${c.created_at ? `Call started<br>${esc(fmtTime(c.created_at))}` : ""}</div>
    </div>

    ${c.escalation_note
      ? `<div class="alert" role="alert"><strong>Escalation:</strong> ${esc(c.escalation_note)}</div>` : ""}

    <div class="booking-card${booked ? "" : " pending"}">
      <div class="bk-label">${booked ? "Booking" : "Booking — not confirmed yet"}</div>
      <div class="bk-value">${esc(cust.booking_window || "No window confirmed")}</div>
      <div class="bk-sub">${esc(cust.service || "Service not captured yet")}${cust.address ? ` · ${esc(cust.address)}` : ""}</div>
    </div>

    <h3>Customer</h3>
    <dl class="kv">
      <dt>Phone</dt><dd>${esc(phone || "—")}</dd>
      <dt>Service</dt><dd>${esc(cust.service || "—")}</dd>
      <dt>Problem</dt><dd>${esc(cust.problem || "—")}</dd>
      <dt>Address / area</dt><dd>${esc(cust.address || "—")}</dd>
      <dt>Booking window</dt><dd>${esc(cust.booking_window || "Not confirmed")}</dd>
      <dt>Urgency</dt><dd>${esc(String(c.urgency || "normal").toUpperCase())}</dd>
      <dt>Urgency reasons</dt><dd>${reasons.length
        ? `<ul>${reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>`
        : "None recorded"}</dd>
      <dt>Reviewed by human</dt><dd>${c.reviewed ? "Yes" : "No"}</dd>
    </dl>

    ${c.next_action
      ? `<div class="next-action"><strong>Next action:</strong> ${esc(c.next_action)}</div>` : ""}

    <h3>AI summary <span class="summary-source">(${esc(c.summary_source || "pending")})</span></h3>
    <div class="summary">${esc(c.summary || "Summary appears once the call is booked or finished.")}</div>

    <h3>Transcript</h3>
    <div class="transcript">${transcript.length ? transcript.map((t) => `
      <div class="bubble ${t.role === "caller" ? "caller" : "receptionist"}">
        <span class="who">${t.role === "caller" ? "Caller" : "Riley (AI)"}${t.ts ? `<span class="ts">${esc(fmtClock(t.ts))}</span>` : ""}</span>${esc(t.text)}
      </div>`).join("") : '<p class="hint">No transcript recorded for this call yet.</p>'}
    </div>

    <div class="actions">
      <button type="button" id="mark-reviewed" class="${c.reviewed ? "btn-ghost" : "btn-primary"}">${c.reviewed ? "Mark not reviewed" : "Mark reviewed"}</button>
      <button type="button" id="regen-summary">Regenerate summary</button>
    </div>
    <div id="detail-error"></div>`;

  $("mark-reviewed").addEventListener("click", async (e) => {
    e.currentTarget.disabled = true;
    try {
      await api(`/api/calls/${encodeURIComponent(id)}/review`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reviewed: !c.reviewed }),
      });
      await refresh();
      await showDetail(id);
    } catch (err) {
      $("detail-error").innerHTML =
        `<p class="error-note">Could not update review status (${esc(err.message)}).</p>`;
      e.currentTarget.disabled = false;
    }
  });

  $("regen-summary").addEventListener("click", async (e) => {
    e.currentTarget.disabled = true;
    e.currentTarget.textContent = "Regenerating…";
    try {
      await api(`/api/calls/${encodeURIComponent(id)}/summary`, { method: "POST" });
      await showDetail(id);
    } catch (err) {
      $("detail-error").innerHTML =
        `<p class="error-note">Could not regenerate the summary (${esc(err.message)}).</p>`;
      e.currentTarget.disabled = false;
      e.currentTarget.textContent = "Regenerate summary";
    }
  });

  loadCalls().catch(() => {});
}

/* ---------------- Test simulator (text) ---------------- */
function addBubble(role, text) {
  const div = document.createElement("div");
  div.className = `bubble ${role === "caller" ? "caller" : "receptionist"}`;
  const who = document.createElement("span");
  who.className = "who";
  who.textContent = role === "caller" ? "Caller (you, testing)" : "Riley (AI)";
  div.appendChild(who);
  div.appendChild(document.createTextNode(text));
  $("chat").appendChild(div);
  $("chat").scrollTop = $("chat").scrollHeight;
}

$("start-call").addEventListener("click", async (e) => {
  e.currentTarget.disabled = true;
  try {
    const call = await api("/api/calls/start", { method: "POST" });
    simCallId = call.id;
    $("chat").innerHTML = "";
    (call.transcript || []).forEach((t) => addBubble(t.role, t.text));
    $("chat-text").disabled = false;
    $("send").disabled = false;
    $("chat-text").focus();
    await refresh();
    await showDetail(call.id);
  } catch (err) {
    $("chat").innerHTML =
      `<p class="error-note">Could not start a test call (${esc(err.message)}). Is the server running?</p>`;
  } finally {
    e.currentTarget.disabled = false;
  }
});

async function sendMessage() {
  const text = $("chat-text").value.trim();
  if (!text || !simCallId || sending) return;
  sending = true;
  $("send").disabled = true;
  $("chat-text").value = "";
  addBubble("caller", text);
  try {
    const { reply, call } = await api(`/api/calls/${encodeURIComponent(simCallId)}/message`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    addBubble("receptionist", reply);
    await refresh();
    if (call && call.id) await showDetail(call.id);
  } catch (err) {
    addBubble("receptionist", `Test call error: ${err.message}. Please try sending again.`);
  } finally {
    sending = false;
    $("send").disabled = false;
    $("chat-text").focus();
  }
}
$("send").addEventListener("click", sendMessage);
$("chat-text").addEventListener("keydown", (e) => { if (e.key === "Enter") sendMessage(); });

/* ---------------- Filters ---------------- */
$("filters").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-filter]");
  if (!btn) return;
  currentFilter = btn.dataset.filter;
  document.querySelectorAll("#filters button").forEach((b) => {
    const on = b === btn;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", String(on));
  });
  loadCalls().catch((err) => {
    $("call-list").innerHTML =
      `<li class="empty">Could not load calls (${esc(err.message)}).</li>`;
  });
});

/* Exposed so voice.js (test voice UI) can refresh the console after a
   voice test call creates/updates a call, without duplicating fetch logic. */
window.RileyConsole = { refresh, showDetail, loadCalls, loadStats };

async function refresh() { await Promise.all([loadStats(), loadCalls()]); }
refresh().catch((err) => {
  $("stats").innerHTML =
    `<p class="error-note">Could not load the console (${esc(err.message)}). Is the server running?</p>`;
  $("call-list").innerHTML = '<li class="empty">Calls unavailable — server not reachable.</li>';
});
