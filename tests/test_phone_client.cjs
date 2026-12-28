const {test}=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const vm=require('node:vm');
const source=readFileSync(join(__dirname,'../server/telephony/webphone/phone.js'),'utf8');
const flush=()=>new Promise(setImmediate);
async function client(){
 const nodes=new Map(),timers=new Map();let next=0;
 function node(){return {textContent:'',value:'',hidden:false,open:false,children:[],classList:{add(){},remove(){}},setAttribute(){},querySelector(){return node()},append(...items){this.children.push(...items)},replaceChildren(...items){this.children=items},showModal(){this.open=true},close(){this.open=false}};}
 const context={console,performance,AbortController,ArrayBuffer,Int16Array,Uint8Array,Date,JSON,Error,matchMedia:()=>({matches:false}),navigator:{},window:{addEventListener(){}},localStorage:{getItem(){return '[]'},setItem(){}},setInterval(){},setTimeout(fn,ms){const id=++next;timers.set(id,{fn,ms});return id},clearTimeout(id){timers.delete(id)},fetch:async()=>({ok:true,json:async()=>({ready:true})}),document:{body:{dataset:{}},getElementById(id){if(!nodes.has(id))nodes.set(id,node());return nodes.get(id)},createElement:node,createDocumentFragment:node,addEventListener(){}}};
 vm.createContext(context);vm.runInContext(source,context);await flush();
 return {context,nodes,timers,run:code=>vm.runInContext(code,context),expire(ms){for(const [id,timer] of [...timers])if(timer.ms===ms){timers.delete(id);timer.fn()}}};
}
test('stalled state fetch times out, aborts and clears the deadline',async()=>{
 const c=await client();let signal;
 c.context.fetch=(_url,options)=>{signal=options.signal;return new Promise(()=>{})};
 const result=c.run("request('state',{})");const rejected=assert.rejects(result,error=>error.code==='REQUEST_TIMEOUT');
 c.expire(4000);await rejected;assert.equal(signal.aborted,true);assert.equal(c.timers.size,0);
});
test('timeout also covers stalled response-body reading',async()=>{
 const c=await client();c.context.fetch=async()=>({ok:true,json:()=>new Promise(()=>{})});
 const result=c.run("request('state',{})");const rejected=assert.rejects(result,error=>error.code==='REQUEST_TIMEOUT');
 await flush();c.expire(4000);await rejected;assert.equal(c.timers.size,0);
});
test('state polling retries after timeout and clears the connection warning',async()=>{
 const c=await client();let count=0;c.context.fetch=()=>{count++;return new Promise(()=>{})};
 c.run("token='call';");const first=c.run('poll()');c.expire(4000);await first;
 assert.equal(c.run('polling'),false);assert.equal(c.run('connectionLost'),true);
 c.context.fetch=async()=>{count++;return {ok:true,json:async()=>({revision:1,transcripts:[],partial:''})}};
 await c.run('poll()');assert.equal(count,2);assert.equal(c.run('connectionLost'),false);assert.equal(c.nodes.get('error').hidden,true);
});
test('a successful reply does not wait for a stalled transcript poll',async()=>{
 const c=await client();c.run("token='call';globalThis.played=0;request=async path=>path==='state'?new Promise(()=>{}):{audio:'test'};play=async()=>{globalThis.played++};");
 await Promise.race([c.run("turn('text',{text:'hello'})"),new Promise((_,reject)=>setTimeout(()=>reject(Error('Reply was blocked by polling')),100))]);
 assert.equal(c.context.played,1);
});
test('hangup closes the transcript sheet and removes previous caller input',async()=>{
 const c=await client();c.run("token='call';$('transcript-dialog').showModal();$('message').value='private draft';$('digits').value='123456';$('partial').textContent='previous speech';$('transcripts').append('old conversation');$('call-keypad').hidden=false;document.body.dataset.keypad='true';finish();");
 assert.equal(c.nodes.get('transcript-dialog').open,false);assert.equal(c.nodes.get('message').value,'');assert.equal(c.nodes.get('digits').value,'');assert.equal(c.nodes.get('partial').textContent,'');assert.equal(c.nodes.get('transcripts').children.length,0);assert.equal(c.nodes.get('call-keypad').hidden,true);assert.equal(c.context.document.body.dataset.phase,'ended');
});
test('a late old-call response cannot restore the cleared transcript after hangup',async()=>{
 const c=await client();let complete;c.context.fetch=()=>new Promise(resolve=>{complete=resolve});c.run("token='call';");const pending=c.run('poll()');
 c.run('finish()');complete({ok:true,json:async()=>({revision:5,partial:'stale speech',transcripts:[{role:'user',text:'stale caller'}]})});await pending;
 assert.equal(c.nodes.get('transcripts').children.length,0);assert.equal(c.nodes.get('partial').textContent,'');assert.equal(c.run('polling'),false);
});
test('booking request timeout never automatically retries a mutation',async()=>{
 const c=await client();let count=0;c.context.fetch=()=>{count++;return new Promise(()=>{})};
 const result=c.run("request('text',{text:'confirm'})");const rejected=assert.rejects(result,error=>error.code==='REQUEST_TIMEOUT');c.expire(60000);await rejected;assert.equal(count,1);
});

