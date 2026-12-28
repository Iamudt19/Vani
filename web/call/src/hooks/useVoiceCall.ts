import {command, resemblesPlayback} from "./conversation";
import {reminderMailbox} from './reminderMailbox';
import {MultilingualMicrophone} from './multilingualMicrophone';
import {failedReplyMessage,requireAssistantReply} from './replyMessages';
import { useCallback, useEffect, useRef, useState } from "react";

const speechLocale = (lang:string) => lang==='kn'?'kn-IN':lang==='en'?'en-IN':'hi-IN';
const localCall=location.port==='8789'&&['localhost','127.0.0.1'].includes(location.hostname);
function initialLanguage(){
  if(!localCall)return 'en';
  try{
    const saved=localStorage.getItem('vani.localVoiceLanguage');
    if(saved&&['hi','en','kn','hinglish'].includes(saved))return saved;
  }catch{/* Storage may be unavailable. */}
  return 'en';
}

function hindiDoctorTranscript(result:SpeechRecognitionEventLike['results'][number]){
  const top=result[0].transcript.trim();
  // Only resolve a misheard surname in a short availability question.
  const query=/^(?:डॉ\.?|डॉक्टर|डाक्टर|doctor|dr\.?)\s*([\p{L}\p{M}]+)\s+(?:कब|किस समय|कितने बजे)\s+(?:मिलेंगे|मिलते हैं|आएंगे|आएँगे|उपलब्ध हैं|फ्री हैं|अवेलेबल हैं)[।?.]?$/iu;
  const original=top.match(query);
  const known=/^(?:शर्मा|वर्मा|गुप्ता|कुमार|सिंह|sharma|verma|gupta|kumar|singh)$/i;
  if(!original||known.test(original[1]))return top;
  const names=new Set(Array.from(result as unknown as ArrayLike<{transcript:string}>)
    .map(a=>a.transcript.trim().match(query)?.[1]??'').filter(n=>known.test(n)));
  return names.size===1?top.replace(original[1],[...names][0]):top;
}
const voiceForLanguage = (lang:string, voice:string) => lang==='kn'?'kn_soumya':lang==='en'?voice:voice==='am_michael'?'hm_omega':'hf_alpha';

export type VoiceMode = "optimized" | "naive";
export type CallStatus = "idle" | "connecting" | "active" | "escalated" | "ended";

export interface TranscriptItem {
  card?:{title:string;detail:string;kind:string};
  tags?:string[];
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
  report: string;
  mode: VoiceMode;
  audioRequestMs?: number;
  ttsQueueMs?: number;
  ttsSynthesisMs?: number;
  networkAndOverheadMs?: number;
  browserPlaybackStartMs?: number;
}

