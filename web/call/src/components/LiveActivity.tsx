import {useEffect,useState} from 'react';

type Call={callRef:string;category:string;status:string;language:string;lastTurnAt:number|null;
  lastSeen:number;responseMs:number|null;durationSeconds:number};
type Live={now:number;live:number;activity:Call[]};
const languages:Record<string,string>={en:'English',hi:'Hindi',kn:'Kannada',hinglish:'Hinglish',other:'Unknown'};
const duration=(s:number)=>`${Math.floor(s/60)}m ${Math.floor(s%60)}s`;

export default function LiveActivity(){
  const [data,setData]=useState<Live>();
  const [offline,setOffline]=useState(false);
  useEffect(()=>{
    const controller=new AbortController();let timer:number;
    async function load(){
      try{
        if(!document.hidden){
          const r=await fetch('/api/live-activity',{signal:controller.signal,cache:'no-store'});
          if(!r.ok)throw Error();
          const next:Live=await r.json();
          if(!Array.isArray(next.activity))throw Error();
          setData(next);setOffline(false);
        }
      }catch{if(!controller.signal.aborted)setOffline(true)}
      finally{if(!controller.signal.aborted)timer=window.setTimeout(load,3000)}
    }
    void load();return ()=>{controller.abort();clearTimeout(timer)};
  },[]);
  return <div className="public-panel live-activity-panel"><h2>Live call details</h2>
    <small role="status">{offline?'Updates unavailable · retrying':data?'Updated '+new Date(data.now*1000).toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata'}):'Connecting…'}</small>
    {data?.activity.length?<div className="public-activity">{data.activity.map(call=><div key={call.callRef}>
      <span className="public-dot"/><b>Call {call.callRef}</b><span>{call.category}</span>
      <small>{call.status} · {languages[call.language]??'Unknown'} · {duration(call.durationSeconds)}</small>
      <small>{call.responseMs==null?'Response time unavailable':`${Math.round(call.responseMs)} ms server response`}
        {call.lastTurnAt?` · Last turn ${new Date(call.lastTurnAt*1000).toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata'})}`:''}</small>
    </div>)}</div>:data&&!offline?<p>No active calls right now.</p>:null}
    <p className="public-note">Call details update automatically. Patient identities and transcripts are protected.</p>
  </div>;
}
