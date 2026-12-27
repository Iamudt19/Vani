import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import test from 'node:test';

const require=createRequire(new URL('../web/call/package.json',import.meta.url));
const ts=require('typescript');
const source=await readFile(new URL('../web/call/src/hooks/multilingualMicrophone.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ES2022}}).outputText;
const {MultilingualMicrophone}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));

function microphone(t,fetcher){
  let tick,now=0,amplitude=.1,stops=0;
  const originalNavigator=Object.getOwnPropertyDescriptor(globalThis,'navigator');
  Object.defineProperty(globalThis,'navigator',{configurable:true,value:{mediaDevices:{getUserMedia:async()=>({getTracks:()=>[{stop:()=>stops++}]})}}});
  t.after(()=>{if(originalNavigator)Object.defineProperty(globalThis,'navigator',originalNavigator);else delete globalThis.navigator;});
  t.mock.method(performance,'now',()=>now);
  t.mock.method(globalThis,'setInterval',callback=>{tick=callback;return 1;});
  t.mock.method(globalThis,'clearInterval',()=>{});
  t.mock.method(globalThis,'fetch',fetcher);
  const oldContext=globalThis.AudioContext,oldRecorder=globalThis.MediaRecorder;
  globalThis.AudioContext=class {
    resume(){return Promise.resolve();}
    close(){return Promise.resolve();}
    createMediaStreamSource(){return {connect(){}};}
    createAnalyser(){return {fftSize:1024,getFloatTimeDomainData(values){values.fill(amplitude);}};}
  };
  globalThis.MediaRecorder=class {
    static isTypeSupported(){return true;}
    constructor(){this.state='inactive';this.mimeType='audio/webm;codecs=opus';}
    start(){this.state='recording';}
    stop(){this.state='inactive';this.ondataavailable?.({data:new Blob(['fixture-audio'])});this.onstop?.();}
  };
  t.after(()=>{globalThis.AudioContext=oldContext;globalThis.MediaRecorder=oldRecorder;});
  const transcripts=[],errors=[];
  const mic=new MultilingualMicrophone('signed-session',{transcript:(...args)=>transcripts.push(args),speech(){},error:message=>errors.push(message)});
  t.after(()=>mic.stop());
  return {mic,transcripts,errors,stops:()=>stops,tick:(time,level)=>{now=time;amplitude=level;tick();}};
}

for(const [text,lang] of [['मुझे डॉक्टर से मिलना है','hi'],['ನನಗೆ ವೈದ್ಯರನ್ನು ಭೇಟಿಯಾಗಬೇಕು','kn'],['I need a doctor','en']]){
  test(`microphone submits audio and preserves ${lang} transcript`,async t=>{
    const state=microphone(t,async(url,options)=>{
      assert.equal(url,'/api/transcribe');
      const payload=JSON.parse(options.body);
      assert.equal(payload.session,'signed-session');
      assert.equal(Buffer.from(payload.audio,'base64').toString(),'fixture-audio');
      assert.equal(payload.mime,'audio/webm;codecs=opus');
      return {ok:true,json:async()=>({transcript:text,detectedLang:lang})};
    });
    await state.mic.start();
    state.tick(0,.1);state.tick(1100,0);
    await new Promise(resolve=>setImmediate(resolve));
    assert.deepEqual(state.transcripts,[[text,lang]]);
    assert.deepEqual(state.errors,[]);
  });
}

test('ending a call ignores an in-flight transcription and releases the microphone',async t=>{
  let respond;
  const state=microphone(t,()=>new Promise(resolve=>{respond=resolve;}));
  await state.mic.start();
  state.tick(0,.1);state.tick(1100,0);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(typeof respond,'function');
  state.mic.stop();
  respond({ok:true,json:async()=>({transcript:'हाँ',detectedLang:'hi'})});
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(state.transcripts,[]);
  assert.deepEqual(state.errors,[]);
  assert.equal(state.stops(),1);
});

test('silence does not upload empty microphone recordings',async t=>{
  let requests=0;
  const state=microphone(t,async()=>{requests++;throw Error('unexpected request');});
  await state.mic.start();
  state.tick(0,0);state.tick(30000,0);
  assert.equal(requests,0);
  assert.deepEqual(state.transcripts,[]);
});
