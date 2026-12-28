import './workspace-navigation.css';

export default function WorkspaceNavigation({tab,live,pending,navigate}:{tab:string;live:boolean;pending:number;navigate:(key:string)=>void}){
  return <nav className="workspace-navigation" aria-label="Vani workspace">
    <div className="mode-toggle workspace">
      {([['call',live?'Voice Call · Live':'Voice Call'],['live','Live Calls'],['console',`Console (${pending})`],
        ['reception','Reception'],['review','Quality'],['policies','Policies'],['','Database'],['scheduling','Scheduling'],['after-hours','Hours'],
        ['routing','Routing'],['integrations','Integrations'],['architecture','Architecture']]).map(([key,label])=>
        <button key={key} className={'btn-pill '+(key==='architecture'?'arch-tab ':'')+(tab===key?'active':'')}
          aria-current={tab===key?'page':undefined} onClick={()=>navigate(key)}>{label}</button>)}
    </div>
  </nav>;
}
