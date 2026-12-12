import { useCallback, useEffect, useRef, useState } from "react";

export type VoiceMode = "optimized" | "naive";
export type CallStatus = "idle" | "connecting" | "active" | "escalated" | "ended";

export interface TranscriptItem {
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
    0: { transcript: string };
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
async function post(route:string, body:object) {
  const response=await fetch('/api/'+route,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(!response.ok) throw Error(route);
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
  const [voice,setVoice]=useState('af_heart');
  const [speed,setSpeed]=useState(.9);
  const [records,setRecords]=useState<RecordsData>({});
  const [judgeProof,proof]=useState<Partial<JudgeProof>>({});
  const [smsList,setSms]=useState<SmsMessage[]>([]);
  const [verifiedName,verify]=useState('');
  const [verifyError,otpError]=useState('');
  const pin=useRef('');
  const topic=useRef('');
  const live=useRef(false), muted=useRef(false), silent=useRef(false), busy=useRef(false);
  const turn=useRef(0);
  const ctx=useRef<AudioContext|null>(null);
  const source=useRef<AudioBufferSourceNode|null>(null);
  const mic=useRef<BrowserSpeechRecognition|null>(null);
  const Recognition=getSpeechRecognitionCtor();
  const refreshJudgeProof=useCallback(async()=>{
    try {const res=await fetch('/api/records'); if(res.ok)setRecords(await res.json());}
    catch {error('Unable to load the CarePlus records.');}
  },[]);
  function pause(){
    const r=mic.current; mic.current=null;
    if(r){r.onresult=r.onend=r.onerror=null;r.stop();}
    setSpeaking(false);setActive(false);
  }
  function quiet(){
    if(source.current){source.current.onended=null;source.current.stop();source.current=null;}
  }
  function listen(){
    if(!live.current||busy.current||muted.current||mic.current||!Recognition)return;
    const r=new Recognition();
    mic.current=r;r.lang='en-IN';r.continuous=false;r.interimResults=false;
    r.addEventListener('speechstart',()=>{if(mic.current===r)setSpeaking(true)});
    r.onresult=e=>{if(mic.current===r)void latest.current(e.results[e.resultIndex][0].transcript)};
    r.onerror=e=>{
      if(e.error==='no-speech')return;
      pause();muted.current=true;setMuted(true);
      error('Mic unavailable ('+e.error+'). Use text or unmute to retry.');
    };
    r.onend=()=>{mic.current=null;setActive(false);setSpeaking(false);setTimeout(listen,250)};
    try{r.start();setActive(true)}catch{pause();error('Use text or retry the microphone.')}
  }
  function message(role:TranscriptItem['role'],text:string){
    setLog(items=>[...items,{id:crypto.randomUUID(),role,text,ts:Date.now()}]);
  }
  function finish(){
    source.current=null;busy.current=false;listen();
  }
  async function sendTextTurn(question:string,_lang?:string,replay=false){
    if(!live.current||!question.trim())return;
    if(busy.current&&!source.current)return;
    pause();quiet();busy.current=true;error('');
    const id=++turn.current, start=performance.now();
    let text=question;
    try{
      if(!replay){
        message('user',question);
        const result=await (await post('ask',{question,topic:topic.current})).json();
        if(id!==turn.current)return;
        topic.current=result.topic;text=result.reply;
        message('assistant',text);
        void refreshJudgeProof();
        const ms=Math.round(performance.now()-start);
        proof(p=>({...p,scheduling_adapter:'CarePlus SQLite',booking_ref:text.match(/A\d+|bed number \d+ for you/i)?.[0]??p.booking_ref,
          latest_turn:{ms_to_first_audio:0,time_to_useful_result_ms:ms},
          timeline:[...(p.timeline??[]),{stage:result.source,ts:new Date().toISOString(),detail:{answer:text}}]}));
      }
      if(silent.current)return finish();
      const audio=await (await post('voice',{voice,speed,text,mode})).arrayBuffer();
      if(id!==turn.current)return;
      const context=ctx.current!;
      const buffer=await context.decodeAudioData(audio);
      if(id!==turn.current)return;
      if(silent.current)return finish();
      const player=context.createBufferSource();
      player.buffer=buffer;player.connect(context.destination);source.current=player;
      player.onended=finish;player.start();
      const ms=Math.round(performance.now()-start);
      latency({turnId:String(id),clientDeltaMs:ms,mode});
      proof(p=>({...p,latest_turn:{...p.latest_turn,ms_to_first_audio:ms}}));
    }catch{
      if(id===turn.current){error('Could not complete the turn. Check the records before retrying a booking.');finish();}
    }
  }
  const latest=useRef(sendTextTurn);
  latest.current=sendTextTurn;
  function endCall(){
    live.current=false;turn.current++;busy.current=false;pause();quiet();
    void ctx.current?.close();ctx.current=null;setStatus('ended');
  }
  useEffect(()=>{
    void refreshJudgeProof();
    const timer=setInterval(refreshJudgeProof,5000);
    return ()=>{clearInterval(timer);if(live.current)endCall()};
  },[refreshJudgeProof]);
  function startCall(){
    ctx.current=new AudioContext();void ctx.current.resume();
    setId(makeSessionId());setLog([]);proof({});latency(null);topic.current='';
    muted.current=silent.current=false;setMuted(false);setSilent(false);
    verify('');otpError('');pin.current=String(100000+Math.floor(Math.random()*900000));
    setSms([{id:'demo',sender:'CarePlus · Demo',message:'Mock verification code '+pin.current,ts:Date.now()}]);
    live.current=true;setStatus('active');error(Recognition?'':'Use Chrome for voice input. Text is available.');
    listen();
  }
  return {sessionId,status,mode,micActive,micMuted,speakerMuted,speaking,audioLevel:speaking?1:0,
    transcripts,smsList,lastLatency,errorMsg,verifiedName,verifyError,judgeProof,refreshJudgeProof,
    providerInfo:{stt:'browser-speech',tts:'Kokoro'},speechRecognitionSupported:!!Recognition,
    startCall,endCall,toggleMode,sendTextTurn,voice,setVoice,speed,setSpeed,records,
    toggleMicMute(){muted.current=!muted.current;setMuted(muted.current);if(muted.current)pause();else listen()},
    toggleSpeakerMute(){silent.current=!silent.current;setSilent(silent.current);if(source.current){quiet();finish()}},
    talkToPerson(){message('system','Local demo only. No live receptionist is connected.')},
    submitKeypadOtp(value:string){
      if(value===pin.current&&pin.current){verify('Demo caller');pin.current='';otpError('')}
      else otpError('Invalid demo code.');
    }
  };
}
