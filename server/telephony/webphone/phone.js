const $ = id => document.getElementById(id);
let phase='idle', token='', generation=0, context, stream, microphone, input, sink, player, volume, wakeLock;
let muted=false, soundMuted=false, started=0, readyAt=0, busy=false, pendingStart=false, finishPlayback;
let frames=[], preroll=[], voiced=0, silence=0, utterance=1, lastPartial=0, partialBusy=false, revision=-1;
let installPrompt, polling=false, stateSequence=0, connectionLost=false;
let requestActive=false, extendedPause=false;
const language=$('language');
try{
  const saved=localStorage.getItem('vani-language');
  if(['en','hi','kn'].includes(saved))language.value=saved;
}catch{}
language.onchange=()=>{try{localStorage.setItem('vani-language',language.value);}catch{}};
$('stop-request').onclick=()=>{if(requestActive&&!busy)void turn('text',{text:'cancel'});};
let lastReplyAudio='';
const live=()=>!!token||pendingStart;
const errors=message=>{ $('error').textContent=message||''; $('error').hidden=!message; };
const gateReset=()=>{frames=[];preroll=[];voiced=silence=0;};
function renderTranscript(state){
  if(state.revision===revision)return;
  revision=state.revision;
  const fragment=document.createDocumentFragment();
  for(const row of state.transcripts||[]){
    const item=document.createElement('div');item.className='transcript-item '+row.role;
    const label=document.createElement('strong');label.textContent=row.role==='user'?'You':'Vani';
    const text=document.createElement('span');text.textContent=row.text;item.append(label,text);fragment.append(item);
  }
  $('transcripts').replaceChildren(fragment);$('partial').textContent=state.partial||'';
  $('transcripts').scrollTop=$('transcripts').scrollHeight;
}
async function fetchJSON(url,options={},timeout=4000){
  const controller=new AbortController();let timer;
  const deadline=new Promise((_,reject)=>{timer=setTimeout(()=>{
    const failure=new Error('Connection timed out. Check Wi-Fi and the last reply or Reception before retrying a booking.');
    failure.code='REQUEST_TIMEOUT';reject(failure);controller.abort();
  },timeout);});
  try{
    return await Promise.race([deadline,(async()=>{
      const response=await fetch(url,{...options,signal:controller.signal});
      const result=await response.json();
      if(!response.ok){const failure=new Error(result.error||'Could not reach your laptop.');failure.status=response.status;throw failure;}
      return result;
    })()]);
  }finally{clearTimeout(timer);}
}
async function request(path,payload,call=token,segment=0){
  const audio=payload instanceof ArrayBuffer;
  const timeout=path==='state'?4000:path==='partial'?10000:path==='end'?5000:60000;
  return fetchJSON('/api/'+path,{method:'POST',headers:{'Content-Type':audio?'audio/pcm':'application/json','X-Vani-Call':call,'X-Vani-Utterance':String(segment)},body:audio?payload:JSON.stringify(payload),keepalive:path==='end'},timeout);
}
function stateUpdate(){if(token)void request('state',{phase:phase==='connecting'?'thinking':phase,muted,sequence:++stateSequence}).catch(()=>{});}
function setPhase(value){
  phase=value;document.body.dataset.phase=value;
  $('dial-screen').hidden=live();$('call-screen').hidden=!live();$('show-transcript').hidden=!live();
  $('install').hidden=live()||matchMedia('(display-mode: standalone)').matches;
  $('status').textContent=({connecting:'Calling…',listening:muted?'Microphone muted':'Listening',thinking:'Thinking…',speaking:'Vani is speaking',ended:'Call ended'})[value]||'';
  $('send-text').disabled=!token||busy;
  $('replay').disabled=!token||busy||!lastReplyAudio;
  $('stop-request').hidden=!requestActive||value!=='listening';
  $('stop-request').textContent=({hi:'प्रक्रिया रोकें',kn:'ವಿನಂತಿ ನಿಲ್ಲಿಸಿ'})[language.value]||'Stop request';
  $('speak').hidden=value!=='speaking';$('speak').disabled=!token||(busy&&!player);
  if(token&&['listening','speaking'].includes(value))stateUpdate();
}
function stopAudio(){if(player){player.onended=null;try{player.stop();}catch{}player.disconnect();player=null;}finishPlayback?.();finishPlayback=undefined;}
function releaseMic(){
  stopAudio();if(microphone){microphone.port.onmessage=null;microphone.disconnect();microphone=null;}
  input?.disconnect();sink?.disconnect();volume?.disconnect();input=sink=volume=null;
  stream?.getTracks().forEach(track=>track.stop());stream=null;
  void context?.close().catch(()=>{});context=null;void wakeLock?.release().catch(()=>{});wakeLock=null;gateReset();
}
async function keepAwake(){try{if('wakeLock' in navigator)wakeLock=await navigator.wakeLock.request('screen');}catch{}}
async function play(result,id,submitted,endpointMs=0){
  if(id!==generation)return;
  if(typeof result.extendedPause==='boolean')extendedPause=result.extendedPause;
  if(typeof result.requestActive==='boolean')requestActive=result.requestActive;
  if(!result.ended)lastReplyAudio=result.audio;
  const bytes=Uint8Array.from(atob(result.audio),character=>character.charCodeAt(0));
  const audioContext=context;
  const buffer=await audioContext.decodeAudioData(bytes.buffer);
  if(id!==generation)return;
  // Each mono reply has its own level; never inherit a quiet synthesis level.
  const samples=buffer.getChannelData(0);
  let peak=0;
  for(const sample of samples)peak=Math.max(peak,Math.abs(sample));
  if(peak<0.0001)throw Error('Silent reply. Open Transcript to read it.');
  const gain=Math.min(12,0.95/peak);
  for(let i=0;i<samples.length;i++)samples[i]*=gain;
  if(audioContext.state!=='running')void audioContext.resume().catch(()=>{});
  const node=audioContext.createBufferSource();player=node;node.buffer=buffer;node.connect(volume);setPhase('speaking');
  let deadline;
  try{
    await new Promise((resolve,reject)=>{
      finishPlayback=resolve;node.onended=resolve;
      deadline=setTimeout(()=>reject(Error('Audio interrupted. Tap Replay.')),buffer.duration*1000+3500);
      node.start();
      if(submitted!==undefined && result.timingMs){
        const {queue=0,recognition=0,answer=0,voice=0}=result.timingMs;
        const elapsed=Math.round(performance.now()-submitted);
        const stages={pause:endpointMs,queue,recognition,answer,voice,'transfer and playback':Math.max(0,elapsed-queue-recognition-answer-voice)};
        const ranked=Object.entries(stages).sort((a,b)=>b[1]-a[1]);
        $('latency-report').textContent='Estimated '+(endpointMs+elapsed)+' ms · Longest stage: '+ranked[0][0]+' · '+ranked.map(([name,ms])=>name+' '+ms+' ms').join(' · ');
      }
    });
  }catch(error){
    if(player===node)stopAudio();
    throw error;
  }finally{clearTimeout(deadline);}
  if(id!==generation||player!==node)return;
  finishPlayback=undefined;
  node.disconnect();player=null;
  if(result.ended){finish();return;}
  busy=false;readyAt=performance.now()+180;gateReset();setPhase('listening');
}
function pcmBuffer(){const pcm=new Int16Array(frames.length*160);frames.forEach((frame,index)=>pcm.set(frame,index*160));return pcm.buffer;}
async function partial(){
  if(partialBusy||busy||!token||frames.length<25)return;
  const id=generation,segment=utterance;partialBusy=true;lastPartial=performance.now();
  try{const result=await request('partial',pcmBuffer(),token,segment);if(id===generation&&segment===utterance&&!busy&&!result.stale)$('partial').textContent=result.text;}
  catch{/* A final turn has priority; a busy partial is skipped, never queued. */}
  finally{if(id===generation)partialBusy=false;}
}
function onFrame(event){
  if(phase!=='listening'||muted||busy||performance.now()<readyAt){gateReset();return;}
  const frame=new Int16Array(event.data);let energy=0;for(const sample of frame)energy+=sample*sample;
  const loud=Math.sqrt(energy/frame.length)>=145;
  if(!frames.length){preroll.push(frame);if(preroll.length>15)preroll.shift();if(!loud)return;frames=[...preroll];preroll=[];lastPartial=0;}
  else frames.push(frame);
  if(loud){voiced++;silence=0;$('status').textContent='Hearing you…';}else silence++;
  if(silence>=(extendedPause||voiced<12?45:20)||frames.length>=750){
    if(voiced>=6){const pcm=pcmBuffer(),segment=utterance++,pause=silence*20;gateReset();void turn('audio',pcm,segment,pause);}
    else{gateReset();$('status').textContent='Listening · speak now';}
  }else if(voiced>=6&&silence===0&&frames.length>=45&&performance.now()-lastPartial>=1400)void partial();
}
async function start(){
  errors();if(!$('number').value)$('number').value='100';if($('number').value!=='100'){errors('Only Vani at 100 is connected.');return;}
  if(!isSecureContext||!navigator.mediaDevices?.getUserMedia){errors('Use the trusted HTTPS calling link on your phone. Open the setup link on your Mac if the certificate has not been installed.');return;}
  const id=++generation;pendingStart=true;busy=true;muted=soundMuted=false;utterance=1;partialBusy=false;revision=-1;lastReplyAudio='';started=Date.now();$('timer').textContent='00:00';
  $('mute').setAttribute('aria-pressed','false');$('mute').querySelector('small').textContent='Mute';$('sound').setAttribute('aria-pressed','false');$('sound').querySelector('small').textContent='Sound';
  $('digits').value='';$('call-keypad').hidden=true;document.body.dataset.keypad='false';$('toggle-keypad').setAttribute('aria-pressed','false');setPhase('connecting');
  try{
    const ctx=new AudioContext();context=ctx;await ctx.resume();
    ctx.onstatechange=()=>{
      if(ctx!==context)return;
      if(ctx.state==='suspended'||ctx.state==='interrupted'){
        errors('Audio paused. Tap here to resume.');
        $('error').onclick=()=>{if(ctx===context)void ctx.resume().then(()=>errors());};
        void ctx.resume().catch(()=>{});
      }else if(ctx.state==='running'&&$('error').onclick){
        $('error').onclick=null;
        if($('error').textContent==='Audio paused. Tap here to resume.')errors();
      }
    };
    const acquired=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true},video:false});
    if(id!==generation){acquired.getTracks().forEach(track=>track.stop());return;}stream=acquired;
    for(const track of stream.getAudioTracks())track.addEventListener('ended',()=>{
      if(id!==generation||!live())return;
      muted=true;$('mute').setAttribute('aria-pressed','true');$('mute').querySelector('small').textContent='Unmute';
      gateReset();setPhase(phase);errors('Microphone disconnected. End the call and allow microphone access before calling again.');
    });
    await ctx.audioWorklet.addModule('/microphone.js');if(id!==generation)return;
    input=ctx.createMediaStreamSource(stream);microphone=new AudioWorkletNode(ctx,'vani-microphone');sink=ctx.createGain();sink.gain.value=0;
    volume=ctx.createGain();volume.connect(ctx.destination);input.connect(microphone);microphone.connect(sink);sink.connect(ctx.destination);microphone.port.onmessage=onFrame;
    const result=await request('start',{number:'100',language:language.value||'en'},'');
    if(id!==generation){void request('end',{},result.call).catch(()=>{});return;}
    token=result.call;pendingStart=false;void keepAwake();void poll();await play(result,id);
  }catch(failure){if(id!==generation)return;const call=token;finish();if(call)void request('end',{},call).catch(()=>{});errors(failure.name==='NotAllowedError'?'Allow microphone access, then call again.':failure.name==='NotFoundError'?'No microphone found.':failure.message);}
}
async function turn(path,payload,segment=0,pause=0){
  const submitted=performance.now();
  if(!token||busy)return;
  errors();busy=true;gateReset();setPhase('thinking');const id=generation;
  try{const result=await request(path,payload,token,segment);void poll();await play(result,id,submitted,pause);}
  catch(failure){if(id!==generation)return;if(failure.status===410)finish();else{busy=false;readyAt=performance.now()+180;setPhase('listening');}errors(failure.message);}
}
function finish(){
  if(token){try{const history=readHistory();localStorage.setItem('vani-phone-recents',JSON.stringify([{ts:started,seconds:Math.max(0,Math.round((Date.now()-started)/1000))},...history].slice(0,20)));}catch{}}
  extendedPause=false;$('latency-report').textContent='';
  requestActive=false;generation++;token='';pendingStart=false;busy=false;polling=false;connectionLost=false;lastReplyAudio='';releaseMic();
  if($('transcript-dialog').open)$('transcript-dialog').close();
  $('transcripts').replaceChildren();$('partial').textContent='';$('message').value='';$('digits').value='';revision=-1;
  $('call-keypad').hidden=true;document.body.dataset.keypad='false';$('toggle-keypad').setAttribute('aria-pressed','false');
  $('number').value='';renderHistory();$('timer').textContent='Call ended';setPhase('ended');
}
function end(){const call=token;finish();if(call)void request('end',{},call).catch(()=>errors('Connection lost. The laptop will close the abandoned call automatically.'));}
function digit(value,active){
  const field=active?$('digits'):$('number');if(active&&busy)return;
  if(!active&&value==='#'){void start();return;}
  if(value==='*')field.value='';else if(value==='#'){if(active&&field.value){const text=field.value;field.value='';void turn('text',{text});}}
  else if(field.value.length<20)field.value+=value;
}
for(const [target,active] of [['keypad',false],['active-keys',true]]){
  for(const [key,letters] of [['1',''],['2','ABC'],['3','DEF'],['4','GHI'],['5','JKL'],['6','MNO'],['7','PQRS'],['8','TUV'],['9','WXYZ'],['*',''],['0','+'],['#','']]){
    const button=document.createElement('button');button.type='button';button.setAttribute('aria-label',key==='*'?'Clear digits':key==='#'?'Send digits':key);
    const label=document.createElement('span');label.textContent=key;const hint=document.createElement('small');hint.textContent=letters;button.append(label,hint);button.onclick=()=>digit(key,active);$(target).append(button);
  }
}
async function poll(){
  if(!token||polling)return;polling=true;const id=generation;
  try{const state=await request('state',{});if(id===generation){renderTranscript(state);if(connectionLost){connectionLost=false;errors();}}}
  catch(failure){if(id===generation){if(failure.status===410){finish();errors('Call ended. Dial 100 to reconnect.');}else{connectionLost=true;errors('Connection interrupted. Check Wi-Fi. Retrying live updates…');}}}
  finally{if(id===generation)polling=false;}
}
$('call').onclick=()=>void start();$('hangup').onclick=end;
$('speak').onclick=()=>{
  if(!token||(busy&&!player))return;
  stopAudio();busy=false;gateReset();readyAt=performance.now()+180;
  if(muted){muted=false;stream?.getAudioTracks().forEach(track=>{track.enabled=true;});$('mute').setAttribute('aria-pressed','false');$('mute').querySelector('small').textContent='Mute';}
  setPhase('listening');
};
$('backspace').onclick=()=>{$('number').value=$('number').value.slice(0,-1);};
$('mute').onclick=()=>{muted=!muted;stream?.getAudioTracks().forEach(track=>{track.enabled=!muted;});$('mute').setAttribute('aria-pressed',String(muted));$('mute').querySelector('small').textContent=muted?'Unmute':'Mute';gateReset();setPhase(phase);stateUpdate();};
$('sound').onclick=()=>{soundMuted=!soundMuted;if(volume)volume.gain.value=soundMuted?0:1;$('sound').setAttribute('aria-pressed',String(soundMuted));$('sound').querySelector('small').textContent=soundMuted?'Sound off':'Sound';};
$('toggle-keypad').onclick=()=>{const open=$('call-keypad').hidden;$('call-keypad').hidden=!open;document.body.dataset.keypad=String(open);$('toggle-keypad').setAttribute('aria-pressed',String(open));};
$('show-transcript').onclick=()=>{$('transcript-dialog').showModal();void poll();};$('close-transcript').onclick=()=>$('transcript-dialog').close();
$('replay').onclick=async()=>{
  if(!token||busy||!lastReplyAudio)return;
  const id=generation;busy=true;gateReset();setPhase('thinking');
  try{await play({audio:lastReplyAudio,ended:false},id);}
  catch{if(id===generation){busy=false;setPhase('listening');errors('Could not replay the reply. Please try again.');}}
};
$('text-form').onsubmit=event=>{event.preventDefault();const text=$('message').value.trim();if(text&&token&&!busy){$('message').value='';void turn('text',{text});}};
$('number').oninput=()=>{$('number').value=$('number').value.replace(/[^0-9]/g,'');};
function readHistory(){
  try{
    const stored=JSON.parse(localStorage.getItem('vani-phone-recents')||'[]');
    if(!Array.isArray(stored))return [];
    const history=[];
    for(const row of stored){
      if(!row||typeof row!=='object'||Array.isArray(row))continue;
      if(!Number.isSafeInteger(row.ts)||row.ts<=0||!Number.isFinite(new Date(row.ts).getTime()))continue;
      if(!Number.isSafeInteger(row.seconds)||row.seconds<0)continue;
      history.push({ts:row.ts,seconds:row.seconds});
      if(history.length===20)break;
    }
    return history;
  }catch{return [];}
}
function renderHistory(){
  const history=missed?[]:readHistory();
  $('history-list').replaceChildren();if(!history.length){const p=document.createElement('p');p.className='empty-history';p.textContent=missed?'No missed calls':'No recent calls';$('history-list').append(p);return;}
  for(const row of history){const button=document.createElement('button');button.className='recent-call';const title=document.createElement('span');title.textContent='Vani · 100';const detail=document.createElement('small');detail.textContent=new Date(row.ts).toLocaleString()+' · '+row.seconds+' sec';title.append(detail);button.append(title);button.onclick=()=>{showTab('tab-keypad');$('number').value='100';void start();};$('history-list').append(button);}
}
window.addEventListener('beforeinstallprompt',event=>{event.preventDefault();installPrompt=event;});
$('install').onclick=async()=>{if(installPrompt){await installPrompt.prompt();installPrompt=null;}else $('install-help').showModal();};
$('close-install').onclick=()=>$('install-help').close();window.addEventListener('appinstalled',()=>{$('install').hidden=true;});
window.addEventListener('pagehide',()=>{if(live())end();});document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible'&&token)void keepAwake();});
setInterval(()=>{if(live()){const seconds=Math.floor((Date.now()-started)/1000);$('timer').textContent=String(Math.floor(seconds/60)).padStart(2,'0')+':'+String(seconds%60).padStart(2,'0');}},1000);
setInterval(()=>void poll(),250);
async function connectivity(){try{const result=await fetchJSON('/api/status');if(!result.ready)throw Error();$('connection').textContent='Connected to laptop';$('connection').classList.add('ready');}catch{$('connection').textContent='Laptop offline · check Wi-Fi';$('connection').classList.remove('ready');}}
window.addEventListener('online',()=>void connectivity());setInterval(()=>{if(!live())void connectivity();},5000);
if('serviceWorker' in navigator)void navigator.serviceWorker.register('/sw.js').catch(()=>{});
void connectivity();setPhase('idle');

