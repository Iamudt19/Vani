import {useState} from 'react';
import {staffFetch} from './staffAuth';

type Entry = {
  id:string;service:string;resource:string;label:string;patient:string;mobileSuffix:string;
  earliest:number;latest:number;status:string;booking:string|null;
};
type Alert = {id:string;entry:string;start:number;expires:number;status:string;message:string;source:string;booking:string|null};
export type WaitlistData = {
  entries:Entry[];alerts:Alert[];resources:{service:string;id:string;label:string}[];offerMinutes:number;
};
const format = new Intl.DateTimeFormat('en-IN',{
  timeZone:'Asia/Kolkata',day:'numeric',month:'short',year:'numeric',hour:'numeric',minute:'2-digit'
});
const when = (seconds:number)=>format.format(seconds*1000);

export default function Waitlist({data,now,offline,refresh}:{data:WaitlistData;now:number;offline:boolean;refresh:()=>void}){
  const [service,setService]=useState('Doctor');
  const [resource,setResource]=useState('');
  const [patient,setPatient]=useState('');
  const [mobile,setMobile]=useState('');
  const [earliest,setEarliest]=useState('');
  const [latest,setLatest]=useState('');
  const [consent,setConsent]=useState(false);
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState('');
  const [history,setHistory]=useState(false);
  const active=data.entries.filter(e=>['Waiting','Offered'].includes(e.status));
  const offers=data.alerts.filter(a=>a.status==='Offered'&&a.expires>now);
  async function act(action:string,id?:string){
    if(busy||offline)return;
    if(action==='Accept'&&!window.confirm('The patient accepted this appointment. Confirm the booking?'))return;
    if(action==='Withdraw'&&!window.confirm('Remove this patient from the waitlist?'))return;
    setBusy(true);setNotice('');
    try{
      const response=await staffFetch('/api/waitlist',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({action,id,service,resource,patient,mobile,earliest,latest,consent})
      });
      const result=await response.json();
      if(!response.ok||!result.ok){setNotice(result.message??'Could not update the waitlist.');return;}
      setNotice(result.message);
      if(action==='Add'){setPatient('');setMobile('');setConsent(false);}
    }catch{setNotice('Could not verify the change. Refresh before retrying.');}
    finally{setBusy(false);refresh();}
  }
  return <article className="reception waitlist" aria-labelledby="waitlist-heading">
    <div className="db-title"><div><h2 id="waitlist-heading">Waitlist &amp; cancelled-slot alerts</h2>
      <small role="status" aria-live="polite">Doctor and lab appointments · {active.length} waiting · {offers.length} open offers</small></div>
      <span className="tag">Demo alerts · no SMS sent</span></div>
    <p className="waitlist-explainer">When an appointment is cancelled or moved, the first matching patient receives a local demo alert.
      Offers hold the slot for up to {data.offerMinutes} minutes. Staff record the patient’s response here; payment is at reception.</p>
    <form onSubmit={e=>{e.preventDefault();void act('Add')}}>
      <fieldset disabled={busy||offline}>
        <legend>Add a waiting patient</legend>
        <div className="filters">
          <label>Appointment type<select value={service} onChange={e=>{setService(e.target.value);setResource('')}}>
            <option>Doctor</option><option>Lab</option></select></label>
          <label>{service==='Doctor'?'Doctor':'Lab test'}<select required value={resource} onChange={e=>setResource(e.target.value)}>
            <option value="">Choose {service==='Doctor'?'a doctor':'a test'}</option>
            {data.resources.filter(r=>r.service===service).map(r=><option key={r.id} value={r.id}>{r.label}</option>)}
          </select></label>
          <label>Patient name<input required minLength={2} maxLength={60} value={patient} onChange={e=>setPatient(e.target.value)}/></label>
          <label>Mobile number<input required type="tel" autoComplete="off" pattern="(\+?91)?[6-9][0-9]{9}" placeholder="10-digit Indian mobile"
            value={mobile} onChange={e=>setMobile(e.target.value)}/></label>
          <label>Earliest start · IST<input required type="datetime-local" value={earliest} onChange={e=>setEarliest(e.target.value)}/></label>
          <label>Latest finish · IST<input required type="datetime-local" value={latest} onChange={e=>setLatest(e.target.value)}/></label>
        </div>
        <div className="filters waitlist-consent"><label><input required type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/>
          Patient agreed to join this waitlist (local demo alerts only).</label>
          <button type="submit">{busy?'Saving…':'Add to waitlist'}</button></div>
      </fieldset>
    </form>
    <p role="status" aria-live="polite">{notice||`${offers.length} appointment ${offers.length===1?'offer':'offers'} awaiting a response.`}</p>
    {offers.length>0&&<div className="waitlist-alerts">
      {offers.map(a=>{
        const entry=data.entries.find(e=>e.id===a.entry);
        return <div className="waitlist-alert" key={a.id}>
          <h3>Slot available · {entry?.patient}</h3>
          <p>{a.message}</p>
          <small>Demo recipient: ••••••{entry?.mobileSuffix} · Freed from {a.source}</small>
          <p><b>Respond by {when(a.expires)} IST</b></p>
          <button disabled={busy||offline} onClick={()=>void act('Accept',a.id)}>Patient accepted · book</button>{' '}
          <button disabled={busy||offline} onClick={()=>void act('Decline',a.id)}>Patient declined</button>
        </div>;
      })}
    </div>}
    <div className="filters"><button aria-pressed={history} onClick={()=>setHistory(!history)}>{history?'Hide completed entries':'Show history'}</button></div>
    <div className="db-scroll"><table aria-label="Appointment waitlist"><thead><tr>
      {['Patient','Appointment','Preferred window · IST','Status','Actions'].map(h=><th key={h}>{h}</th>)}
    </tr></thead><tbody>{(history?data.entries:active).map(e=><tr key={e.id}>
      <td>{e.patient}<small>••••••{e.mobileSuffix} · {e.id}</small></td>
      <td>{e.label}<small>{e.service}</small></td>
      <td>{when(e.earliest)}<small>to {when(e.latest)}</small></td>
      <td><span className={'tag '+e.status}>{e.status}</span>{e.booking&&<small>Booking {e.booking}</small>}</td>
      <td>{['Waiting','Offered'].includes(e.status)&&<button disabled={busy||offline} onClick={()=>void act('Withdraw',e.id)}>Remove</button>}</td>
    </tr>)}</tbody></table></div>
    {!(history?data.entries:active).length&&<p>No waiting patients. Add a patient and their preferred appointment window above.</p>}
    {history&&data.alerts.length>0&&<details className="waitlist-history"><summary>Alert history · {data.alerts.length}</summary>
      <ul>{data.alerts.map(a=><li key={a.id}>{data.entries.find(e=>e.id===a.entry)?.patient} · {when(a.start)} IST · {a.status}{a.booking&&' · '+a.booking}</li>)}</ul>
    </details>}
    <footer>Patients are matched in order of joining. A full 30-minute appointment must fit their window.
      Declined or expired offers pass to the next matching patient. Lab tests share their department’s calendar.</footer>
  </article>;
}