test('Recents safely handles malformed JSON and non-array history',async()=>{
 const c=await client();
 for(const saved of ['null','{}','"history"','42','true','{broken']){
  c.context.localStorage.getItem=()=>saved;
  assert.doesNotThrow(()=>c.run('renderHistory()'),saved);
  assert.equal(c.nodes.get('history-list').children[0].textContent,'No recent calls');
 }
});
test('Recents retains valid records and skips invalid entries',async()=>{
 const c=await client();
 const valid={ts:1700000000000,seconds:0};
 const rows=[null,{},'bad',{ts:'yesterday',seconds:5},{ts:-1,seconds:5},{ts:1e20,seconds:5},{ts:1700000000000,seconds:-5},{ts:1700000000000,seconds:'30'},valid,{ts:1700000000001,seconds:60}];
 c.context.localStorage.getItem=()=>JSON.stringify(rows);
 assert.doesNotThrow(()=>c.run('renderHistory()'));
 assert.equal(c.nodes.get('history-list').children.length,2);
 const recovered=JSON.parse(c.run('JSON.stringify(readHistory())'));
 assert.deepEqual(recovered,[valid,rows.at(-1)]);
});
test('a new completed call repairs malformed saved history',async()=>{
 const c=await client();let saved='null';
 c.context.localStorage.getItem=()=>saved;c.context.localStorage.setItem=(_key,value)=>{saved=value};
 c.run("token='call';started=Date.now()-2000;finish();");
 const records=JSON.parse(saved);assert.equal(records.length,1);assert.equal(records[0].seconds,2);assert.ok(records[0].ts>0);
 assert.doesNotThrow(()=>c.run('renderHistory()'));
});
test('history is limited to 20 valid calls and retained when adding a call',async()=>{
 const c=await client();let saved=JSON.stringify(Array.from({length:30},(_,i)=>({ts:1700000000000+i,seconds:i})));
 c.context.localStorage.getItem=()=>saved;c.context.localStorage.setItem=(_key,value)=>{saved=value};
 c.run('renderHistory()');assert.equal(c.nodes.get('history-list').children.length,20);
 c.run("token='call';started=Date.now();finish();");
 const rows=JSON.parse(saved);assert.equal(rows.length,20);assert.equal(rows[1].ts,1700000000000);
});
test('blocked browser storage does not break Recents or hangup',async()=>{
 const c=await client();c.context.localStorage.getItem=()=>{throw Error('Storage blocked')};c.context.localStorage.setItem=()=>{throw Error('Storage blocked')};
 assert.doesNotThrow(()=>c.run('renderHistory()'));assert.doesNotThrow(()=>c.run("token='call';finish();"));
 assert.equal(c.context.document.body.dataset.phase,'ended');
});

