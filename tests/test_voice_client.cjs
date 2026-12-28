// Offline hook lifecycle checks. Uses the installed TypeScript compiler and a
// minimal React hook harness; no browser, network or provider is contacted.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {test} = require('node:test');
const {webcrypto} = require('node:crypto');
const ts = require('../web/call/node_modules/typescript');

const source = fs.readFileSync(path.join(__dirname, '../web/call/src/hooks/useVoiceCall.ts'), 'utf8')
  .replaceAll('import.meta.env.DEV', 'false');
const compiled = ts.transpileModule(source, {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
const json = (data, status=200) => new Response(JSON.stringify(data), {status,headers:{'Content-Type':'application/json'}});

function harness(options={}) {
  const states=[], refs=[], requests=[], timers=new Map(), spoken=[];
  let timerId=0, confirmations=0, cancelled=0,stateCursor=0,refCursor=0;
  const react={
    useState(initial){
      const index=stateCursor++;
      if(!states[index])states[index]={value:typeof initial==='function'?initial():initial};
      const state=states[index];
      return [state.value,value=>{state.value=typeof value==='function'?value(state.value):value}];
    },
    useRef(value){const index=refCursor++;return refs[index]??(refs[index]={current:value})},
    useCallback:fn=>fn,useEffect(){},
  };
  const speech={
    getVoices:()=>[],
    speak(utterance){spoken.push(utterance);if(options.startSpeech!==false)Promise.resolve().then(()=>utterance.onstart?.())},
    cancel(){cancelled++},
  };
  const window={
    setTimeout(fn,delay){const id=++timerId;timers.set(id,{fn,delay});return id},
    clearTimeout:id=>timers.delete(id),
    speechSynthesis:speech,
    confirm(){confirmations++;return options.consent===true},
  };
  async function fetch(route,init={}) {
    const body=init.body?JSON.parse(init.body):{};
    requests.push({route,body,signal:init.signal});
    const custom=options.fetch?.(route,init,body);
    if(custom!==undefined)return await custom;
    if(route==='/api/session')return json({session:'signed-server-session',expires:9999999999});
    if(route==='/api/call')return json({session:'call-view',reply:'Hello from the hospital.',tts:options.tts??'browser',browserSpeechAllowed:options.tts!=='text'});
    if(route==='/api/ask')return json({reply:'The pharmacy is on the ground floor.',source:'hospital',topic:'pharmacy'});
    if(route==='/api/voice')return json({error:'Voice unavailable'},503);
    if(route==='/api/end')return json({});
    throw Error('Unexpected request '+route);
  }
  const module={exports:{}};
  const context={exports:module.exports,module,window,fetch,Response,Headers,AbortController,DOMException,crypto:webcrypto,
    location:options.location??{hostname:'test.invalid',port:''},navigator:{userAgent:'Desktop'},matchMedia:()=>({matches:false}),
    localStorage:{getItem:()=>options.savedLanguage},
    performance,console,setTimeout:window.setTimeout,clearTimeout:window.clearTimeout,
    SpeechSynthesisUtterance:class {constructor(text){this.text=text}},
    AudioContext:options.AudioContext??class {constructor(){throw Error('No audio device in test')}},
    require(name){
      if(name==='./replyMessages'){
        const source=fs.readFileSync(path.join(__dirname,'../web/call/src/hooks/replyMessages.ts'),'utf8');
        const exports={};
        vm.runInNewContext(ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{exports});
        return exports;
      }
      if(name==='react')return react;
      if(name==='./multilingualMicrophone')return {MultilingualMicrophone:{supported:()=>false}};
      if(name==='./conversation')return {command:()=>undefined,resemblesPlayback:()=>false};
      if(name==='./reminderMailbox')return {reminderMailbox:()=> 'private-mailbox'};
      throw Error('Unexpected module '+name);
    },
  };
  vm.runInNewContext(compiled,context,{filename:'useVoiceCall.js'});
  const render=()=>{stateCursor=0;refCursor=0;return module.exports.useVoiceCall()};
  let call=render();
  return {get call(){return call},rerender(){call=render()},states,requests,timers,spoken,
    get confirmations(){return confirmations},get cancelled(){return cancelled},
    transcripts:()=>states.flatMap(s=>Array.isArray(s.value)?s.value:[]).filter(item=>item?.role),
    errors:()=>states.map(s=>s.value).filter(value=>typeof value==='string'),
  };
}

test('new calls start in English and local callers can keep their chosen language',()=>{
  const location={hostname:'127.0.0.1',port:'8789'};
  assert.equal(harness().call.lang,'en');
  assert.equal(harness({location}).call.lang,'en');
  assert.equal(harness({location,savedLanguage:'hi'}).call.lang,'hi');
});

test('public calls obtain a server session and declined browser voice leaves usable text', async()=>{
  const h=harness();
  await h.call.startCall();
  await h.call.sendTextTurn('Where is the pharmacy?');
  assert.deepEqual(h.requests.map(r=>r.route),['/api/session','/api/call','/api/ask']);
  assert.equal(h.requests[0].body.mailbox,'private-mailbox');
  assert.equal(h.requests[1].body.session,'signed-server-session');
  assert.equal(h.requests[2].body.session,'signed-server-session');
  assert.equal(h.confirmations,1);
  assert.equal(h.spoken.length,0);
  assert.ok(h.transcripts().some(item=>item.text.includes('ground floor')));
  h.call.endCall();
  assert.equal(h.requests.at(-1).body.session,'signed-server-session');
});

test('ending a call aborts an in-flight question and suppresses a late reply', async()=>{
  let askSignal;
  const h=harness({fetch(route,init){
    if(route==='/api/ask')return new Promise((resolve,reject)=>{
      askSignal=init.signal;
      init.signal.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError')),{once:true});
    });
  }});
  await h.call.startCall();
  const pending=h.call.sendTextTurn('Book an appointment');
  assert.ok(askSignal);
  h.call.endCall();
  await pending;
  assert.equal(askSignal.aborted,true);
  assert.ok(h.errors().includes('ended'));
  assert.equal(h.requests.filter(r=>r.route==='/api/voice').length,0);
});

test('failed server voice retains the reply and sends the authenticated voice request', async()=>{
  const h=harness({tts:'server'});
  await h.call.startCall();
  await h.call.sendTextTurn('Where is the pharmacy?');
  const voice=h.requests.find(r=>r.route==='/api/voice');
  assert.equal(voice.body.session,'signed-server-session');
  assert.ok(h.transcripts().some(item=>item.text.includes('ground floor')));
  assert.ok(h.errors().some(text=>text.includes('continue typing')));
  h.call.endCall();
});

test('an explicit browser fallback keeps consent and avoids repeated server synthesis', async()=>{
  const h=harness({tts:'server',fetch(route){
    if(route==='/api/voice')return json({error:'Use browser voice',browserSpeechAllowed:true},409);
  }});
  await h.call.startCall();
  // Greeting synthesis now runs after the call is already active.
  await new Promise(resolve=>setImmediate(resolve));
  await h.call.sendTextTurn('Where is the pharmacy?');
  await h.call.sendTextTurn('What are visiting hours?');
  assert.equal(h.confirmations,1);
  assert.equal(h.requests.filter(r=>r.route==='/api/voice').length,1);
  assert.equal(h.spoken.length,0);
  assert.equal(h.transcripts().filter(item=>item.role==='assistant').length,3);
  h.call.endCall();
});

test('ending during session creation aborts startup without opening a call', async()=>{
  let sessionSignal;
  const h=harness({fetch(route,init){
    if(route==='/api/session')return new Promise((resolve,reject)=>{
      sessionSignal=init.signal;
      init.signal.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError')),{once:true});
    });
  }});
  const pending=h.call.startCall();
  h.call.endCall();
  await pending;
  assert.equal(sessionSignal.aborted,true);
  assert.deepEqual(h.requests.map(r=>r.route),['/api/session']);
  assert.ok(h.errors().includes('ended'));
});

test('browser voice requires consent and ending the call cancels playback', async()=>{
  const h=harness({consent:true});
  await h.call.startCall();
  assert.equal(h.confirmations,1);
  assert.equal(h.spoken.length,1);
  assert.ok(h.transcripts().some(item=>item.role==='system'&&item.text.includes('speech service')));
  h.call.endCall();
  assert.ok(h.cancelled>0);
  assert.equal(h.spoken[0].onend,null);
});

test('ending while browser speech is pending does not hang call startup', async()=>{
  const h=harness({consent:true,startSpeech:false});
  const pending=h.call.startCall();
  for(let i=0;i<50&&!h.spoken.length;i++)await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.spoken.length,1);
  h.call.endCall();
  await pending;
  assert.ok(h.errors().includes('ended'));
});

test('an unanswered request has a bounded timeout and preserves uncertain mutation status', async()=>{
  const h=harness({fetch(route,init){
    if(route==='/api/ask')return new Promise((resolve,reject)=>{
      init.signal.addEventListener('abort',()=>reject(new DOMException('Timeout','AbortError')),{once:true});
    });
  }});
  await h.call.startCall();
  const pending=h.call.sendTextTurn('Confirm appointment');
  const timeout=[...h.timers.values()].find(timer=>timer.delay===25000);
  assert.ok(timeout);timeout.fn();
  await pending;
  assert.ok(h.errors().some(text=>text.includes('may have completed')));
  assert.ok(h.errors().every(text=>!text.includes('Render may be asleep')));
  h.call.endCall();
});

test('an unknown database commit outcome warns before repeating an action', async()=>{
  const h=harness({fetch(route){
    if(route==='/api/ask')return json({error:'Database busy.',outcomeUnknown:true},503);
  }});
  await h.call.startCall();
  await h.call.sendTextTurn('Confirm appointment');
  assert.ok(h.errors().some(text=>text.includes('check booking or payment status')));
  assert.equal(h.requests.filter(r=>r.route==='/api/ask').length,1);
  h.call.endCall();
});

test('controlled session errors tell the caller to start a new call', async()=>{
  const h=harness({fetch(route){
    if(route==='/api/ask')return json({error:'Session expired. Start a new call.'},401);
  }});
  await h.call.startCall();
  await h.call.sendTextTurn('Where is the pharmacy?');
  assert.ok(h.errors().includes('Session expired. Start a new call.'));
  h.call.endCall();
});

test('browser voice control requires consent before replacing pending server speech', async()=>{
  let voiceSignal;
  const h=harness({tts:'server',consent:true,fetch(route,init){
    if(route==='/api/voice')return new Promise((resolve,reject)=>{
      voiceSignal=init.signal;
      init.signal.addEventListener('abort',()=>reject(new DOMException('Cancelled','AbortError')),{once:true});
    });
  }});
  await h.call.startCall();
  assert.ok(voiceSignal);
  assert.ok(h.errors().includes('active'));
  h.call.toggleBrowserVoice();
  assert.equal(h.confirmations,1);
  assert.equal(voiceSignal.aborted,true);
  assert.equal(h.spoken.length,1);
  assert.equal(h.requests.filter(r=>r.route==='/api/ask').length,0);
  h.call.endCall();
});

test('declining browser voice control keeps replies in text', async()=>{
  const h=harness({tts:'text'});
  await h.call.startCall();
  h.call.toggleBrowserVoice();
  await h.call.sendTextTurn('Where is the pharmacy?');
  assert.equal(h.confirmations,1);
  assert.equal(h.spoken.length,0);
  assert.ok(h.transcripts().some(item=>item.text.includes('ground floor')));
  h.call.endCall();
});

test('disabling browser voice cancels speech and consent resets for the next call', async()=>{
  const h=harness({consent:true});
  await h.call.startCall();
  h.call.toggleBrowserVoice();
  assert.ok(h.cancelled>0);
  await h.call.sendTextTurn('Where is the pharmacy?');
  assert.equal(h.spoken.length,1);
  h.call.endCall();
  await h.call.startCall();
  assert.equal(h.confirmations,2);
  assert.equal(h.spoken.length,2);
  h.call.endCall();
});

test('enabling browser voice preserves an in-flight booking request', async()=>{
  let askSignal,complete;
  const h=harness({tts:'text',consent:true,fetch(route,init){
    if(route==='/api/ask')return new Promise(resolve=>{askSignal=init.signal;complete=resolve});
  }});
  await h.call.startCall();
  const pending=h.call.sendTextTurn('Book an appointment');
  h.call.toggleBrowserVoice();
  assert.equal(askSignal.aborted,false);
  assert.equal(h.spoken.length,0);
  complete(json({reply:'Please choose a doctor.',source:'booking',topic:'doctor'}));
  await pending;
  assert.equal(h.spoken.length,1);
  assert.equal(h.requests.filter(r=>r.route==='/api/ask').length,1);
  h.call.endCall();
});

test('demo resend honors backend SMSfalse and shows its mock code without claimingSMSdelivery', async()=>{
  const h=harness({tts:'text',fetch(route){
    if(route==='/api/ask')return json({reply:'Enter the demo code.',topic:'beds',source:'booking',step:'otp',smsEnabled:false,demo:true,otp:'123456',mobileSuffix:'4321'});
  }});
  await h.call.startCall();
  await h.call.requestSmsCode();
  h.rerender();
  assert.equal(h.call.smsEnabled,false);
  assert.equal(h.call.step,'otp');
  assert.equal(h.call.mobileSuffix,'4321');
  assert.ok(h.call.smsList[0].message.includes('123456'));
  h.call.endCall();
});

test('OTP response preserves mobile suffix and verified identity uses the response SMSmode', async()=>{
  const replies=[
    {reply:'Enter SMS code.',step:'otp',smsEnabled:true,mobileSuffix:'4321'},
    {reply:'Incorrect code.',step:'otp',smsEnabled:true},
    {reply:'Please confirm.',step:'confirm',verified:true,smsEnabled:false,demo:true},
  ];
  const h=harness({tts:'text',fetch(route){
    if(route==='/api/ask')return json({topic:'beds',source:'booking',...replies.shift()});
  }});
  await h.call.startCall();
  await h.call.sendTextTurn('9876543210');h.rerender();
  await h.call.sendTextTurn('000000');h.rerender();
  assert.equal(h.call.mobileSuffix,'4321');
  await h.call.sendTextTurn('123456');h.rerender();
  assert.equal(h.call.smsEnabled,false);
  assert.equal(h.call.verifiedName,'Demo caller');
  h.call.endCall();
});

test('real SMS replies never expose a returned internal challenge as a demo code', async()=>{
  const h=harness({tts:'text',fetch(route){
    if(route==='/api/ask')return json({reply:'Check your SMS.',topic:'beds',source:'booking',step:'otp',smsEnabled:true,otp:'123456'});
  }});
  await h.call.startCall();
  await h.call.sendTextTurn('9876543210');h.rerender();
  assert.equal(h.call.smsList.length,0);
  h.call.endCall();
});

test('booking receipt survives a later hospital information reply', async()=>{
  let count=0;
  const h=harness({tts:'text',fetch(route){
    if(route==='/api/ask')return json(count++===0
      ? {reply:'Booking A100 saved.',booking:'A100',state:'Reserved',deposit:500,razorpay:true,smsEnabled:true}
      : {reply:'The pharmacy is downstairs.',smsEnabled:true});
  }});
  await h.call.startCall();
  await h.call.sendTextTurn('Confirm');h.rerender();
  await h.call.sendTextTurn('Where is the pharmacy?');h.rerender();
  assert.equal(h.call.smsList[0].id,'A100');
  assert.equal(h.call.deposit.reference,'A100');
  h.call.endCall();
});

test('payment link switches to its own booking reference and amount', async()=>{
  let count=0;
  const h=harness({tts:'text',fetch(route){
    if(route==='/api/ask')return json(count++===0
      ? {reply:'Booking A100 saved.',booking:'A100',state:'Reserved',deposit:500,razorpay:true}
      : {reply:'Link for B200.',link:'https://rzp.io/i/fictional',linkReference:'B200',amount:300});
  }});
  await h.call.startCall();
  await h.call.sendTextTurn('Confirm');h.rerender();
  await h.call.sendTextTurn('Send payment link');h.rerender();
  assert.equal(h.call.deposit.reference,'B200');
  assert.equal(h.call.deposit.amount,300);
  assert.equal(h.call.deposit.link,'https://rzp.io/i/fictional');
  h.call.endCall();
});

test('reminder capability repairs malformed or nonUUID4 browser storage before sessioncreation',()=>{
  const mailboxSource=fs.readFileSync(path.join(__dirname,'../web/call/src/hooks/reminderMailbox.ts'),'utf8');
  const mailboxCompiled=ts.transpileModule(mailboxSource,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
  for(const saved of ['------------------------------------','00000000-0000-0000-0000-000000000000','00000000-0000-4000-0000-000000000000']){
    let stored;
    const module={exports:{}};
    const repaired='66b1bba7-ce55-4244-aa37-6646c995e102';
    vm.runInNewContext(mailboxCompiled,{exports:module.exports,module,crypto:{randomUUID:()=>repaired},localStorage:{getItem:()=>saved,setItem:(_key,value)=>{stored=value}}});
    assert.equal(module.exports.reminderMailbox(),repaired);
    assert.equal(stored,repaired);
  }
});

test('optimized speech starts before the second sentence is ready and reports the slowest stage',async()=>{
  const players=[];
  class AudioContext {
    state='running';
    async resume(){}
    async decodeAudioData(){return {}}
    createGain(){return {connect(){},disconnect(){},gain:{}}}
    createBufferSource(){return {connect(){},disconnect(){},stop(){},start(){players.push(this)}}}
  }
  const first='The reception desk is open every day.';
  const rest='Our team can help you with appointment scheduling and directions to the correct department.';
  let complete;
  const audio=()=>new Response('audio',{headers:{'Server-Timing':'tts_queue;dur=1, tts_synthesis;dur=500'}});
  const h=harness({tts:'kokoro',AudioContext,fetch(route,init,body){
    if(route==='/api/ask')return json({reply:first+' '+rest});
    if(route==='/api/voice')return body.text===rest?new Promise(resolve=>{complete=resolve}):audio();
  }});
  await h.call.startCall();
  await new Promise(setImmediate);
  const previous=players.length;
  await h.call.sendTextTurn('When is reception open?');
  h.rerender();
  assert.equal(players.length,previous+1);
  assert.match(h.call.lastLatency.report,/Longest stage: Synthesis/);
  assert.equal(h.requests.filter(r=>r.route==='/api/ask').length,1);
  assert.deepEqual(h.requests.filter(r=>r.route==='/api/voice').slice(-2).map(r=>r.body.text),[first,rest]);
  complete(audio());
  await players.at(-1).onended();
  assert.equal(players.length,previous+2);
});
