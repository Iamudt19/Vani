import {useState} from "react";

export type Stay = {
  service?:string; id:string; bed:string; type:string; room:string; patient:string|null;
  status:string; arrival:number; departure:number; expires:number|null; reminder?:string;
};
const zone = {timeZone:"Asia/Kolkata"};
const date = new Intl.DateTimeFormat("en-GB",{...zone,day:"numeric",month:"short",year:"numeric"});
const time = new Intl.DateTimeFormat("en-US",{...zone,hour:"numeric",minute:"2-digit"});
function moment(seconds:number){
  return <><b>{time.format(seconds*1000)}</b><small>{date.format(seconds*1000)}</small></>;
}

export default function Reception({schedule,now,ids,act}:{act:(action:string,id:string)=>void;schedule:Stay[],now:number,ids:string[]}){
  const [service,setService]=useState("");
  const [bed,setBed]=useState("");
  const [period,setPeriod]=useState("All active");
  const [query,setQuery]=useState("");
  const [from,setFrom]=useState("");
  const [until,setUntil]=useState("");
  const start=from?Date.parse(from+"+05:30")/1000:now;
  const end=until?Date.parse(until+"+05:30")/1000:Infinity;
  function actions(s:Stay){
    if(s.status==="Admitted")return ["Discharge"];
    if(s.status==="On Hold")return ["Cancel"];
    if(s.status==="Pending approval")return s.arrival>now?["Approve","Reschedule","Cancel"]:["Approve","Cancel"];
    if(s.arrival>now)return [...(s.reminder && !['No patient inbox','Attending'].includes(s.reminder)?['Send reminder']:[]),"Reschedule","Cancel"];
    return s.service?[]:["Admit","Cancel"];
  }
  const matches=schedule.filter(s=>{
    if(service && (s.service??"Bed")!==service)return false;
    if(bed && bed!==s.bed)return false;
    if(![s.id,s.patient,s.bed,s.type,s.room].join(" ").toLowerCase().includes(query.toLowerCase().trim()))return false;
    if(period==="Upcoming" && !(["Reserved","Confirmed"].includes(s.status) && s.arrival>now))return false;
    if(period==="Due now" && !(["Reserved","Confirmed"].includes(s.status) && s.arrival<=now))return false;
    if(period==="Requests & holds" && !["Pending approval","On Hold"].includes(s.status))return false;
    return s.arrival<end && (s.departure>start || s.status==="Admitted");
  });
  return <article className="reception">
    <div className="filters">
      {["","Bed","Doctor","Ambulance","Lab"].map(k=><button key={k} aria-pressed={k===service}
        onClick={()=>{setService(k);setBed("")}}>{k||"All"} · {schedule.filter(s=>!k||(s.service??"Bed")===k).length}</button>)}
    </div>
    <div className="filters">
      {["Upcoming","Due now","Requests & holds","All active"].map(label=>
        <button key={label} aria-pressed={period===label} onClick={()=>setPeriod(label)}>{label}</button>)}
    </div>
    <div className="filters">
      {(!service||service==="Bed")&&<label>Bed<select value={bed} onChange={e=>setBed(e.target.value)}><option value="">All beds</option>
        {ids.map(id=><option key={id}>{id}</option>)}</select></label>}
      <label>From · IST<input type="datetime-local" value={from} onChange={e=>setFrom(e.target.value)}/></label>
      <label>Until · IST<input type="datetime-local" value={until} onChange={e=>setUntil(e.target.value)}/></label>
      <label>Find a booking<input type="search" placeholder="Name, room or booking ID" value={query} onChange={e=>setQuery(e.target.value)}/></label>
      <button onClick={()=>{setService("");setQuery("");setFrom("");setUntil("");setBed("");setPeriod("All active")}}>Reset</button>
    </div>
    {end<=start?<p role="alert">Choose an end time after the start time.</p>:<>
    <div className="db-scroll"><table aria-label="Reception schedule">
      <thead><tr>{["Service","Start","Expected end","Patient","Booking","Status","Reminder response","Actions"].map(h=><th key={h}>{h}</th>)}</tr></thead>
      <tbody>{matches.map(s=><tr key={s.id}>
        <td><small>{s.service??"Bed"}</small><b>{s.bed}</b><small>{s.type}{s.room?" · Room "+s.room:""}</small></td>
        <td>{moment(s.arrival)}</td><td>{moment(s.departure)}</td>
        <td>{s.patient??"Awaiting details"}</td><td>{s.id}</td>
        <td><span className={"tag "+s.status}>{["Reserved","Confirmed"].includes(s.status)&&s.arrival<=now?"Due now":s.status}</span>
          {s.expires&&<small>Hold until {time.format(s.expires*1000)}</small>}</td>
        <td>{s.reminder??'—'}</td>
        <td>{actions(s).map(a=><button key={a} onClick={()=>act(a,a==="Discharge"?s.bed:s.id)}>{a}</button>)}</td>
      </tr>)}</tbody>
    </table></div>
    {!matches.length&&<p>No matching bookings. Try another time range or select All services.</p>}
    <footer>{matches.length} matching · All times in India (IST). Service totals include all active and upcoming bookings. See bed history in <a href="/?dashboard=bookings">Bookings</a>.</footer>
    </>}
  </article>
}
