import {useEffect, useState} from 'react';
import {reminderMailbox} from '../hooks/reminderMailbox';

type Reminder = {
  id:string; reference:string; service:string; label:string; start:number;
  response:string; lead:number;
};
const format = new Intl.DateTimeFormat('en-IN', {
  timeZone:'Asia/Kolkata', weekday:'short', day:'numeric', month:'short', year:'numeric',
  hour:'numeric', minute:'2-digit',
});

async function request(route:string, body:object, signal?:AbortSignal) {
  let session='';
  if(!import.meta.env.DEV){
    const result=await fetch('/api/session',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({mailbox:reminderMailbox()}),signal});
    const payload=await result.json();
    if(!result.ok)throw Error(payload.error||'Could not open the reminder inbox.');
    session=payload.session;
  }
  const response = await fetch('/api/reminders'+route, {
    method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({...body, session, mailbox:reminderMailbox()}), signal,
  });
  const data = await response.json();
  if (!response.ok) throw Error(data.error || 'Reminders are unavailable. Please retry.');
  return data;
}

export default function AppointmentReminders({revision, onChange}:{revision:number; onChange:()=>void}) {
  const [items, setItems] = useState<Reminder[]>([]);
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [offline, setOffline] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [notice, setNotice] = useState('');
  const [editing, setEditing] = useState<{id:string; action:'cancel'|'reschedule'}>();
  const [time, setTime] = useState('');
  const [now, setNow] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let timer:number;
    async function load() {
      try {
        const data = await request('', {}, controller.signal);
        if (controller.signal.aborted) return;
        setItems(data.items); setNow(data.now); setOffline(false); setLoaded(true);
      } catch {
        if (!controller.signal.aborted) setOffline(true);
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(load, 30000);
      }
    }
    void load();
    return () => {controller.abort(); clearTimeout(timer);};
  }, [revision, refresh]);

  async function respond(item:Reminder, action:'confirm'|'reschedule'|'cancel') {
    setBusy(true); setNotice('');
    try {
      const data = await request('/respond', {id:item.id, action, time});
      setNotice(data.message); setEditing(undefined); setTime(''); onChange();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Could not verify the change. Refresh before retrying.');
    } finally {
      setBusy(false); setRefresh(n => n+1);
    }
  }

  return <section className="appointment-reminders" aria-label="Appointment reminders">
    <div className="reminder-heading"><h3>Appointment reminders</h3>
      <button type="button" className="btn-mini" disabled={busy} onClick={() => setRefresh(n => n+1)}>Refresh</button>
    </div>
    <p className="reminder-help">Local inbox · Doctor and lab visits · All times IST. No SMS sent.</p>
    {offline && <p role="alert">Unable to refresh reminders. Check your connection and retry.</p>}
    <p role="status">{notice}</p>
    {!items.length && <p className="sms-empty">{loaded
      ? 'Reminders appear 24 hours and 2 hours before visits booked or verified in this browser.'
      : 'Loading reminders…'}</p>}
    {items.map(item => <article key={item.id} className="sms-bubble reminder-card">
      <div className="sms-sender">CarePlus · {item.reference}</div>
      <strong>{item.label}</strong>
      <p>{format.format(item.start*1000)} IST</p>
      <p>{item.response === 'Confirmed' ? 'You’re attending. Reception has your response.' : 'Will you be attending your appointment?'}</p>
      <div className="reminder-actions">
        <button type="button" className="btn-mini" disabled={busy || offline || item.response === 'Confirmed'}
          onClick={() => void respond(item, 'confirm')}>{item.response === 'Confirmed' ? 'Attendance confirmed' : 'Confirm'}</button>
        <button type="button" className="btn-mini" disabled={busy || offline}
          onClick={() => {setEditing({id:item.id, action:'reschedule'}); setTime(''); setNotice('');}}>Reschedule</button>
        <button type="button" className="btn-mini" disabled={busy || offline}
          onClick={() => {setEditing({id:item.id, action:'cancel'}); setNotice('');}}>Cancel</button>
      </div>
      {editing?.id === item.id && (editing.action === 'reschedule'
        ? <form className="reminder-form" onSubmit={event => {event.preventDefault(); void respond(item, 'reschedule');}}>
            <label>New appointment time · IST
              <input type="datetime-local" required value={time} disabled={busy}
                min={new Date(now*1000+19800000).toISOString().slice(0,16)}
                onChange={event => setTime(event.target.value)}/>
            </label>
            <small>The original slot stays booked until an available new time is saved.</small>
            <button className="btn-mini" disabled={busy || offline || !time} type="submit">Check &amp; reschedule</button>
            <button className="btn-mini" disabled={busy} type="button" onClick={() => setEditing(undefined)}>Keep original</button>
          </form>
        : <div className="reminder-form">
            <p>Cancel {item.reference}? This releases your appointment slot.</p>
            <button className="btn-mini" disabled={busy || offline} type="button" onClick={() => void respond(item, 'cancel')}>Yes, cancel appointment</button>
            <button className="btn-mini" disabled={busy} type="button" onClick={() => setEditing(undefined)}>Keep appointment</button>
          </div>)}
    </article>)}
  </section>;
}
