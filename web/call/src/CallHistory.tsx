import {useEffect,useState} from 'react';

type Entry={callRef:string;started:number;state:string;duration:number;
  events:{at:number;category:string;action:string;language:string;ms:number|null}[];
  handoffs:{at:number;queue:string;status:string}[]};
const when=(at:number)=>new Date(at*1000).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',dateStyle:'medium',timeStyle:'medium'});

export default function CallHistory(){
  const [page,setPage]=useState(0),[revision,refresh]=useState(0);
  const [data,setData]=useState<{calls:Entry[];more:boolean}>(),[error,fail]=useState(false);
  useEffect(()=>{
    const c=new AbortController();
    fail(false);setData(undefined);
    fetch('/api/call-history?page='+page,{signal:c.signal,cache:'no-store'}).then(async r=>{
      if(!r.ok)throw Error();
      const result=await r.json();
      if(!c.signal.aborted)setData(result);
    }).catch(()=>{if(!c.signal.aborted)fail(true)});
    return ()=>c.abort();
  },[page,revision]);
  return <section className="public-panel" style={{display:'block'}}>
    <div className="db-title"><h2>Call history</h2><button onClick={()=>refresh(v=>v+1)}>Refresh history</button></div>
    <p>Choose a call to review recorded steps and handoffs. Times are in IST.</p>
    {error?<p role="alert">Could not load history.</p>:!data?<p>Loading calls…</p>:!data.calls.length?<p>No calls on this page.</p>:null}
    {data?.calls.map(call=><details className="history-row" key={call.callRef}>
      <summary><strong>{when(call.started)}</strong> {call.state} · {Math.floor(call.duration/60)}m {call.duration%60}s · {call.events.length} turns
        <small>Call {call.callRef} · {call.events[call.events.length-1]?.action??'No recorded turns'}</small></summary>
      {!!call.events.length&&<div className="db-scroll"><table><thead><tr>{['Time','Request','Step','Language','Response'].map(x=><th key={x}>{x}</th>)}</tr></thead>
        <tbody>{call.events.map((e,i)=><tr key={i}><td>{when(e.at)}</td><td>{e.category}</td><td>{e.action}</td><td>{e.language}</td><td>{e.ms==null?'—':e.ms+' ms'}</td></tr>)}</tbody></table></div>}
      {call.handoffs.map((h,i)=><p key={i}>{when(h.at)} · {h.queue} · {h.status}</p>)}
      {!call.handoffs.length&&<p>No handoff recorded.</p>}
    </details>)}
    <div className="db-title"><button disabled={!page} onClick={()=>setPage(page-1)}>Newer</button>Page {page+1}
      <button disabled={!data?.more} onClick={()=>setPage(page+1)}>Older</button></div>
  </section>
}
