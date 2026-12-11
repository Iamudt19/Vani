import React, { useState } from "react";
import { useVoiceCall } from "./hooks/useVoiceCall";

const DEMO_UTTERANCES = [
  {
    label: "Journey 1: Book Appointment",
    lang: "en",
    text: "Hi, I want to register as a new patient and book an appointment for tomorrow.",
  },
  {
    label: "Journey 1b: Bed Hold",
    lang: "en",
    text: "Do you have a general ward bed available for admission today?",
  },
  {
    label: "Journey 2: Hinglish Reschedule",
    lang: "hi",
    text: "Namaste, mujhe Dr. Sharma ke saath kal ki appointment reschedule karni hai.",
  },
  {
    label: "Journey 3: Urgent Safety (EN)",
    lang: "en",
    text: "I am having severe chest pain and difficulty breathing right now.",
  },
];

export function App() {
  const {
    sessionId,
    status,
    mode,
    micActive,
    speaking,
    audioLevel,
    transcripts,
    smsList,
    lastLatency,
    errorMsg,
    startCall,
    endCall,
    talkToPerson,
    toggleMode,
    sendTextTurn,
    requestMockOtp,
  } = useVoiceCall();

  const [draft, setDraft] = useState("");
  const [lang, setLang] = useState<"en" | "hi">("en");
  const isLive = status === "active" || status === "connecting" || status === "escalated";

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!draft.trim() || !isLive) return;
    sendTextTurn(draft.trim(), lang);
    setDraft("");
  };

  return (
    <div className="page">
      <header className="topbar">
        <div>
          <h1>Vani — Hospital Voice Receptionist</h1>
          <p className="subtitle">Session: <code>{sessionId}</code> · Status: <strong>{status}</strong></p>
        </div>
        <div className="topbar-actions">
          <div className="mode-toggle" role="group" aria-label="Pipeline mode">
            <button
              type="button"
              className={mode === "optimized" ? "btn-pill active" : "btn-pill"}
              onClick={() => toggleMode("optimized")}
            >
              Optimized (&le;1.2s)
            </button>
            <button
              type="button"
              className={mode === "naive" ? "btn-pill active-naive" : "btn-pill"}
              onClick={() => toggleMode("naive")}
            >
              Naive Baseline
            </button>
          </div>
          {lastLatency && (
            <div className={`latency-badge ${lastLatency.clientDeltaMs <= 1200 ? "ok" : "slow"}`}>
              First audio: <strong>{lastLatency.clientDeltaMs} ms</strong> ({lastLatency.mode})
            </div>
          )}
        </div>
      </header>

      <main className="layout">
        <section className="call-panel">
          <div className="call-controls">
            {!isLive ? (
              <button type="button" className="btn-primary" onClick={() => void startCall()}>
                Start Voice Call
              </button>
            ) : (
              <button type="button" className="btn-danger" onClick={() => void endCall()}>
                End Call
              </button>
            )}
            <button
              type="button"
              className="btn-warn"
              disabled={!isLive}
              onClick={talkToPerson}
            >
              Talk to a person
            </button>
            <div className="vad-meter" title="Browser VAD speech activity">
              <span className={`vad-dot ${speaking ? "speaking" : micActive ? "ready" : ""}`} />
              <span>{speaking ? "Caller speaking (barge-in armed)" : micActive ? "Mic + VAD active" : "Mic idle"}</span>
              <div className="level-bar">
                <div className="level-fill" style={{ width: `${Math.round(audioLevel * 100)}%` }} />
              </div>
            </div>
          </div>

          {errorMsg && <div className="alert">{errorMsg}</div>}

          <div className="transcript-box">
            {transcripts.length === 0 ? (
              <p className="placeholder">Start a call and speak—or trigger a demo journey below.</p>
            ) : (
              transcripts.map((t) => (
                <div
                  key={t.id}
                  className={`msg msg-${t.role} ${t.partial ? "partial" : ""} ${t.safety ? "safety" : ""}`}
                >
                  <span className="msg-role">
                    {t.role === "user" ? "Caller" : t.role === "assistant" ? "Vani" : "System"}
                    {t.safety ? " · SAFETY" : t.filler ? " · FILLER" : t.proactive ? " · PROACTIVE" : ""}
                  </span>
                  <p>{t.text}</p>
                </div>
              ))
            )}
          </div>

          <form className="text-turn-form" onSubmit={handleSubmit}>
            <select value={lang} onChange={(e) => setLang(e.target.value as "en" | "hi")} aria-label="Language">
              <option value="en">EN</option>
              <option value="hi">HI / Hinglish</option>
            </select>
            <input
              type="text"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder={isLive ? "Type a test utterance (measures t0 -> t_audio)..." : "Start call first..."}
              disabled={!isLive}
            />
            <button type="submit" disabled={!isLive || !draft.trim()}>
              Send Turn
            </button>
          </form>

          <div className="quick-demos">
            {DEMO_UTTERANCES.map((item) => (
              <button
                key={item.label}
                type="button"
                className="btn-chip"
                disabled={!isLive}
                onClick={() => sendTextTurn(item.text, item.lang)}
              >
                {item.label}
              </button>
            ))}
          </div>
        </section>

        <aside className="phone-panel" aria-label="Mock Phone OTP Panel">
          <div className="phone-frame">
            <div className="phone-notch" />
            <div className="phone-header">
              <span>Caller Phone (Mock SMS)</span>
              <button type="button" className="btn-mini" disabled={!isLive} onClick={requestMockOtp}>
                Test OTP SMS
              </button>
            </div>
            <div className="sms-list">
              {smsList.length === 0 ? (
                <p className="sms-empty">No SMS received yet. OTP codes and booking confirmations appear here.</p>
              ) : (
                smsList.map((sms) => (
                  <div key={sms.id} className="sms-bubble">
                    <div className="sms-sender">{sms.sender}</div>
                    <div>{sms.message}</div>
                  </div>
                ))
              )}
            </div>
          </div>
        </aside>
      </main>
    </div>
  );
}
export default App;
