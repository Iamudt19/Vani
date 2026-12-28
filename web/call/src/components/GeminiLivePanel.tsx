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
  const [emailDraft, setEmailDraft] = useState("");
  const transcriptRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (uiMeta.emailPreview) setEmailDraft(uiMeta.emailPreview);
  }, [uiMeta.emailPreview]);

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
              Start Voice Call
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
          <div className="vad-meter" title="Vani HD voice">
            <span className={`vad-dot ${speaking ? "speaking" : isLive && !micMuted ? "ready" : ""}`} />
            <span>
              {micMuted
                ? "Mic muted"
                : speaking
                  ? "Caller speaking"
                  : playing
                    ? "Vani speaking"
                    : waiting
                      ? "Checking…"
                      : isLive
                        ? "Listening"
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
              Tap <strong>Start Voice Call</strong> for natural HD voice (English, Hindi &amp; Hinglish) connected to CarePlus Hospital.
            </p>
          ) : (
            transcripts.map((t) => (
              <div
                key={t.id}
                className={`msg msg-${t.role} ${t.partial ? "partial" : ""} ${t.safety ? "safety" : ""}`}
              >
                <span className="msg-role">
                  {t.role === "user" ? "Patient" : "Vani"}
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
            <span>Vani HD Voice</span>
            <span style={{ fontSize: "0.72rem", color: isLive ? "#34d399" : "#94a3b8" }}>
              {isLive ? "Live" : "Standby"}
            </span>
          </div>
          <div className="sms-bubble">
            <strong>Natural Voice Calling</strong>
            <p style={{ margin: "6px 0 0", fontSize: "0.84rem" }}>
              Speak naturally in English, Hindi, or Hinglish. You can also type or fix your email below anytime.
            </p>
          </div>
          <form
            className="sms-bubble"
            style={{ display: "flex", flexDirection: "column", gap: "6px" }}
            onSubmit={(e) => {
              e.preventDefault();
              if (!isLive || !emailDraft.trim()) return;
              void sendTextTurn(`My exact email address is ${emailDraft.trim()}`);
            }}
          >
            <strong style={{ fontSize: "0.8rem" }}>Quick Email Check / Edit</strong>
            <div style={{ display: "flex", gap: "6px" }}>
              <input
                type="email"
                value={emailDraft}
                onChange={(e) => setEmailDraft(e.target.value)}
                placeholder="name@gmail.com"
                disabled={!isLive}
                style={{
                  flex: 1,
                  padding: "6px 8px",
                  borderRadius: "8px",
                  border: "1px solid #334155",
                  background: "#1e293b",
                  color: "#f8fafc",
                  fontSize: "0.82rem",
                }}
              />
              <button type="submit" className="btn-mini" disabled={!isLive || !emailDraft.trim()}>
                Confirm
              </button>
            </div>
          </form>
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
