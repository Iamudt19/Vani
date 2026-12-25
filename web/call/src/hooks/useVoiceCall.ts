import {command, resemblesPlayback} from "./conversation";
import {reminderMailbox} from './reminderMailbox';
import { useCallback, useEffect, useRef, useState } from "react";

export type VoiceMode = "optimized" | "naive";
export type CallStatus = "idle" | "connecting" | "active" | "escalated" | "ended";

export interface TranscriptItem {
  card?:{title:string;detail:string;kind:string};
  id: string;
  role: "user" | "assistant" | "system";
  text: string;
  partial?: boolean;
  safety?: boolean;
  filler?: boolean;
  proactive?: boolean;
  ts: number;
}

export interface SmsMessage {
  id: string;
  sender: string;
  message: string;
  ts: number;
}

export interface JudgeProof {
  staging_only: boolean;
  scheduling_adapter: string;
  session_id: string;
  booking_ref: string | null;
  patient_masked: { full_name: string | null; phone_masked: string | null };
  payments: Array<{ order_id: string; status: string; amount_inr: number; currency: string }>;
  reconciliation_cases: Array<{ case_id: string; reason: string; refund_status: string }>;
  handoffs: Array<{
    handoff_id: string;
    status: string;
    queue: string;
    assigned_owner: string;
    staff_id?: string | null;
    caller_notified_text: string;
  }>;
  timeline: Array<{ ts: string; stage: string; detail: Record<string, unknown> }>;
  latest_turn?: {
    ms_to_first_audio: number;
    time_to_useful_result_ms?: number;
    interruption_stop_ms?: number;
  } | null;
  timings_summary?: {
    p50_ms: number;
    useful_result_p50_ms?: number;
    interruption_stop_p50_ms?: number;
  };
}

export interface LastLatencySample {
  turnId: string;
  clientDeltaMs: number;
  mode: VoiceMode;
}

interface BrowserSpeechRecognition extends EventTarget {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  start(): void;
  stop(): void;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  onerror: ((ev: { error?: string }) => void) | null;
  onend: (() => void) | null;
}

interface SpeechRecognitionEventLike {
  resultIndex: number;
  results: ArrayLike<{
    isFinal: boolean;
    0: { transcript: string; confidence?:number };
  }>;
}

