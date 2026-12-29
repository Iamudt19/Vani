import Architecture from './Architecture';
import Dashboard from './Dashboard';
import {VaniLogo} from './components/VaniLogo';
import AppointmentReminders from './components/AppointmentReminders';
import PhoneCallMonitor from './components/PhoneCallMonitor';
import {Intro,Payment} from './Workspace';
import {PhoneView} from './components/PhoneView';
import {BookForm} from './components/BookForm';
import {PayOrder} from './components/PayOrder';
import {GeminiLivePanel} from './components/GeminiLivePanel';
import PitchPage from './PitchPage';
const route=()=>{
  if(location.pathname==='/pitch')return 'pitch';
  if(location.pathname==='/pay')return 'pay';
  if(location.pathname==='/phone')return 'phone';
  if(location.pathname==='/book')return 'book';
  const params=new URLSearchParams(location.search);
  if(params.get('checkin'))return 'reception';
  return params.get('dashboard')??'call';
};
import React, { useState } from "react";
import { useVoiceCall } from "./hooks/useVoiceCall";

export function App() {
  const {
    emailPreview,deposit,verifiedBookings,afterHours,checkinPass,paymentNote,pay,smsEnabled,mobileSuffix,requestSmsCode,
    playing,hint,interrupt,lang, changeLanguage, service, waiting, step, holdUntil,
    status,connectionNote,
    micActive,
    micMuted,
    speakerMuted,
    speaking,
    transcripts,
    smsList,
    errorMsg,
    verifiedName,
    verifyError,
    refreshJudgeProof,
    startCall,
    endCall,
    toggleMicMute,
    toggleSpeakerMute,
    talkToPerson,
    sendTextTurn,
    submitKeypadOtp,
    micWaveform,micWaveformReady,
  } = useVoiceCall();

  const [draft, setDraft] = useState("");
  const [emailDraft, setEmailDraft] = useState("");
  const [otpInput, setOtpInput] = useState("");
  const isEmailStep = step === "email" || step === "email-confirm" || step === "form-email" || step === "otp-email";
  React.useEffect(() => {
    if (isEmailStep && emailPreview) setEmailDraft(emailPreview);
    else if (!isEmailStep) setEmailDraft("");
  }, [isEmailStep, emailPreview]);

  const transcriptRef=React.useRef<HTMLDivElement>(null);
  React.useEffect(()=>{
    const el=transcriptRef.current;
    if(el)el.scrollTop=el.scrollHeight;
  },[transcripts]);
  const connecting = status === "connecting";
  const isLive = status === "active" || status === "escalated";

  const handleOtpSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (waiting || !otpInput.trim() || !isLive) return;
    submitKeypadOtp(otpInput.trim());
    setOtpInput("");
  };


  const [tab,setTab]=useState(route);
  const [phoneVisible,setPhoneVisible]=useState(false);
  const [voiceEngine,setVoiceEngine]=useState<'gemini'|'standard'>('gemini');
  React.useEffect(()=>{
    if(tab!=='call') return;
    let stopped=false, timer=0;
    async function publish(){
      const panel=document.querySelector<HTMLElement>('.phone-frame');
      if(panel){
        // Send only displayed caller information, never keypad input or staff data.
        const text=Array.from(panel.querySelectorAll<HTMLElement>(
          '.phone-header span:last-child,.sms-bubble,.sms-empty,[role="status"],article,.android-summary'
        )).map(el=>{const copy=el.cloneNode(true) as HTMLElement;copy.querySelectorAll('button,input,select').forEach(n=>n.remove());return Array.from(copy.childNodes,n=>n.textContent?.trim()).filter(Boolean).join(' · ')}).filter(Boolean).join('\n\n');
        try {
          await fetch('http://127.0.0.1:8776/panel',{method:'POST',
            headers:{'Content-Type':'application/json'},body:JSON.stringify({panel:text}),
            signal:AbortSignal.timeout(2500)});
        } catch { /* The optional Android bridge is not running. */ }
      }
      if(!stopped)timer=window.setTimeout(publish,2000);
    }
    void publish();
    return ()=>{stopped=true;window.clearTimeout(timer)};
  },[tab]);
  const [intro,showIntro]=useState(()=>route()==='call'&&!matchMedia('(prefers-reduced-motion: reduce)').matches);
  const closeIntro=React.useCallback(()=>showIntro(false),[]);
  const [pending,setPending]=useState(0);
  React.useEffect(()=>{
    const change=()=>setTab(route());window.addEventListener('popstate',change);
    const count=async()=>{try{const r=await fetch('/api/queue-count');if(r.ok)setPending((await r.json()).count)}catch{}};
    void count();const id=setInterval(count,import.meta.env.DEV?5000:15000);
    return ()=>{clearInterval(id);window.removeEventListener('popstate',change)};
  },[]);
  function navigate(next:string){
    const target=next==='phone'?'/phone':next==='call'?'/':'/?dashboard='+next;
    history.pushState({},'',target);setTab(next);
  }
  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (waiting || !draft.trim() || !isLive) return;
    sendTextTurn(draft.trim(), lang);
    setDraft("");
  };

  if(tab==='book')return <BookForm/>;
  if(tab==='pay')return <PayOrder/>;
  if(tab==='pitch')return <PitchPage onOpenApp={navigate}/>;
  return (

    <>
    {intro&&<Intro close={closeIntro}/>}
    <div className={"page "+(intro?"page-under-intro":"page-ready")}>
      <header className="topbar">
        <div className="brand-block">
          <VaniLogo variant="header" isLive={isLive} speaking={playing||speaking} onClick={()=>showIntro(true)} title="Replay Vani intro"/>
          <p className="subtitle">
            CarePlus Hospital · Patna
            {isLive&&<span className="queue-pill" style={{marginLeft:8,background:'#dcf7ed',color:'#085f50'}}>Live</span>}
            {afterHours&&<span className="queue-pill" style={{marginLeft:8,background:'#fef3c7',color:'#92400e'}}>After-hours</span>}
          </p>
        </div>
        <div className="mode-toggle workspace" aria-label="Workspace">
           {[["call",isLive?"Voice Call · Live":"Voice Call"],["live","Live Calls"],["console","Console ("+pending+")"],["reception","Reception"],["review","Quality"],["","Database"],["architecture","Architecture"]].map(([key,title])=>
             <button key={key} className={"btn-pill "+(key==="architecture"?"arch-tab ":"")+(tab===key?"active":"")} aria-pressed={tab===key} onClick={()=>navigate(key)}>{title}</button>)}
        </div>
      </header>
      {tab!=="call"&&isLive&&<div className="live-strip" role="status">Voice call active · {micMuted?"Mic muted":"Mic enabled"}
         <button className="btn-chip" onClick={toggleMicMute}>{micMuted?"Unmute":"Mute"}</button>
         <button className="btn-chip" onClick={()=>navigate("call")}>Return to call</button>
         <button className="btn-chip" onClick={endCall}>End call</button>
      </div>}
      {tab==="phone"?<PhoneView
        status={status} isLive={isLive} connecting={connecting} connectionNote={connectionNote}
        playing={playing} speaking={speaking} micMuted={micMuted} speakerMuted={speakerMuted}
        waiting={waiting} step={step} transcripts={transcripts} verifiedBookings={verifiedBookings}
        errorMsg={errorMsg} startCall={startCall} endCall={endCall}
        toggleMicMute={toggleMicMute} toggleSpeakerMute={toggleSpeakerMute}
        sendTextTurn={sendTextTurn} submitKeypadOtp={submitKeypadOtp}
        onExit={()=>navigate('call')}
      />:tab==="architecture"?<Architecture/>:tab!=="call"&&<Dashboard view={tab} key={tab}/>}
      <div style={{display:tab==='call'?'block':'none'}}><PhoneCallMonitor onVisible={setPhoneVisible}/></div>
      {tab==="call"&&!phoneVisible&&voiceEngine==="gemini"&&<GeminiLivePanel onSwitchStandard={()=>setVoiceEngine('standard')}/>}
      <main className="layout" style={{display:tab==="call"&&!phoneVisible&&voiceEngine==="standard"?"grid":"none"}}>
        <section className="call-panel">
          <div className="call-controls">
            {connecting ? (
              <>
                <span role="status" aria-live="polite">{connectionNote}</span>
                <button type="button" className="btn-secondary" onClick={endCall}>Cancel</button>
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
              className="btn-chip"
              disabled={isLive || connecting}
              onClick={() => setVoiceEngine('gemini')}
            >
              Use HD Voice
            </button>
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
              <svg className="mic-waveform" viewBox="0 0 96 28" role="img" aria-label={micMuted ? "Microphone muted" : micWaveformReady ? "Live microphone waveform" : "Microphone level unavailable. Check browser microphone permission."}>
                <title>{micMuted ? "Microphone muted" : micWaveformReady ? "Live microphone waveform" : "Microphone level unavailable. Check browser microphone permission."}</title>
                <path d={`M0 14 ${micWaveform.map((sample,index)=>`L ${index*2} ${14-sample*12}`).join(" ")}`} />
              </svg>
            </div>
          </div>


          {step==="checkout" && <div className="email-review" role="status"><strong>Choose payment</strong><button className="btn-chip" disabled={waiting} onClick={()=>sendTextTurn("email")}>Email link</button><button className="btn-chip" disabled={waiting} onClick={()=>sendTextTurn("sms")}>SMS link</button><button className="btn-chip" disabled={waiting} onClick={()=>sendTextTurn("both")}>Both</button><button className="btn-chip" disabled={waiting} onClick={()=>sendTextTurn("pay at reception")}>Pay at reception</button></div>}
          {step==="payment-choice" && <div className="email-review" role="status">
            <strong>How would you like to receive the payment link?</strong>
            <button className="btn-chip" disabled={waiting} onClick={()=>sendTextTurn("email")}>Email</button>
            <button className="btn-chip" disabled={waiting} onClick={()=>sendTextTurn("sms")}>SMS</button>
            <button className="btn-chip" disabled={waiting} onClick={()=>sendTextTurn("both")}>Both</button>
            <button className="btn-chip" disabled={waiting} onClick={()=>sendTextTurn("pay at reception")}>Pay at reception</button>
          </div>}
          {isEmailStep && <form className="email-review" role="status" onSubmit={(e)=>{e.preventDefault();const val=emailDraft.trim();if(waiting||!val)return;const same=Boolean(emailPreview&&val.toLowerCase()===emailPreview.toLowerCase()&&step==="email-confirm");void sendTextTurn(same?"yes":val);}}>
            <strong>{emailPreview?"Confirm or fix email":"Type email address"}</strong>
            <input
              type="email"
              value={emailDraft}
              onChange={(e)=>setEmailDraft(e.target.value)}
              placeholder="name@gmail.com"
              disabled={waiting}
              autoComplete="email"
              aria-label="Email address"
              style={{flex:'1 1 200px',padding:'6px 10px',borderRadius:8,border:'1px solid #cbd5e1',fontSize:'0.88rem',minWidth:180}}
            />
            <button type="submit" className="btn-chip" disabled={waiting||!emailDraft.trim()}>{emailPreview&&emailDraft.trim().toLowerCase()===emailPreview.toLowerCase()?"Yes, send here":"Save & check"}</button>
            <button type="button" className="btn-chip" disabled={waiting} onClick={()=>sendTextTurn("cancel")}>Cancel</button>
            <small style={{width:'100%',color:'#64748b'}}>Browser voice often mishears spelled names — typing here is instant and exact.</small>
          </form>}
          {step && step!=="checkout" && step!=="payment-choice" && !isEmailStep && <div role="status" style={{background:"#e6f6f3",padding:12,borderRadius:10}}>
            <strong>{service==="Lookup" ? (step==="lookup-otp" ? "Enter your six-digit code" : "Find your booking") : <>{service} booking · {step==="otp"?"Verify mobile":step}</>}</strong>
            {holdUntil>0 && <> · Hold ends at {new Date(holdUntil*1000).toLocaleTimeString("en-IN",{timeZone:"Asia/Kolkata"})} IST</>}
            <button className="btn-chip" disabled={waiting} onClick={()=>sendTextTurn("Cancel")}>Stop this request</button>
          </div>}
          {hint&&<small role="status">{hint}</small>}
          {errorMsg && <div className="alert">{errorMsg}</div>}

          {(() => {
            const hasUser=transcripts.some(t=>t.role==='user');
            const hasResolved=transcripts.some(t=>t.card?.kind==='confirmed');
            const hasHandoff=transcripts.some(t=>t.card?.kind==='handoff');
            const stage=hasHandoff?4:hasResolved?3:hasUser?2:isLive?1:0;
            const steps=[['01','Answer'],['02','Understand'],['03','Resolve'],['04','Hand off']];
            return <div className="flow-stepper" aria-label="Call progress">
              {steps.map(([num,label],i)=>{
                const n=i+1;
                return <div key={num} className={`flow-step ${stage>n?'is-done':stage===n?'is-active':''}`}>
                  <span>{num}</span><strong>{label}</strong>
                </div>;
              })}
            </div>;
          })()}
          <div ref={transcriptRef} className="transcript-box">
            {transcripts.length === 0 ? (
              <p className="placeholder">
                Tap <strong>Start Voice Call</strong> and speak or type below.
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

                  {t.card&&<div className={"action-card action-"+t.card.kind}><span className="action-dot">{t.card.kind==='confirmed'?'✓':t.card.kind==='handoff'?'→':'•'}</span><div><strong>{t.card.title}</strong><div className="action-sub">{t.card.detail}</div></div></div>}
                  {t.tags&&t.tags.length>0&&<div className="context-pills">{t.tags.map((tag,i)=><span key={`${tag}-${i}`} className="context-pill">{tag}</span>)}</div>}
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
              inputMode={step==="lookup-otp"?"numeric":step==="email"||step==="form-email"?"email":"text"}
              placeholder={step==="lookup-otp"?"Six-digit code":step==="lookup-email"?"Booking ID, phone or email":step==="email-confirm"?"Yes or corrected email":step.includes("email")?"name@example.com":isLive ? "Type your question or answer…" : "Start call first..."}
              disabled={!isLive}
            />
            <button type="submit" disabled={waiting || !isLive || !draft.trim()}>
              Send Turn
            </button>
          </form>

          <div className="quick-demos">
            <button className="btn-chip" disabled={!isLive||!!step} onClick={()=>sendTextTurn("Book a bed")}>Book a bed</button>
            <button className="btn-chip" disabled={!isLive||!!step||waiting} onClick={()=>sendTextTurn("Book an appointment")}>Book a doctor</button>
            <button className="btn-chip" disabled={!isLive||!!step||waiting} onClick={()=>sendTextTurn("Book a lab test")}>Book a lab test</button>
            <button className="btn-chip" disabled={!isLive||!!step||waiting} onClick={()=>sendTextTurn("Check my booking")}>Check my booking</button>
          </div>
        </section>

        <aside className="phone-panel" aria-label="Caller verification and payment">
          <div className="phone-frame">
            <div className="phone-notch" />
            <div className="phone-header">
              <span>Caller Verification</span>
              <span style={{ fontSize: "0.72rem", color: verifiedName ? "#34d399" : "#94a3b8" }}>
                {verifiedName ? `Verified: ${verifiedName}` : "Unverified"}
              </span>
            </div>

            {isLive && step==="otp" && <div className="sms-bubble">
              <p>{smsEnabled?"Check your SMS.":"Demo mode. No SMS was sent."}</p>
              {mobileSuffix && <button type="button" className="btn-mini" disabled={waiting}
                onClick={()=>{setOtpInput("");void requestSmsCode()}}>
                {smsEnabled?"Resend SMS":"Send real SMS"} to +91 ••••••{mobileSuffix}
              </button>}
              <small> Use only your own number. SMS charges may apply.</small>
            </div>}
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
                <p className="sms-empty">{smsEnabled?"Check your phone for the SMS code. Enter it here.":"Your demo code and booking receipts appear here."}</p>
              ) : (
                smsList.map((sms) => (
                  <div key={sms.id} className="sms-bubble">
                    <div className="sms-sender">{sms.sender}</div>
                    <div>{sms.message}</div>
                  </div>
                ))
              )}
            </div>

            {deposit&&step!=="payment-choice"&&!step.startsWith("email")&&<div className="android-summary"><Payment key={deposit.reference} {...deposit} sms={smsEnabled} pay={pay} check={()=>sendTextTurn('Check payment status')}/></div>}
            {verifiedBookings.length>0&&<div className="sms-list" aria-label="Verified bookings">
              {verifiedBookings.map(b=><div key={b.reference} className="sms-bubble">
                <div className="sms-sender">Verified · {b.reference}{b.patient?` · ${b.patient}`:''} ({b.service})</div>
                <div><strong>{b.resource}</strong> · {b.when}</div>
                <div style={{fontSize:'0.75rem',color:'#94a3b8'}}>{b.status} · {b.payment}</div>
              </div>)}
            </div>}
            {checkinPass&&<div className="sms-bubble" style={{background:'#f0fdf4',borderColor:'#86efac',color:'#14532d',textAlign:'center'}}>
              <div className="sms-sender" style={{color:'#15803d'}}>Check-In QR Pass · {checkinPass.reference}</div>
              <img src={checkinPass.qrUrl} alt={`Check-in QR for ${checkinPass.reference}`} width={132} height={132} style={{background:'#fff',padding:6,borderRadius:10,border:'1px solid #bbf7d0',margin:'6px auto',display:'block'}}/>
              <small style={{display:'block',color:'#166534'}}>Show at reception for instant one-scan check-in.</small>
            </div>}
            {paymentNote&&<div role="status">{paymentNote}</div>}
            <AppointmentReminders revision={transcripts.length} onChange={() => void refreshJudgeProof()}/>
          </div>
        </aside>
      </main>
    </div>
    </>
  );
}
export default App;
