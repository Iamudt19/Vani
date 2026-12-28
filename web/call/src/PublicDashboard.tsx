import {useEffect,useState} from 'react';
import Management from './Management';
import CallHistory from './CallHistory';
import TwilioCallTest from './TwilioCallTest';
import LiveActivity from './components/LiveActivity';
import './dashboard.css';
import './public-dashboard.css';

type Snapshot={now:number;live:number;callsToday:number;turnsToday:number;medianMs:number|null;
  p95Ms?:number|null;queues?:{name:string;count:number;urgent:number}[];
  openRequests:number;urgentRequests:number;beds:{type:string;status:string;count:number}[];
  doctors:{name:string;specialty:string;weekdays:string;start:number;end:number;fee:number}[];
  departments:{name:string;hours:string}[];services:{name:string;fee:number}[];upcoming:Record<string,number>;
  hourly?:number[];reasons?:{name:string;count:number}[];activity?:{category:string;status:string;durationSeconds:number}[];
  twilioConfigured?:boolean};

function CallEntry(){
  const [failed,setFailed]=useState(false);
  return <div className="public-call-entry">
    {!failed?<img src="/api/qr" alt="QR code to open the Vani web dialer" width={116} height={116} onError={()=>setFailed(true)}/>:<span className="qr-fallback">Open /phone</span>}
    <div><h2>Scan to call live</h2><p>Open the web dialer on your phone. Allow microphone access to speak with Vani.</p>
      <a className="public-link" href="/phone">Open web dialer →</a></div>
  </div>;
}

export default function PublicDashboard({view}:{view:string}){
  const [data,setData]=useState<Snapshot>();
  const [offline,setOffline]=useState(false);
  const [revision,refresh]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    let timer:number;
    async function load(){
      try{
        const r=await fetch('/api/public-dashboard',{signal:controller.signal,cache:'no-store'});
        if(!r.ok)throw Error();
        const next:Snapshot=await r.json();
        if(!next.upcoming||!Array.isArray(next.doctors))throw Error();
        setData(next);setOffline(false);
      }catch{if(!controller.signal.aborted)setOffline(true)}
      finally{if(!controller.signal.aborted)timer=window.setTimeout(load,15000)}
    }
    void load();return ()=>{controller.abort();clearTimeout(timer)};
  },[view,revision]);
  const title=view==='policies'?'Policies & call history':view==='live'?'Live calls':view==='reception'?'Unified reception':view==='review'?'Call quality':view==='console'?'Front desk console':'CarePlus database';
  const metrics=data?{
    'Active calls':data.live,'Calls today':data.callsToday,'Turns today':data.turnsToday,
    'Median response':data.medianMs===null?'—':data.medianMs+' ms',
    'Open requests':data.openRequests,'Urgent requests':data.urgentRequests
  }:{};
  const peak=Math.max(1,...(data?.hourly??[]));
  return <main className="db public-vani">
    <div className="db-title"><div><h1>{title}</h1><small role="status">Open dashboard · {offline?'Connection unavailable':data?'Updated '+new Date(data.now*1000).toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata'}):'Connecting…'}</small></div>
      <button onClick={()=>refresh(n=>n+1)}>↻ Refresh</button></div>
    {(view==='live'||view==='console')&&<LiveActivity/>}
    {view!=='policies'&&<Management view={view}/>}
    {view==='policies'&&<div className="public-panel">
      <h2>Booking and routing rules</h2>
      <p>Appointment changes must fit the doctor’s schedule and an available slot. A failed move keeps the original booking.</p>
      <p>Online deposits hold a slot until payment or expiry. A queued email does not confirm payment.</p>
      <p>Urgent requests go to triage. Billing, diagnostics and outpatient requests have separate queues. A queue entry does not confirm a transfer.</p>
      <a href="/?dashboard=after-hours">Department hours</a> · <a href="/?dashboard=routing">Routing queues</a> · <a href="/?dashboard=">Doctor schedules</a>
    </div>}
    {['policies','review','console','live'].includes(view)&&<CallHistory/>}
    {offline&&<p role="alert">Could not refresh. Retrying automatically.</p>}
    {(view==='live'||view==='console')&&<CallEntry/>}

    {data&&<>
      <div className="public-metrics">{Object.entries(metrics).map(([label,value])=><div key={label}><span>{label}</span><strong>{value}</strong></div>)}</div>
      {view==='console'&&<div className="public-panel"><h2>Handoff queues</h2>
        {(data.queues??[]).map(q=><div className="public-reason" key={q.name}><span>{q.name}</span><b>{q.count} open · {q.urgent} urgent</b></div>)}
        <a className="public-link" href="/?dashboard=routing">View patient routing →</a>
      </div>}
      {view==='review'&&<div className="public-panel"><h2>Response activity by hour</h2><p>Recorded turns today, in IST.</p>
        <div className="public-reason"><span>95th percentile response time</span><b>{data.p95Ms==null?'No samples':data.p95Ms+' ms'}</b></div>
        <div className="public-chart" role="img" aria-label={(data.hourly??[]).map((v,i)=>`${i}:00 ${v} turns`).join(', ')}>
          {(data.hourly??[]).map((v,i)=><div key={i} title={`${i}:00 · ${v} turns`}><i style={{height:`${v/peak*100}%`}}/><small>{i%3===0?i:''}</small></div>)}
        </div>
        <h2>Common requests</h2>{data.reasons?.length?data.reasons.map(r=><div className="public-reason" key={r.name}><span>{r.name}</span><b>{r.count}</b></div>):<p>No requests recorded today.</p>}
      </div>}
      {view==='reception'&&<article><h2>Active and upcoming bookings</h2>
        <div className="public-metrics">{Object.entries(data.upcoming).map(([name,count])=><div key={name}><span>{name}</span><strong>{count}</strong></div>)}</div>
        <h2>Bed capacity</h2><div className="db-scroll"><table><thead><tr><th>Type</th><th>Status</th><th>Count</th></tr></thead>
          <tbody>{data.beds.map(b=><tr key={b.type+b.status}><td>{b.type}</td><td>{b.status}</td><td>{b.count}</td></tr>)}</tbody></table></div>
      </article>}
      {view===''&&<article><h2>Doctor directory</h2><div className="db-scroll"><table>
        <thead><tr><th>Doctor</th><th>Specialty</th><th>Weekdays</th><th>Hours (IST)</th><th>Fee ₹</th></tr></thead>
        <tbody>{data.doctors.map(d=><tr key={d.name+d.specialty}><td>Dr {d.name}</td><td>{d.specialty}</td>
          <td>{Array.from(d.weekdays).map(n=>['Mon','Tue','Wed','Thu','Fri','Sat','Sun'][Number(n)]).join(', ')}</td>
          <td>{d.start}:00–{d.end}:00</td><td>{d.fee}</td></tr>)}</tbody></table></div>
        <h2>Departments</h2>{data.departments.map(d=><p key={d.name}>{d.name} · {d.hours}</p>)}
        <h2>Services</h2>{data.services.map(s=><p key={s.name}>{s.name} · ₹{s.fee}</p>)}
        <h2>Bed capacity</h2>{data.beds.map(b=><p key={b.type+b.status}>{b.type} · {b.status} · {b.count}</p>)}
      </article>}
    </>}
    {(view==='live'||view==='console')&&<TwilioCallTest/>}
    <p className="public-note">Patient details stay private. Request a personal booking form by email during your call.</p>
  </main>;
}
