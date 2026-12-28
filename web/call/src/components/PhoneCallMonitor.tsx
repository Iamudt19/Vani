import {useEffect,useRef,useState} from 'react';
import {VaniLogo} from './VaniLogo';

type Snapshot={id?:string;available?:boolean;active:boolean;phase?:string;muted?:boolean;started?:number;partial?:string;timingMs?:Record<string,number>;transcriptionMs?:number;transcripts:{id:string;role:string;text:string;ts:number}[]};
export default function PhoneCallMonitor({onVisible}:{onVisible:(value:boolean)=>void}){
 const [state,setState]=useState<Snapshot>({active:false,transcripts:[]});
 const [dismissed,dismiss]=useState('');
 const [now,tick]=useState(Date.now());
 const box=useRef<HTMLDivElement>(null);
 useEffect(()=>{
  // The Android bridge exists only on the local development host.
  if(!['localhost','127.0.0.1','[::1]'].includes(location.hostname))return;
  let stopped=false;let timer:ReturnType<typeof setTimeout>;let controller:AbortController|undefined;
  const poll=async()=>{
   controller=new AbortController();const deadline=setTimeout(()=>controller?.abort(),4000);
   try{const result=await fetch('/api/phone/state',{signal:controller.signal});if(!result.ok)throw Error();const next=await result.json();if(!stopped)setState(next);}
   catch{if(!stopped)setState(previous=>({...previous,active:false,available:false,phase:'offline',partial:''}));}
   finally{clearTimeout(deadline);}
   if(!stopped)timer=setTimeout(poll,1500);
  };
  void poll();const clock=setInterval(()=>tick(Date.now()),1000);
  return()=>{stopped=true;controller?.abort();clearTimeout(timer);clearInterval(clock)};
 },[]);
 const visible=!!state.id&&state.id!==dismissed&&(state.active||state.transcripts.length>0);
 useEffect(()=>{onVisible(visible)},[visible,onVisible]);
 useEffect(()=>{if(box.current)box.current.scrollTop=box.current.scrollHeight},[state.transcripts.length,state.partial]);
 if(!visible)return null;
 const seconds=Math.max(0,Math.floor((now-(state.started??now))/1000));
 const duration=String(Math.floor(seconds/60)).padStart(2,'0')+':'+String(seconds%60).padStart(2,'0');
 const stages=Object.entries(state.timingMs??{}).sort((a,b)=>b[1]-a[1]);
 const label=state.available===false?'Connection lost · reconnecting…':!state.active?'Call ended':state.muted?'Microphone muted':state.phase==='speaking'?'Vani speaking':state.phase==='thinking'?'Thinking…':'Listening';
 return <section className="phone-monitor" aria-label="Android phone call">
  <aside className="phone-monitor-visual">
   <span className="phone-source">ANDROID · WI-FI CALL</span>
   <VaniLogo variant="hero" isLive={state.active} speaking={state.active&&(state.phase==='speaking'||!!state.partial)}/>
   <h2>Vani Phone</h2><p>100 · CarePlus reception</p>
   <div className={'phone-orb '+(state.active?'connected ':'')+(state.phase==='speaking'?'talking':'')} aria-label={label}>
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6.6 10.8a15.5 15.5 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.24 11.4 11.4 0 0 0 3.6.58 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.26.2 2.47.58 3.6a1 1 0 0 1-.25 1z"/></svg>
   </div><strong role="status">{label}</strong>{state.active&&<span className="phone-duration">{duration}</span>}
   {stages.length>0&&<small>Longest server stage · {stages[0][0]}<br/>{stages.map(([key,ms])=>key+' '+ms+' ms').join(' · ')}</small>}
   {!stages.length&&!!state.transcriptionMs&&<small>Local transcription: {state.transcriptionMs} ms</small>}
   <p className="phone-monitor-note">Audio plays on your phone. This view follows the same call.</p>
   {!state.active&&<button className="btn-secondary" onClick={()=>dismiss(state.id??'')}>Return to browser calling</button>}
  </aside>
  <div className="phone-monitor-chat"><div className="phone-chat-heading"><h2>Live conversation</h2><span>{state.active?'● Live':'Ended'}</span></div>
   <div ref={box} className="transcript-box phone-transcript" aria-live="polite">
    {state.transcripts.map(row=><div key={row.id} className={'msg msg-'+row.role}><span className="msg-role">{row.role==='user'?'Caller · Android':'Vani'}</span><p>{row.text}</p></div>)}
    {state.partial&&<div className="msg msg-user partial"><span className="msg-role">Caller · transcribing…</span><p>{state.partial}</p></div>}
   </div>
  </div>
 </section>
}
