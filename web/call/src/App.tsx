import React, { useState } from "react";
import { useVoiceCall } from "./hooks/useVoiceCall";

const DEMO_UTTERANCES = [
  {label:"Journey 1: Doctors",lang:"en",text:"When can I meet a heart specialist?"},
  {label:"Journey 2: Bed Availability",lang:"en",text:"How many ICU beds are vacant?"},
  {label:"Journey 3: Nurses",lang:"en",text:"How many nurses work at night?"},
  {label:"Journey 4: Hospital Hours",lang:"en",text:"When does the hospital close?"},
];

export function App() {
  const {
    playing,barge,toggleBarge,hint,interrupt,lang, changeLanguage, service, waiting, step, holdUntil, records, voice, setVoice, speed, setSpeed, sessionId,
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

  const [draft, setDraft] = useState("");
  const [otpInput, setOtpInput] = useState("");
  const [showJudgeProof, setShowJudgeProof] = useState(true);

  const transcriptRef=React.useRef<HTMLDivElement>(null);
  React.useEffect(()=>{
    const el=transcriptRef.current;
    if(el)el.scrollTop=el.scrollHeight;
  },[transcripts]);
  const isLive = status === "active" || status === "connecting" || status === "escalated";

  const handleOtpSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (waiting || !otpInput.trim() || !isLive) return;
    submitKeypadOtp(otpInput.trim());
    setOtpInput("");
  };

  const triggerCheckoutPay = async (msg: string) => {
    const m = msg.match(/\/checkout\/(order_[a-zA-Z0-9]+)/);
    if (!m) return;
    await fetch(`/checkout/${m[1]}/pay`, { method: "POST" });
  };

  const triggerVerifyLink = async (msg: string) => {
    const m = msg.match(/\/verify\/([^\s?]+\?session_id=[^\s)]+)/);
    if (!m) return;
    await fetch(`/verify/${m[1]}`);
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (waiting || !draft.trim() || !isLive) return;
    sendTextTurn(draft.trim(), lang);
    setDraft("");
  };

  return (
    <div className="page">
      <header className="topbar">
        <div>
          <h1>Vani — Hospital Voice Receptionist</h1>
          <p className="subtitle">
            Session: <code>{sessionId}</code> · Status: <strong>{status}</strong> · STT:{" "}
            <code>{providerInfo.stt === "mock" && speechRecognitionSupported ? "browser-speech" : providerInfo.stt}</code>{" "}
            · TTS: <code>{providerInfo.tts === "mock" ? "browser-voice" : providerInfo.tts}</code>
          </p>
        </div>
        <div className="topbar-actions">
          <a className="btn-pill active" style={{textDecoration:"none"}} href="/?dashboard=reception" target="_blank" rel="noopener">Reception ↗</a>
          <a className="btn-pill active" style={{textDecoration:"none"}} href="/?dashboard" target="_blank" rel="noopener">Database ↗</a>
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
          <button
            type="button"
            className="btn-pill"
            style={{ border: "1px solid #cbd5e1" }}
            onClick={() => {
              setShowJudgeProof((v) => !v);
              void refreshJudgeProof();
            }}
          >
            {showJudgeProof ? "Hide Judge Proof" : "Show Judge Proof"}
          </button>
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
            {playing&&<button type="button" className="btn-secondary" onClick={interrupt}>Interrupt</button>}
            <div className="vad-meter" title="Browser VAD speech activity">
              <span className={`vad-dot ${speaking ? "speaking" : micActive && !micMuted ? "ready" : ""}`} />
              <span>
                {micMuted
                  ? "Mic muted"
                  : speaking
                    ? "Caller speaking"
                    : playing ? "Vani speaking" : waiting ? "Checking…" : micActive
                      ? "Listening"
                      : "Mic idle"}
              </span>
              <div className="level-bar">
                <div className="level-fill" style={{ width: `${Math.round(audioLevel * 100)}%` }} />
              </div>
            </div>
          </div>

          {step && <div role="status" style={{background:"#e6f6f3",padding:12,borderRadius:10}}>
            <strong>{service} booking · {step==="otp"?"Verify mobile":step}</strong>
            {holdUntil>0 && <> · Hold ends at {new Date(holdUntil*1000).toLocaleTimeString("en-IN",{timeZone:"Asia/Kolkata"})} IST</>}
            <button className="btn-chip" disabled={waiting} onClick={()=>sendTextTurn("Cancel")}>Stop this request</button>
          </div>}
          {hint&&<small role="status">{hint}</small>}
          {errorMsg && <div className="alert">{errorMsg}</div>}

          <div ref={transcriptRef} className="transcript-box">
            {transcripts.length === 0 ? (
              <p className="placeholder">
                Demo only. No real ambulance dispatch or SMS. Use fictional details only. Click <strong>Start Voice Call</strong> and speak into your mic, type below, or click a Journey button.
              </p>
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
            <select value={lang} onChange={(e) => changeLanguage(e.target.value)} aria-label="Language">
              <option value="en">English</option>
              <option value="hi">हिन्दी</option><option value="hinglish">Hinglish</option>
            </select>
            <input
              type="text"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder={isLive ? "Type a test utterance (measures t0 -> t_audio)..." : "Start call first..."}
              disabled={!isLive}
            />
            <button type="submit" disabled={waiting || !isLive || !draft.trim()}>
              Send Turn
            </button>
          </form>

          <div className="quick-demos">
            <button className="btn-chip" disabled={!isLive||!!step} onClick={()=>sendTextTurn("Book a bed")}>Book a bed</button>
            {["Book an appointment","Book an ambulance","Book a lab test","Reschedule booking","Cancel booking"].map(label=>
              <button key={label} className="btn-chip" disabled={!isLive||!!step||waiting} onClick={()=>sendTextTurn(label)}>{label}</button>)}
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

          <details>
            <summary style={{cursor:"pointer"}}>CarePlus records &amp; voice settings</summary>
            <p>Fictional data · Confirm to reserve · Payment at reception · Chrome may process microphone audio online.</p>
            <label><input type="checkbox" checked={barge} onChange={toggleBarge}/> Allow voice interruptions</label>
            <p>Try “repeat that”, “speak slower”, “wait” or “end call”. Use headphones if your microphone picks up replies.</p>
            <div className="text-turn-form">
              <select aria-label="Voice" value={voice} onChange={e=>setVoice(e.target.value)}>
                <option value="af_heart">{lang==="en"?"Heart":"Alpha"} · Female</option><option value="am_michael">{lang==="en"?"Michael":"Omega"} · Male</option>
              </select>
              <select aria-label="Speed" value={speed} onChange={e=>setSpeed(Number(e.target.value))}>
                {[.8,.9,1].map(n=><option key={n} value={n}>{n}×</option>)}
              </select>
              <button disabled={!isLive} onClick={()=>void sendTextTurn([...transcripts].reverse().find(t=>t.role==="assistant")?.text??"Welcome to CarePlus Hospital.","en",true)}>Replay</button>
            </div>
            <p>{records.beds?.filter(row=>row[5]==="Vacant").length} physically vacant · {records.beds?.filter(row=>row[4]==="Reserved").length} reserved · {records.beds?.filter(row=>row[4]==="Occupied").length} occupied · Times in India · Prices in rupees</p>
            {Object.entries(records).map(([key,rows])=> <details key={key}>
              <summary style={{cursor:"pointer",textTransform:"capitalize"}}>{key} · {rows.length-1}</summary>
              <div style={{overflowX:"auto"}}><table style={{textAlign:"left",width:"100%",fontSize:"0.85rem"}}>
                <tbody>{rows.map((row,i)=><tr key={i}>{row.map((v,j)=>i?<td key={j}>{v??"Unassigned"}</td>:<th key={j}>{v}</th>)}</tr>)}</tbody>
              </table></div>
            </details>)}
          </details>

          {showJudgeProof && (
            <div
              style={{
                border: "1px solid #cbd5e1",
                borderRadius: "10px",
                padding: "12px",
                background: "#f8fafc",
                fontSize: "0.8rem",
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                <strong>Staging Judge Proof Timeline</strong>
                <span style={{ background: "#fef3c7", color: "#92400e", padding: "2px 8px", borderRadius: "999px", fontWeight: 700, fontSize: "0.7rem" }}>
                  STAGING ONLY · SCHEDULING ADAPTER: {judgeProof?.scheduling_adapter ?? "SIMULATED (Local SQLite Sandbox)"}
                </span>
              </div>

              <div style={{ display: "flex", gap: "14px", flexWrap: "wrap", marginTop: "8px", color: "#334155" }}>
                <span>
                  Booking Ref: <code>{judgeProof?.booking_ref ?? "pending"}</code>
                </span>
                <span>
                  Patient: <code>{judgeProof?.patient_masked?.full_name ?? "—"}</code> (<code>{judgeProof?.patient_masked?.phone_masked ?? "***"}</code>)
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
                <div style={{ marginTop: "8px", padding: "6px 8px", background: "#fff", borderRadius: "6px", border: "1px solid #e2e8f0" }}>
                  <strong>Handoff:</strong> <code>{judgeProof.handoffs[0].status}</code> · Queue:{" "}
                  <code>{judgeProof.handoffs[0].queue}</code> · Owner: <code>{judgeProof.handoffs[0].assigned_owner}</code>
                  {judgeProof.handoffs[0].caller_notified_text && (
                    <div style={{ color: "#475569", marginTop: "2px" }}>Caller told: {judgeProof.handoffs[0].caller_notified_text}</div>
                  )}
                </div>
              )}

              <ol style={{ margin: "8px 0 0", paddingLeft: "18px", color: "#1e293b" }}>
                {(judgeProof?.timeline ?? []).length === 0 ? (
                  <li style={{ color: "#64748b" }}>No booking state transitions yet.</li>
                ) : (
                  judgeProof.timeline!.map((ev, i) => (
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
              <button type="submit" className="btn-mini" disabled={waiting || !isLive || step!=="otp" || !otpInput.trim()}>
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
                      <button
                        type="button"
                        className="btn-mini"
                        style={{ marginTop: "6px", background: "#0f766e", borderColor: "#14b8a6" }}
                        onClick={() => void triggerCheckoutPay(sms.message)}
                      >
                        Pay Sandbox Checkout
                      </button>
                    )}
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