let favorite=false, missed=false, tab='tab-keypad';
try{favorite=localStorage.getItem('vani-favorite')==='yes';}catch{}
function showTab(key){
  tab=key;
  const dial=tab==='tab-keypad';
  $('history').hidden=!dial;$('dial-content').hidden=!dial;
  $('directory').hidden=dial;
  $('title').textContent=dial?'Dial':tab==='contacts'?'Contacts':'Favorites';
  for(const name of ['tab-keypad','contacts','favorites'])$(name).setAttribute('aria-pressed',String(name===tab));
  $('favorite').textContent=favorite?'★':'☆';
  $('favorite').setAttribute('aria-pressed',String(favorite));
  $('contact').disabled=tab==='favorites'&&!favorite;
  $('contact').textContent=$('contact').disabled?'No favorites':'Vani · 100';
  $('favorite').hidden=$('contact').disabled;
  renderHistory();
}
for(const key of ['tab-keypad','contacts','favorites'])$(key).onclick=()=>showTab(key);
$('favorite').onclick=()=>{
  favorite=!favorite;
  try{localStorage.setItem('vani-favorite',favorite?'yes':'no');}catch{}
  showTab(tab);
};
$('contact').onclick=()=>{showTab('tab-keypad');$('number').value='100';void start();};
$('collapse').onclick=()=>{$('dial-content').hidden=true;};
for(const key of ['all','missed'])$(key).onclick=()=>{
  missed=key==='missed';
  $('all').setAttribute('aria-pressed',String(!missed));$('missed').setAttribute('aria-pressed',String(missed));
  renderHistory();
};
showTab(tab);
