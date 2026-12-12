import React, { useEffect, useRef, useState } from "react";
import { VaniLogo } from "./components/VaniLogo";
import { useVoiceCall } from "./hooks/useVoiceCall";

interface RazorpayHandlerResponse {
  razorpay_payment_id: string;
  razorpay_order_id: string;
  razorpay_signature: string;
}

interface RazorpayInstance {
  open(): void;
  on(event: "payment.failed", cb: (resp: { error?: { description?: string; reason?: string } }) => void): void;
}

declare global {
  interface Window {
    Razorpay?: new (options: Record<string, unknown>) => RazorpayInstance;
  }
}

const RAZORPAY_KEY_ID = (import.meta.env.VITE_RAZORPAY_KEY_ID as string | undefined) || "";

type ActiveTab = "call" | "console" | "review";

const DEMO_UTTERANCES = [
  {
    label: "1. Sunday Rule (Dr. Mehta)",
    lang: "en",
    text: "Can I see Dr. Mehta this Sunday?",
  },
  {
    label: "2. Hinglish Slot (Dr. Rao)",
    lang: "hi",
    text: "Mujhe Dr. Rao ke saath Friday evening ka slot chahiye.",
  },
  {
    label: "3. Bed Availability (Dad)",
    lang: "en",
    text: "My dad needs a bed. Is anything available?",
  },
  {
    label: "4. Urgent Chest Pain",
    lang: "en",
    text: "One more thing. I've had some chest tightness since yesterday.",
  },
  {
    label: "5. Billing Pre-approval",
    lang: "en",
    text: "I need help with MRI pre-approval, policy number 4491, callback before 5 PM.",
  },
];

const VOICE_OPTIONS = [
  { id: "soft_warm", label: "Vani · Soft Warm (Default)" },
  { id: "af_nicole", label: "Nicole · Whisper Soft" },
  { id: "af_bella", label: "Bella · Gentle Female" },
  { id: "af_sarah", label: "Sarah · Calm Clear" },
  { id: "hf_alpha", label: "Ananya · Hindi Soft" },
  { id: "am_michael", label: "Michael · Calm Male" },
];

const DEPT_QUEUES: Array<{ key: string; title: string }> = [
  { key: "triage_nurse_line", title: "Triage nurse line" },
  { key: "billing_desk", title: "Billing desk" },
  { key: "diagnostics", title: "Diagnostics" },
  { key: "opd_front_desk", title: "OPD front desk" },
  { key: "on_call_team", title: "On-call team" },
];

const EXAMPLE_HOSPITAL_RULES = [
  { label: "Doctor schedules", detail: "Dr. Mehta, Cardiology OPD: Monday to Saturday (closed Sunday)", passed: true },
  { label: "Booking rules", detail: "Follow-ups stay with the same doctor; exact confirmation before write", passed: true },
  { label: "Departments", detail: "Cardiology OPD, second floor · Billing Desk, ground floor", passed: true },
  { label: "Escalation paths", detail: "Chest pain goes straight to the triage nurse line", passed: true },
];

const CONNECTED_SYSTEMS = [
  {
    tag: "EHR · HIS · Patient records",
    title: "Hospital information systems",
    desc: "Frontdesk reads live patient records, admission orders, and departments before replying.",
  },
  {
    tag: "Doctor rosters · Slots",
    title: "Doctor schedules and rosters",
    desc: "Live clinic days and atomic slot holds mean Vani only offers slots that really exist.",
  },
  {
    tag: "Roles · PII Masking · Audit log",
    title: "Your access rules",
    desc: "Verified session tokens, out-of-band OTP/links, and masked audit entries enforce permissions.",
  },
  {
    tag: "Deepgram Nova-2 · Cartesia · Twilio",
    title: "Phone lines and routing",
    desc: "Low-latency streaming voice with instant barge-in in English, Hindi, and Hinglish.",
  },
  {
    tag: "Nurse line · Billing · On-call",
    title: "Staff handoffs",
    desc: "Urgent calls and complex billing queries route to the right desk with full context attached.",
  },
  {
    tag: "Razorpay Standard Checkout · Webhook",
    title: "Custom payment connections",
    desc: "HMAC-SHA256 verified order creation and live same-call payment confirmation.",
  },
];

