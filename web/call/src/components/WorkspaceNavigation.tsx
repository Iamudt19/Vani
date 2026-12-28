import {useRef} from 'react';
import './workspace-navigation.css';

const products=[['call','Frontdesk','Speak with the hospital receptionist'],['phone','Voice agents','Open the web dialer'],
  ['console','Front desk console','Monitor calls and handoffs'],['review','Call quality','Review response metrics'],
  ['integrations','Integrations','Check connected services']];
const capabilities=[['scheduling','Appointment scheduling','Find booking options and availability'],
  ['after-hours','After-hours coverage','See hospital hours and coverage'],['routing','Patient routing','See reception queues']];
const groups:[string,string[][]][]=[['Product',products],['Capabilities',capabilities]];

export default function WorkspaceNavigation({tab,live,pending,navigate}:{tab:string;live:boolean;pending:number;navigate:(key:string)=>void}){
  const menu=useRef<HTMLDetailsElement>(null);
  function go(key:string){if(menu.current)menu.current.open=false;navigate(key)}
  return <nav className="workspace-navigation" aria-label="Vani workspace">
    <div className="mode-toggle workspace">
      {([['call',live?'Voice Call · Live':'Voice Call'],['live','Live Calls'],['console',`Console (${pending})`],
        ['reception','Reception'],['review','Quality'],['','Database'],['architecture','Architecture']]).map(([key,label])=>
        <button key={key} className={'btn-pill '+(key==='architecture'?'arch-tab ':'')+(tab===key?'active':'')}
          aria-current={tab===key?'page':undefined} onClick={()=>go(key)}>{label}</button>)}
    </div>
    <details ref={menu} className="workspace-menu"><summary>Capabilities ▾</summary>
      <div className="workspace-menu-panel">
        {groups.map(([heading,items])=><div key={heading}>
          <h2>{heading}</h2>{items.map(([key,label,description])=><button key={key} onClick={()=>go(key)}>
            <strong>{label}</strong><small>{description}</small></button>)}
        </div>)}
      </div>
    </details>
  </nav>;
}
