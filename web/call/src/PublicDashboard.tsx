import {useEffect,useState} from 'react';
import Dashboard from './Dashboard';
import {setStaffToken} from './staffAuth';

type Snapshot={now:number;live:number;callsToday:number;turnsToday:number;medianMs:number|null;
  openRequests:number;urgentRequests:number;beds:{type:string;status:string;count:number}[];
  doctors:{name:string;specialty:string;weekdays:string;start:number;end:number;fee:number}[];
  departments:{name:string;hours:string}[];services:{name:string;fee:number}[];upcoming:Record<string,number>};

export default function PublicDashboard({view}:{view:string}){
  const [data,setData]=useState<Snapshot>();
  const [offline,setOffline]=useState(false);
  const [privateTools,setPrivateTools]=useState(false);
  const [revision,refresh]=useState(0);
  useEffect(()=>{
    if(privateTools)return;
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
      finally{if(!controller.signal.aborted)timer=window.setTimeout(load,view==='live'?5000:15000)}
    }
    void load();return ()=>{controller.abort();clearTimeout(timer)};
  },[view,revision,privateTools]);
  function closePrivate(){setStaffToken('');setPrivateTools(false);refresh(n=>n+1)}
  if(privateTools)return <><div className="live-strip"><button className="btn-chip" onClick={closePrivate}>Return to open dashboard</button></div><Dashboard view={view}/></>;
  const title=view==='live'?'Live calls':view==='reception'?'Unified reception':view==='review'?'Call quality':view==='console'?'Front desk console':'CarePlus database';
  const metrics=data?{
    'Active calls':data.live,'Calls today':data.callsToday,'Turns today':data.turnsToday,
    'Median response':data.medianMs===null?'—':data.medianMs+' ms',
    'Open requests':data.openRequests,'Urgent requests':data.urgentRequests
  }:{};
  return <main className="db">
    <div className="db-title"><div><h1>{title}</h1><small role="status">Open read-only view · {offline?'Connection unavailable':data?'Updated '+new Date(data.now*1000).toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata'}):'Connecting…'}</small></div>
      <button onClick={()=>refresh(n=>n+1)}>↻ Refresh</button></div>
    {offline&&<p role="alert">Could not refresh. Retrying automatically.</p>}
    {data&&<>
      <section>{Object.entries(metrics).map(([label,value])=><div key={label}>{label}<strong>{value}</strong></div>)}</section>
      {view==='reception'&&<article><h2>Active and upcoming bookings</h2>
        <section>{Object.entries(data.upcoming).map(([name,count])=><div key={name}>{name}<strong>{count}</strong></div>)}</section>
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
      </article>}
      <p>Patient identities and call transcripts are excluded from this view.</p>
    </>}
    <button onClick={()=>setPrivateTools(true)}>Private staff tools</button>
  </main>;
}
