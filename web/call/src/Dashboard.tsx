import {useEffect, useState} from "react";
import "./dashboard.css";
import {Console,type Summary} from "./Console";
import Reception, {type Stay} from "./Reception";
import Waitlist, {type WaitlistData} from "./Waitlist";
import {getStaffToken,setStaffToken,staffFetch} from "./staffAuth";

type Tables = Record<string, (string | number | null)[][]>;
const labels: Record<string,string> = {daily:"Daily rate (₹)",fee:"Fee (₹)",rupees:"Price (₹)",id:"ID"};

const editable:Record<string,Record<number,string>>={
  doctors:{2:'specialty',6:'fee'},nurses:{2:'department',3:'shift',4:'hours'},beds:{3:'daily'},
  departments:{1:'hours'},services:{1:'rupees'},ambulances:{1:'driver',3:'rate'},patients:{1:'name'},
  appointments:{1:'patient'},labs:{3:'patient'},trips:{2:'patient'},bookings:{3:'patient'}
};
export default function Dashboard({view}:{view:string}){
  const [editing,edit]=useState<{table:string;key:string;field:string;previous:string|number}>();
  const [saving,save]=useState(false);
  const [tables,setTables]=useState<Tables>({});
  const [summary,setSummary]=useState<Summary>();
  const reception=view==="reception";
  const [current,select]=useState(view==="bookings"?"bookings":"beds");
  const [schedule,setSchedule]=useState<Stay[]>([]);
  const [waitlist,setWaitlist]=useState<WaitlistData>();
  const [now,setNow]=useState(0);
  const [query,search]=useState("");
  const [updated,setUpdated]=useState("");
  const [offline,setOffline]=useState(false);
  const [storage,setStorage]=useState('');
  const [revision,refresh]=useState(0);
  const [authRequired,setAuthRequired]=useState(false);
  const [tokenInput,setTokenInput]=useState('');
  useEffect(()=>{
    const changed=()=>{
      setAuthRequired(false);setSummary(undefined);setTables({});setUpdated('');
      setSchedule([]);setWaitlist(undefined);refresh(n=>n+1);
    };
    window.addEventListener('vani-staff-auth',changed);
    return ()=>window.removeEventListener('vani-staff-auth',changed);
  },[]);

  useEffect(()=>{
    const controller=new AbortController();
    let timer:number;
    let denied=false;
    async function load(){
      try{
        const qs=revision>0?"?fresh=1":"";
        const res=await staffFetch("/api/desk"+qs,{signal:controller.signal,cache:"no-store"});
        if(res.status===403){
          denied=true;setAuthRequired(true);setSummary(undefined);setTables({});setUpdated('');
          return;
        }
        if(!res.ok)throw Error();
        const data=await res.json();
        if(!data.tables?.beds)throw Error();
        setSummary(data.console);setTables(data.tables);setSchedule(data.schedule);setNow(data.now);
        setWaitlist(data.waitlist);
        setStorage(data.storage??'');
        setUpdated(new Date().toLocaleTimeString());
        setOffline(false);setAuthRequired(false);
      }catch{
        if(!controller.signal.aborted)setOffline(true);
      }finally{
        if(!controller.signal.aborted&&!denied)timer=window.setTimeout(load,view==="live"?5000:15000);
      }
    }
    void load();
    return ()=>{controller.abort();clearTimeout(timer)};
  },[revision,view]);

  const [columns=[],...rows]=tables[current]??[];
  const results=rows.filter(row=>row.map(v=>v??"Unassigned").join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const beds=tables.beds?.slice(1)??[];
  const vacant=beds.filter(row=>row[5]==="Vacant").length;
  const [notice,notify]=useState('');
  const [checkinInput,setCheckinInput]=useState('');
  const [moving,move]=useState('');
  const [time,setTime]=useState('');
  useEffect(()=>{
    const tok=new URLSearchParams(location.search).get('checkin');
    if(!tok)return;
    history.replaceState({},'','/?dashboard=reception');
    void (async()=>{
      try{
        const r=await staffFetch('/api/checkin',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:tok})});
        const j=await r.json();
        notify(j.message||j.error||'Check-in status unavailable.');
        refresh(n=>n+1);
      }catch{notify('Could not verify check-in pass.')}
    })();
  },[]);
  async function act(action:string,id:string,when?:string){
    if(action==='Reschedule'&&!when){move(id);setTime('');notify('');return;}
    if(!window.confirm(action+' · '+id+(when?' to '+when+' IST':'')+'?'))return;
    try{
      const response=await staffFetch('/api/staff',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,id,time:when})});
      const body=await response.json();
      notify(body.message||body.error||'Please refresh to verify the booking.');move('');
    }catch{notify('Could not verify the change. Refresh before retrying.')}
    refresh(n=>n+1);
  }
  const serviceTable=['trips','appointments','labs'].includes(current);
  const actions:Record<string,string[]>=serviceTable?{Confirmed:['Reschedule','Cancel']}:current==='beds'?{Occupied:['Discharge'],Cleaning:['Cleaned']}:
    {Reserved:['Admit','Reschedule','Cancel'],'Pending approval':['Approve','Reschedule','Cancel'],'On Hold':['Cancel']};
  const actionable=serviceTable||current==='beds'||current==='bookings';
  const count=(status:string)=>beds.filter(b=>b[5]===status).length;
  const reserved=schedule.filter(s=>["Reserved","Confirmed"].includes(s.status));
  const metrics={"Physically vacant":vacant,"Occupied now":count("Occupied"),
    "Upcoming bookings":reserved.filter(s=>s.arrival>now).length,
    "Due now":reserved.filter(s=>s.arrival<=now).length};
  if(authRequired)return <main className="db"><h1>Manage hospital records</h1>
    <p>Enter the hospital’s staff access token to open this dashboard.</p>
    {getStaffToken()&&<p role="alert">Access denied. Check the token or the server’s staff access configuration.</p>}
    <form className="db-title" onSubmit={e=>{
      e.preventDefault();if(!tokenInput.trim())return;
      setStaffToken(tokenInput);setTokenInput('');
    }}>
      <label>Staff token <input type="password" autoComplete="off" required value={tokenInput} onChange={e=>setTokenInput(e.target.value)}/></label>
      <button type="submit">Enable management</button>
    </form>
  </main>;
  if(view==="review"||view==="console"||view==="live")return summary?<>{offline&&<p role="alert">Offline · showing last update</p>}<Console data={summary} tables={tables} review={view==="review"} liveOnly={view==="live"} refresh={()=>refresh(n=>n+1)}/></>:<p>{offline?"Connection unavailable":"Loading front desk…"}</p>;
  return <main className="db">
    <div className="db-title"><div><h1>{reception?"Unified reception":"CarePlus database"}</h1>
      <small role="status">{storage&&storage+' · '}{offline?"Disconnected · Updates paused":updated?"Updated "+updated+" · Refreshes every "+(view==="live"?"5":"15")+" seconds":"Connecting…"}</small></div>
      <button onClick={()=>refresh(n=>n+1)}>↻ Refresh</button></div>
    {updated && <>
      <section>{Object.entries(metrics).map(([label,n])=><div key={label}>{label}<strong>{n}</strong></div>)}</section>
      {moving&&<form className="db-title" onSubmit={e=>{e.preventDefault();void act("Reschedule",moving,time)}}>
        <label>New start for {moving} · IST <input required type="datetime-local" value={time} onChange={e=>setTime(e.target.value)}/></label>
        <button type="submit">Check &amp; move</button><button type="button" onClick={()=>move("")}>Keep original</button>
      </form>}
      {notice&&<p role="status">{notice}</p>}
      {reception?<><form className="db-title" style={{padding:'12px 16px',background:'#f0fdf4',border:'1px solid #86efac',borderRadius:12,marginBottom:12}} onSubmit={async e=>{
        e.preventDefault();
        const val=checkinInput.trim();
        if(!val)return;
        try{
          const payload=val.includes('.')?{token:val}:{reference:val.toUpperCase()};
          const r=await staffFetch('/api/checkin',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
          const j=await r.json();
          notify(j.message||j.error||'Check-in failed.');
          if(r.ok){setCheckinInput('');refresh(n=>n+1);}
        }catch{notify('Could not reach check-in endpoint.')}
      }}>
        <div style={{display:'flex',gap:8,alignItems:'center',flexWrap:'wrap'}}>
          <strong>Instant Check-In (QR / Ref):</strong>
          <input type="text" placeholder="Scan QR or enter VAN-1004 / A05" value={checkinInput} onChange={e=>setCheckinInput(e.target.value)} style={{minWidth:240}}/>
          <button type="submit" disabled={!checkinInput.trim()}>Check in patient</button>
        </div>
      </form><form className="db-title" style={{padding:'12px 16px',background:'#fff',border:'1px solid #dae3e8',borderRadius:12,marginBottom:14}} onSubmit={async e=>{
        e.preventDefault();
        const fd=new FormData(e.currentTarget);
        try{
          const r=await staffFetch('/api/staff/delay',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({doctor:fd.get('doctor'),minutes:Number(fd.get('minutes')||30)})});
          notify((await r.json()).message||'Delay alert processed.');
        }catch{notify('Could not send delay alert.');}
      }}>
        <div style={{display:'flex',gap:8,alignItems:'center',flexWrap:'wrap'}}>
          <strong>Doctor delay broadcast:</strong>
          <select name="doctor" aria-label="Doctor" style={{padding:'6px 10px',borderRadius:8,border:'1px solid #dae3e8'}}>
            {(tables.doctors?.slice(1)??[]).map(d=><option key={String(d[0])} value={String(d[0])}>Dr. {d[1]} · {d[2]}</option>)}
          </select>
          <select name="minutes" aria-label="Delay minutes" defaultValue="30" style={{padding:'6px 10px',borderRadius:8,border:'1px solid #dae3e8'}}>
            {[15,30,45,60].map(m=><option key={m} value={m}>+{m} min</option>)}
          </select>
          <button type="submit">Notify today’s patients</button>
        </div>
      </form><Reception act={act} schedule={schedule} now={now} ids={beds.map(row=>String(row[0]))}/>
        {waitlist&&<Waitlist data={waitlist} now={now} offline={offline} refresh={()=>refresh(n=>n+1)}/>}</>:<>
      <p>Vacant beds can have future reservations. <a href="/?dashboard=reception">View arrival and departure times →</a></p>
      <div className="db-grid">
        <nav aria-label="Tables"><h3>Tables</h3>
          {Object.entries(tables).map(([name,data])=><button key={name} aria-pressed={current===name}
            onClick={()=>{edit(undefined);select(name);search("");move("");notify("")}}>{name}<span>{data.length-1}</span></button>)}
        </nav>
        <article>
          <div className="db-title"><h2>{current}</h2><input type="search" aria-label="Search rows" placeholder="Search rows…" value={query} onChange={e=>search(e.target.value)}/></div>
          {editing&&<form className="row-editor" onSubmit={async e=>{
            e.preventDefault();
            const input=String(new FormData(e.currentTarget).get('value'));
            const value=typeof editing.previous==='number'?Number(input):input;
            save(true);
            try{
              const r=await staffFetch('/api/record-edit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...editing,value})});
              const result=await r.json();
              if(!r.ok){notify(result.error||'Change rejected.');return}
              edit(undefined);notify('Saved.');refresh(n=>n+1);
            }catch{notify('Could not verify the change. Refresh before retrying.')}finally{save(false)}
          }} key={JSON.stringify(editing)}>
            <label>{editing.key} · {editing.field} <input autoFocus required name="value" type={typeof editing.previous==='number'?'number':'text'} defaultValue={editing.previous}/></label>
            <button disabled={saving}>Save change</button><button type="button" onClick={()=>edit(undefined)}>Discard</button>
          </form>}
          <div className="db-scroll" key={current}>
            <table aria-label={current}><thead><tr>{actionable&&<th>Actions</th>}{columns.map(col=><th key={String(col)}>{current==="beds"&&col==="status"?"Commitment":labels[String(col)]??col}</th>)}</tr></thead>
            <tbody>{results.map(row=><tr key={String(row[0])}>{actionable&&<td>{actions[String(row[serviceTable?columns.indexOf('status'):current==='beds'?5:2])]?.map(action=>
                <button key={action} onClick={()=>act(action,String(row[0]))}>{action}</button>)??'—'}</td>}{row.map((cell,i)=><td key={i}>
              {columns[i]==="status"?<span className={'tag '+cell}>{cell}</span>:cell??"Unassigned"}
              {editable[current]?.[i]&&cell!=null&&(editable[current][i]!=='patient'||['Reserved','Pending approval','Confirmed'].includes(String(row[columns.indexOf('status')])))&&
                <button className="edit-cell" aria-label={'Edit '+editable[current][i]+' for '+row[0]} onClick={()=>{notify('');edit({table:current,key:String(row[0]),field:editable[current][i],previous:cell})}}>Edit</button>}
            </td>)}</tr>)}</tbody></table>
          </div>
          <footer>{results.length?results.length+" of "+rows.length+" rows":"No matching rows"} ·  Times in India</footer>
        </article>
      </div>
      </>}
    </>}
  </main>
}
