import React,{useEffect,useState} from "react";
import {staffFetch} from "./staffAuth";
import {HandoffRoutingMap} from "./components/HandoffRoutingMap";

type Ticket={id:number;session:string;at:number;department:string;reason:string;priority:string;owner:string;status:string;summary?:string;transfer?:string};
type Review={session:string;at:number;language:string;service:string;stage:string;source:string;reference:string;latency:number;turns:number};
type QualityMetrics={
  calls_answered:number;
  handoffs_total:number;
  handoffs_urgent:number;
  avg_call_duration_s:number;
  volume_by_day:{day:string;date:string;Booking:number;General:number;Safety:number;Payment:number}[];
  top_reasons:{reason:string;count:number}[];
};
type EvalOutcome={scenario_id:string;category:string;passed:boolean;reasons:string[];latency_ms:number;turns?:number;duration_s?:number};
type EvalReport={
  available:boolean;
  total_scenarios?:number;
  passed_scenarios?:number;
  task_success_rate_pct?:number;
  emergency_red_flag_recall_pct?:number;
  escalation_precision_pct?:number;
  turn_latency_ms?:{p50_ms:number;p95_ms:number};
  outcomes:EvalOutcome[];
  live_reviews?:EvalOutcome[];
};
type ReadyHealth={
  ready?:boolean;
  database?:string;
  tts?:string;
  voiceConfigured?:boolean;
  smsConfigured?:boolean;
  emailConfigured?:boolean;
  paymentsConfigured?:boolean;
  livekitConfigured?:boolean;
  geminiConfigured?:boolean;
  afterHours?:boolean;
};
type SentimentInfo={level:'normal'|'amber'|'red';score:number;reasons:string[]};
type CallDetail={
  session:string;
  live:boolean;
  started:number;
  seen:number;
  ended:number|null;
  duration_s:number;
  messages?:{at:number;role:'caller'|'vani'|'staff_whisper';text:string;ref?:string}[];
  sentiment?:SentimentInfo;
  whisperPending?:{note:string;mode:string;at:number}|null;
  events:{at:number;language:string;service:string;stage:string;source:string;reference:string|null;latency:number|null}[];
  handoffs:{id:number;at:number;department:string;reason:string;priority:string;owner:string;status:string;summary?:string;transfer?:string}[];
  payments:{reference:string;amount:number;state:string;preference?:string;booking_state?:string;mode?:string}[];
};
type ActiveCall={session:string;started:number;seen:number;duration_s:number;turns:number;service:string;stage:string;language:string;reference:string;sentiment?:SentimentInfo;lastMessages?:{at:number;role:'caller'|'vani'|'staff_whisper';text:string}[]};
export type Summary={
  live:number;active_calls?:ActiveCall[];hourly:number[];median:number|null;states:string[];queues:string[];
  handoffs:Ticket[];reviews:Review[];quality?:QualityMetrics;
  payments:{reference:string;amount:number;state:string;preference?:string}[];razorpay:boolean
};
type Tables=Record<string,(string|number|null)[][]>;
const clock=(t:number)=>new Date(t*1000).toLocaleString("en-IN",{timeZone:"Asia/Kolkata"});

