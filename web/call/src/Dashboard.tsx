import {useEffect, useState, type FormEvent} from "react";
import "./dashboard.css";
import {Console,type Summary} from "./Console";
import Reception, {type Stay} from "./Reception";
import Waitlist, {type WaitlistData} from "./Waitlist";
import {getStaffToken,setStaffToken,staffFetch} from "./staffAuth";

type Tables = Record<string, (string | number | null)[][]>;
const labels: Record<string,string> = {daily:"Daily rate (₹)",fee:"Fee (₹)",rupees:"Price (₹)",id:"ID"};

export default function Dashboard({view}:{view:string}){
  const [authorized,setAuthorized]=useState(()=>Boolean(getStaffToken()));
  const [tokenInput,setTokenInput]=useState("");
  const [authError,setAuthError]=useState("");
  const [authBusy,setAuthBusy]=useState(false);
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

  useEffect(()=>{
    if(!authorized)return;
    const controller=new AbortController();
    let timer:number;
    async function load(){
      try{
        const res=await staffFetch("/api/desk",{signal:controller.signal,cache:"no-store"});
        if(!res.ok)throw Error();
        const data=await res.json();
        if(!data.tables?.beds)throw Error();
        setSummary(data.console);setTables(data.tables);setSchedule(data.schedule);setNow(data.now);
        setWaitlist(data.waitlist);
        setStorage(data.storage??'');
        setUpdated(new Date().toLocaleTimeString());
        setOffline(false);
      }catch{
        if(!controller.signal.aborted)setOffline(true);
      }finally{
        if(!controller.signal.aborted)timer=window.setTimeout(load,5000);
      }
    }
    void load();
    return ()=>{controller.abort();clearTimeout(timer)};
  },[revision,authorized]);

  const [columns=[],...rows]=tables[current]??[];
  const results=rows.filter(row=>row.map(v=>v??"Unassigned").join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const beds=tables.beds?.slice(1)??[];
  const vacant=beds.filter(row=>row[5]==="Vacant").length;
  const [notice,notify]=useState('');
  const [moving,move]=useState('');
  const [time,setTime]=useState('');
  async function act(action:string,id:string,when?:string){
    if(action==='Reschedule'&&!when){move(id);setTime('');notify('');return;}
    if(!window.confirm(action+' · '+id+(when?' to '+when+' IST':'')+'?'))return;
    try{
      const response=await staffFetch('/api/staff',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,id,time:when})});
      notify((await response.json()).message);move('');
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
  async function unlock(e:FormEvent){
    e.preventDefault();
    const candidate=tokenInput.trim();
    if(!candidate||authBusy)return;
    setAuthBusy(true);setAuthError("");
    try{
      const response=await fetch("/api/desk",{cache:"no-store",headers:{Authorization:`Bearer ${candidate}`}});
      if(!response.ok)throw new Error();
      setStaffToken(candidate);setTokenInput("");setAuthorized(true);
    }catch{
      setAuthError("Staff access was rejected. Check that VANI_ADMIN_TOKEN is set in Render and matches this token.");
    }finally{setAuthBusy(false)}
  }
  if(!authorized)return <main className="db" style={{maxWidth:720,margin:"36px auto"}}>
    <h1>Staff access</h1>
    <p>Enter the Render staff token to open reception, database, and review tools. It stays in memory in this tab.</p>
    <form onSubmit={unlock} style={{display:"grid",gap:12,maxWidth:480}}>
      <label>Staff access token<input type="password" autoComplete="current-password" value={tokenInput} onChange={e=>setTokenInput(e.target.value)} required/></label>
      <button type="submit" disabled={authBusy}>{authBusy?"Checking…":"Unlock staff view"}</button>
    </form>
    {authError&&<p role="alert">{authError}</p>}
    <small>Render must have VANI_ADMIN_TOKEN configured with a random value of at least 32 characters.</small>
  </main>;
  if(view==="review"||view==="console")return summary?<>{offline&&<p role="alert">Offline · showing last update</p>}<Console data={summary} tables={tables} review={view==="review"} refresh={()=>refresh(n=>n+1)}/></>:<p>{offline?"Connection unavailable":"Loading front desk…"}</p>;
  return <main className="db">
    <div className="db-title"><div><h1>{reception?"Unified reception":"CarePlus database"}</h1>
      <small role="status">{storage&&storage+' · '}{offline?"Disconnected · Updates paused":updated?"Updated "+updated+" · Refreshes every 5 seconds":"Connecting…"}</small></div>
      <button onClick={()=>refresh(n=>n+1)}>↻ Refresh</button></div>
    {updated && <>
      <section>{Object.entries(metrics).map(([label,n])=><div key={label}>{label}<strong>{n}</strong></div>)}</section>
      {moving&&<form className="db-title" onSubmit={e=>{e.preventDefault();void act("Reschedule",moving,time)}}>
        <label>New start for {moving} · IST <input required type="datetime-local" value={time} onChange={e=>setTime(e.target.value)}/></label>
        <button type="submit">Check &amp; move</button><button type="button" onClick={()=>move("")}>Keep original</button>
      </form>}
      {notice&&<p role="status">{notice}</p>}
      {reception?<><Reception act={act} schedule={schedule} now={now} ids={beds.map(row=>String(row[0]))}/>
        {waitlist&&<Waitlist data={waitlist} now={now} offline={offline} refresh={()=>refresh(n=>n+1)}/>}</>:<>
      <p>Vacant beds can have future reservations. <a href="/?dashboard=reception">View arrival and departure times →</a></p>
      <div className="db-grid">
        <nav aria-label="Tables"><h3>Tables</h3>
          {Object.entries(tables).map(([name,data])=><button key={name} aria-pressed={current===name}
            onClick={()=>{select(name);search("");move("");notify("")}}>{name}<span>{data.length-1}</span></button>)}
        </nav>
        <article>
          <div className="db-title"><h2>{current}</h2><input type="search" aria-label="Search rows" placeholder="Search rows…" value={query} onChange={e=>search(e.target.value)}/></div>
          <div className="db-scroll" key={current}>
            <table aria-label={current}><thead><tr>{actionable&&<th>Actions</th>}{columns.map(col=><th key={String(col)}>{current==="beds"&&col==="status"?"Commitment":labels[String(col)]??col}</th>)}</tr></thead>
            <tbody>{results.map(row=><tr key={String(row[0])}>{actionable&&<td>{actions[String(row[serviceTable?columns.indexOf('status'):current==='beds'?5:2])]?.map(action=>
                <button key={action} onClick={()=>act(action,String(row[0]))}>{action}</button>)??'—'}</td>}{row.map((cell,i)=><td key={i}>
              {columns[i]==="status"?<span className={'tag '+cell}>{cell}</span>:cell??"Unassigned"}
            </td>)}</tr>)}</tbody></table>
          </div>
          <footer>{results.length?results.length+" of "+rows.length+" rows":"No matching rows"} · Sample data · Times in India</footer>
        </article>
      </div>
      </>}
    </>}
  </main>
}
