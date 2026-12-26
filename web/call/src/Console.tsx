import React,{useState} from "react";
import {staffFetch} from "./staffAuth";

type Ticket={id:number;session:string;at:number;department:string;reason:string;priority:string;owner:string;status:string;summary?:string;transfer?:string};
type Review={session:string;at:number;language:string;service:string;stage:string;source:string;reference:string;latency:number;turns:number};
export type Summary={
  live:number;hourly:number[];median:number|null;states:string[];queues:string[];
  handoffs:Ticket[];reviews:Review[];payments:{reference:string;amount:number;state:string;preference?:string}[];razorpay:boolean
};
type Tables=Record<string,(string|number|null)[][]>;
const clock=(t:number)=>new Date(t*1000).toLocaleString("en-IN",{timeZone:"Asia/Kolkata"});
const sections=["CarePlus database","Kokoro · local voice","Browser speech recognition","Ollama · optional routing","Mock phone verification"];

export function Console({data,tables,refresh,review}:{data:Summary;tables:Tables;refresh:()=>void;review:boolean}){
 const [notice,setNotice]=useState('');
 const [busy,setBusy]=useState(false);
 const [doc,choose]=useState(String(tables.doctors[1][0]));
 const active=data.handoffs.filter(h=>h.status!=="Resolved");
 const urgent=active.filter(h=>h.priority==="Urgent");
 const max=Math.max(...data.hourly,1);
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
 if(review)return <div className="console-page">
   <section className="console-section"><div className="section-head"><h2>Conversation review</h2><button className="btn-chip" onClick={refresh}>Refresh</button></div>
    <p>Latest turn per session · IST · Only metadata is logged here. Names, phone numbers and messages are excluded.</p>
    {!data.reviews.length&&<p>Ask Vani a question to see your first call review.</p>}
    <div className="review-grid">{data.reviews.map(r=><div className="handoff-item" key={r.session}>
     <div className="handoff-top"><code>{r.session}</code><span className="queue-pill">{r.source}</span></div>
     <b>{r.service} · {r.stage}</b><div>{clock(r.at)} · {r.turns} turns · {r.language}</div>
     <div>{r.reference||"No booking reference"} · {r.latency==null?"Audio not measured":r.latency+" ms to audio"}</div>
    </div>)}</div>
   </section>
   <section className="console-section"><h2>Connections</h2><div className="systems-grid">
    {[...sections,data.razorpay?"Razorpay · test mode":"Payments · simulation only"].map(s=><div className="system-tile" key={s}>{s}</div>)}
   </div></section>
   <section className="console-section"><h2>Booking deposits</h2>
    {data.payments.length===0?"No demo deposits yet.":data.payments.map(p=><p key={p.reference}>{p.reference} · ₹{p.amount} · {p.state}{p.state==="Pending"&&p.preference?" · "+p.preference:""}</p>)}</section>
 </div>;
 return <div className="console-page">
   <div className="console-stats">
    {Object.entries({"Live calls":data.live,"Calls today":data.hourly.reduce((a,b)=>a+b,0),"Median first audio":data.median==null?"—":data.median+" ms",...Object.fromEntries(data.queues.map(q=>[q,active.filter(h=>h.department===q).length]))}).map(([k,v])=>
     <div className="stat-card" key={k}><span className="stat-label">{k}</span><strong className="stat-value">{v}</strong></div>)}
   </div>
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
    {data.handoffs.filter(h=>h.status===state).map(h=><form key={h.id} className="handoff-item" onSubmit={submit}>
      <input type="hidden" name="action" value="queue"/><input type="hidden" name="id" value={h.id}/>
      <b>H-{h.id} · {h.priority}</b><span>{h.reason}</span><small>{clock(h.at)} · {h.session}</small>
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
