import {useEffect,useState} from 'react';
import Dashboard from './Dashboard';
import {getStaffToken,setStaffToken} from './staffAuth';

// Separate from the open public dashboard. Private records and actions remain protected.
export default function StaffWorkspace(){
  const [view,setView]=useState('reception');
  const [signedIn,setSignedIn]=useState(()=>Boolean(getStaffToken()));
  useEffect(()=>{
    const update=()=>setSignedIn(Boolean(getStaffToken()));
    window.addEventListener('vani-staff-auth',update);
    return ()=>window.removeEventListener('vani-staff-auth',update);
  },[]);
  return <><header className="topbar"><h1>Vani staff workspace</h1><a href="/">Return to Vani</a></header>
    <nav className="mode-toggle workspace" aria-label="Staff views">
      {['reception','live','console','review',''].map(v=><button key={v} className="btn-pill" aria-pressed={view===v} onClick={()=>setView(v)}>{v||'Database'}</button>)}
      {signedIn&&<button className="btn-chip" onClick={()=>setStaffToken('')}>Sign out</button>}
    </nav><Dashboard key={view} view={view}/></>;
}
