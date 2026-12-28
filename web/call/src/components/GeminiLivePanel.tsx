import React, { useEffect, useRef, useState } from "react";
import { useGeminiLiveCall } from "../hooks/useGeminiLiveCall";

interface Props {
  onSwitchStandard: () => void;
}

export function GeminiLivePanel({ onSwitchStandard }: Props) {
  const {
    status,
    lang,
    setLang,
    micMuted,
    speakerMuted,
    speaking,
    playing,
    waiting,
    connectionNote,
    errorMsg,
    transcripts,
    uiMeta,
    startCall,
    endCall,
    toggleMicMute,
    toggleSpeakerMute,
    sendTextTurn,
  } = useGeminiLiveCall();

  const [draft, setDraft] = useState("");
  const transcriptRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = transcriptRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [transcripts]);

  const connecting = status === "connecting";
  const isLive = status === "active";

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!isLive || !draft.trim()) return;
    void sendTextTurn(draft.trim());
    setDraft("");
  };

  return (
    <main className="layout">
      <section className="call-panel">
        <div className="call-controls">
          {connecting ? (
            <>
              <span role="status" aria-live="polite">{connectionNote || "Connecting…"}</span>
              <button type="button" className="btn-secondary" onClick={() => void endCall()}>Cancel</button>
            </>
          ) : !isLive ? (
            <button type="button" className="btn-primary" onClick={() => void startCall()}>
              Start Gemini Live Call
            </button>
          ) : (
            <button type="button" className="btn-danger" onClick={() => void endCall()}>
              End Call
            </button>
          )}
          <button
            type="button"
            className={`btn-secondary ${micMuted ? "muted" : ""}`}
            disabled={!isLive}
            onClick={toggleMicMute}
          >
            {micMuted ? "Unmute Mic" : "Mute Mic"}
          </button>
          <button
            type="button"
            className={`btn-secondary ${speakerMuted ? "muted" : ""}`}
            disabled={!isLive}
            onClick={toggleSpeakerMute}
          >
            {speakerMuted ? "Unmute Audio" : "Mute Audio"}
          </button>
          <button type="button" className="btn-chip" disabled={isLive || connecting} onClick={onSwitchStandard}>
            Switch to Standard
          </button>
          <div className="vad-meter" title="Gemini Live HD WebRTC voice">
            <span className={`vad-dot ${speaking ? "speaking" : isLive && !micMuted ? "ready" : ""}`} />
            <span>
              {micMuted
                ? "Mic muted"
                : speaking
                  ? "Caller speaking"
                  : playing
                    ? "Vani speaking"
                    : waiting
                      ? "Checking hospital DB…"
                      : isLive
                        ? "Gemini Live Listening"
                        : "HD Voice Ready"}
            </span>
          </div>
        </div>

        {uiMeta.step && (
          <div role="status" style={{ background: "#e6f6f3", padding: 12, borderRadius: 10 }}>
            <strong>{uiMeta.service || "Booking"} · {uiMeta.step === "otp" ? "Verify mobile" : uiMeta.step}</strong>
            {uiMeta.emailPreview && <span style={{ marginLeft: 8 }}>({uiMeta.emailPreview})</span>}
          </div>
        )}
        {uiMeta.link && (
          <div role="status" style={{ background: "#eff6ff", padding: 12, borderRadius: 10 }}>
            <strong>Payment link ready: </strong>
            <a href={uiMeta.link} target="_blank" rel="noreferrer">{uiMeta.link}</a>
          </div>
        )}
        {errorMsg && <div className="alert">{errorMsg}</div>}

        <div ref={transcriptRef} className="transcript-box">
          {transcripts.length === 0 ? (
            <p className="placeholder">
              Tap <strong>Start Gemini Live Call</strong> for natural HD voice (English, Hindi &amp; Hinglish) powered by Gemini Live + your live CarePlus Hospital database.
            </p>
          ) : (
            transcripts.map((t) => (
              <div
                key={t.id}
                className={`msg msg-${t.role} ${t.partial ? "partial" : ""} ${t.safety ? "safety" : ""}`}
              >
                <span className="msg-role">
                  {t.role === "user" ? "Caller" : "Vani"}
                  {t.safety ? " · SAFETY" : ""}
                </span>
                <p>{t.text}</p>
              </div>
            ))
          )}
        </div>

        <form className="text-turn-form" onSubmit={handleSubmit}>
          <select value={lang} onChange={(e) => setLang(e.target.value)} aria-label="Language" disabled={isLive || connecting}>
            <option value="en">English</option>
            <option value="hi">हिन्दी</option>
            <option value="hinglish">Hinglish</option>
          </select>
          <input
            type="text"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder={isLive ? "Optional: type an email, OTP, or message…" : "Start call first…"}
            disabled={!isLive}
          />
          <button type="submit" disabled={!isLive || !draft.trim()}>Send</button>
        </form>
      </section>

      <aside className="phone-panel" aria-label="Live call details">
        <div className="phone-frame">
          <div className="phone-notch" />
          <div className="phone-header">
            <span>Gemini Live HD</span>
            <span style={{ fontSize: "0.72rem", color: isLive ? "#34d399" : "#94a3b8" }}>
              {isLive ? "WebRTC Live" : "Standby"}
            </span>
          </div>
          <div className="sms-bubble">
            <strong>What’s improved</strong>
            <p style={{ margin: "6px 0 0", fontSize: "0.84rem" }}>
              Native Gemini voice understands Indian English, Hindi, Hinglish, emails, times, and interruptions directly — no glitchy browser SpeechRecognition.
            </p>
          </div>
          {(uiMeta.booking || uiMeta.paidReference || uiMeta.receptionReference) && (
            <div className="sms-bubble" style={{ background: "#f0fdf4", borderColor: "#86efac", color: "#14532d" }}>
              <strong>Booking ID</strong>
              <div>{uiMeta.paidReference || uiMeta.receptionReference || uiMeta.booking}</div>
            </div>
          )}
        </div>
      </aside>
    </main>
  );
}
