import {useState,type FormEvent} from 'react';

export async function requestTwilioCall(mobile:string){
  const session=await fetch('/api/session',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
  if(!session.ok)throw Error('Could not start the call session.');
  const {session:sid}=await session.json();
  return fetch('/api/twilio/call-me',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({mobile,session:sid,consent:true})});
}

export default function TwilioCallTest(){
  const [number,setNumber]=useState('');
  const [consent,setConsent]=useState(false);
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState('');
  async function submit(e:FormEvent){
    e.preventDefault();if(busy||!consent||!number.trim())return;
    setBusy(true);setMessage('');
    try{
      const r=await requestTwilioCall(number.trim());
      const body=await r.json();
      setMessage(body.message||body.error||'Call status unavailable.');
      if(r.ok){setNumber('');setConsent(false);}
    }catch(e){setMessage(e instanceof Error?e.message:'Could not reach the call service.');}
    finally{setBusy(false);}
  }
  return <article><h2>Twilio call test</h2>
    <form onSubmit={submit}>
      <label>Your phone number <input type="tel" required placeholder="10-digit Indian number or +country code" value={number} onChange={e=>setNumber(e.target.value)}/></label>
      <p><label><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/> I agree to receive this test call.</label></p>
      <button disabled={busy||!consent||!number.trim()}>{busy?'Requesting call…':'Call my number'}</button>
    </form>
    {message&&<p role="status">{message}</p>}
    <p>Trial accounts require a verified destination. Check Voice Geo Permissions for the destination country.</p>
  </article>;
}