interface BrowserSpeechRecognition extends EventTarget {
  maxAlternatives:number;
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
class ApiError extends Error {
  constructor(message:string, readonly status:number, readonly detail:Record<string,unknown>){super(message)}
}
async function post(route:string, body:object, signal?:AbortSignal) {
  const started=performance.now();
  const request=new AbortController();
  const cancel=()=>request.abort();
  signal?.addEventListener('abort',cancel,{once:true});
  if(signal?.aborted)request.abort();
  const timeout=window.setTimeout(cancel,route==='voice'?20000:route==='session'||route==='call'?60000:25000);
  try{
    const response=await fetch('/api/'+route,{signal:request.signal,method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(!response.ok){
      const detail=await response.json().catch(()=>({}));
      throw new ApiError(typeof detail.error==='string'?detail.error:'Request failed.',response.status,detail);
    }
    // Consume before releasing the deadline: delayed response bodies must not
    // leave a call or voice request waiting indefinitely.
    const payload=await response.arrayBuffer();
    const headers=new Headers(response.headers);
    headers.set('X-Vani-Client-Request-Ms',String(performance.now()-started));
    return new Response(payload,{status:response.status,headers});
  }finally{
    window.clearTimeout(timeout);
    signal?.removeEventListener('abort',cancel);
  }
}

async function localPost(route:string,body:object,signal:AbortSignal,retry:boolean){
  try{return await post(route,body,signal)}
  catch(exc){
    if(!retry||!(exc instanceof TypeError)||signal.aborted||
       !['127.0.0.1','localhost'].includes(location.hostname))throw exc;
    await new Promise(resolve=>window.setTimeout(resolve,250));
    if(signal.aborted)throw exc;
    return post(route,body,signal);
  }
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
  const [lang,setLang]=useState(initialLanguage);
  const language=useRef(lang);
  const [voice,setVoice]=useState('af_heart');
  const activeVoice=voiceForLanguage(lang,voice);
  const [context,setContext]=useState<string[]>([]);
  const [mobileSuffix,setMobileSuffix]=useState('');
  const [smsEnabled,setSmsEnabled]=useState(false);
  const [deposit,setDeposit]=useState<{reference:string;amount:number;razorpay:boolean;link?:string}|null>(null);
  const [verifiedBookings,setVerifiedBookings]=useState<Array<{reference:string;service:string;resource:string;patient?:string;when:string;payment:string;status:string}>>([]);
  const [afterHours,setAfterHours]=useState(false);
  const [checkinPass,setCheckinPass]=useState<{reference:string;qrUrl:string;url:string}|null>(null);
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
    const payload=JSON.stringify({session:session.current});
    if(navigator.sendBeacon){
      navigator.sendBeacon('/api/end',new Blob([payload],{type:'application/json'}));
    }else{
      void fetch('/api/end',{method:'POST',keepalive:true,headers:{'Content-Type':'application/json'},body:payload}).catch(()=>{});
    }
    session.current='';
  }
  useEffect(()=>{
    const onHide=()=>release();
    window.addEventListener('pagehide',onHide);
    return ()=>window.removeEventListener('pagehide',onHide);
  },[]);
  const topic=useRef('');
  const live=useRef(false), muted=useRef(false), silent=useRef(false), busy=useRef(false);
  const turn=useRef(0);
  const submitting=useRef(false);
  const prefetchTimer=useRef<number|undefined>(undefined);
  const lastPrefetch=useRef('');
  const [waiting,setWaiting]=useState(false);
  const ctx=useRef<AudioContext|null>(null);
  const micStream=useRef<MediaStream|null>(null);
  const micSource=useRef<MediaStreamAudioSourceNode|null>(null);
  const micAnalyser=useRef<AnalyserNode|null>(null);
  const localV8=useRef(false);
  const lastVoiceAt=useRef(0);
  const activeStep=useRef("");
  const lastSpeech=useRef(0);
  const micMuteGain=useRef<GainNode|null>(null);
  const micFrame=useRef<number|null>(null);
  const [micWaveform,setMicWaveform]=useState<number[]>(()=>Array(48).fill(0));
  const [micWaveformReady,setMicWaveformReady]=useState(false);
  const source=useRef<AudioBufferSourceNode|null>(null);
  const mic=useRef<BrowserSpeechRecognition|null>(null);
  const multilingualStt=useRef(false);
  const multilingualMic=useRef<MultilingualMicrophone|null>(null);
  const [playing,setPlaying]=useState(false);
  const [hint,setHint]=useState('');
  const [barge,setBarge]=useState(false);
  const allowInterrupt=useRef(false);
  const output=useRef<GainNode|null>(null);
  const lastReply=useRef('');
  const echoUntil=useRef(0);
  const opening=useRef<AbortController|null>(null);
  const [connectionNote,setConnectionNote]=useState('');
  const pendingVoice=useRef<AbortController|null>(null);
  const pendingAsk=useRef<AbortController|null>(null);
  const browserUtterance=useRef<SpeechSynthesisUtterance|null>(null);
  const browserSpeechReject=useRef<((reason:Error)=>void)|null>(null);
  const browserStartTimer=useRef<number|undefined>(undefined);
  const browserVoiceChoice=useRef<boolean|null>(null);
  const voiceFailed=useRef(false);
  const [browserVoice,setBrowserVoice]=useState(false);
  const browserVoiceSupported=typeof window!=='undefined'&&'speechSynthesis' in window&&typeof SpeechSynthesisUtterance!=='undefined';
  const selectedTts=useRef('server');
  const [ttsLabel,setTtsLabel]=useState('Server voice');
  const Recognition=getSpeechRecognitionCtor();
  const refreshJudgeProof=useCallback(async()=>{
    try {const res=await fetch('/api/directory'); if(res.ok)setRecords((await res.json()).directory);}
    catch {error('Unable to load the CarePlus records.');}
  },[]);
  function volume(value:number){
    if(output.current)output.current.gain.value=value;
  }
  function stopMicMeter(){
    if(micFrame.current!==null){
      cancelAnimationFrame(micFrame.current);
      micFrame.current=null;
    }
    micSource.current?.disconnect();
    micAnalyser.current?.disconnect();
    micMuteGain.current?.disconnect();
    micSource.current=null;
    micAnalyser.current=null;
    micMuteGain.current=null;
    micStream.current?.getTracks().forEach(track=>track.stop());
    micStream.current=null;
    setMicWaveformReady(false);
    setMicWaveform(Array(48).fill(0));
  }
  async function startMicMeter(context:AudioContext){
    if(!navigator.mediaDevices?.getUserMedia)return;
    try{
      const stream=await navigator.mediaDevices.getUserMedia({
        audio:{echoCancellation:true,noiseSuppression:true,autoGainControl:true}
      });
      if(ctx.current!==context||!live.current){
        stream.getTracks().forEach(track=>track.stop());
        return;
      }
      stream.getAudioTracks().forEach(track=>track.enabled=!muted.current);
      stopMicMeter();
      const analyser=context.createAnalyser();
      analyser.fftSize=256;
      analyser.smoothingTimeConstant=.35;
      const source=context.createMediaStreamSource(stream);
      const silentGain=context.createGain();
      silentGain.gain.value=0;
      source.connect(analyser);
      analyser.connect(silentGain);
      silentGain.connect(context.destination);
      micStream.current=stream;
      setMicWaveformReady(true);
      micSource.current=source;
      micAnalyser.current=analyser;
      micMuteGain.current=silentGain;
      const samples=new Uint8Array(analyser.fftSize);
      let lastUpdate=0;
      const draw=(time:number)=>{
        if(micAnalyser.current!==analyser||ctx.current!==context)return;
        if(time-lastUpdate>=33){
          analyser.getByteTimeDomainData(samples);
          const rms=Math.sqrt(samples.reduce((sum,v)=>sum+((v-128)/128)**2,0)/samples.length);
          if(rms>.018&&mic.current)lastVoiceAt.current=time;
          if(lastSpeech.current && mic.current){
            if(rms>.018)lastSpeech.current=time;
            else if(time-lastSpeech.current>=400){
              lastSpeech.current=0;
              // Request the final transcript, never act on an interim choice.
              try{mic.current.stop()}catch{/* Recognition already ended. */}
            }
          }
          const stride=Math.max(1,Math.floor(samples.length/48));
          const points=Array.from({length:48},(_,index)=>{
            const value=(samples[Math.min(samples.length-1,index*stride)]-128)/128;
            return Math.max(-1,Math.min(1,value*4));
          });
          setMicWaveform(points);
          lastUpdate=time;
        }
        micFrame.current=requestAnimationFrame(draw);
      };
      micFrame.current=requestAnimationFrame(draw);
    }catch{
      setMicWaveformReady(false);
      setMicWaveform(Array(48).fill(0));
    }
  }
  function pause(){
    multilingualMic.current?.stop();multilingualMic.current=null;
    const r=mic.current;mic.current=null;
    if(r){r.onresult=r.onend=r.onerror=null;r.stop()}
    volume(1);setSpeaking(false);setActive(false);
  }
  function quiet(){

    pendingVoice.current?.abort();pendingVoice.current=null;
    if(browserUtterance.current){
      browserUtterance.current.onend=browserUtterance.current.onerror=null;
      window.speechSynthesis?.cancel();browserUtterance.current=null;
      echoUntil.current=performance.now()+300;
    }
    window.clearTimeout(browserStartTimer.current);browserStartTimer.current=undefined;
    browserSpeechReject.current?.(new DOMException('Voice cancelled','AbortError'));browserSpeechReject.current=null;
    if(source.current){
      source.current.onended=null;source.current.stop();source.current.disconnect();
      source.current=null;echoUntil.current=performance.now()+300;
    }
    output.current?.disconnect();output.current=null;setPlaying(false);
  }
  function interrupt(){
    if(submitting.current||!busy.current)return;
    turn.current++;quiet();busy.current=false;setHint('');listen();
  }
  function listen(){
    lastVoiceAt.current=0;
    const slowEntry=['otp','mobile','email','name','pickup','destination'].some(field=>activeStep.current.includes(field));
    if(!live.current||submitting.current||muted.current||mic.current||multilingualMic.current)return;
    if(busy.current&&(!(source.current||browserUtterance.current)||!allowInterrupt.current))return;
    if(multilingualStt.current&&MultilingualMicrophone.supported()){
      // Don't transcribe the assistant's own playback as a patient request.
      if(busy.current)return;
      const recorder=new MultilingualMicrophone(session.current,{
        silenceMs:slowEntry?900:400,
        transcript:(text,detected,speechEnd)=>{
          if(multilingualMic.current!==recorder||!live.current)return;
          // Only auto-switch language when the actual transcript script is Hindi/Kannada;
          // do NOT let Deepgram multi mis-tag short English date/time replies as Hindi!
          const hasDevanagari=/[\u0900-\u097F]/.test(text);
          const hasKannada=/[\u0C80-\u0CFF]/.test(text);
          if(hasKannada){language.current='kn';setLang('kn');}
          else if(hasDevanagari){language.current='hi';setLang('hi');}
          else if(detected==='en' && language.current!=='en' && !/\b(aaj|kal|parso|baje|subah|shaam|kya|kitna|chahiye|nahi|haan)\b/i.test(text)){
            // Keep English when user speaks clear English
          }
          interrupt();
          void latest.current(text,language.current,false,false,speechEnd);
        },
        speech:active=>{if(multilingualMic.current===recorder){setSpeaking(active);setHint(active?'Listening…':'Transcribing…');}},
        waveform:samples=>{
          if(multilingualMic.current!==recorder)return;
          setMicWaveformReady(samples!==null);
          setMicWaveform(samples??Array(48).fill(0));
        },
        error:message=>{if(multilingualMic.current===recorder){pause();muted.current=true;setMuted(true);error(message);}},
      });
      multilingualMic.current=recorder;setActive(true);
      void recorder.start();
      return;
    }
    if(!Recognition)return;
    const r=new Recognition();
    mic.current=r;r.lang=speechLocale(language.current);
    lastSpeech.current=0;
    if(localV8.current)r.maxAlternatives=5;
    r.continuous=false;r.interimResults=true;
    let overlapped=false;
    let started=false;
    function speechStarted(){
      if(mic.current!==r)return;
      setHint('');setSpeaking(true);
      if(!started){started=true;overlapped=!!(source.current||browserUtterance.current)||performance.now()<echoUntil.current}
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
      let text=localV8.current&&result.isFinal&&!step&&r.lang==='hi-IN'
        ?hindiDoctorTranscript(result):result[0].transcript.trim();
      if(localV8.current&&result.isFinal&&!step&&/^when is (?:doctor|dr\.?) [a-z]+(?: [a-z]+)? available[?.]?$/i.test(text)
         &&!/(sharma|verma|singh|gupta|kumar|cancel|not|emergency|pain|help)/i.test(text)){
        const alternatives=Array.from(result as unknown as ArrayLike<{transcript:string}>)
          .map(a=>a.transcript.trim()).filter(t=>/^when is (?:doctor|dr\.?) (?:sharma|verma|singh|gupta|kumar) available[?.]?$/i.test(t));
        if(new Set(alternatives).size===1)text=alternatives[0];
      }
      if(!text)return;
      const echo=(overlapped||source.current||browserUtterance.current||(!started&&performance.now()<echoUntil.current))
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
      if(result.isFinal===false){
        if(!lastSpeech.current&&!slowEntry)lastSpeech.current=performance.now();
        if(!['otp','mobile','email'].some(k=>step.includes(k)))setHint(text);
        // Speculative read-only pre-fetch while the caller is still talking.
        const q=text.trim();
        if(q.length>=5 && q!==lastPrefetch.current && !slowEntry){
          window.clearTimeout(prefetchTimer.current);
          prefetchTimer.current=window.setTimeout(()=>{
            lastPrefetch.current=q;
            void fetch('/api/prefetch',{method:'POST',headers:{'Content-Type':'application/json'},
              body:JSON.stringify({session:session.current,question:q,lang:language.current})}).catch(()=>{});
          },220);
        }
        return;
      }
      lastSpeech.current=0;
      window.clearTimeout(prefetchTimer.current);
      lastPrefetch.current='';
      const confidence=result[0].confidence;
      // Chrome Android often reports lower confidence (0.35–0.54) on mobile mics.
      if(confidence && confidence<(overlapped ? .45 : .15)){
        volume(1);
        setSpeaking(false);started=false;overlapped=false;
        setHint('I missed that. Please say it again or type your answer.');
        if(!source.current && !browserUtterance.current && !silent.current && !busy.current){
          void latest.current(language.current==='kn'?'ಕ್ಷಮಿಸಿ, ಕೇಳಿಸಲಿಲ್ಲ. ಮತ್ತೊಮ್ಮೆ ಹೇಳುತ್ತೀರಾ?':language.current==='en'?'Sorry, I missed that. Could you repeat it?':'मुझे सुनाई नहीं दिया। कृपया फिर से बोलें।',undefined,true);
        }
        return;
      }
      const speechEnd=lastVoiceAt.current;
      interrupt();
      void latest.current(text,undefined,false,false,speechEnd);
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
      volume(1);mic.current=null;setActive(false);setSpeaking(false);setTimeout(listen,100);
    };
    try{r.start();setActive(true)}catch{pause();error('Use text or retry the microphone.')}
  }
  function message(role:TranscriptItem['role'],text:string,card?:TranscriptItem['card'],safety=false,tags?:string[]){
    setLog(items=>[...items,{id:crypto.randomUUID(),role,text,card,safety,tags,ts:Date.now()}]);
  }
  function finish(){
    quiet();busy.current=false;listen();
  }
  function allowBrowserVoice(){
    if(browserVoiceChoice.current===null){
      browserVoiceChoice.current=window.confirm(language.current==='hi'
        ?'क्या ब्राउज़र इस कॉल के जवाब पढ़कर सुनाए? ब्राउज़र जवाब अपने वॉइस प्रदाता को भेज सकता है। मना करने पर जवाब चैट में दिखेंगे।'
        :'Read replies aloud using browser speech for this call? Your browser may send replies to its voice provider. Choose Cancel for text replies.');
      setBrowserVoice(browserVoiceChoice.current);
      if(browserVoiceChoice.current)message('system',language.current==='hi'
        ?'ब्राउज़र की वॉइस सेवा चालू है। आप इसे कॉल के दौरान बंद कर सकते हैं।'
        :'Browser speech service enabled. You can turn it off during this call.');
    }
    return browserVoiceChoice.current;
  }
  async function playBrowserReply(text:string,id:number,rate:number){
    if(id!==turn.current||silent.current)return null;
    if(!browserVoiceSupported)throw Error('Browser voice is unavailable. Read the reply in chat.');
    allowBrowserVoice();
    if(!browserVoiceChoice.current){setTtsLabel('Text');finish();return null}
    setTtsLabel('Browser voice');
    return await new Promise<number>((resolve,reject)=>{
      // Clause-by-clause streaming TTS: speak the first sentence/clause right
      // away while queuing remaining clauses sequentially for lower perceived lag.
      const rawChunks=text.length>90
        ? (text.match(/[^.?!।;]+[.?!।;]*/g)??[text]).map(s=>s.trim()).filter(Boolean)
        : [text];
      const chunks:string[]=[];
      for(const part of rawChunks){
        if(chunks.length && chunks[chunks.length-1].length<28)chunks[chunks.length-1]+=' '+part;
        else chunks.push(part);
      }
      const voices=window.speechSynthesis.getVoices();
      const langPrefix=language.current==='kn'?'kn':language.current==='en'?'en':'hi';
      const matching=voices.filter(v=>v.lang.toLowerCase().startsWith(langPrefix));
      const score=(v:SpeechSynthesisVoice)=>{
        const n=v.name.toLowerCase();
        let s=mode==='optimized'&&v.localService?40:0;
        if(n.includes('neerja')||n.includes('swara')||n.includes('ananya')||n.includes('aria')||n.includes('ava')||n.includes('jenny')||n.includes('samantha'))s+=10;
        if(n.includes('natural')||n.includes('online')||n.includes('neural'))s+=8;
        if(n.includes('google'))s+=6;
        if(v.lang.toLowerCase()===speechLocale(language.current).toLowerCase())s+=5;
        if(n.includes('female'))s+=2;
        if(n.includes('espeak')||n.includes('compact'))s-=10;
        return s;
      };
      const chosenVoice=[...matching].sort((a,b)=>score(b)-score(a))[0]??null;
      if(language.current==='kn'&&!chosenVoice){
        reject(Error('Kannada voice is unavailable on this device. The reply is available in chat.'));
        return;
      }
      let started=false;
      let idx=0;
      const speakNext=()=>{
        if(id!==turn.current||silent.current){finish();return;}
        const piece=chunks[idx++];
        if(!piece){finish();return;}
        const utterance=new SpeechSynthesisUtterance(piece);
        utterance.lang=speechLocale(language.current);
        utterance.rate=Math.max(0.88,Math.min(1.05,rate));
        utterance.pitch=1.04;
        utterance.voice=chosenVoice;
        browserUtterance.current=utterance;browserSpeechReject.current=reject;
        if(idx===1){
          browserStartTimer.current=window.setTimeout(()=>{
            if(browserUtterance.current===utterance){quiet();reject(Error('Browser audio did not start. The reply is available in chat.'))}
          },5000);
        }
        utterance.onstart=()=>{
          if(idx===1){
            window.clearTimeout(browserStartTimer.current);browserStartTimer.current=undefined;
            if(id!==turn.current)return;
            started=true;browserSpeechReject.current=null;setPlaying(true);setHint('');resolve(performance.now());listen();
          }
        };
        utterance.onend=()=>{
          if(browserUtterance.current===utterance&&id===turn.current){
            if(idx<chunks.length)speakNext();
            else finish();
          }
        };
        utterance.onerror=()=>{
          if(browserUtterance.current!==utterance||id!==turn.current)return;
          if(!started)reject(Error('Browser voice could not start. Read the reply in chat.'));
          error('Audio could not play. The reply is available in chat.');finish();
        };
        window.speechSynthesis.speak(utterance);
      };
      speakNext();
    });
  }
  function toggleBrowserVoice(){
    if(!browserVoiceSupported)return;
    if(!live.current){setHint('Start a call to choose browser voice.');return}
    if(browserVoiceChoice.current===true){
      browserVoiceChoice.current=false;setBrowserVoice(false);
      if(browserUtterance.current){turn.current++;quiet();busy.current=false;listen()}
      setTtsLabel(selectedTts.current==='browser'||selectedTts.current==='text'?'Text':'Server voice');
      setHint('Browser voice disabled for this call. Replies remain available in chat.');
      return;
    }
    // Turning the explicit control on asks again after a prior decline.
    browserVoiceChoice.current=null;
    if(!allowBrowserVoice())return;
    setTtsLabel('Browser voice');
    // Replace only pending/failed speech; never replay over current audio or
    // cancel a booking request that is still awaiting its authoritative reply.
    if((pendingVoice.current||voiceFailed.current)&&!source.current&&lastReply.current&&!submitting.current&&!silent.current){
      const text=lastReply.current,id=++turn.current;
      quiet();busy.current=true;voiceFailed.current=false;error('');
      void playBrowserReply(text,id,speed).catch(()=>{
        if(id===turn.current){error('Browser audio unavailable. Read the reply in chat.');finish()}
      });
    }
  }
  async function sendTextTurn(question:string,_lang?:string,replay=false,requestSms=false,lastSpeech?:number){
    if(!live.current||!question.trim())return;
    if(submitting.current){error('Please wait for the previous response.');return;}
    if(!replay)setHint('');
    let rate=speed;
    if(!replay){
      const action=step && /^(pause|hold on|wait|रुकिए)$/i.test(question.trim()) ? undefined : command(question);
      if(action==='end'){requestEndCall();return}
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
    const recognition=lastSpeech?Math.max(0,Math.round(start-lastSpeech)):0;
    if(!replay)latency(null);
    const report=(stages:Record<string,number>,total:number)=>{
      if(lastSpeech)stages['Speech finalization']=recognition;
      const ranked=Object.entries(stages).sort((a,b)=>b[1]-a[1]);
      const origin=lastSpeech?'Estimated from speech end':lastSpeech===0?'From final transcript':'From submission';
      return origin+' · '+total+' ms · Longest stage: '+ranked[0][0]+' · '+ranked.map(([name,value])=>name+' '+Math.round(value)+' ms').join(' · ');
    };
    let voiceRequested=start;
    let text=question;let event:number|undefined;
    try{
      if(!replay){
        submitting.current=true;setWaiting(true);
        const isResendOtp=step==='otp'&&/\b(resend|re-?send|send\s+(?:again|new|another)|didn'?t\s+(?:get|receive)|not\s+received)\b|फिर से भेज|दोबारा भेज/i.test(question);
        message('user',step.startsWith('email')?'Email response':(requestSms||isResendOtp)?'Resend code requested':step==='otp'?'Verification code':step==='mobile'?'Mobile number provided':question);
        const controller=new AbortController();pendingAsk.current=controller;
        const fillerTimer=window.setTimeout(()=>{
          if(id===turn.current&&submitting.current)setHint(language.current==='kn'?'ಪರಿಶೀಲಿಸುತ್ತಿದ್ದೇನೆ…':language.current==='en'?'Checking that for you…':'जाँच रही हूँ…');
        },450);
        let result;
        try{
          const lookup=localV8.current&&!step&&!smsEnabled&&!requestSms&&
            /^(?:hello|hi|hey|namaste|नमस्ते|when is (?:doctor|dr\.?) (?:sharma|verma|singh|gupta|kumar) available|(?:डॉक्टर|डॉ\.?) (?:शर्मा|वर्मा|सिंह|गुप्ता|कुमार) कब मिलेंगे)[?.!।]?$/i.test(question.trim());
          result=await (await localPost('ask',{question,lang:_lang??language.current,sms:smsEnabled||requestSms,session:session.current,topic:topic.current,reminderMailbox:reminderMailbox()},controller.signal,lookup)).json();
        }finally{
          window.clearTimeout(fillerTimer);
          if(pendingAsk.current===controller)pendingAsk.current=null;
        }
        if(id!==turn.current)return;
        const reply=requireAssistantReply(result);
        submitting.current=false;setWaiting(false);
        const smsActive=typeof result.smsEnabled==='boolean'?result.smsEnabled:smsEnabled;
        if(typeof result.smsEnabled==='boolean')setSmsEnabled(result.smsEnabled);
        if(result.step==='otp'&&smsActive)setSms([]);
        setMobileSuffix(current=>result.step==='otp'?result.mobileSuffix??current:'');
        setService(result.service??'Bed');
        if((!step || service!==(result.service??'Bed')) && result.step){verify('');setSms([])}
        setEmailPreview(result.emailPreview??'');
        activeStep.current=result.step??(result.cancellationFailed?step:'');setStep(activeStep.current);
        setHold(current=>result.holdUntil??(result.cancellationFailed?current:0));
        if(result.cancelled){setSms([]);otpError('');setPaymentNote('');setContext([]);}
        if(result.step==='type'||result.step==='arrival'){verify('');setSms([])}
        if(!smsActive&&/^\d{6}$/.test(String(result.otp??'')))setSms([{id:'demo',sender:'CarePlus · Demo',message:'Mock verification code '+result.otp,ts:Date.now()}]);
        if(result.verified){verify(smsActive?'SMS verified':'Demo caller');otpError('');setSms([])}
        if(Array.isArray(result.bookings))setVerifiedBookings(result.bookings);
        if(typeof result.afterHours==='boolean')setAfterHours(result.afterHours);
        if(!localV8.current&&result.detectedLang&&['en','hi','kn','hinglish'].includes(result.detectedLang)&&result.detectedLang!==language.current){
          language.current=result.detectedLang;setLang(result.detectedLang);
        }
        if(result.booking)setSms([{id:result.booking,sender:'CarePlus · Booking',message:result.booking+' · '+result.state,ts:Date.now()}]);
        if(result.step!=='otp' && step==='otp' && !result.booking)setSms([]);
        topic.current=result.topic;text=reply;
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
          setDeposit(current=>{
            const reference=result.linkReference??result.reference??current?.reference;
            if(!reference)return null;
            if(current && current.reference===reference)return {...current,amount:result.amount??current.amount,link:result.link};
            return {reference,amount:result.amount,razorpay:true,link:result.link};
          });
        }
        if(result.booking){
          setPaymentNote('');
          setDeposit(result.deposit?{reference:result.booking,amount:result.deposit,razorpay:result.razorpay,link:result.link}:null);
        }
        if(result.checkinQrUrl){
          setCheckinPass({reference:result.paidReference||result.receptionReference||result.booking||'Booking',qrUrl:result.checkinQrUrl,url:result.checkinUrl||''});
        }
        const card=result.booking?{title:result.booking,detail:`${result.state} · Confirmation queued`,kind:'confirmed'}:
          result.link?{title:'Payment link ready',detail:result.deliveryState==='queued'?'Queued via Email / SMS':'Open on screen or check status',kind:'confirmed'}:
          result.handoff?{title:`Transferred to ${result.department}`,detail:`${result.handoff} · Summary of the call attached`,kind:'handoff'}:
          result.holdUntil?{title:'Temporary hold',detail:'Expires '+new Date(result.holdUntil*1000).toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata'})+' IST',kind:'hold'}:undefined;
        const modelTag=result.replyModel==='vani-v8'?'Vani v8':result.replyModel==='vani-v8-cached'?'Vani v8 (cached)':'';
        const tags=[...(modelTag?[modelTag]:[]),...(result.verified?['Caller verified']:[]),...(Array.isArray(result.context)?result.context.filter(Boolean):[])].slice(0,4);
        lastReply.current=text;message('assistant',text,card,result.safety,tags);
        if(import.meta.env.DEV)void refreshJudgeProof();
        const ms=Math.round(performance.now()-start);
        proof(p=>({...p,scheduling_adapter:'CarePlus '+(result.storage??'database'),booking_ref:result.booking??text.match(/A\d+|bed number \d+ for you/i)?.[0]??p.booking_ref,
          latest_turn:{ms_to_first_audio:0,time_to_useful_result_ms:ms},
          timeline:[...(p.timeline??[]),{stage:result.source,ts:new Date().toISOString(),detail:{answer:text}}]}));
      }
      if(silent.current)return finish();
      voiceRequested=performance.now();
      const answer=voiceRequested-start;
      if(browserVoiceChoice.current===true||selectedTts.current==='browser'||(language.current==='kn'&&selectedTts.current!=='text')){
        const started=await playBrowserReply(text,id,rate);
        if(started!==null&&id===turn.current){
          const ms=recognition+Math.round(started-start);
          if(!replay)latency({turnId:String(id),clientDeltaMs:ms,mode,report:report({Answer:answer,'Browser voice':started-voiceRequested},ms),browserPlaybackStartMs:Math.round(started-voiceRequested)});
          proof(p=>({...p,latest_turn:{...p.latest_turn,ms_to_first_audio:ms}}));
        }
        return;
      }
      if(selectedTts.current==='text')return finish();
      const controller=new AbortController();pendingVoice.current=controller;
      setHint('Preparing audio. Your reply is already available in chat.');
      const timeout=window.setTimeout(()=>controller.abort(),20000);
      // Start long answers at a sentence boundary. Never re-submit the action.
      const split=mode==='optimized' && text.length>110
        ? text.match(/^(.{24,100}?[!?।]|.{24,100}?(?<!\bDr)(?<!\bMr)(?<!\bMrs)(?<!\bMs)\.)\s+(.{24,})$/iu)
        : null;
      const requestAudio=(part:string)=>post('voice',{session:session.current,voice:voiceForLanguage(language.current,voice),speed:rate,text:part,mode},controller.signal);
      let audio:ArrayBuffer;
      let audioRequestMs:number|undefined,ttsQueueMs:number|undefined,ttsSynthesisMs:number|undefined;
      try{
        const response=await requestAudio(split?.[1]??text);
        audioRequestMs=Number(response.headers.get('X-Vani-Client-Request-Ms'));
        const timing=response.headers.get('Server-Timing')??'';
        const queue=timing.match(/tts_queue;dur=([\d.]+)/),synthesis=timing.match(/tts_synthesis;dur=([\d.]+)/);
        ttsQueueMs=queue?Number(queue[1]):undefined;ttsSynthesisMs=synthesis?Number(synthesis[1]):undefined;
        audio=await response.arrayBuffer();
      }finally{window.clearTimeout(timeout)}
      if(id!==turn.current)return;
      const audioReady=performance.now();
      const tail=split?requestAudio(split[2]).then(r=>r.arrayBuffer()).catch(()=>null):null;
      await playReply(audio,id,tail);
      if(!tail&&pendingVoice.current===controller)pendingVoice.current=null;
      if(id!==turn.current)return;
      const ms=recognition+Math.round(performance.now()-start);
      if(event)void post('timing',{event,session:session.current,ms}).catch(()=>{});
      const stages:Record<string,number>={Answer:answer,Playback:performance.now()-audioReady};
      const voiceTime=audioReady-voiceRequested;
      if(ttsQueueMs!==undefined&&ttsSynthesisMs!==undefined){
        stages.Queue=ttsQueueMs;stages.Synthesis=ttsSynthesisMs;
        stages['Voice transfer and overhead']=Math.max(0,voiceTime-ttsQueueMs-ttsSynthesisMs);
      }else stages['Voice request']=voiceTime;
      if(!replay)latency({turnId:String(id),clientDeltaMs:ms,mode,report:report(stages,ms),audioRequestMs,ttsQueueMs,ttsSynthesisMs,
        networkAndOverheadMs:audioRequestMs!==undefined&&ttsQueueMs!==undefined&&ttsSynthesisMs!==undefined?Math.max(0,audioRequestMs-ttsQueueMs-ttsSynthesisMs):undefined,
        browserPlaybackStartMs:Math.round(performance.now()-audioReady)});
      proof(p=>({...p,latest_turn:{...p.latest_turn,ms_to_first_audio:ms}}));
    }catch(exc){
      if(id!==turn.current)return;
      if(!submitting.current && exc instanceof ApiError && exc.status===409 && exc.detail.browserSpeechAllowed===true){
        selectedTts.current='browser';
        try{
          const fallback=performance.now();
          const started=await playBrowserReply(text,id,rate);
          if(!replay&&started!==null&&id===turn.current){
            const ms=recognition+Math.round(started-start);
            latency({turnId:String(id),clientDeltaMs:ms,mode,report:report({
              Answer:voiceRequested-start,'Server fallback':fallback-voiceRequested,'Browser voice':started-fallback
            },ms)});
          }
        }catch{if(id===turn.current){error('Voice unavailable. Your reply is available in chat.');finish()}}
        return;
      }
      const failedAsk=submitting.current;
      voiceFailed.current=!failedAsk;
      submitting.current=false;
      setWaiting(false);
      setHint('');
      const timedOut=exc instanceof DOMException&&exc.name==='AbortError';
      const unknownOutcome=exc instanceof ApiError&&exc.detail.outcomeUnknown===true;
      const serverBusy=exc instanceof ApiError&&(exc.status===502||exc.status===503||exc.status===504||exc.detail.retryable===true);
      if(failedAsk)message('assistant',failedReplyMessage(language.current,timedOut||unknownOutcome,serverBusy));
      const askError=timedOut||unknownOutcome
        ? 'The request could not be confirmed. Your last action may have completed; check booking or payment status before trying again.'
        : serverBusy?'The server is busy or updating right now. Please wait a moment and try again.'
        : exc instanceof ApiError?exc.message:'Could not get a reply. Check your connection and try again.';
      error(failedAsk ? askError : 'Audio unavailable or delayed. Your reply is available in chat; you can continue typing.');
      finish();
    }
  }

  async function playReply(audio:ArrayBuffer,id:number,tail:Promise<ArrayBuffer|null>|null=null){
    const context=ctx.current;
    if(id!==turn.current)return;
    if(!context)throw Error('Audio unavailable. Use the reply in chat.');
    if(context.state==='suspended'){
      let timer:number|undefined;
      try{
        await Promise.race([context.resume(),new Promise<never>((_,reject)=>{
          timer=window.setTimeout(()=>reject(Error('Audio playback is blocked. Use Replay to retry.')),3000);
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
    player.onended=async()=>{
      if(source.current!==player)return;
      if(!tail)return finish();
      const rest=await tail;
      if(id!==turn.current||source.current!==player)return;
      player.disconnect();output.current?.disconnect();source.current=null;
      try{
        if(!rest)throw Error();
        await playReply(rest,id);
      }catch{
        if(id===turn.current){error('Remaining audio unavailable. Read the full reply in chat.');finish()}
      }
    };
    player.start();
    listen();
  }
  const latest=useRef(sendTextTurn);
  latest.current=sendTextTurn;
  function requestEndCall(){
    if(localV8.current&&service==='Bed'&&holdUntil>Date.now()/1000&&step){
      const warning=language.current==='hi'
        ?'बेड अभी होल्ड पर है। कॉल बंद करने पर होल्ड हट जाएगा। कॉल बंद करें?'
        :'This bed is only on hold. Ending the call releases it. End the call anyway?';
      if(!window.confirm(warning))return;
    }
    endCall();
  }
  function endCall(){
    opening.current?.abort();
    opening.current=null;
    pendingAsk.current?.abort();pendingAsk.current=null;
    browserVoiceChoice.current=null;setBrowserVoice(false);voiceFailed.current=false;
    stopMicMeter();
    setConnectionNote('');
    setSmsEnabled(false);setHint('');lastReply.current='';setDeposit(null);setVerifiedBookings([]);release();submitting.current=false;setWaiting(false);activeStep.current='';setStep('');setEmailPreview('');setHold(0);live.current=false;turn.current++;busy.current=false;pause();quiet();
    void ctx.current?.close();ctx.current=null;setStatus('ended');
  }
  useEffect(()=>{
    if(status!=='active'&&status!=='escalated')return;
    const timer=window.setInterval(()=>{
      if(live.current&&!localV8.current&&session.current){
        void fetch('/api/heartbeat',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({session:session.current})}).catch(()=>{});
      }
    },20000);
    return ()=>clearInterval(timer);
  },[status]);

  useEffect(()=>{
    if(typeof window!=='undefined'&&'speechSynthesis' in window){
      window.speechSynthesis.getVoices();
    }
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
    setConnectionNote('Connecting to the hospital assistant…');
    setHint('');
    error('');
    const slow=window.setTimeout(()=>{
      if(opening.current===request)setConnectionNote('Still waiting for the server. It may be starting or the connection may be slow.');
    },3000);
    const timeout=window.setTimeout(()=>request.abort(),65000);
    ++turn.current;
    try{
      try{
        const context=new AudioContext();ctx.current=context;
        void context.resume().catch(()=>{});
      }catch{ctx.current=null}
      let sid=crypto.randomUUID();
      if(!import.meta.env.DEV){
        const issued=await (await localPost('session',{mailbox:reminderMailbox()},request.signal,true)).json();
        if(opening.current!==request)return;
        if(typeof issued.session!=='string'||!issued.session)throw Error('Unable to create a secure session.');
        sid=issued.session;
      }
      session.current=sid;
      browserVoiceChoice.current=null;setBrowserVoice(false);voiceFailed.current=false;
      const text=language.current==='en'
        ? 'Hello, this is CarePlus Hospital in Patna. How can I help you today?'
        : 'केयर प्लस अस्पताल में आपका स्वागत है। मैं आपकी कैसे मदद कर सकती हूँ?';
      // Establish the call independently of synthesis so a slow voice cannot
      // hold the text conversation on the connecting screen.
      const res=await localPost('call',{session:sid},request.signal,true);
      if(opening.current!==request)return;
      const openingData=await res.json();
      localV8.current=openingData.localV8===true;
      multilingualStt.current=openingData.multilingualSttConfigured===true;
      const label=openingData.session;
      if(opening.current!==request)return;
      if(!label)throw Error('Invalid call response');
      setId(label);
      setLog([]);
      proof({});
      latency(null);
      topic.current='';
      setContext([]);
      setDeposit(null);
      setCheckinPass(null);
      setPaymentNote('');
      muted.current=silent.current=false;
      setMuted(false);
      setSilent(false);
      verify('');
      otpError('');
      setSms([]);
      error(Recognition||(multilingualStt.current&&MultilingualMicrophone.supported())?'':'Voice input is unavailable on this device. Text is available.');
      live.current=true;
      const isMobile=/Android|iPhone|iPad|iPod/i.test(navigator.userAgent)||matchMedia('(pointer: coarse)').matches;
      if(ctx.current&&!isMobile&&!multilingualStt.current)void startMicMeter(ctx.current);
      setStatus('active');
      const greeting=typeof openingData?.reply==='string'?openingData.reply:text;
      lastReply.current=greeting;message('assistant',greeting);
      if(typeof openingData.afterHours==='boolean')setAfterHours(openingData.afterHours);
      if(openingData.bookingEnabled===false){
        message('system','Booking is currently unavailable in this chat. I can help with hospital information. Please contact reception to reserve a service.');
      }
      selectedTts.current=openingData?.tts==='browser'&&openingData?.browserSpeechAllowed===true?'browser':openingData?.tts==='text'?'text':'server';
      setTtsLabel(selectedTts.current==='browser'?'Browser voice':selectedTts.current==='text'?'Text':'Server voice');
      void sendTextTurn(greeting,undefined,true);
    }catch{
      if(opening.current!==request)return;
      endCall();
      error('Could not connect to the hospital assistant. The server may be unavailable or the request timed out. Please try again.');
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
    if(!['en','hi','kn','hinglish'].includes(value))return;
    language.current=value;setLang(value);
    if(localCall){
      try{localStorage.setItem('vani.localVoiceLanguage',value)}catch{/* Session only. */}
    }
    if(localV8.current&&live.current){
      pause();
      if(!submitting.current){
        interrupt();
        listen();
      }
      return;
    }
    if(live.current&&!submitting.current){
      void latest.current('Please reply in '+(value==='kn'?'Kannada':value==='en'?'English':'Hindi'),value);
    }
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
  return {connectionNote,emailPreview,activeVoice,context,deposit,verifiedBookings,afterHours,checkinPass,pay,smsEnabled,setSmsEnabled,paymentNote,playing,barge,toggleBarge,hint,interrupt:interruptPlayback,lang,changeLanguage,service,waiting,step,holdUntil,sessionId,status,mode,micActive,micMuted,speakerMuted,speaking,audioLevel:speaking?1:0,
    browserVoice,browserVoiceSupported,toggleBrowserVoice,
    transcripts,smsList,lastLatency,errorMsg,verifiedName,verifyError,judgeProof,refreshJudgeProof,micWaveform,micWaveformReady,
    providerInfo:{stt:multilingualStt.current?'deepgram-multilingual':'browser-speech',tts:ttsLabel},speechRecognitionSupported:!!Recognition||MultilingualMicrophone.supported(),
    startCall,endCall:requestEndCall,toggleMode,sendTextTurn,voice,setVoice,speed,setSpeed,records,
    toggleMicMute(){
      muted.current=!muted.current;
      setMuted(muted.current);
      micStream.current?.getAudioTracks().forEach(track=>track.enabled=!muted.current);
      if(muted.current)pause();else listen();
    },
    toggleSpeakerMute(){silent.current=!silent.current;setSilent(silent.current);if(silent.current)interrupt()},
    talkToPerson(){void sendTextTurn('Talk to a person')},
    mobileSuffix,requestSmsCode:()=>sendTextTurn('resend code',undefined,false,true),
    submitKeypadOtp(value:string){
      if(step==='otp')void sendTextTurn(value);
      else otpError('Wait for the verification prompt.');
    }
  };
}