test('replay uses in-memory reply without submitting another conversation turn',async()=>{
 const c=await client();let requests=0;c.context.fetch=()=>{requests++;throw Error('Unexpected request')};
 c.run("token='call';busy=false;lastReplyAudio='saved-audio';globalThis.replayed='';play=async result=>{globalThis.replayed=result.audio};");
 await c.nodes.get('replay').onclick();
 assert.equal(c.context.replayed,'saved-audio');assert.equal(requests,0);
});
test('hangup clears the replay buffer and disables replay for the next caller',async()=>{
 const c=await client();c.run("token='call';lastReplyAudio='old-reply';finish();");
 assert.equal(c.run('lastReplyAudio'),'');assert.equal(c.nodes.get('replay').disabled,true);
});

test('quiet short replies are captured across a normal mid-sentence pause',async()=>{
 const c=await client();c.run("token='call';phase='listening';readyAt=0;globalThis.submissions=[];turn=async(path,audio,segment)=>submissions.push({path,bytes:audio.byteLength,segment});partial=async()=>{};");
 c.context.quietFrame=new Int16Array(160).fill(260).buffer;c.context.silentFrame=new Int16Array(160).buffer;
 c.run("for(let i=0;i<7;i++)onFrame({data:quietFrame});for(let i=0;i<30;i++)onFrame({data:silentFrame});");
 assert.equal(c.context.submissions.length,0);
 c.run("for(let i=0;i<7;i++)onFrame({data:quietFrame});for(let i=0;i<45;i++)onFrame({data:silentFrame});");
 assert.equal(c.context.submissions.length,1);assert.equal(c.context.submissions[0].segment,1);
});
test('background noise and a single click do not submit a spoken turn',async()=>{
 const c=await client();c.run("token='call';phase='listening';readyAt=0;globalThis.submissions=0;turn=async()=>submissions++;partial=async()=>{};");
 c.context.noiseFrame=new Int16Array(160).fill(100).buffer;c.context.clickFrame=new Int16Array(160).fill(1800).buffer;
 c.run("for(let i=0;i<100;i++)onFrame({data:noiseFrame});onFrame({data:clickFrame});for(let i=0;i<50;i++)onFrame({data:noiseFrame});");
 assert.equal(c.context.submissions,0);
});
test('Speak now stops playback, unmutes the mic and returns to listening',async()=>{
 const c=await client();let stopped=false,disconnected=false;const track={enabled:false};
 c.context.testTrack=track;c.context.testPlayer={stop(){stopped=true},disconnect(){disconnected=true}};
 c.run("token='call';phase='speaking';busy=true;muted=true;player=testPlayer;stream={getAudioTracks:()=>[testTrack]};request=async()=>({});");
 c.nodes.get('speak').onclick();
 assert.equal(stopped,true);assert.equal(disconnected,true);assert.equal(track.enabled,true);assert.equal(c.run('phase'),'listening');assert.equal(c.run('busy'),false);
});

test('greeting and two quieter replies resume output and return to listening',async()=>{
 const c=await client();
 c.context.atob=atob;
 c.run(`token='call';volume={};globalThis.levels=[];
 context={state:'running',resume:async()=>{context.state='running'},
 decodeAudioData:async()=>({duration:1,getChannelData:()=>new Float32Array([levels.length?0.08:0.8])}),
 createBufferSource:()=>({connect(){},disconnect(){},start(){levels.push(context.state);this.onended()}})};`);
 for(let n=0;n<3;n++){
  await c.run("busy=true;play({audio:'YQ=='},generation)");
  assert.equal(c.run('phase'),'listening');
  assert.equal(c.run('busy'),false);
  c.run("context.state='suspended'");
 }
 assert.deepEqual([...c.context.levels],['running','running','running']);
});

test('ordinary speech submits at 400 ms and dictated fields retain 900 ms',async()=>{
 for(const [extended,limit] of [[false,20],[true,45]]){
  const c=await client();
  c.run(`token='call';phase='listening';readyAt=0;extendedPause=${extended};
    globalThis.waits=[];turn=async(path,audio,segment,pause)=>waits.push(pause);
    for(let i=0;i<24;i++)onFrame({data:new Int16Array(160).fill(500).buffer});
    for(let i=0;i<${limit-1};i++)onFrame({data:new Int16Array(160).buffer});`);
  assert.equal(c.context.waits.length,0);
  c.run('onFrame({data:new Int16Array(160).buffer})');
  assert.deepEqual([...c.context.waits],[limit*20]);
 }
});
