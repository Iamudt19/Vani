// Exercise reminder session reuse without network access or a browser.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const ts=require('../web/call/node_modules/typescript');
const source=fs.readFileSync(require('node:path').join(__dirname,'../web/call/src/components/AppointmentReminders.tsx'),'utf8').replaceAll('import.meta.env.DEV','false');
const compiled=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022,jsx:ts.JsxEmit.ReactJSX}}).outputText;

function harness({rejectFirst=false}={}){
  let sessions=0,reminders=0;
  const module={exports:{}};
  vm.runInNewContext(compiled+'\nexports.testRequest=request;',{
    module,exports:module.exports,AbortController,DOMException,
    window:{setTimeout:()=>1,clearTimeout(){}},
    require(name){
      if(name==='react'||name==='react/jsx-runtime')return {};
      if(name==='../hooks/reminderMailbox')return {reminderMailbox:()=> '66b1bba7-ce55-4244-aa37-6646c995e102'};
      throw Error(name);
    },
    async fetch(route){
      if(route==='/api/session')return {ok:true,json:async()=>({session:'signed-'+ ++sessions,expires:Date.now()/1000+7200})};
      reminders++;
      if(rejectFirst&&reminders===1)return {ok:false,status:401,json:async()=>({error:'Session expired'})};
      return {ok:true,json:async()=>({items:[]})};
    },
  });
  return {request:module.exports.testRequest,get sessions(){return sessions},get reminders(){return reminders}};
}

test('concurrent and repeated reminder refreshes share a session instead of exhausting the call quota',async()=>{
  const h=harness();
  await Promise.all(Array.from({length:10},()=>h.request('',{})));
  for(let i=0;i<10;i++)await h.request('',{});
  assert.equal(h.sessions,1);
  assert.equal(h.reminders,20);
});

test('an expired reminder session is renewed on retry',async()=>{
  const h=harness({rejectFirst:true});
  await assert.rejects(h.request('',{}),/Session expired/);
  await h.request('',{});
  assert.equal(h.sessions,2);
  assert.equal(h.reminders,2);
});
