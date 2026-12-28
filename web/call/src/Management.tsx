import {useEffect,useState} from 'react';
import Dashboard from './Dashboard';
import {getStaffToken,setStaffToken} from './staffAuth';

export default function Management({view}:{view:string}){
  const [authorized,setAuthorized]=useState(!!getStaffToken());
  const [tool,select]=useState(view==='bookings'?'bookings':view===''?'':view==='review'?'review':view==='routing'?'console':'reception');
  const [open,toggle]=useState(authorized||view==='bookings'||location.pathname==='/staff'||new URLSearchParams(location.search).has('checkin'));
  useEffect(()=>{
    const changed=()=>setAuthorized(!!getStaffToken());
    window.addEventListener('vani-staff-auth',changed);
    return ()=>window.removeEventListener('vani-staff-auth',changed);
  },[]);
  return <div className="public-panel">
    <div className="db-title" style={{flexWrap:'wrap',gap:8}}>
      {([['reception','Manage bookings'],['','Edit database'],['console','Handoffs & callbacks'],['live','Monitor calls'],['review','Review quality']]).map(([key,title])=>
        <button key={key} aria-pressed={open&&tool===key} onClick={()=>{select(key);toggle(true)}}>{title}</button>)}
      {open&&<button onClick={()=>toggle(false)}>Collapse</button>}
      {authorized&&<button onClick={()=>{setStaffToken('');toggle(false)}}>Sign out</button>}
    </div>
    {open&&<Dashboard key={tool} view={tool}/>}
  </div>
}
