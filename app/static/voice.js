/* Browser voice test for Riley — TEST MODE ONLY.
 *
 * The product is real phone calls: customers dial the business number
 * and Twilio streams the audio to /twilio/media-stream. This file is
 * only so Assad can talk to Riley from his own browser while testing.
 * It uses the Web Speech API (mic in, speechSynthesis out) and the
 * existing console API (POST /api/calls/start, POST /api/calls/{id}/message).
 * Self-contained: injects its UI into #voice-test-slot, depends on no
 * app.js internals, exposes window.RileyVoice.
 */
(function () {
  "use strict";

  var LABEL = "Browser voice test — for testing only; " +
    "customers call the business phone number";

  var Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  var state = {
    callId: null,
    active: false,      // a test call is running
    listening: false,
    speaking: false,
    autoListen: true,
    recognition: null,
  };
  var els = {};

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }

  function setStatus(text) {
    if (els.status) els.status.textContent = text;
  }

  function addLine(who, text) {
    if (!els.log) return;
    var line = el("p", "rv-line");
    var name = el("span", "rv-who", who + ": ");
    line.appendChild(name);
    line.appendChild(document.createTextNode(text));
    els.log.appendChild(line);
    els.log.scrollTop = els.log.scrollHeight;
  }

  function notifyConsole(call) {
    // Let the operator console refresh if it wants to; harmless if not.
    document.dispatchEvent(new CustomEvent("riley-voice-call-updated", {
      detail: { call: call },
    }));
  }

  /* Riley's replies can contain a numbered window list; read it in a
   * way that makes sense aloud ("option 1, ..."). */
  function speakable(text) {
    return text.replace(/^\s*(\d)\.\s*/gm, "Option $1: ");
  }

  function speak(text, thenListen) {
    addLine("Riley (AI)", text);
    if (!("speechSynthesis" in window)) {
      setStatus("Speech output is not supported in this browser — " +
        "Riley's reply is shown above. You can still type below.");
      if (thenListen) maybeListen();
      return;
    }
    window.speechSynthesis.cancel();
    var utter = new SpeechSynthesisUtterance(speakable(text));
    utter.rate = 1.0;
    state.speaking = true;
    utter.onend = utter.onerror = function () {
      state.speaking = false;
      if (thenListen) maybeListen();
    };
    window.speechSynthesis.speak(utter);
  }

  function maybeListen() {
    if (state.active && state.autoListen && !state.speaking) listen();
  }

  function listen() {
    if (!Recognition || state.listening || state.speaking) return;
    var rec = new Recognition();
    rec.lang = "en-US";
    rec.interimResults = false;
    rec.maxAlternatives = 1;
    state.recognition = rec;
    state.listening = true;
    setStatus("Listening… speak now (Riley answers after you pause).");
    if (els.micBtn) els.micBtn.textContent = "Listening… tap to stop mic";

    rec.onresult = function (event) {
      var text = event.results[0][0].transcript.trim();
      if (text) sendText(text);
    };
    rec.onerror = function (event) {
      state.listening = false;
      if (els.micBtn) els.micBtn.textContent = "Talk";
      if (event.error === "not-allowed" || event.error === "service-not-allowed") {
        setStatus("Microphone permission was denied. Allow the mic in " +
          "your browser (address-bar icon), or type your reply below.");
      } else if (event.error === "no-speech") {
        setStatus("I didn't hear anything. Tap Talk and try again, " +
          "or type below.");
      } else {
        setStatus("Voice input error (" + event.error + "). " +
          "You can type your reply below instead.");
      }
    };
    rec.onend = function () {
      state.listening = false;
      if (els.micBtn) els.micBtn.textContent = "Talk";
    };
    try {
      rec.start();
    } catch (err) {
      state.listening = false;
      setStatus("Could not start the microphone. Type your reply below.");
    }
  }

  function stopListening() {
    if (state.recognition && state.listening) {
      try { state.recognition.stop(); } catch (err) { /* already stopped */ }
    }
    state.listening = false;
  }

  function sendText(text) {
    if (!state.callId) {
      setStatus("Start the voice test first.");
      return Promise.resolve(null);
    }
    addLine("You", text);
    setStatus("Riley is thinking…");
    return fetch("/api/calls/" + state.callId + "/message", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: text }),
    })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (data) {
        notifyConsole(data.call);
        var done = data.call && data.call.step === "done";
        speak(data.reply, !done);
        if (done) {
          state.active = false;
          setStatus("Test call finished — it is in the operator console " +
            "above (status: " + data.call.status + "). Start again any time.");
          if (els.startBtn) els.startBtn.textContent = "Start voice test";
        } else {
          setStatus("Your turn — talk or type.");
        }
        return data;
      })
      .catch(function (err) {
        setStatus("Could not reach the server (" + err.message + "). " +
          "Is uvicorn still running?");
        return null;
      });
  }

  function start() {
    stopListening();
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    setStatus("Starting test call…");
    return fetch("/api/calls/start", { method: "POST" })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (call) {
        state.callId = call.id;
        state.active = true;
        if (els.log) els.log.innerHTML = "";
        if (els.startBtn) els.startBtn.textContent = "Restart voice test";
        notifyConsole(call);
        var greeting = call.transcript && call.transcript[0]
          ? call.transcript[0].text : "";
        speak(greeting, true);
        if (!Recognition) {
          setStatus("Voice input is not supported in this browser " +
            "(use Chrome for mic input). Type your replies below — " +
            "Riley will still speak hers.");
        } else {
          setStatus("Test call live. Answer Riley by voice or typing.");
        }
        return call;
      })
      .catch(function (err) {
        setStatus("Could not start (" + err.message + "). " +
          "Is uvicorn still running?");
        return null;
      });
  }

  function stop() {
    state.active = false;
    stopListening();
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    state.speaking = false;
    setStatus("Voice test stopped. The call stays in the operator console.");
    if (els.startBtn) els.startBtn.textContent = "Start voice test";
  }

  function inject() {
    var slot = document.getElementById("voice-test-slot");
    if (!slot || slot.dataset.rileyVoice) return false;
    slot.dataset.rileyVoice = "1";

    var style = el("style");
    style.textContent =
      ".rv-box{border:1px solid currentColor;border-radius:10px;" +
      "padding:14px;margin:14px 0;opacity:.98}" +
      ".rv-label{font-weight:600;margin:0 0 4px}" +
      ".rv-hint{font-size:.9em;opacity:.75;margin:0 0 10px}" +
      ".rv-row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}" +
      ".rv-row button{cursor:pointer;padding:8px 14px;border-radius:8px}" +
      ".rv-row input[type=text]{flex:1;min-width:180px;padding:8px;" +
      "border-radius:8px}" +
      ".rv-status{font-size:.9em;opacity:.85;margin:10px 0 0}" +
      ".rv-log{max-height:220px;overflow-y:auto;margin-top:10px}" +
      ".rv-line{margin:4px 0}.rv-who{font-weight:600}";
    slot.appendChild(style);

    var box = el("section", "rv-box");
    box.setAttribute("aria-label", LABEL);
    box.appendChild(el("p", "rv-label", LABEL));
    box.appendChild(el("p", "rv-hint",
      "Talk to Riley here to test her. Real customers never see this " +
      "page — they dial the business number and Riley answers the phone."));

    var row = el("div", "rv-row");
    els.startBtn = el("button", "", "Start voice test");
    els.startBtn.type = "button";
    els.startBtn.addEventListener("click", start);
    row.appendChild(els.startBtn);

    els.micBtn = el("button", "", "Talk");
    els.micBtn.type = "button";
    els.micBtn.addEventListener("click", function () {
      if (!state.callId) { start(); return; }
      if (state.listening) stopListening(); else listen();
    });
    row.appendChild(els.micBtn);

    var stopBtn = el("button", "", "Stop");
    stopBtn.type = "button";
    stopBtn.addEventListener("click", stop);
    row.appendChild(stopBtn);

    var autoLabel = el("label", "");
    var auto = document.createElement("input");
    auto.type = "checkbox";
    auto.checked = true;
    auto.addEventListener("change", function () {
      state.autoListen = auto.checked;
    });
    autoLabel.appendChild(auto);
    autoLabel.appendChild(document.createTextNode(" Auto-listen after Riley speaks"));
    row.appendChild(autoLabel);
    box.appendChild(row);

    var typeRow = el("div", "rv-row");
    typeRow.style.marginTop = "8px";
    els.input = document.createElement("input");
    els.input.type = "text";
    els.input.placeholder = "…or type what the caller would say";
    els.input.setAttribute("aria-label", "Type a caller reply");
    var sendBtn = el("button", "", "Send");
    sendBtn.type = "button";
    function sendTyped() {
      var text = els.input.value.trim();
      if (!text) return;
      els.input.value = "";
      if (!state.callId) {
        start().then(function () { sendText(text); });
      } else {
        sendText(text);
      }
    }
    sendBtn.addEventListener("click", sendTyped);
    els.input.addEventListener("keydown", function (e) {
      if (e.key === "Enter") sendTyped();
    });
    typeRow.appendChild(els.input);
    typeRow.appendChild(sendBtn);
    box.appendChild(typeRow);

    els.status = el("p", "rv-status",
      Recognition
        ? "Ready. Start the test, allow the microphone, and answer Riley."
        : "Voice input is not supported in this browser (use Chrome " +
          "for mic input). You can still start and type replies.");
    box.appendChild(els.status);

    els.log = el("div", "rv-log");
    box.appendChild(els.log);

    slot.appendChild(box);
    return true;
  }

  window.RileyVoice = {
    start: start,
    stop: stop,
    listen: listen,
    sendText: sendText,
    speak: speak,
    inject: inject,
    state: state,
    label: LABEL,
    speechInputSupported: !!Recognition,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", inject);
  } else {
    inject();
  }
})();