function getSpeechRecognitionCtor(): (new () => BrowserSpeechRecognition) | null {
  const w = window as unknown as {
    SpeechRecognition?: new () => BrowserSpeechRecognition;
    webkitSpeechRecognition?: new () => BrowserSpeechRecognition;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

function makeSessionId(): string {
  return `call-${Math.random().toString(36).slice(2, 10)}`;
}

type RecordsData = Record<string, (string|number|null)[][]>;
async function post(route:string, body:object, signal?:AbortSignal) {
  const response=await fetch('/api/'+route,{signal,method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(!response.ok) throw Error((await response.json().catch(()=>null))?.error || 'Request failed.');
  return response;
}

export function useVoiceCall(){
  const [sessionId,setId]=useState(makeSessionId);
  const [status,setStatus]=useState<CallStatus>('idle');
  const [mode,toggleMode]=useState<VoiceMode>('optimized');
  const [micActive,setActive]=useState(false);
  const [micMuted,setMuted]=useState(false);
  const [speakerMuted,setSilent]=useState(false);
  const [speaking,setSpeaking]=useState(false);
  const [transcripts,setLog]=useState<TranscriptItem[]>([]);
  const [errorMsg,error]=useState('');
  const [lastLatency,latency]=useState<LastLatencySample|null>(null);
  const [lang,setLang]=useState('en');
  const language=useRef('en');
  const [voice,setVoice]=useState('af_heart');
  const activeVoice=lang==='en'?voice:voice==='am_michael'?'hm_omega':'hf_alpha';
  const [context,setContext]=useState<string[]>([]);
  const [mobileSuffix,setMobileSuffix]=useState('');
  const [smsEnabled,setSmsEnabled]=useState(false);
  const [deposit,setDeposit]=useState<{reference:string;amount:number;razorpay:boolean;link?:string}|null>(null);
  const [paymentNote,setPaymentNote]=useState('');
  async function pay(action:string,extra:object={}){
    if(!deposit)return;
    const route=action==='order'?'create-order':action==='verify'?'verify-payment':action==='status'?'payment-status':'payment';
    const sid=session.current;
    const result=await (await post(route,{...extra,session:sid,reference:deposit.reference,action})).json();
    if(result.message && sid===session.current){
      setPaymentNote(result.message);
      if(result.state!=='Pending')setDeposit(current=>current?.reference===deposit.reference?null:current)
    }
    return result;
  }
  const [speed,setSpeed]=useState(.9);
  const [records,setRecords]=useState<RecordsData>({});
  const [judgeProof,proof]=useState<Partial<JudgeProof>>({});
  const [smsList,setSms]=useState<SmsMessage[]>([]);
  const [verifiedName,verify]=useState('');
  const [verifyError,otpError]=useState('');
  const session=useRef('');
  const [service,setService]=useState('Bed');
  const [emailPreview,setEmailPreview]=useState('');
  const [step,setStep]=useState('');
  const [holdUntil,setHold]=useState(0);
  function release(){
    if(!session.current)return;
    void fetch('/api/end',{method:'POST',keepalive:true,headers:{'Content-Type':'application/json'},body:JSON.stringify({session:session.current})}).catch(()=>{});
    session.current='';
  }
  const topic=useRef('');
  const live=useRef(false), muted=useRef(false), silent=useRef(false), busy=useRef(false);
  const turn=useRef(0);
  const submitting=useRef(false);
  const [waiting,setWaiting]=useState(false);
  const ctx=useRef<AudioContext|null>(null);
  const source=useRef<AudioBufferSourceNode|null>(null);
  const mic=useRef<BrowserSpeechRecognition|null>(null);
  const [playing,setPlaying]=useState(false);
  const [hint,setHint]=useState('');
  const [barge,setBarge]=useState(true);
  const allowInterrupt=useRef(true);
  const output=useRef<GainNode|null>(null);
  const lastReply=useRef('');
  const echoUntil=useRef(0);
  const opening=useRef<AbortController|null>(null);
  const [connectionNote,setConnectionNote]=useState('');
  const pendingVoice=useRef<AbortController|null>(null);
  const pendingAsk=useRef<AbortController|null>(null);
  const utterance=useRef<SpeechSynthesisUtterance|null>(null);
  const browserPreferred=useRef(false);
  const voiceFailed=useRef(false);
  const voiceText=useRef('');
  const [browserVoice,setBrowserVoice]=useState(false);
  const browserVoiceSupported=typeof window!=='undefined' && 'speechSynthesis' in window && 'SpeechSynthesisUtterance' in window;
  const Recognition=getSpeechRecognitionCtor();
  const refreshJudgeProof=useCallback(async()=>{
    try {const res=await fetch('/api/records'); if(res.ok)setRecords(await res.json());}
    catch {error('Unable to load the CarePlus records.');}
  },[]);
  function volume(value:number){
    if(output.current)output.current.gain.value=value;
  }
  function pause(){
    const r=mic.current;mic.current=null;
    if(r){r.onresult=r.onend=r.onerror=null;r.stop()}
    volume(1);setSpeaking(false);setActive(false);
  }
  function quiet(){
    pendingVoice.current?.abort();pendingVoice.current=null;
    if(utterance.current){
      utterance.current.onend=utterance.current.onerror=null;
      utterance.current=null;
      window.speechSynthesis.cancel();
      echoUntil.current=performance.now()+450;
    }
    if(source.current){
      source.current.onended=null;source.current.stop();source.current.disconnect();
      source.current=null;echoUntil.current=performance.now()+450;
    }
    output.current?.disconnect();output.current=null;setPlaying(false);
  }
  function interrupt(){
    if(submitting.current||!busy.current)return;
    turn.current++;quiet();busy.current=false;setHint('');listen();
  }
  function listen(){
    if(!live.current||submitting.current||muted.current||mic.current||!Recognition)return;
    if(busy.current&&(!(source.current||utterance.current)||!allowInterrupt.current))return;
    const r=new Recognition();
    mic.current=r;r.lang=language.current==='en'?'en-IN':'hi-IN';
    r.continuous=false;r.interimResults=true;
    let overlapped=false;
    let started=false;
    function speechStarted(){
      if(mic.current!==r)return;
      setHint('');setSpeaking(true);
      if(!started){started=true;overlapped=!!(source.current||utterance.current)||performance.now()<echoUntil.current}
      if(source.current){
        overlapped=true;
        // Keep the reply audible until recognition confirms a real interruption.
        volume(.65);
      }
    }
    r.addEventListener('speechstart',speechStarted);
    r.onresult=e=>{
      if(mic.current!==r)return;
      const result=e.results[e.resultIndex];
      if(!result)return;
      const text=result[0].transcript.trim();
      if(!text)return;
      const echo=(overlapped||source.current||utterance.current||(!started&&performance.now()<echoUntil.current))
        && resemblesPlayback(text,lastReply.current);
      if(echo){
        volume(1);
        if(result.isFinal){
          setHint('That sounded like part of my reply. Please repeat after playback or click Interrupt.');
          setSpeaking(false);started=false;overlapped=false;
        }
        return;
      }
      speechStarted();
      if(result.isFinal===false)return;
      const confidence=result[0].confidence;
      // Chrome can use zero when it has no score. Avoid sending uncertain
      // snippets to the booking flow, especially during overlapping playback.
      if(confidence && confidence<(overlapped ? .65 : .55)){
        volume(1);
        setSpeaking(false);started=false;overlapped=false;
        setHint('I missed that. Please say it again or type your answer.');
        if(!source.current && !utterance.current && !silent.current && !busy.current){
          void latest.current(language.current==='en'?'Sorry, I missed that. Could you repeat it?':'मुझे सुनाई नहीं दिया। कृपया फिर से बोलें।',undefined,true);
        }
        return;
      }
      interrupt();
      void latest.current(text);
    };
    r.onerror=e=>{
      if(e.error==='aborted'||e.error==='no-speech'){
        volume(1);
        if(!busy.current)setHint('Still listening. Say “repeat that” to hear the last answer.');
        return;
      }
      pause();muted.current=true;setMuted(true);
      error('Mic unavailable ('+e.error+'). Use text or unmute to retry.');
    };
    r.onend=()=>{
      if(mic.current!==r)return;
      volume(1);mic.current=null;setActive(false);setSpeaking(false);setTimeout(listen,250);
    };
    try{r.start();setActive(true)}catch{pause();error('Use text or retry the microphone.')}
  }
  function message(role:TranscriptItem['role'],text:string,card?:TranscriptItem['card'],safety=false){
    setLog(items=>[...items,{id:crypto.randomUUID(),role,text,card,safety,ts:Date.now()}]);
  }
  function finish(){
    quiet();busy.current=false;listen();
  }
  function playBrowserReply(text:string, id:number, rate:number){
    if(id!==turn.current || !browserVoiceSupported || silent.current)return false;
    const item=new SpeechSynthesisUtterance(text);
    item.lang=language.current==='en'?'en-IN':'hi-IN';
    item.rate=rate;
    utterance.current=item;
    item.onend=()=>{if(utterance.current===item){utterance.current=null;finish()}};
    item.onerror=()=>{
      if(utterance.current!==item)return;
      error('Browser voice is unavailable. The reply is still shown in the transcript.');
      finish();
    };
    setPlaying(true);setHint('');
    window.speechSynthesis.speak(item);
    listen();
    return true;
  }
  function toggleBrowserVoice(){
    if(!browserVoiceSupported)return;
    const enabled=!browserPreferred.current;
    browserPreferred.current=enabled;setBrowserVoice(enabled);
    // Only replace audio that is still being generated. Never replay over
    // already-playing audio, and never replace an in-flight answer request.
    if(enabled && (pendingVoice.current||voiceFailed.current) && voiceText.current && !submitting.current && !silent.current){
      const id=++turn.current;
      quiet();busy.current=true;voiceFailed.current=false;error('');
      playBrowserReply(voiceText.current,id,speed);
    }
  }
  async function sendTextTurn(question:string,_lang?:string,replay=false,requestSms=false){
    if(!live.current||!question.trim())return;
    if(submitting.current){error('Please wait for the previous response.');return;}
    if(!replay)setHint('');
    let rate=speed;
    if(!replay){
      const action=step && /^(pause|hold on|wait|रुकिए)$/i.test(question.trim()) ? undefined : command(question);
      if(action==='end'){endCall();return}
      if(action==='pause'){interrupt();setHint('Listening. Say “repeat that” to hear the reply again.');return}
      if(action){
        if(action!=='repeat'){
          rate=Math.max(.8,Math.min(1,Math.round((speed+(action==='slower'?-.1:.1))*10)/10));
          setSpeed(rate);setHint('Voice speed '+rate+'×');
        }
        if(!lastReply.current){if(action==='repeat')setHint('There is no answer to repeat yet.');return}
        if(silent.current){setHint('Unmute Audio to hear the last answer.');return}
        question=lastReply.current;replay=true;
      }
    }
    pause();quiet();busy.current=true;voiceFailed.current=false;error('');
    const id=++turn.current, start=performance.now();
    let text=question;let event:number|undefined;
    try{
      if(!replay){
        submitting.current=true;setWaiting(true);
        message('user',step.startsWith('email')?'Email response':requestSms?'Send code by SMS':step==='otp'?'Verification code':step==='mobile'?'Mobile number provided':question);
        const request=new AbortController();pendingAsk.current=request;
        const timeout=window.setTimeout(()=>request.abort(),120000);
        let result;
        try{
          result=await (await post('ask',{question,lang,sms:smsEnabled||requestSms,session:session.current,topic:topic.current,reminderMailbox:reminderMailbox()},request.signal)).json();
        }finally{
          window.clearTimeout(timeout);
          if(pendingAsk.current===request)pendingAsk.current=null;
        }
        if(id!==turn.current)return;
        submitting.current=false;setWaiting(false);
        if(result.smsEnabled || requestSms){setSmsEnabled(true);setSms([])}
        setMobileSuffix(result.mobileSuffix??'');
        setService(result.service??'Bed');
        if((!step || service!==(result.service??'Bed')) && result.step){verify('');setSms([])}
        setEmailPreview(result.emailPreview??'');
        setStep(result.step??'');setHold(result.holdUntil??0);
        if(result.step==='type'||result.step==='arrival'){verify('');setSms([])}
        if(result.otp)setSms([{id:'demo',sender:'CarePlus · Demo',message:'Mock verification code '+result.otp,ts:Date.now()}]);
        if(result.verified){verify(smsEnabled?'SMS verified':'Demo caller');otpError('');setSms([])}
        if(result.booking)setSms([{id:result.booking,sender:'CarePlus · Booking',message:result.booking+' · '+result.state,ts:Date.now()}]);
        if(result.step!=='otp' && step==='otp' && !result.booking)setSms([]);
        topic.current=result.topic;text=result.reply;
        event=result.event;setContext(result.context??[]);
        if(result.receptionReference){
          setDeposit(null);
          setPaymentNote("Pay at reception · Payment pending");
        }
        if(result.paidReference){
          setDeposit(current=>current?.reference===result.paidReference?null:current);
          setPaymentNote(result.reply);
        }
        if(result.link && !result.booking){
          setPaymentNote('');
          setDeposit(current=>current?{...current,link:result.link}:result.linkReference?{reference:result.linkReference,amount:result.amount,razorpay:true,link:result.link}:null);
        }
        if(result.booking){
          setPaymentNote('');
          setDeposit(result.deposit?{reference:result.booking,amount:result.deposit,razorpay:result.razorpay,link:result.link}:null);
        }
        const card=result.booking?{title:result.booking,detail:result.state,kind:'confirmed'}:
          result.handoff?{title:result.handoff,detail:result.department,kind:'handoff'}:
          result.holdUntil?{title:'Temporary hold',detail:'Expires '+new Date(result.holdUntil*1000).toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata'})+' IST',kind:'hold'}:undefined;
        lastReply.current=text;message('assistant',text,card,result.safety);
        if(import.meta.env.DEV)void refreshJudgeProof();
        const ms=Math.round(performance.now()-start);
        proof(p=>({...p,scheduling_adapter:'CarePlus '+(result.storage??'database'),booking_ref:result.booking??text.match(/A\d+|bed number \d+ for you/i)?.[0]??p.booking_ref,
          latest_turn:{ms_to_first_audio:0,time_to_useful_result_ms:ms},
          timeline:[...(p.timeline??[]),{stage:result.source,ts:new Date().toISOString(),detail:{answer:text}}]}));
      }
      if(silent.current)return finish();
      voiceText.current=text;
      if(browserPreferred.current && playBrowserReply(text,id,rate))return;
      const controller=new AbortController();pendingVoice.current=controller;
      setHint('Generating audio… You can switch to browser voice.');
      const timeout=window.setTimeout(()=>controller.abort(),90000);
      let audio:ArrayBuffer;
      try{
        audio=await (await post('voice',{voice:activeVoice,speed:rate,text,mode},controller.signal)).arrayBuffer();
      }finally{window.clearTimeout(timeout)}
      if(id!==turn.current)return;
      await playReply(audio,id);
      if(pendingVoice.current===controller)pendingVoice.current=null;
      if(id!==turn.current)return;
      const ms=Math.round(performance.now()-start);
      if(event)void post('timing',{event,session:session.current,ms}).catch(()=>{});
      latency({turnId:String(id),clientDeltaMs:ms,mode});
      proof(p=>({...p,latest_turn:{...p.latest_turn,ms_to_first_audio:ms}}));
    }catch{
      if(id!==turn.current)return;
      const failedAsk=submitting.current;
      voiceFailed.current=!failedAsk;
      submitting.current=false;
      setWaiting(false);
      setHint('');
      error(failedAsk ? 'Could not get a reply. Check your connection before retrying.' : 'Voice unavailable. The reply is shown in the transcript; select browser voice or Replay.');
      finish();
    }
  }

  async function playReply(audio:ArrayBuffer,id:number){
    const context=ctx.current;
    if(id!==turn.current)return;
    if(!context)throw Error('Audio playback is unavailable.');
    if(context.state==='suspended'){
      let timer:number|undefined;
      try{
        await Promise.race([context.resume(),new Promise<never>((_,reject)=>{
          timer=window.setTimeout(()=>reject(Error('Audio playback was blocked.')),3000);
        })]);
      }finally{window.clearTimeout(timer)}
    }
    const buffer=await context.decodeAudioData(audio);
    if(id!==turn.current)return;
    if(silent.current)return finish();
    const player=context.createBufferSource();
    output.current=context.createGain();
    output.current.connect(context.destination);
    player.buffer=buffer;
    player.connect(output.current);
    source.current=player;
    setPlaying(true);
    setHint('');
    player.onended=()=>{if(source.current===player)finish()};
    player.start();
    listen();
  }
  const latest=useRef(sendTextTurn);
  latest.current=sendTextTurn;
  function endCall(){
    opening.current?.abort();
    opening.current=null;
    pendingAsk.current?.abort();pendingAsk.current=null;
    setConnectionNote('');
    setSmsEnabled(false);setHint('');lastReply.current='';setDeposit(null);release();submitting.current=false;setWaiting(false);setStep('');setEmailPreview('');setHold(0);live.current=false;turn.current++;busy.current=false;pause();quiet();
    void ctx.current?.close();ctx.current=null;setStatus('ended');
  }
  useEffect(()=>{
    const leave=()=>{if(live.current || opening.current)endCall()};
    window.addEventListener("pagehide",leave);
    const timer=import.meta.env.DEV ? setInterval(refreshJudgeProof,5000) : undefined;
    const beat=import.meta.env.DEV ? setInterval(()=>{
      if(session.current)void post('call',{session:session.current}).catch(()=>{});
    },30000) : undefined;
    return ()=>{
      window.removeEventListener("pagehide",leave);
      clearInterval(timer);
      clearInterval(beat);
      leave();
    };
  },[refreshJudgeProof]);

  async function startCall(){
    if(opening.current || live.current)return;
    const request=new AbortController();
    opening.current=request;
    setStatus('connecting');
    setConnectionNote('Connecting to Render…');
    setHint('');
    error('');
    const slow=window.setTimeout(()=>{
      if(opening.current===request)setConnectionNote('Still connecting to the hospital service…');
    },3000);
    const timeout=window.setTimeout(()=>request.abort(),120000);
    ++turn.current;
    try{
      // Unlock audio from the user gesture. Text and browser voice still work
      // if this browser cannot create an AudioContext.
      try{
        const context=new AudioContext();ctx.current=context;
        void context.resume().catch(()=>{});
      }catch{/* AudioContext unavailable */}
      const sid=crypto.randomUUID();
      const text=language.current==='en'
        ? 'Hello, this is CarePlus Hospital in Patna. How can I help you today?'
        : 'केयर प्लस अस्पताल में आपका स्वागत है। मैं आपकी कैसे मदद कर सकती हूँ?';
      // Establish the session before requesting audio. A slow synthesizer
      // must not block the call or prevent the greeting appearing as text.
      const res=await post('call',{session:sid},request.signal);
      if(opening.current!==request)return;
      const label=(await res.json()).session;
      if(opening.current!==request)return;
      if(!label)throw Error('Invalid call response');
      session.current=sid;
      setId(label);
      setLog([]);
      proof({});
      latency(null);
      topic.current='';
      setContext([]);
      setDeposit(null);
      setPaymentNote('');
      muted.current=silent.current=false;
      setMuted(false);
      setSilent(false);
      verify('');
      otpError('');
      setSms([]);
      error(Recognition?'':'Use Chrome for voice input. Text is available.');
      live.current=true;
      setStatus('active');
      lastReply.current=text;
      message('assistant',text);
      void sendTextTurn(text,undefined,true);
    }catch{
      if(opening.current!==request)return;
      endCall();
      error('Could not start the call on Render. Please try again.');
    }finally{
      window.clearTimeout(slow);
      window.clearTimeout(timeout);
      if(opening.current===request){
        opening.current=null;
        setConnectionNote('');
      }
    }
  }
  function changeLanguage(value:string){
    language.current=value;setLang(value);
    if(mic.current){pause();setTimeout(listen,250)}
  }
  function interruptPlayback(){
    pause();interrupt();echoUntil.current=0;
    if(!muted.current)setHint('Listening. Say “repeat that” to replay the answer.');
  }
  function toggleBarge(){
    allowInterrupt.current=!allowInterrupt.current;setBarge(allowInterrupt.current);
    if(busy.current&&!allowInterrupt.current)pause();else listen();
  }
  return {connectionNote,emailPreview,activeVoice,context,deposit,pay,smsEnabled,setSmsEnabled,paymentNote,playing,barge,toggleBarge,hint,interrupt:interruptPlayback,lang,changeLanguage,service,waiting,step,holdUntil,sessionId,status,mode,micActive,micMuted,speakerMuted,speaking,audioLevel:speaking?1:0,
    browserVoice,browserVoiceSupported,toggleBrowserVoice,
    transcripts,smsList,lastLatency,errorMsg,verifiedName,verifyError,judgeProof,refreshJudgeProof,
    providerInfo:{stt:'browser-speech',tts:'Kokoro'},speechRecognitionSupported:!!Recognition,
    startCall,endCall,toggleMode,sendTextTurn,voice,setVoice,speed,setSpeed,records,
    toggleMicMute(){muted.current=!muted.current;setMuted(muted.current);if(muted.current)pause();else listen()},
    toggleSpeakerMute(){silent.current=!silent.current;setSilent(silent.current);if(silent.current)interrupt()},
    talkToPerson(){void sendTextTurn('Talk to a person')},
    mobileSuffix,requestSmsCode:()=>sendTextTurn('resend code',undefined,false,true),
    submitKeypadOtp(value:string){
      if(step==='otp')void sendTextTurn(value);
      else otpError('Wait for the verification prompt.');
    }
  };
}