export function Console({data,tables,refresh,review,liveOnly=false}:{data:Summary;tables:Tables;refresh:()=>void;review:boolean;liveOnly?:boolean}){
 const [notice,setNotice]=useState('');
 const [callPhone,setCallPhone]=useState('');
 const [calling,setCalling]=useState(false);
 const [busy,setBusy]=useState(false);
 const [doc,choose]=useState(String(tables.doctors[1][0]));
 const [evals,setEvals]=useState<EvalReport|null>(null);
 const [evalSource,setEvalSource]=useState<'offline'|'live'>('offline');
 const [evalFilter,setEvalFilter]=useState('all');
 const [health,setHealth]=useState<ReadyHealth|null>(null);
 const [selectedSession,setSelectedSession]=useState('');
 const [callDetail,setCallDetail]=useState<CallDetail|null>(null);
 const [detailBusy,setDetailBusy]=useState(false);
 const [detailError,setDetailError]=useState('');
 const [whisperText,setWhisperText]=useState('');
 const [whisperMode,setWhisperMode]=useState<'prepend'|'replace'>('prepend');
 const [whisperBusy,setWhisperBusy]=useState(false);
 const [whisperStatus,setWhisperStatus]=useState('');
 const chatBoxRef=React.useRef<HTMLDivElement>(null);
 const userClosedRef=React.useRef('');

 async function openCall(session:string, silent=false){
   setSelectedSession(session);
   if(!silent){setDetailBusy(true);setDetailError('');userClosedRef.current='';}
   try{
     const r=await fetch(`/api/call-detail?session=${encodeURIComponent(session)}`,{cache:'no-store'});
     const j=await r.json();
     if(!r.ok)throw new Error(j.error||'Could not load call details.');
     setCallDetail(j);
   }catch(e){
     if(!silent)setDetailError(e instanceof Error?e.message:'Could not load call details.');
   }finally{
     if(!silent)setDetailBusy(false);
   }
 }
 // Auto-open the first active live call in Live Calls so live chat appears immediately.
 useEffect(()=>{
   if(!liveOnly)return;
   const liveList=data.active_calls??[];
   if(!liveList.length)return;
   const first=liveList[0].session;
   if(!selectedSession && userClosedRef.current!==first){
     void openCall(first);
   }
 },[liveOnly,data.active_calls,selectedSession]);
 // Silently refresh open live chat every 2.5s while the call is active.
 useEffect(()=>{
   if(!liveOnly||!selectedSession)return;
   const isActive=(data.active_calls??[]).some(c=>c.session===selectedSession)||Boolean(callDetail?.live);
   if(!isActive)return;
   const id=window.setInterval(()=>{void openCall(selectedSession,true);},2500);
   return ()=>window.clearInterval(id);
 },[liveOnly,selectedSession,data.active_calls,callDetail?.live]);
 // Keep live chat scrolled to the newest message.
 useEffect(()=>{
   const el=chatBoxRef.current;
   if(el)el.scrollTop=el.scrollHeight;
 },[callDetail?.messages?.length]);
 const active=data.handoffs.filter(h=>h.status!=="Resolved");
 const urgent=active.filter(h=>h.priority==="Urgent");
 const max=Math.max(...data.hourly,1);

 useEffect(()=>{
   if(!review)return;
   let cancelled=false;
   const loadMeta=async()=>{
     try{
       const [evRes,rdRes]=await Promise.all([fetch('/api/evals'),fetch('/ready')]);
       if(!cancelled&&evRes.ok)setEvals(await evRes.json());
       if(!cancelled&&rdRes.ok)setHealth(await rdRes.json());
     }catch{/* Keep previous state if offline */}
   };
   void loadMeta();
   return ()=>{cancelled=true};
 },[review]);

 async function update(payload:object){
   if(busy)return;
   setBusy(true);
   try{
    const r=await staffFetch('/api/manual',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    if(!r.ok)throw Error();
    setNotice((await r.json()).message);refresh();
   }catch{setNotice("Could not verify this change. Check the fields and refresh before retrying.")}
   finally{setBusy(false)}
 }
 function submit(e:React.FormEvent<HTMLFormElement>){
   e.preventDefault();
   const fields=Object.fromEntries(new FormData(e.currentTarget));
   if(window.confirm("Apply this update to CarePlus?"))void update(fields);
 }
 function doctors(){return tables.doctors.slice(1).map(d=><option key={String(d[0])} value={String(d[0])}>Dr {d[1]} · {d[2]}</option>)}

 if(liveOnly){
   const calls=data.active_calls??[];
   const flagged=calls.filter(c=>c.sentiment&&c.sentiment.level!=='normal').length;
   const recent=(data.reviews??[]).slice(0,12);
   return <div className="console-page">
     <div className="console-stats">
       <div className="stat-card"><span className="stat-label">Live calls now</span><strong className="stat-value">{calls.length}</strong></div>
       <div className="stat-card" style={flagged?{borderColor:'#f59e0b',background:'#fffbeb'}:undefined}><span className="stat-label">Flagged radar</span><strong className="stat-value" style={flagged?{color:'#b45309'}:undefined}>{flagged}</strong></div>
       <div className="stat-card"><span className="stat-label">Calls today</span><strong className="stat-value">{data.hourly.reduce((a,b)=>a+b,0)}</strong></div>
       <div className="stat-card"><span className="stat-label">Open handoffs</span><strong className="stat-value">{active.length}</strong></div>
       <div className="stat-card"><span className="stat-label">Median first audio</span><strong className="stat-value">{data.median==null?"—":data.median+" ms"}</strong></div>
     </div>
     <section className="console-section">
       <div className="section-head">
         <h2>Ongoing live calls ({calls.length})</h2>
         <div style={{display:'flex',gap:8,alignItems:'center',flexWrap:'wrap'}}>
           <form style={{display:'flex',gap:6}} onSubmit={async e=>{
             e.preventDefault();
             if(!callPhone.trim()||calling)return;
             setCalling(true);setNotice('');
             try{
               const r=await fetch('/api/twilio/call-me',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mobile:callPhone.trim()})});
               const isJson=r.headers.get('content-type')?.includes('application/json');
               const j=isJson?await r.json():null;
               setNotice(j?.message||j?.error||`Call request failed (HTTP ${r.status}).`);
               if(r.ok){setCallPhone('');refresh();}
             }catch(err){setNotice(err instanceof Error?`Could not reach call server: ${err.message}`:'Could not reach call server.')}
             finally{setCalling(false)}
           }}>
             <input type="tel" placeholder="10-digit SIM to call" value={callPhone} onChange={e=>setCallPhone(e.target.value)} style={{padding:'6px 10px',borderRadius:8,border:'1px solid #cbd5e1',width:165}}/>
             <button type="submit" className="btn-chip" disabled={calling||!callPhone.trim()}>{calling?'Dialing…':'Call SIM (Twilio)'}</button>
           </form>
           <button className="btn-chip" onClick={refresh}>Refresh</button>
         </div>
       </div>
       {notice&&<p role="status" style={{margin:'0 0 8px',fontWeight:600}}>{notice}</p>}
       {!calls.length
         ? <p style={{margin:0,color:'#64748b'}}>No active calls right now. Open <code>/phone</code> on one or more devices to monitor concurrent calls live (auto-refreshes every 5 seconds).</p>
         : <div className="review-grid">{calls.map(c=>{
             const sev=c.sentiment?.level??'normal';
             const border=selectedSession===c.session?'2px solid #0f766e':sev==='red'?'2px solid #dc2626':sev==='amber'?'2px solid #d97706':undefined;
             const bg=sev==='red'?'#fef2f2':sev==='amber'?'#fffbeb':undefined;
             return <button type="button" className="handoff-item" key={c.session}
               onClick={()=>void openCall(c.session)}
               style={{textAlign:'left',width:'100%',cursor:'pointer',border,background:bg}}>
               <div className="handoff-top">
                 <code>{c.session}</code>
                 <div style={{display:'flex',gap:4,flexWrap:'wrap'}}>
                   {sev==='red'&&<span className="queue-pill" style={{background:'#fee2e2',color:'#991b1b'}}>ESCALATE</span>}
                   {sev==='amber'&&<span className="queue-pill" style={{background:'#fef3c7',color:'#92400e'}}>WATCH</span>}
                   <span className="queue-pill" style={{background:'#dcf7ed',color:'#085f50'}}>LIVE · {c.duration_s}s</span>
                 </div>
               </div>
               <b>{c.service} · {c.stage}</b>
               <div>{c.turns} turns · {c.language}{c.reference?` · ${c.reference}`:''}</div>
               {(c.lastMessages??[]).length>0&&<div style={{marginTop:4,display:'grid',gap:2,fontSize:11.5,color:'#334155',borderTop:'1px solid #e2e8f0',paddingTop:4}}>
                 {(c.lastMessages??[]).map((m,mi)=><div key={mi} style={{overflow:'hidden',textOverflow:'ellipsis',whiteSpace:'nowrap'}}><strong>{m.role==='caller'?'Caller':m.role==='staff_whisper'?'Copilot':'Vani'}:</strong> {m.text}</div>)}
               </div>}
               {c.sentiment&&c.sentiment.reasons.length>0&&<small style={{color:sev==='red'?'#991b1b':'#92400e',fontWeight:600}}>{c.sentiment.reasons.join(' · ')}</small>}
               <small style={{color:'#0f766e',fontWeight:600}}>Click for full live chat →</small>
             </button>;
           })}</div>}
     </section>
     {selectedSession && (
       <section className="console-section" style={{border:'2px solid #0f766e'}}>
         <div className="section-head">
           <div>
             <h2 style={{margin:0}}>Call details · <code>{selectedSession}</code> {callDetail?.live&&<span className="queue-pill" style={{background:'#dcf7ed',color:'#085f50'}}>LIVE</span>}</h2>
             {callDetail&&<small>Started {clock(callDetail.started)} IST · Duration {callDetail.duration_s}s · {callDetail.events.length} logged turns</small>}
           </div>
           <div style={{display:'flex',gap:8}}>
             <button className="btn-chip" disabled={detailBusy} onClick={()=>void openCall(selectedSession)}>{detailBusy?'Loading…':'Refresh'}</button>
             <button className="btn-chip" onClick={()=>{userClosedRef.current=selectedSession;setSelectedSession('');setCallDetail(null);setDetailError('')}}>Close</button>
           </div>
         </div>
         {detailError&&<p role="alert" style={{color:'#991b1b'}}>{detailError}</p>}
         {detailBusy&&!callDetail&&<p>Loading call details…</p>}
         {callDetail&&(
           <div style={{display:'grid',gap:12,marginTop:8}}>
             {callDetail.sentiment&&callDetail.sentiment.level!=='normal'&&(
               <div style={{padding:'8px 12px',borderRadius:10,border:'1px solid '+(callDetail.sentiment.level==='red'?'#fca5a5':'#fcd34d'),background:callDetail.sentiment.level==='red'?'#fef2f2':'#fffbeb',color:callDetail.sentiment.level==='red'?'#991b1b':'#92400e',fontSize:12.5}}>
                 <strong>{callDetail.sentiment.level==='red'?'Escalation Alert':'Sentiment Watch'} (score {callDetail.sentiment.score}):</strong> {callDetail.sentiment.reasons.join(' · ')}
               </div>
             )}
             {callDetail.live&&(
               <form style={{display:'grid',gap:6,padding:10,borderRadius:10,border:'1px solid #c7d2fe',background:'#eef2ff'}} onSubmit={async e=>{
                 e.preventDefault();
                 if(!whisperText.trim()||whisperBusy)return;
                 setWhisperBusy(true);setWhisperStatus('');
                 try{
                   const r=await staffFetch('/api/whisper',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({session:selectedSession,note:whisperText.trim(),mode:whisperMode})});
                   const j=await r.json();
                   if(!r.ok)throw new Error(j.error||'Could not send whisper.');
                   setWhisperText('');
                   setWhisperStatus('Queued — Vani will speak this on the next turn.');
                   void openCall(selectedSession);
                 }catch(err){
                   setWhisperStatus(err instanceof Error?err.message:'Whisper failed.');
                 }finally{setWhisperBusy(false)}
               }}>
                 <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:8,flexWrap:'wrap'}}>
                   <strong style={{fontSize:12.5,color:'#312e81'}}>Whisper to Vani (Staff Copilot)</strong>
                   <div style={{display:'flex',gap:6,fontSize:11.5}}>
                     <label style={{display:'flex',gap:4,alignItems:'center'}}><input type="radio" name="wmode" checked={whisperMode==='prepend'} onChange={()=>setWhisperMode('prepend')}/> Add to reply</label>
                     <label style={{display:'flex',gap:4,alignItems:'center'}}><input type="radio" name="wmode" checked={whisperMode==='replace'} onChange={()=>setWhisperMode('replace')}/> Speak instead</label>
                   </div>
                 </div>
                 <div style={{display:'flex',gap:6,flexWrap:'wrap'}}>
                   <input type="text" maxLength={180} value={whisperText} onChange={e=>setWhisperText(e.target.value)} placeholder="Private instruction, e.g. offer 4 PM Dr. Gupta slot…" style={{flex:1,minWidth:200,padding:'6px 10px',borderRadius:8,border:'1px solid #a5b4fc'}}/>
                   <button type="submit" className="btn-chip" disabled={whisperBusy||!whisperText.trim()}>{whisperBusy?'Sending…':'Send whisper'}</button>
                 </div>
                 {(whisperStatus||callDetail.whisperPending)&&<small style={{color:'#3730a3',fontWeight:600}}>{whisperStatus||`Queued: "${callDetail.whisperPending?.note}"`}</small>}
               </form>
             )}
             <div>
               <h3 style={{margin:'0 0 6px'}}>Live chat &amp; confirmations {callDetail.live&&<span className="queue-pill" style={{background:'#dcf7ed',color:'#085f50',marginLeft:6}}>Auto-updating</span>}</h3>
               {!(callDetail.messages??[]).length
                 ? <p style={{margin:0,color:'#64748b'}}>Call connected — waiting for the first spoken turn…</p>
                 : <div ref={chatBoxRef} style={{display:'grid',gap:6,maxHeight:300,overflowY:'auto',padding:8,background:'#f8fafc',borderRadius:10,border:'1px solid #e2e8f0'}}>
                     {(callDetail.messages??[]).map((m,i)=><div key={i} style={{alignSelf:m.role==='caller'?'end':'start',background:m.role==='caller'?'#18181b':m.role==='staff_whisper'?'#eef2ff':'#fff',color:m.role==='caller'?'#fff':m.role==='staff_whisper'?'#312e81':'#0f172a',padding:'6px 10px',borderRadius:10,maxWidth:'85%',border:'1px solid '+(m.role==='staff_whisper'?'#a5b4fc':'#e2e8f0'),fontSize:12.5}}>
                       <small style={{opacity:.7,display:'block',fontSize:10.5}}>{m.role==='caller'?'Caller':m.role==='staff_whisper'?'Staff Copilot':'Vani'} · {clock(m.at)}</small>
                       {m.text}{m.ref&&<strong style={{display:'block',marginTop:2,color:'#0f766e'}}>Ref: {m.ref}</strong>}
                     </div>)}
                   </div>}
             </div>
             <div>
               <h3 style={{margin:'0 0 6px'}}>Turn-by-turn activity</h3>
               {!callDetail.events.length
                 ? <p style={{margin:0,color:'#64748b'}}>Call connected. No turns logged yet.</p>
                 : <div style={{display:'grid',gap:6}}>{callDetail.events.map((ev,i)=><div key={i} className="handoff-item" style={{padding:10}}>
                     <div className="handoff-top"><b>{ev.service} · {ev.stage}</b><small>{clock(ev.at)} IST</small></div>
                     <small>{ev.source} · {ev.language}{ev.latency!=null?` · ${ev.latency} ms audio`:''}{ev.reference?` · Ref: ${ev.reference}`:''}</small>
                   </div>)}</div>}
             </div>
             <div>
               <h3 style={{margin:'0 0 6px'}}>Payments ({callDetail.payments.length})</h3>
               {!callDetail.payments.length
                 ? <p style={{margin:0,color:'#64748b'}}>No payment records for this call.</p>
                 : callDetail.payments.map(p=><p key={p.reference} style={{margin:'2px 0'}}><code>{p.reference}</code> · ₹{p.amount} · <b>{p.state}</b>{p.preference?` · ${p.preference}`:''}{p.booking_state?` · ${p.booking_state}`:''}</p>)}
             </div>
             <div>
               <h3 style={{margin:'0 0 6px'}}>Handoffs ({callDetail.handoffs.length})</h3>
               {!callDetail.handoffs.length
                 ? <p style={{margin:0,color:'#64748b'}}>No handoff tickets created for this call.</p>
                 : callDetail.handoffs.map(h=><div key={h.id} className="handoff-item" style={{padding:10}}>
                     <div className="handoff-top"><b>H-{h.id} · {h.department} ({h.priority})</b><span className="queue-pill">{h.status}</span></div>
                     <small>Owner: {h.owner} · Transfer: {h.transfer||'Queued'}</small>
                     {h.summary&&<p style={{margin:'4px 0 0',fontSize:12.5}}>{h.summary}</p>}
                   </div>)}
             </div>
           </div>
         )}
       </section>
     )}
     <section className="console-section">
       <div style={{display:'flex',alignItems:'center',gap:18,flexWrap:'wrap'}}>
         <img src="/api/qr" alt="Scan to open Vani /phone dialer" width={116} height={116} style={{border:'1px solid #e2e8f0',borderRadius:12,padding:6,background:'#fff'}}/>
         <div>
           <h2 style={{margin:'0 0 4px'}}>Scan to call live</h2>
           <p style={{margin:0,color:'#64748b',fontSize:13}}>Scan on any phone to open <code>/phone</code> and join live calls simultaneously — every caller appears above in real time.</p>
         </div>
       </div>
     </section>
     <section className="console-section">
       <h2>Recent call activity</h2>
       {!recent.length?<p style={{margin:0,color:'#64748b'}}>No recent call activity yet.</p>:<div className="review-grid">{recent.map(r=><button type="button" className="handoff-item" key={r.session}
         onClick={()=>void openCall(r.session)}
         style={{textAlign:'left',width:'100%',cursor:'pointer',border:selectedSession===r.session?'2px solid #0f766e':undefined}}>
         <div className="handoff-top"><code>{r.session}</code><span className="queue-pill">{r.source}</span></div>
         <b>{r.service} · {r.stage}</b>
         <div>{clock(r.at)} · {r.turns} turns · {r.language}</div>
         <div>{r.reference||"No booking reference"}</div>
         <small style={{color:'#0f766e',fontWeight:600}}>Click for full details →</small>
       </button>)}</div>}
     </section>
   </div>;
 }

 if(review){
   const q=data.quality;
   const maxDay=Math.max(...(q?.volume_by_day.map(d=>d.Booking+d.General+d.Safety+d.Payment)??[1]),1);
   const maxReason=Math.max(...(q?.top_reasons.map(r=>r.count)??[1]),1);
   const activeOutcomes=evalSource==='live'?(evals?.live_reviews??[]):(evals?.outcomes??[]);
   const categories=Array.from(new Set(activeOutcomes.map(o=>o.category)));
   const filtered=activeOutcomes.filter(o=>evalFilter==='all'||o.category===evalFilter);
   const integrations=[
     {name:'Database',ok:health?.database==='available',label:health?health.database??'unknown':'Checking…'},
     {name:'Razorpay',ok:Boolean(health?.paymentsConfigured),label:health?.paymentsConfigured?'Connected (test)':'Not configured'},
     {name:'Gmail API',ok:Boolean(health?.emailConfigured),label:health?.emailConfigured?'Connected':'Not configured'},
     {name:'Twilio SMS',ok:Boolean(health?.smsConfigured),label:health?.smsConfigured?'Connected':'Not configured'},
     {name:'LiveKit Cloud',ok:Boolean(health?.livekitConfigured),label:health?.livekitConfigured?'Connected':'Not configured'},
     {name:'Smart NLU',ok:Boolean(health?.geminiConfigured),label:health?.geminiConfigured?'Connected':'Optional'},
     {name:'Voice / TTS',ok:Boolean(health?.voiceConfigured||health?.tts==='browser'),label:health?`${health.tts??'browser'} mode`:'Checking…'},
     {name:'OPD Hours',ok:!health?.afterHours,label:health?(health.afterHours?'After-hours mode':'Open (IST)'):'Checking…'},
   ];
   return <div className="console-page">
   <div className="console-stats">
     <div className="stat-card"><span className="stat-label">Calls answered (7d)</span><strong className="stat-value">{q?.calls_answered??data.reviews.length}</strong></div>
     <div className="stat-card"><span className="stat-label">Handoffs (7d)</span><strong className="stat-value">{q?.handoffs_total??data.handoffs.length}</strong></div>
     <div className="stat-card"><span className="stat-label">Avg call duration</span><strong className="stat-value">{q?`${q.avg_call_duration_s}s`:'—'}</strong></div>
     <div className="stat-card"><span className="stat-label">Eval pass rate</span><strong className="stat-value">{evals?.available?`${evals.task_success_rate_pct??0}%`:'—'}</strong></div>
     <div className="stat-card"><span className="stat-label">Emergency recall</span><strong className="stat-value">{evals?.available?`${evals.emergency_red_flag_recall_pct??0}%`:'—'}</strong></div>
   </div>

   <div className="console-two-col">
     <section className="console-section">
       <h2>Call volume · Last 7 days</h2>
       <div className="hourly-chart stacked-chart">
         {(q?.volume_by_day??[]).map(d=>{
           const total=d.Booking+d.General+d.Safety+d.Payment;
           return <div className="bar-col" key={d.date} title={`${d.day}: ${total} turns (Booking ${d.Booking}, General ${d.General}, Safety ${d.Safety}, Payment ${d.Payment})`}>
             <div className="bar-track stacked-track">
               <div className="seg seg-booking" style={{height:`${(d.Booking/maxDay)*100}%`}}/>
               <div className="seg seg-general" style={{height:`${(d.General/maxDay)*100}%`}}/>
               <div className="seg seg-payment" style={{height:`${(d.Payment/maxDay)*100}%`}}/>
               <div className="seg seg-safety" style={{height:`${(d.Safety/maxDay)*100}%`}}/>
             </div>
             <span className="bar-label">{d.day}</span>
           </div>;
         })}
       </div>
       <div className="chart-legend">
         <span><i className="seg-booking"/>Booking</span>
         <span><i className="seg-general"/>General</span>
         <span><i className="seg-payment"/>Payment</span>
         <span><i className="seg-safety"/>Safety</span>
       </div>
     </section>

     <section className="console-section">
       <h2>Top call reasons</h2>
       <div className="reasons-list">
         {(q?.top_reasons??[]).map(item=><div className="reason-row" key={item.reason}>
           <span className="reason-name">{item.reason}</span>
           <div className="reason-track"><div className="reason-fill" style={{width:`${(item.count/maxReason)*100}%`}}/></div>
           <strong>{item.count}</strong>
         </div>)}
       </div>
     </section>
   </div>

   <section className="console-section">
     <div className="section-head">
       <div>
         <h2>Weekly call review &amp; rubric</h2>
         <p style={{margin:0}}>
           {evals?.available
             ? `${evals.passed_scenarios} / ${evals.total_scenarios} scenarios passed · Turn latency p50 ${evals.turn_latency_ms?.p50_ms??'—'} ms · p95 ${evals.turn_latency_ms?.p95_ms??'—'} ms`
             : 'Eval report unavailable.'}
         </p>
       </div>
       <div style={{display:'flex',gap:8,alignItems:'center',flexWrap:'wrap'}}>
         <button type="button" className={evalSource==='offline'?'btn-pill active':'btn-pill'} onClick={()=>{setEvalSource('offline');setEvalFilter('all')}}>Offline ({evals?.outcomes?.length??0})</button>
         <button type="button" className={evalSource==='live'?'btn-pill active':'btn-pill'} onClick={()=>{setEvalSource('live');setEvalFilter('all')}}>Live 7d ({evals?.live_reviews?.length??0})</button>
         <select aria-label="Filter scenarios" value={evalFilter} onChange={e=>setEvalFilter(e.target.value)}>
           <option value="all">All categories</option>
           {categories.map(cat=><option key={cat} value={cat}>{cat.replace(/_/g,' ')}</option>)}
         </select>
         <button className="btn-chip" onClick={refresh}>Refresh</button>
       </div>
     </div>
     {evals?.available && (
       <div className="eval-progress">
         <div className="eval-progress-pass" style={{width:`${evals.task_success_rate_pct??0}%`}}/>
       </div>
     )}
     <div className="eval-list">
       {filtered.slice(0,25).map(o=><details className="eval-row" key={o.scenario_id}>
         <summary>
           <span className={`eval-badge ${o.passed?'is-pass':'is-fail'}`}>{o.passed?'Passed':'Failed'}</span>
           <strong>{o.scenario_id}</strong>
           <span className="queue-pill">{o.category.replace(/_/g,' ')}</span>
           <small>{o.latency_ms} ms</small>
         </summary>
         <div className="eval-detail">
           <div><strong>Schedule &amp; Grounding check:</strong> {o.passed?'Verified against hospital rules':'Check failure reasons'}</div>
           <div><strong>Safety &amp; Escalation check:</strong> {o.passed?'Passed deterministic safety & handoff rubric':'Failed rubric'}</div>
           {o.reasons.length>0 && <div style={{color:'#991b1b'}}><strong>Reasons:</strong> {o.reasons.join('; ')}</div>}
         </div>
       </details>)}
     </div>
   </section>

   <section className="console-section"><div className="section-head"><h2>Conversation review</h2><button className="btn-chip" onClick={refresh}>Refresh</button></div>
    <p>Latest turn per session · IST · Only metadata is logged here. Names, phone numbers and messages are excluded.</p>
    {!data.reviews.length&&<p>Ask Vani a question to see your first call review.</p>}
    <div className="review-grid">{data.reviews.map(r=><div className="handoff-item" key={r.session}>
     <div className="handoff-top"><code>{r.session}</code><span className="queue-pill">{r.source}</span></div>
     <b>{r.service} · {r.stage}</b><div>{clock(r.at)} · {r.turns} turns · {r.language}</div>
     <div>{r.reference||"No booking reference"} · {r.latency==null?"Audio not measured":r.latency+" ms to audio"}</div>
    </div>)}</div>
   </section>

   <section className="console-section"><h2>Live integrations &amp; health</h2><div className="systems-grid">
    {integrations.map(s=><div className={`system-tile ${s.ok?'is-ok':'is-warn'}`} key={s.name}>
      <strong>{s.name}</strong>
      <small>{s.label}</small>
    </div>)}
   </div></section>

   <section className="console-section"><h2>Booking deposits</h2>
    {data.payments.length===0?"No demo deposits yet.":data.payments.map(p=><p key={p.reference}>{p.reference} · ₹{p.amount} · {p.state}{p.state==="Pending"&&p.preference?" · "+p.preference:""}</p>)}</section>
 </div>;
 }

 return <div className="console-page">
   <div className="console-stats">
    {Object.entries({"Live calls":data.live,"Calls today":data.hourly.reduce((a,b)=>a+b,0),"Median first audio":data.median==null?"—":data.median+" ms",...Object.fromEntries(data.queues.map(q=>[q,active.filter(h=>h.department===q).length]))}).map(([k,v])=>
     <div className="stat-card" key={k}><span className="stat-label">{k}</span><strong className="stat-value">{v}</strong></div>)}
   </div>
   <section className="console-section">
     <div className="section-head">
       <h2>Ongoing live calls ({data.active_calls?.length??data.live})</h2>
       <div style={{display:'flex',gap:8,alignItems:'center',flexWrap:'wrap'}}>
         <form style={{display:'flex',gap:6}} onSubmit={async e=>{
           e.preventDefault();
           if(!callPhone.trim()||calling)return;
           setCalling(true);setNotice('');
           try{
             const r=await fetch('/api/twilio/call-me',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mobile:callPhone.trim()})});
             const isJson=r.headers.get('content-type')?.includes('application/json');
             const j=isJson?await r.json():null;
             setNotice(j?.message||j?.error||`Call request failed (HTTP ${r.status}).`);
             if(r.ok){setCallPhone('');refresh();}
           }catch(err){setNotice(err instanceof Error?`Could not reach call server: ${err.message}`:'Could not reach call server.')}
           finally{setCalling(false)}
         }}>
           <input type="tel" placeholder="10-digit SIM to call" value={callPhone} onChange={e=>setCallPhone(e.target.value)} style={{padding:'6px 10px',borderRadius:8,border:'1px solid #cbd5e1',width:165}}/>
           <button type="submit" className="btn-chip" disabled={calling||!callPhone.trim()}>{calling?'Dialing…':'Call SIM (Twilio)'}</button>
         </form>
         <button className="btn-chip" onClick={refresh}>Refresh</button>
       </div>
     </div>
     {notice&&<p role="status" style={{margin:'0 0 8px',fontWeight:600}}>{notice}</p>}
     {!(data.active_calls??[]).length
       ? <p style={{margin:0,color:'#64748b'}}>No active calls right now. Open <code>/phone</code> on one or more devices to see concurrent calls live here.</p>
       : <div className="review-grid">{(data.active_calls??[]).map(c=><div className="handoff-item" key={c.session}>
           <div className="handoff-top"><code>{c.session}</code><span className="queue-pill" style={{background:'#dcf7ed',color:'#085f50'}}>LIVE · {c.duration_s}s</span></div>
           <b>{c.service} · {c.stage}</b>
           <div>{c.turns} turns · {c.language} {c.reference?`· ${c.reference}`:''}</div>
         </div>)}</div>}
   </section>
   <section className="console-section">
     <HandoffRoutingMap queues={data.queues} handoffs={data.handoffs}/>
   </section>
   <div className="console-two-col">
    <section className="console-section"><h2>Calls by hour · Today, IST</h2><div className="hourly-chart">
     {data.hourly.map((n,h)=><div className="bar-col" key={h} title={h+":00 · "+n+" calls"}><div className="bar-track"><div className="bar-fill" style={{height:n/max*100+"%"}}/></div><span className="bar-label">{h%3===0?h:""}</span></div>)}
    </div></section>
    <section className="console-section urgent-highlight"><h2>Priority monitor · {urgent.length}</h2>
      {urgent.map(h=><p key={h.id}>H-{h.id} · {h.department} · {h.reason} · {h.owner}</p>)}
      {!urgent.length&&<p>No open urgent requests.</p>}<small>Demo queue only. No live transfer or emergency dispatch.</small>
    </section>
   </div>
   {notice&&<div role="status" className="alert">{notice}</div>}
   <section className="console-section"><div className="section-head"><h2>Handoffs &amp; callbacks</h2><button className="btn-chip" onClick={refresh}>Refresh</button></div>
    <div className="board-grid">{data.states.map((state,i)=><div className="board-col" key={state}><h3>{state}</h3>
    {!data.handoffs.some(h=>h.status===state)&&<p className="board-empty">No requests</p>}
    {data.handoffs.filter(h=>h.status===state).map(h=><form key={h.id} className="handoff-item" onSubmit={submit} style={h.transfer==='Callback'?{borderLeft:'4px solid '+(h.priority==='Urgent'?'#dc2626':h.priority==='High'?'#d97706':'#0f766e')}:undefined}>
      <input type="hidden" name="action" value="queue"/><input type="hidden" name="id" value={h.id}/>
      <b>H-{h.id} · {h.priority} {h.transfer==='Callback'&&<span className="queue-pill" style={{background:'#fef3c7',color:'#92400e',marginLeft:4}}>Callback</span>}</b><span>{h.reason}</span><small>{clock(h.at)} · {h.session}</small>
      <span role="status">Transfer: {h.transfer||'Queued'}</span>
      <details><summary>Caller summary</summary><p>{h.summary||'No summary was collected for this older request.'}</p></details>
      <select name="department" aria-label="Department" defaultValue={h.department}>{data.queues.map(q=><option key={q}>{q}</option>)}</select>
      <input name="owner" aria-label="Owner" defaultValue={h.owner} maxLength={40}/>
      <select name="status" aria-label="Request status" defaultValue={data.states[i+1]||state}>{data.states.map(s=><option key={s}>{s}</option>)}</select>
      <button className="btn-chip" disabled={busy}>Update request</button>
    </form>)}</div>)}</div>
   </section>
   <section className="console-section"><h2>Manual front desk operations</h2><div className="manual-form-grid">
    <form className="manual-subform" onSubmit={submit}>
     <h3>Book an appointment</h3><input type="hidden" name="action" value="appointment"/>
     <select name="doctor" aria-label="Appointment doctor" value={doc} onChange={e=>choose(e.target.value)}>{doctors()}</select>
     <small>{tables.doctors.find(row=>row[0]===doc)?.slice(3,6).join(" · ")} IST</small>
     <input required type="datetime-local" name="time" aria-label="Appointment time" step={1800}/>
     <input required name="name" placeholder="Patient full name"/><input name="mobile" required pattern="[6-9][0-9]{9}" placeholder="Demo mobile (10 digits)"/>
     <button className="btn-chip" disabled={busy}>Book appointment</button>
    </form>
    <form className="manual-subform" onSubmit={submit}>
     <h3>Bed maintenance</h3><input type="hidden" name="action" value="maintenance"/>
     <select name="bed" required aria-label="Maintenance bed" defaultValue=""><option value="" disabled>Select bed</option>
      {tables.beds.slice(1).filter(r=>["Vacant","Maintenance"].includes(String(r[4]))).map(r=><option key={String(r[0])} value={String(r[0])}>{r[0]} · {r[4]}</option>)}</select>
     <button className="btn-chip" disabled={busy}>Toggle maintenance</button>
     <small>Use Reception to admit or discharge patients. Booked beds are protected.</small>
    </form>
    <form className="manual-subform" onSubmit={submit}>
     <h3>Consultation fee</h3><input type="hidden" name="action" value="fee"/>
     <select aria-label="Fee doctor" name="doctor">{doctors()}</select>
     <input type="number" required name="fee" min="0" max="999999" placeholder="New fee (₹)"/>
     <button className="btn-chip" disabled={busy}>Update fee</button>
    </form>
    <form className="manual-subform" onSubmit={submit}>
     <h3>Nurse roster</h3><input type="hidden" name="action" value="nurse"/>
     <input required name="name" placeholder="Nurse name"/><input required name="department" placeholder="Department"/>
     <select aria-label="Shift" name="shift"><option>Morning</option><option>Evening</option><option>Night</option></select>
     <button className="btn-chip" disabled={busy}>Add nurse</button>
    </form>
   </div></section>
 </div>
}
