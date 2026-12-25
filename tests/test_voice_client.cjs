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
  const states=[], requests=[], timers=new Map(), spoken=[];
  let timerId=0, confirmations=0, cancelled=0;
  const react={
    useState(initial){
      const state={value:typeof initial==='function'?initial():initial};states.push(state);
      return [state.value,value=>{state.value=typeof value==='function'?value(state.value):value}];
    },
    useRef: value=>({current:value}),useCallback:fn=>fn,useEffect(){},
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
    performance,console,setTimeout:window.setTimeout,clearTimeout:window.clearTimeout,
    SpeechSynthesisUtterance:class {constructor(text){this.text=text}},
    AudioContext:class {constructor(){throw Error('No audio device in test')}},
    require(name){
      if(name==='react')return react;
      if(name==='./conversation')return {command:()=>undefined,resemblesPlayback:()=>false};
      if(name==='./reminderMailbox')return {reminderMailbox:()=> 'private-mailbox'};
      throw Error('Unexpected module '+name);
    },
  };
  vm.runInNewContext(compiled,context,{filename:'useVoiceCall.js'});
  return {call:module.exports.useVoiceCall(),states,requests,timers,spoken,
    get confirmations(){return confirmations},get cancelled(){return cancelled},
    transcripts:()=>states.flatMap(s=>Array.isArray(s.value)?s.value:[]).filter(item=>item?.role),
    errors:()=>states.map(s=>s.value).filter(value=>typeof value==='string'),
  };
}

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