export function App() {
  const {
    sessionId,
    status,
    mode,
    micActive,
    micMuted,
    speakerMuted,
    speaking,
    audioLevel,
    transcripts,
    smsList,
    lastLatency,
    errorMsg,
    verifiedName,
    verifyError,
    judgeProof,
    refreshJudgeProof,
    contextChips,
    rulesChecked,
    voice,
    speed,
    setVoiceProfile,
    consoleData,
    refreshConsole,
    updateHandoffBoard,
    runManualAction,
    providerInfo,
    speechRecognitionSupported,
    startCall,
    endCall,
    toggleMicMute,
    toggleSpeakerMute,
    talkToPerson,
    toggleMode,
    sendTextTurn,
    submitKeypadOtp,
  } = useVoiceCall();

  const [tab, setTab] = useState<ActiveTab>("call");
  const [draft, setDraft] = useState("");
  const [otpInput, setOtpInput] = useState("");
  const [showJudgeProof, setShowJudgeProof] = useState(true);
  const [lang, setLang] = useState<"en" | "hi">("en");
  const [previewBusy, setPreviewBusy] = useState(false);
  const [rzpStatus, setRzpStatus] = useState<{ kind: "ok" | "err" | "info"; text: string } | null>(null);
  const [rzpBusy, setRzpBusy] = useState(false);
  const [showRulesPanel, setShowRulesPanel] = useState(true);
  const [manualSlotId, setManualSlotId] = useState("");
  const [manualPatientName, setManualPatientName] = useState("");
  const [manualPhone, setManualPhone] = useState("");
  const [manualDob, setManualDob] = useState("1990-01-01");
  const [manualBedId, setManualBedId] = useState("");
  const [manualBedStatus, setManualBedStatus] = useState("occupied");
  const [manualDocId, setManualDocId] = useState("");
  const [manualDocFee, setManualDocFee] = useState("900");
  const [manualNurseName, setManualNurseName] = useState("");
  const [manualNurseDept, setManualNurseDept] = useState("Cardiology OPD");
  const [manualFeedback, setManualFeedback] = useState<{ ok: boolean; text: string } | null>(null);
  const [manualBusy, setManualBusy] = useState(false);
  const [introStage, setIntroStage] = useState<"entering" | "exiting" | "done">("entering");
  const transcriptRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (introStage === "entering") {
      const tExit = window.setTimeout(() => setIntroStage("exiting"), 1350);
      return () => window.clearTimeout(tExit);
    }
    if (introStage === "exiting") {
      const tDone = window.setTimeout(() => setIntroStage("done"), 360);
      return () => window.clearTimeout(tDone);
    }
  }, [introStage]);

  const dismissIntro = () => {
    if (introStage === "entering") {
      setIntroStage("exiting");
    } else if (introStage === "exiting") {
      setIntroStage("done");
    }
  };

  useEffect(() => {
    const el = transcriptRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [transcripts]);

  const isLive = status === "active" || status === "connecting" || status === "escalated";

  const handleOtpSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!otpInput.trim() || !isLive) return;
    submitKeypadOtp(otpInput.trim());
    setOtpInput("");
  };

  const triggerCheckoutPay = async (msg: string) => {
    const m = msg.match(/\/checkout\/(order_[a-zA-Z0-9]+)/);
    if (!m) return;
    await fetch(`/checkout/${m[1]}/pay`, { method: "POST" });
    void refreshConsole();
  };

  const triggerVerifyLink = async (msg: string) => {
    const m = msg.match(/\/verify\/([^\s?]+\?session_id=[^\s)]+)/);
    if (!m) return;
    await fetch(`/verify/${m[1]}`);
    void refreshConsole();
  };

  const payWithRazorpay = async (opts?: { amountInr?: number; localOrderId?: string; description?: string }) => {
    const amountInr = opts?.amountInr ?? 500;
    if (!RAZORPAY_KEY_ID) {
      setRzpStatus({ kind: "err", text: "VITE_RAZORPAY_KEY_ID is not configured." });
      return;
    }
    if (!window.Razorpay) {
      setRzpStatus({ kind: "err", text: "Razorpay checkout.js failed to load. Check network access." });
      return;
    }
    setRzpBusy(true);
    setRzpStatus({ kind: "info", text: "Creating Razorpay order..." });
    try {
      const orderResp = await fetch("/api/create-order", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          amount: Math.max(100, Math.round(amountInr * 100)),
          currency: "INR",
          receipt: `vani_${sessionId}_${Date.now()}`,
          session_id: sessionId,
          local_order_id: opts?.localOrderId,
        }),
      });
      const orderData = (await orderResp.json()) as { order_id?: string; amount?: number; currency?: string; error?: string };
      if (!orderResp.ok || !orderData.order_id) {
        setRzpStatus({ kind: "err", text: orderData.error || "Unable to create Razorpay order." });
        return;
      }

      const rzp = new window.Razorpay({
        key: RAZORPAY_KEY_ID,
        amount: orderData.amount,
        currency: orderData.currency || "INR",
        order_id: orderData.order_id,
        name: "CarePlus Hospital",
        description: opts?.description || "Hospital Appointment / Bed Deposit",
        theme: { color: "#0f766e" },
        handler: async (resp: RazorpayHandlerResponse) => {
          try {
            const verifyRes = await fetch("/api/verify-payment", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                razorpay_payment_id: resp.razorpay_payment_id,
                razorpay_order_id: resp.razorpay_order_id,
                razorpay_signature: resp.razorpay_signature,
                session_id: sessionId,
              }),
            });
            const verifyData = (await verifyRes.json()) as { verified?: boolean; payment_id?: string; error?: string };
            if (verifyRes.ok && verifyData.verified) {
              setRzpStatus({
                kind: "ok",
                text: `Payment verified (${verifyData.payment_id || resp.razorpay_payment_id}).`,
              });
              void refreshJudgeProof();
              void refreshConsole();
            } else {
              setRzpStatus({
                kind: "err",
                text: verifyData.error || "Signature verification failed. Payment not marked paid.",
              });
            }
          } catch {
            setRzpStatus({ kind: "err", text: "Network error while verifying Razorpay payment." });
          }
        },
        modal: {
          ondismiss: () => {
            setRzpStatus({ kind: "info", text: "Checkout dismissed (payment cancelled)." });
          },
        },
      });

      rzp.on("payment.failed", (failure) => {
        const desc = failure?.error?.description || failure?.error?.reason || "Payment failed.";
        setRzpStatus({ kind: "err", text: `Payment failed: ${desc}` });
      });
      rzp.open();
    } catch {
      setRzpStatus({ kind: "err", text: "Failed to initialize Razorpay checkout." });
    } finally {
      setRzpBusy(false);
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!draft.trim() || !isLive) return;
    sendTextTurn(draft.trim(), lang);
    setDraft("");
  };

  const replayLastSoft = async () => {
    const lastReply =
      [...transcripts].reverse().find((t) => t.role === "assistant")?.text ??
      "Good morning, CarePlus Hospital. I'm Vani, your AI frontdesk assistant. How may I help you today?";
    setPreviewBusy(true);
    try {
      const res = await fetch("/api/voice/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: lastReply, voice, speed, lang }),
      });
      if (res.ok) {
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const audio = new Audio(url);
        audio.onended = () => URL.revokeObjectURL(url);
        await audio.play();
      }
    } finally {
      setPreviewBusy(false);
    }
  };

  return (
    <>
      {introStage !== "done" && (
        <div
          className={`vani-intro-overlay ${introStage === "exiting" ? "is-exiting" : ""}`}
          onClick={dismissIntro}
          role="dialog"
          aria-label="Vani Welcome Reveal"
        >
          <div className="vani-intro-center">
            <VaniLogo variant="hero" isLive speaking />
            <p className="vani-intro-sub">
              CarePlus Hospital · AI Voice Frontdesk
            </p>
          </div>
        </div>
      )}

      <div className={`page ${introStage === "entering" ? "page-under-intro" : "page-ready"}`}>
        <header className="topbar">
          <div className="brand-block">
            <VaniLogo
              variant="header"
              isLive={isLive}
              speaking={speaking || status === "active"}
              onClick={() => setIntroStage("entering")}
              title="Click to replay animated Vani intro"
            />
            <p className="subtitle">
              Hospital Voice Frontdesk · Session: <code>{sessionId}</code> · Status: <strong>{status}</strong> · STT:{" "}
              <code>{providerInfo.stt === "mock" && speechRecognitionSupported ? "browser-speech" : providerInfo.stt}</code>{" "}
              · TTS: <code>{providerInfo.tts === "mock" ? "browser-voice" : `${providerInfo.tts} (${voice})`}</code>
            </p>
          </div>
        <div className="topbar-actions">
          <div className="mode-toggle" role="tablist" aria-label="Workspace View">
            <button
              type="button"
              className={tab === "call" ? "btn-pill active" : "btn-pill"}
              onClick={() => setTab("call")}
            >
              Voice Call
            </button>
            <button
              type="button"
              className={tab === "console" ? "btn-pill active" : "btn-pill"}
              onClick={() => {
                setTab("console");
                void refreshConsole();
              }}
            >
              Front Desk Console ({consoleData?.handoffs?.length ?? 0})
            </button>
            <button
              type="button"
              className={tab === "review" ? "btn-pill active" : "btn-pill"}
              onClick={() => {
                setTab("review");
                void refreshConsole();
              }}
            >
              Quality Review &amp; Records
            </button>
          </div>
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

      {tab === "call" && (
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
              <button type="button" className="btn-warn" disabled={!isLive} onClick={talkToPerson}>
                Talk to a person
              </button>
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
              <div className="vad-meter" title="Browser VAD speech activity">
                <span className={`vad-dot ${speaking ? "speaking" : micActive && !micMuted ? "ready" : ""}`} />
                <span>
                  {micMuted
                    ? "Mic muted"
                    : speaking
                      ? "Caller speaking"
                      : micActive
                        ? "Mic + VAD active"
                        : "Mic idle"}
                </span>
                <div className="level-bar">
                  <div className="level-fill" style={{ width: `${Math.round(audioLevel * 100)}%` }} />
                </div>
              </div>
            </div>

            <div className="voice-bar">
              <label className="voice-field">
                <span>Soft Voice:</span>
                <select value={voice} onChange={(e) => setVoiceProfile(e.target.value, speed)}>
                  {VOICE_OPTIONS.map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="voice-field">
                <span>Pace:</span>
                <select value={speed} onChange={(e) => setVoiceProfile(voice, Number(e.target.value))}>
                  <option value={0.85}>0.85× Gentle</option>
                  <option value={0.9}>0.90× Soft Default</option>
                  <option value={1.0}>1.0× Standard</option>
                </select>
              </label>
              <button
                type="button"
                className="btn-chip"
                disabled={previewBusy}
                onClick={() => void replayLastSoft()}
              >
                {previewBusy ? "Synthesizing..." : "Preview / Replay Soft Voice"}
              </button>
              <button
                type="button"
                className="btn-chip"
                onClick={() => {
                  setShowJudgeProof((v) => !v);
                  void refreshJudgeProof();
                }}
              >
                {showJudgeProof ? "Hide Proof" : "Show Proof"}
              </button>
            </div>

            {contextChips.length > 0 && (
              <div className="context-strip">
                {contextChips.map((chip) => (
                  <span key={chip} className="context-chip">
                    {chip}
                  </span>
                ))}
              </div>
            )}

            {(rulesChecked.length > 0 || showRulesPanel) && (
              <div className="rules-card">
                <div className="rules-header">
                  <strong>Hospital context</strong>
                  <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                    <span>{rulesChecked.length > 0 ? "Checked rules (live)" : "Example rules"}</span>
                    <button
                      type="button"
                      className="btn-chip"
                      style={{ padding: "2px 8px", fontSize: "0.7rem" }}
                      onClick={() => setShowRulesPanel((v) => !v)}
                    >
                      {showRulesPanel ? "Hide" : "Show"}
                    </button>
                  </div>
                </div>
                {(rulesChecked.length > 0 ? rulesChecked : EXAMPLE_HOSPITAL_RULES).map((rule) => (
                  <div key={rule.label} className="rule-row">
                    <span className="rule-label">{rule.label}</span>
                    <span className="rule-detail">{rule.detail}</span>
                    <span className="rule-check">{rule.passed ? "✓" : "·"}</span>
                  </div>
                ))}
              </div>
            )}

            {errorMsg && <div className="alert">{errorMsg}</div>}

            <div ref={transcriptRef} className="transcript-box">
              {transcripts.length === 0 ? (
                <p className="placeholder">
                  Click <strong>Start Voice Call</strong> and speak into your mic, type below, or run a Frontdesk Journey button.
                </p>
              ) : (
                transcripts.map((t) => (
                  <div
                    key={t.id}
                    className={`msg msg-${t.role} ${t.partial ? "partial" : ""} ${t.safety ? "safety" : ""}`}
                  >
                    <span className="msg-role">
                      {t.role === "user" ? "Caller" : t.role === "assistant" ? "Vani · Frontdesk" : "System"}
                      {t.safety ? " · TRIAGE SAFETY" : t.filler ? " · FILLER" : t.proactive ? " · PROACTIVE" : ""}
                    </span>
                    <p>{t.text}</p>
                    {t.actionCard && (
                      <div className={`action-card action-${t.actionCard.kind}`}>
                        <span className="action-dot">✓</span>
                        <div>
                          <strong>{t.actionCard.title}</strong>
                          <div className="action-sub">{t.actionCard.subtitle}</div>
                        </div>
                      </div>
                    )}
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
                placeholder={isLive ? "Ask anything or interrupt mid-sentence..." : "Start call first..."}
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

            {showJudgeProof && (
              <div className="proof-card">
                <div className="proof-top">
                  <strong>Staging Judge Proof Timeline</strong>
                  <span className="proof-badge">
                    STAGING ONLY · SCHEDULING ADAPTER: {judgeProof?.scheduling_adapter ?? "SIMULATED (Local SQLite Sandbox)"}
                  </span>
                </div>

                <div className="proof-metrics">
                  <span>
                    Booking Ref: <code>{judgeProof?.booking_ref ?? "pending"}</code>
                  </span>
                  <span>
                    Patient: <code>{judgeProof?.patient_masked?.full_name ?? "—"}</code> (
                    <code>{judgeProof?.patient_masked?.phone_masked ?? "***"}</code>)
                  </span>
                  <span>
                    Payment: <code>{judgeProof?.payments?.[0]?.status ?? "none"}</code>
                  </span>
                  <span>
                    Audio Cutoff: <strong>{judgeProof?.timings_summary?.interruption_stop_p50_ms ?? 0} ms</strong>
                  </span>
                  <span>
                    First Audio: <strong>{judgeProof?.latest_turn?.ms_to_first_audio ?? 0} ms</strong>
                  </span>
                  <span>
                    Useful Result: <strong>{judgeProof?.latest_turn?.time_to_useful_result_ms ?? 0} ms</strong>
                  </span>
                </div>

                {judgeProof?.handoffs && judgeProof.handoffs.length > 0 && (
                  <div className="handoff-box">
                    <strong>Handoff:</strong> <code>{judgeProof.handoffs[0].status}</code> · Queue:{" "}
                    <code>{judgeProof.handoffs[0].queue}</code> · Owner: <code>{judgeProof.handoffs[0].assigned_owner}</code>
                    {judgeProof.handoffs[0].caller_notified_text && (
                      <div style={{ color: "#475569", marginTop: "2px" }}>Caller told: {judgeProof.handoffs[0].caller_notified_text}</div>
                    )}
                  </div>
                )}

                <ol className="proof-list">
                  {(judgeProof?.timeline ?? []).length === 0 ? (
                    <li style={{ color: "#64748b" }}>No booking state transitions yet.</li>
                  ) : (
                    judgeProof!.timeline.map((ev, i) => (
                      <li key={`${ev.ts}-${i}`}>
                        <strong>{ev.stage}</strong>: <code>{JSON.stringify(ev.detail)}</code>
                      </li>
                    ))
                  )}
                </ol>
              </div>
            )}
          </section>

          <aside className="phone-panel" aria-label="Mock Phone OTP Panel">
            <div className="phone-frame">
              <div className="phone-notch" />
              <div className="phone-header">
                <span>Caller Phone (Out-of-Band)</span>
                <span style={{ fontSize: "0.72rem", color: verifiedName ? "#34d399" : "#94a3b8" }}>
                  {verifiedName ? `Verified: ${verifiedName}` : "Unverified"}
                </span>
              </div>

              <form onSubmit={handleOtpSubmit} style={{ display: "flex", gap: "6px" }}>
                <input
                  type="password"
                  inputMode="numeric"
                  maxLength={6}
                  value={otpInput}
                  onChange={(e) => setOtpInput(e.target.value)}
                  placeholder="Keypad OTP (6 digits)"
                  disabled={!isLive}
                  className="otp-input"
                />
                <button type="submit" className="btn-mini" disabled={!isLive || !otpInput.trim()}>
                  Verify
                </button>
              </form>
              {verifyError && <div style={{ color: "#fca5a5", fontSize: "0.76rem" }}>{verifyError}</div>}

              <div className="sms-list">
                {smsList.length === 0 ? (
                  <p className="sms-empty">Verification codes, secure links, and payment links appear here (never in transcript).</p>
                ) : (
                  smsList.map((sms) => (
                    <div key={sms.id} className="sms-bubble">
                      <div className="sms-sender">{sms.sender}</div>
                      <div>{sms.message}</div>
                      {sms.message.includes("/verify/") && (
                        <button
                          type="button"
                          className="btn-mini"
                          style={{ marginTop: "6px", background: "#0f766e", borderColor: "#14b8a6" }}
                          onClick={() => void triggerVerifyLink(sms.message)}
                        >
                          Tap Secure Verify Link
                        </button>
                      )}
                      {sms.message.includes("/checkout/") && (
                        <div style={{ display: "flex", gap: "6px", flexWrap: "wrap", marginTop: "6px" }}>
                          <button
                            type="button"
                            className="btn-mini"
                            style={{ background: "#0284c7", borderColor: "#38bdf8" }}
                            disabled={rzpBusy}
                            onClick={() => {
                              const om = sms.message.match(/\/checkout\/(order_[a-zA-Z0-9]+)/);
                              const am = sms.message.match(/INR\s+(\d+)/i);
                              void payWithRazorpay({
                                amountInr: am ? Number(am[1]) : 500,
                                localOrderId: om?.[1],
                                description: "Hospital Booking Deposit",
                              });
                            }}
                          >
                            Pay with Razorpay
                          </button>
                          <button
                            type="button"
                            className="btn-mini"
                            style={{ background: "#0f766e", borderColor: "#14b8a6" }}
                            onClick={() => void triggerCheckoutPay(sms.message)}
                          >
                            Sandbox Instant Pay
                          </button>
                        </div>
                      )}
                    </div>
                  ))
                )}
              </div>

              <div style={{ borderTop: "1px solid #1e293b", paddingTop: "8px", display: "flex", flexDirection: "column", gap: "6px" }}>
                <button
                  type="button"
                  className="btn-mini"
                  style={{ background: "#0284c7", borderColor: "#38bdf8", padding: "7px 10px", fontWeight: 600 }}
                  disabled={rzpBusy}
                  onClick={() => void payWithRazorpay({ amountInr: 500, description: "CarePlus Hospital Consultation Deposit" })}
                >
                  {rzpBusy ? "Opening Razorpay..." : "Pay with Razorpay (₹500)"}
                </button>
                {rzpStatus && (
                  <div
                    style={{
                      fontSize: "0.75rem",
                      color: rzpStatus.kind === "ok" ? "#34d399" : rzpStatus.kind === "err" ? "#fca5a5" : "#cbd5e1",
                    }}
                  >
                    {rzpStatus.text}
                  </div>
                )}
              </div>
            </div>
          </aside>
        </main>
      )}

      {tab === "console" && (
        <main className="console-page">
          <div className="console-stats">
            <div className="stat-card">
              <span className="stat-label">Live calls</span>
              <strong className="stat-value">{consoleData?.live_calls_count ?? 0}</strong>
            </div>
            <div className="stat-card">
              <span className="stat-label">Calls today</span>
              <strong className="stat-value">{consoleData?.calls_today_count ?? 0}</strong>
            </div>
            <div className="stat-card">
              <span className="stat-label">p50 First Audio</span>
              <strong className="stat-value">{Math.round(consoleData?.metrics_summary?.p50_ms ?? 0)} ms</strong>
            </div>
            {DEPT_QUEUES.map((dq) => (
              <div key={dq.key} className="stat-card">
                <span className="stat-label">{dq.title}</span>
                <strong className="stat-value">{consoleData?.department_queues?.[dq.key] ?? 0}</strong>
              </div>
            ))}
          </div>

          <section className="console-two-col">
            <div className="console-section">
              <div className="section-head">
                <h2>Hourly Call &amp; Activity Volume</h2>
                <span className="queue-pill">Today · {consoleData?.calls_today_count ?? 0} calls</span>
              </div>
              <div className="hourly-chart">
                {(() => {
                  const bars = consoleData?.hourly_volume ?? [];
                  const maxVal = Math.max(1, ...bars.map((b) => b.count));
                  return bars.map((b) => (
                    <div key={b.hour} className="bar-col" title={`${b.label}: ${b.count} events`}>
                      <div className="bar-track">
                        <div
                          className="bar-fill"
                          style={{ height: `${Math.max(8, Math.round((b.count / maxVal) * 100))}%` }}
                        />
                      </div>
                      <span className="bar-label">{b.label}</span>
                    </div>
                  ));
                })()}
              </div>
            </div>

            <div className="console-section urgent-highlight">
              <div className="section-head">
                <h2>Urgent &amp; Priority Handoff Monitor</h2>
                <span className="urgency-pill urgent">
                  {(consoleData?.handoffs ?? []).filter((h) => h.urgency === "urgent" || h.urgency === "emergency").length} active
                </span>
              </div>
              {(() => {
                const urgent =
                  (consoleData?.handoffs ?? []).find((h) => h.urgency === "urgent" || h.urgency === "emergency") ??
                  consoleData?.handoffs?.[0];
                if (!urgent) {
                  return <p className="board-empty">No urgent escalations right now.</p>;
                }
                return (
                  <div className="handoff-item">
                    <div className="handoff-top">
                      <span className="queue-pill">{(urgent.department_queue || urgent.queue).replace(/_/g, " ")}</span>
                      <span className={`urgency-pill ${urgent.urgency}`}>{urgent.urgency}</span>
                    </div>
                    <div className="handoff-reason">{urgent.reason}</div>
                    <p className="handoff-summary">{urgent.summary}</p>
                    <div className="handoff-meta">
                      Owner: <code>{urgent.assigned_owner}</code> · Status: <code>{urgent.status}</code>
                    </div>
                  </div>
                );
              })()}
            </div>
          </section>

          <section className="console-section manual-desk-card">
            <div className="section-head">
              <h2>Manual Front Desk Operations (Direct HIS/SQLite Writes)</h2>
              {manualFeedback && (
                <span className={`urgency-pill ${manualFeedback.ok ? "normal" : "urgent"}`}>
                  {manualFeedback.text}
                </span>
              )}
            </div>
            <div className="manual-form-grid">
              <form
                className="manual-subform"
                onSubmit={async (e) => {
                  e.preventDefault();
                  const availSlots = (consoleData?.records?.slots ?? []).filter((s) => s.status === "available");
                  const chosenSlot = manualSlotId || String(availSlots[0]?.slot_id ?? "");
                  if (!chosenSlot) {
                    setManualFeedback({ ok: false, text: "No available slots to book." });
                    return;
                  }
                  setManualBusy(true);
                  const res = await runManualAction("book_appointment", {
                    slot_id: chosenSlot,
                    patient_name: manualPatientName || "Walk-in Patient",
                    phone: manualPhone || "9990001111",
                    dob: manualDob || "1990-01-01",
                  });
                  setManualBusy(false);
                  if (res.ok) {
                    setManualPatientName("");
                    setManualPhone("");
                    setManualFeedback({
                      ok: true,
                      text: `Booked ${String(res.result?.appointment_id || "")} (${String(res.result?.doctor_name || "")})`,
                    });
                  } else {
                    setManualFeedback({ ok: false, text: res.error || "Booking failed" });
                  }
                }}
              >
                <h3>Manual Appointment Booking</h3>
                <select
                  value={manualSlotId}
                  onChange={(e) => setManualSlotId(e.target.value)}
                >
                  <option value="">Select available slot...</option>
                  {(consoleData?.records?.slots ?? [])
                    .filter((s) => s.status === "available")
                    .map((s) => (
                      <option key={String(s.slot_id)} value={String(s.slot_id)}>
                        {String(s.doctor_name)} · {String(s.starts_at_iso).slice(0, 16)} (₹{String(s.fee_inr)})
                      </option>
                    ))}
                </select>
                <input
                  type="text"
                  placeholder="Patient Full Name"
                  value={manualPatientName}
                  onChange={(e) => setManualPatientName(e.target.value)}
                />
                <input
                  type="text"
                  placeholder="Phone (10 digits)"
                  value={manualPhone}
                  onChange={(e) => setManualPhone(e.target.value)}
                />
                <input
                  type="text"
                  placeholder="DOB (YYYY-MM-DD)"
                  value={manualDob}
                  onChange={(e) => setManualDob(e.target.value)}
                />
                <button type="submit" className="btn-primary" disabled={manualBusy}>
                  Book Appointment Manually
                </button>
              </form>

              <form
                className="manual-subform"
                onSubmit={async (e) => {
                  e.preventDefault();
                  const bedsList = consoleData?.records?.beds ?? [];
                  const targetBed = manualBedId || String(bedsList[0]?.bed_id ?? "");
                  if (!targetBed) return;
                  setManualBusy(true);
                  const res = await runManualAction("set_bed_status", {
                    bed_id: targetBed,
                    status: manualBedStatus,
                  });
                  setManualBusy(false);
                  setManualFeedback(
                    res.ok
                      ? { ok: true, text: `Bed ${targetBed} updated -> ${manualBedStatus}` }
                      : { ok: false, text: res.error || "Bed update failed" }
                  );
                }}
              >
                <h3>Bed Occupancy Control</h3>
                <select value={manualBedId} onChange={(e) => setManualBedId(e.target.value)}>
                  <option value="">Select bed...</option>
                  {(consoleData?.records?.beds ?? []).map((b) => (
                    <option key={String(b.bed_id)} value={String(b.bed_id)}>
                      {String(b.bed_label)} ({String(b.ward_type)}) — {String(b.status)}
                    </option>
                  ))}
                </select>
                <select value={manualBedStatus} onChange={(e) => setManualBedStatus(e.target.value)}>
                  <option value="available">available</option>
                  <option value="reserved">reserved</option>
                  <option value="occupied">occupied</option>
                  <option value="maintenance">maintenance</option>
                </select>
                <button type="submit" className="btn-secondary" disabled={manualBusy}>
                  Update Bed Status
                </button>

                <div style={{ borderTop: "1px solid #e2e8f0", paddingTop: "8px", marginTop: "4px" }}>
                  <h3 style={{ marginBottom: "6px" }}>Active Appointments</h3>
                  <div className="mini-appt-list">
                    {(consoleData?.records?.appointments ?? [])
                      .filter((a) => a.status !== "cancelled")
                      .slice(0, 4)
                      .map((a) => (
                        <div key={String(a.appointment_id)} className="mini-appt-row">
                          <span>
                            {String(a.doctor_name)} · {String(a.starts_at_iso).slice(5, 16)}
                          </span>
                          <button
                            type="button"
                            className="btn-chip"
                            onClick={async () => {
                              const res = await runManualAction("cancel_appointment", {
                                appointment_id: String(a.appointment_id),
                              });
                              setManualFeedback(
                                res.ok
                                  ? { ok: true, text: `Cancelled ${String(a.appointment_id)}` }
                                  : { ok: false, text: res.error || "Cancel failed" }
                              );
                            }}
                          >
                            Cancel
                          </button>
                        </div>
                      ))}
                  </div>
                </div>
              </form>

              <form
                className="manual-subform"
                onSubmit={async (e) => {
                  e.preventDefault();
                  const docs = consoleData?.records?.doctors ?? [];
                  const targetDoc = manualDocId || String(docs[0]?.doctor_id ?? "");
                  if (!targetDoc) return;
                  setManualBusy(true);
                  const res = await runManualAction("update_doctor_fee", {
                    doctor_id: targetDoc,
                    fee_inr: Number(manualDocFee),
                  });
                  setManualBusy(false);
                  setManualFeedback(
                    res.ok
                      ? { ok: true, text: `Updated fee for ${targetDoc} -> INR ${manualDocFee}` }
                      : { ok: false, text: res.error || "Fee update failed" }
                  );
                }}
              >
                <h3>Doctor Fee &amp; Nurse Roster</h3>
                <select value={manualDocId} onChange={(e) => setManualDocId(e.target.value)}>
                  <option value="">Select doctor...</option>
                  {(consoleData?.records?.doctors ?? []).map((d) => (
                    <option key={String(d.doctor_id)} value={String(d.doctor_id)}>
                      {String(d.name)} (₹{String(d.fee_inr)})
                    </option>
                  ))}
                </select>
                <input
                  type="number"
                  min={100}
                  value={manualDocFee}
                  onChange={(e) => setManualDocFee(e.target.value)}
                  placeholder="Fee (INR)"
                />
                <button type="submit" className="btn-secondary" disabled={manualBusy}>
                  Update Consultation Fee
                </button>
                <div style={{ display: "flex", gap: "6px", marginTop: "6px" }}>
                  <input
                    type="text"
                    placeholder="Nurse Name"
                    value={manualNurseName}
                    onChange={(e) => setManualNurseName(e.target.value)}
                    style={{ flex: 1 }}
                  />
                  <input
                    type="text"
                    placeholder="Department"
                    value={manualNurseDept}
                    onChange={(e) => setManualNurseDept(e.target.value)}
                    style={{ flex: 1 }}
                  />
                </div>
                <button
                  type="button"
                  className="btn-chip"
                  disabled={manualBusy || !manualNurseName.trim()}
                  onClick={async () => {
                    setManualBusy(true);
                    const res = await runManualAction("add_nurse", {
                      name: manualNurseName.trim(),
                      department: manualNurseDept,
                    });
                    setManualBusy(false);
                    if (res.ok) {
                      setManualNurseName("");
                      setManualFeedback({ ok: true, text: `Added nurse ${String(res.result?.name || "")}` });
                    } else {
                      setManualFeedback({ ok: false, text: res.error || "Failed to add nurse" });
                    }
                  }}
                >
                  + Add Nurse to Roster
                </button>
              </form>
            </div>
          </section>

          <section className="console-section">
            <div className="section-head">
              <h2>Department-Routed Handoffs &amp; Callbacks Board</h2>
              <button type="button" className="btn-chip" onClick={() => void refreshConsole()}>
                Refresh Console
              </button>
            </div>
            <div className="board-grid">
              {(["needs_review", "ready_to_call", "in_progress", "resolved"] as const).map((col) => {
                const items = consoleData?.callback_board?.[col] ?? [];
                return (
                  <div key={col} className="board-col">
                    <h3>
                      {col.replace(/_/g, " ")} ({items.length})
                    </h3>
                    {items.length === 0 ? (
                      <p className="board-empty">No items</p>
                    ) : (
                      items.map((h) => (
                        <div key={h.handoff_id} className="handoff-item">
                          <div className="handoff-top">
                            <span className="queue-pill">{(h.department_queue || h.queue).replace(/_/g, " ")}</span>
                            <span className={`urgency-pill ${h.urgency}`}>{h.urgency}</span>
                          </div>
                          <div className="handoff-reason">{h.reason}</div>
                          <p className="handoff-summary">{h.summary}</p>
                          <div className="handoff-meta">
                            Owner: <code>{h.assigned_owner}</code> · Status: <code>{h.status}</code>
                          </div>
                          <div className="handoff-actions">
                            {col !== "in_progress" && col !== "resolved" && (
                              <button
                                type="button"
                                className="btn-chip"
                                onClick={() => void updateHandoffBoard(h.handoff_id, "in_progress", "frontdesk_staff")}
                              >
                                Accept / Start
                              </button>
                            )}
                            {col !== "resolved" && (
                              <button
                                type="button"
                                className="btn-chip"
                                onClick={() => void updateHandoffBoard(h.handoff_id, "resolved", "frontdesk_staff")}
                              >
                                Resolve
                              </button>
                            )}
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                );
              })}
            </div>
          </section>
        </main>
      )}

      {tab === "review" && (
        <main className="console-page">
          <section className="console-section">
            <div className="section-head">
              <h2>Conversation Review &amp; Quality Evals</h2>
              <button type="button" className="btn-chip" onClick={() => void refreshConsole()}>
                Refresh
              </button>
            </div>
            {(consoleData?.reviews ?? []).length === 0 ? (
              <p style={{ color: "#64748b" }}>Start a voice call and complete a turn to inspect live rule &amp; eval checks.</p>
            ) : (
              <div className="review-grid">
                {consoleData!.reviews.map((r) => (
                  <div key={r.session_id} className="handoff-item">
                    <div className="handoff-top">
                      <code>{r.session_id}</code>
                      <span className={`urgency-pill ${r.tools_ok ? "normal" : "urgent"}`}>
                        {r.tools_ok ? "Tools Grounded ✓" : "Tool Warning"}
                      </span>
                    </div>
                    <div className="handoff-meta">
                      Intent: <strong>{r.last_intent ?? "unknown"}</strong> · Turns: {r.turns_count}
                    </div>
                    {r.context_chips.length > 0 && (
                      <div className="context-strip" style={{ marginTop: "2px" }}>
                        {r.context_chips.map((c) => (
                          <span key={c} className="context-chip">
                            {c}
                          </span>
                        ))}
                      </div>
                    )}
                    <p className="handoff-summary">{r.last_reply_masked}</p>
                  </div>
                ))}
              </div>
            )}
          </section>

          <section className="console-section">
            <div className="section-head">
              <h2>Works With The Systems You Already Run</h2>
              <span className="queue-pill">Live Integrations Active</span>
            </div>
            <div className="systems-grid">
              {CONNECTED_SYSTEMS.map((sys) => (
                <div key={sys.title} className="system-tile">
                  <div className="system-tag">{sys.tag}</div>
                  <h3>{sys.title}</h3>
                  <p>{sys.desc}</p>
                </div>
              ))}
            </div>
          </section>

          <section className="console-section">
            <h2>Live CarePlus Hospital Records (Authoritative SQLite)</h2>
            {consoleData?.records &&
              Object.entries(consoleData.records).map(([tableName, rows]) => (
                <details key={tableName} open={tableName === "doctors" || tableName === "beds"}>
                  <summary style={{ cursor: "pointer", fontWeight: 600, padding: "6px 0", textTransform: "capitalize" }}>
                    {tableName} ({rows.length})
                  </summary>
                  {rows.length > 0 && (
                    <div style={{ overflowX: "auto" }}>
                      <table className="records-table">
                        <thead>
                          <tr>
                            {Object.keys(rows[0]).map((col) => (
                              <th key={col}>{col}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map((row, idx) => (
                            <tr key={idx}>
                              {Object.values(row).map((val, j) => (
                                <td key={j}>{val === null || val === undefined ? "—" : String(val)}</td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </details>
              ))}
          </section>
        </main>
      )}
      </div>
    </>
  );
}

export default App;
