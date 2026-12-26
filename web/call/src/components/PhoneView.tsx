import { useRef, useState } from "react";
import type { TranscriptItem } from "../hooks/useVoiceCall";
import { useLiveKitCall } from "../hooks/useLiveKitCall";

type VerifiedBooking = {
  reference: string;
  service: string;
  resource: string;
  when: string;
  payment: string;
  status: string;
};

const QUICK_SCENARIOS = [
  "Book a bed",
  "Book a doctor appointment",
  "Book a blood test",
  "Book an ambulance",
  "Doctor timings and fees",
  "Available beds and rates",
  "Lab test prices",
  "Pharmacy and OPD hours",
  "Nurses on duty",
  "Check my booking",
];

export function PhoneView({
  status,
  isLive,
  connecting,
  connectionNote,
  playing,
  speaking,
  micMuted,
  speakerMuted,
  waiting,
  step,
  transcripts,
  verifiedBookings,
  errorMsg,
  startCall,
  endCall,
  toggleMicMute,
  toggleSpeakerMute,
  sendTextTurn,
  submitKeypadOtp,
  onExit,
}: {
  status: string;
  isLive: boolean;
  connecting: boolean;
  connectionNote: string;
  playing: boolean;
  speaking: boolean;
  micMuted: boolean;
  speakerMuted: boolean;
  waiting: boolean;
  step: string;
  transcripts: TranscriptItem[];
  verifiedBookings: VerifiedBooking[];
  errorMsg: string;
  startCall: () => Promise<void>;
  endCall: () => void;
  toggleMicMute: () => void;
  toggleSpeakerMute: () => void;
  sendTextTurn: (q: string) => void;
  submitKeypadOtp: (v: string) => void;
  onExit: () => void;
}) {
  const [digits, setDigits] = useState("100");
  const [draft, setDraft] = useState("");
  const [recording, setRecording] = useState(false);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const recStreamRef = useRef<MediaStream | null>(null);
  const lk = useLiveKitCall();
  const keys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "*", "0", "#"];

  async function toggleRecording() {
    if (recording) {
      recorderRef.current?.stop();
      recStreamRef.current?.getTracks().forEach((t) => t.stop());
      recorderRef.current = null;
      recStreamRef.current = null;
      setRecording(false);
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const chunks: BlobPart[] = [];
      const rec = new MediaRecorder(stream);
      rec.ondataavailable = (e) => {
        if (e.data.size > 0) chunks.push(e.data);
      };
      rec.onstop = () => {
        if (!chunks.length) return;
        const blob = new Blob(chunks, { type: rec.mimeType || "audio/webm" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `vani-call-${Date.now()}.webm`;
        a.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 5000);
      };
      rec.start();
      recStreamRef.current = stream;
      recorderRef.current = rec;
      setRecording(true);
    } catch {
      setRecording(false);
    }
  }

  function pressKey(k: string) {
    if (k === "*") {
      setDigits("");
      return;
    }
    if (k === "#") {
      if (isLive && step.includes("otp") && digits) {
        submitKeypadOtp(digits);
        setDigits("");
      } else if (isLive && digits) {
        sendTextTurn(digits);
        setDigits("");
      }
      return;
    }
    setDigits((prev) => (prev + k).slice(0, 12));
  }

  return (
    <main className="mobile-phone-shell" aria-label="Vani Phone App">
      <div className="mobile-phone-top">
        <div>
          <strong>Vani Call</strong>
          <small>
            CarePlus Hospital ·{" "}
            {lk.connected
              ? "Connected (LiveKit HD)"
              : isLive
                ? "Connected (100)"
                : connecting || lk.connecting
                  ? "Connecting…"
                  : status}
          </small>
        </div>
        <button type="button" className="btn-mini" onClick={onExit}>
          Full view
        </button>
      </div>

      {lk.connected ? (
        <section className="incall-body">
          <div className="incall-status">
            <span className="vad-dot ready" />
            <strong>LiveKit HD Call · Deepgram</strong>
          </div>
          <div className="incall-transcript">
            {lk.messages.length === 0 ? (
              <p className="dialer-sub" style={{ padding: 12 }}>
                Connected to LiveKit room. Waiting for the LiveKit agent worker to join —
                use <strong>Call 100</strong> on the dialer if no worker is running.
              </p>
            ) : (
              lk.messages.map((t) => (
                <div key={t.id} className={`msg msg-${t.role}`}>
                  <span className="msg-role">{t.role === "user" ? "You" : "Vani"}</span>
                  <p>{t.text}</p>
                </div>
              ))
            )}
          </div>
          {lk.bookings.length > 0 && (
            <div className="incall-cards">
              {lk.bookings.map((b) => (
                <div key={b.reference} className="sms-bubble">
                  <div className="sms-sender">Verified · {b.reference}</div>
                  <div><strong>{b.service} · {b.resource}</strong> · {b.when}</div>
                  <div style={{ fontSize: "0.75rem", color: "#94a3b8" }}>{b.status} · {b.payment}</div>
                </div>
              ))}
            </div>
          )}
          <div className="incall-chips">
            {QUICK_SCENARIOS.map((label) => (
              <button key={label} type="button" className="btn-mini" onClick={() => void lk.sendTextTurn(label)}>
                {label}
              </button>
            ))}
          </div>
          <form
            className="incall-form"
            onSubmit={(e) => {
              e.preventDefault();
              if (!draft.trim()) return;
              void lk.sendTextTurn(draft.trim());
              setDraft("");
            }}
          >
            <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Type or speak into mic…" />
            <button type="submit" className="btn-mini" disabled={!draft.trim()}>Send</button>
          </form>
          <div className="incall-controls" style={{ gridTemplateColumns: "1fr 1fr 1fr" }}>
            <button type="button" className="btn-secondary" onClick={() => void lk.toggleMute()}>
              {lk.muted ? "Unmute" : "Mute"}
            </button>
            <button type="button" className={recording ? "btn-warn" : "btn-secondary"} onClick={() => void toggleRecording()}>
              {recording ? "Stop Rec" : "Record"}
            </button>
            <button type="button" className="btn-danger" onClick={() => { if (recording) void toggleRecording(); lk.disconnect(); }}>
              End
            </button>
          </div>
          {lk.error && <p className="dialer-error">{lk.error}</p>}
        </section>
      ) : !isLive ? (
        <section className="dialer-body">
          <div className="dialer-display">{digits || "100"}</div>
          <p className="dialer-sub">Tap Call to reach CarePlus AI Frontdesk (100)</p>
          <div className="dialer-pad">
            {keys.map((k) => (
              <button key={k} type="button" className="dialer-key" onClick={() => pressKey(k)}>
                {k}
              </button>
            ))}
          </div>
          <button
            type="button"
            className="dialer-call-btn"
            disabled={connecting || lk.connecting}
            onClick={() => void startCall()}
          >
            {connecting ? connectionNote || "Connecting…" : "Call 100"}
          </button>
          <button
            type="button"
            className="btn-secondary"
            style={{ borderRadius: 999, padding: 10 }}
            disabled={lk.connecting || connecting}
            onClick={() => void lk.connect()}
          >
            {lk.connecting ? "Connecting LiveKit HD…" : "LiveKit HD Call (requires worker)"}
          </button>
          {(lk.error || errorMsg) && <p className="dialer-error">{lk.error || errorMsg}</p>}
        </section>
      ) : (
        <section className="incall-body">
          <div className="incall-status">
            <span className={`vad-dot ${speaking ? "speaking" : playing ? "ready" : "ready"}`} />
            <strong>
              {speaking ? "Hearing you…" : playing ? "Vani speaking…" : waiting ? "Checking…" : "Listening"}
            </strong>
          </div>

          <div className="incall-transcript">
            {transcripts.slice(-6).map((t) => (
              <div key={t.id} className={`msg msg-${t.role} ${t.safety ? "safety" : ""}`}>
                <span className="msg-role">{t.role === "user" ? "You" : t.role === "assistant" ? "Vani" : "System"}</span>
                <p>{t.text}</p>
              </div>
            ))}
          </div>

          {verifiedBookings.length > 0 && (
            <div className="incall-cards">
              {verifiedBookings.map((b) => (
                <div key={b.reference} className="sms-bubble">
                  <div className="sms-sender">Verified · {b.reference}</div>
                  <div><strong>{b.service} · {b.resource}</strong> · {b.when}</div>
                  <div style={{ fontSize: "0.75rem", color: "#94a3b8" }}>{b.status} · {b.payment}</div>
                </div>
              ))}
            </div>
          )}

          {step.includes("otp") && (
            <div className="incall-otp-pad">
              <div className="dialer-display" style={{ fontSize: "1.3rem", marginBottom: 8 }}>
                {digits || "Enter / say 6-digit OTP"}
              </div>
              <div className="dialer-pad">
                {keys.map((k) => (
                  <button key={k} type="button" className="dialer-key small" onClick={() => pressKey(k)}>
                    {k === "#" ? "OK" : k === "*" ? "CLR" : k}
                  </button>
                ))}
              </div>
            </div>
          )}

          <div className="incall-chips">
            {QUICK_SCENARIOS.map((label) => (
              <button key={label} type="button" className="btn-mini" disabled={waiting} onClick={() => sendTextTurn(label)}>
                {label}
              </button>
            ))}
          </div>

          <form
            className="incall-form"
            onSubmit={(e) => {
              e.preventDefault();
              if (!draft.trim() || waiting) return;
              sendTextTurn(draft.trim());
              setDraft("");
            }}
          >
            <input
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder="Say or type anything…"
            />
            <button type="submit" className="btn-mini" disabled={waiting || !draft.trim()}>Send</button>
          </form>

          <div className="incall-controls" style={{ gridTemplateColumns: "repeat(4, 1fr)" }}>
            <button type="button" className="btn-secondary" onClick={toggleMicMute}>
              {micMuted ? "Unmute" : "Mute"}
            </button>
            <button type="button" className="btn-secondary" onClick={toggleSpeakerMute}>
              {speakerMuted ? "Sound Off" : "Speaker"}
            </button>
            <button type="button" className={recording ? "btn-warn" : "btn-secondary"} onClick={() => void toggleRecording()}>
              {recording ? "Stop" : "Rec"}
            </button>
            <button type="button" className="btn-danger" onClick={() => { if (recording) void toggleRecording(); endCall(); }}>
              End
            </button>
          </div>
          {errorMsg && <p className="dialer-error">{errorMsg}</p>}
        </section>
      )}
    </main>
  );
}
