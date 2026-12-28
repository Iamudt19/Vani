import {useEffect,useState} from 'react';
import Management from './Management';
import './dashboard.css';
import './public-dashboard.css';

type Queue={name:string;count:number;urgent:number};
type Data={queues:Queue[];departments:{name:string;hours:string}[];twilioConfigured:boolean};
type Ready={ready:boolean;afterHours:boolean;smsConfigured:boolean;emailConfigured:boolean;paymentsConfigured:boolean;
  livekitConfigured:boolean;geminiConfigured:boolean;multilingualSttConfigured:boolean};

export default function OperationsView({view,navigate}:{view:string;navigate:(key:string)=>void}){
  const [data,setData]=useState<Data>();
  const [ready,setReady]=useState<Ready>();
  const [failed,setFailed]=useState(false);
  useEffect(()=>{
    const controller=new AbortController();let timer:number;
    async function load(){
      try{
        const responses=await Promise.all(['/api/public-dashboard','/ready'].map(url=>fetch(url,{signal:controller.signal,cache:'no-store'})));
        if(responses.some(r=>!r.ok))throw Error();
        const [d,r]=await Promise.all(responses.map(x=>x.json()));setData(d);setReady(r);setFailed(false);
      }catch{if(!controller.signal.aborted)setFailed(true)}
      finally{if(!controller.signal.aborted)timer=window.setTimeout(load,15000)}
    }
    void load();return ()=>{controller.abort();clearTimeout(timer)};
  },[]);
  const title=({'integrations':'Integrations','scheduling':'Appointment scheduling','after-hours':'After-hours coverage','routing':'Patient routing'} as Record<string,string>)[view];
  const integrations=ready?[['SMS verification',ready.smsConfigured],['Email delivery',ready.emailConfigured],
    ['Payments',ready.paymentsConfigured],['Twilio voice',data?.twilioConfigured],['LiveKit',ready.livekitConfigured],
    ['Language understanding',ready.geminiConfigured],['Multilingual transcription',ready.multilingualSttConfigured]]:[];
  return <main className="db public-vani"><div className="db-title"><div><h1>{title}</h1><small>CarePlus Hospital · Live configuration</small></div></div>
    {(view==='routing'||view==='scheduling')&&<Management key={view} view={view}/>}
    {failed&&<p role="alert">Could not refresh service information. Retrying automatically.</p>}
    {view==='integrations'&&<div className="public-panel"><h2>Service configuration</h2>
      <p>Configuration status does not guarantee that an external provider is responding.</p>
      {integrations.map(([name,on])=><div className="public-reason" key={String(name)}><span>{name}</span><b>{on?'Configured':'Not configured'}</b></div>)}
    </div>}
    {view==='routing'&&<div className="public-panel"><h2>Reception queues</h2><p>Open requests by destination.</p>
      {data?.queues?.map(q=><div className="public-reason" key={q.name}><span>{q.name}</span><b>{q.count} open · {q.urgent} urgent</b></div>)}
      <button onClick={()=>navigate('reception')}>Open reception</button></div>}
    {view==='after-hours'&&<div className="public-panel"><h2>{!ready?'Checking hours…':ready.afterHours?'After-hours coverage':'Daytime coverage'}</h2>
      <p>Reception coverage runs Monday to Saturday, 8 AM to 8 PM IST. Vani accepts requests outside these hours. Department hours vary.</p>
      {data?.departments.map(d=><div className="public-reason" key={d.name}><span>{d.name}</span><b>{d.hours}</b></div>)}
      <button onClick={()=>navigate('routing')}>View routing queues</button></div>}
    {view==='scheduling'&&<div className="public-panel"><h2>Book through Vani</h2>
      <p>Start a voice call and describe the appointment you need. Vani checks availability and can send a personal booking form to your email when you request one.</p>
      <button onClick={()=>navigate('call')}>Go to voice call</button> <button onClick={()=>navigate('')}>View doctor directory</button></div>}
  </main>;
}
