import {useState} from 'react';
import PublicDashboard from './PublicDashboard';

const views=[['reception','Reception'],['live','Live calls'],['console','Console'],['review','Quality'],['','Database']];

// The workspace landing page uses the same open summaries as the main site.
export default function StaffWorkspace(){
  const [view,setView]=useState('reception');
  return <div className="page page-ready">
    <header className="topbar"><div><h1>Vani workspace</h1><p className="subtitle">CarePlus Hospital · Patna</p></div><a href="/">Return to Vani</a></header>
    <nav className="mode-toggle workspace" aria-label="Workspace views">
      {views.map(([key,label])=><button key={key} className={'btn-pill '+(view===key?'active':'')}
        aria-pressed={view===key} onClick={()=>setView(key)}>{label}</button>)}
    </nav>
    <PublicDashboard key={view} view={view}/>
  </div>;
}
