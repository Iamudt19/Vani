/** Capture one utterance at a time; audio stays in memory and keys stay on the server. */
export class MultilingualMicrophone {
  private stream:MediaStream|null=null;
  private context:AudioContext|null=null;
  private recorder:MediaRecorder|null=null;
  private controller:AbortController|null=null;
  private timer:ReturnType<typeof setInterval>|undefined;
  private stopped=false;
  private transcribing=false;
  private lastSpeech=0;
  private began=0;

  static supported(){
    return typeof MediaRecorder!=='undefined'&&typeof AudioContext!=='undefined'&&!!navigator.mediaDevices?.getUserMedia;
  }

  constructor(private session:string, private callbacks:{
    transcript:(text:string,lang:string,lastSpeech:number)=>void;
    speech:(active:boolean)=>void;
    silenceMs?:number;
    waveform?:(samples:number[]|null)=>void;
    error:(message:string)=>void;
  }){}

  async start(){
    try{
      const stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true,autoGainControl:true}});
      if(this.stopped){stream.getTracks().forEach(t=>t.stop());return;}
      this.stream=stream;
      const context=new AudioContext();this.context=context;
      await context.resume();
      if(this.stopped)return;
      const analyser=context.createAnalyser();analyser.fftSize=1024;
      context.createMediaStreamSource(stream).connect(analyser);
      const samples=new Float32Array(analyser.fftSize);
      this.callbacks.waveform?.(Array(48).fill(0));
      this.timer=setInterval(()=>{
        if(this.stopped)return;
        analyser.getFloatTimeDomainData(samples);
        const stride=Math.max(1,Math.floor(samples.length/48));
        this.callbacks.waveform?.(Array.from({length:48},(_,i)=>Math.max(-1,Math.min(1,samples[i*stride]*4))));
        if(this.transcribing)return;
        const rms=Math.sqrt(samples.reduce((sum,n)=>sum+n*n,0)/samples.length);
        const now=performance.now();
        if(rms>.012){
          this.lastSpeech=now;
          if(!this.recorder){
            try{this.began=now;this.record();this.callbacks.speech(true);}
            catch{this.stop();this.callbacks.error('Microphone recording is unavailable. Retry or type your message.');return;}
          }
        }
        if(this.recorder?.state==='recording'&&((now-this.lastSpeech>=(this.callbacks.silenceMs??450)&&now-this.began>300)||now-this.began>20000)){
          this.transcribing=true;
          this.recorder.stop();
          this.callbacks.speech(false);
        }
      },30);
    }catch{
      if(!this.stopped){this.stop();this.callbacks.error('Microphone access failed. Allow microphone access or type your message.');}
    }
  }

  private record(){
    if(!this.stream)return;
    const mime=['audio/webm;codecs=opus','audio/ogg;codecs=opus','audio/mp4'].find(t=>MediaRecorder.isTypeSupported(t));
    const recorder=new MediaRecorder(this.stream,mime?{mimeType:mime}:undefined);
    this.recorder=recorder;
    const parts:Blob[]=[];
    recorder.ondataavailable=e=>{if(e.data.size)parts.push(e.data);};
    recorder.onerror=()=>{if(!this.stopped){this.stop();this.callbacks.error('Microphone recording failed. Retry the microphone or type your message.');}};
    recorder.onstop=()=>{
      this.recorder=null;
      if(!this.stopped)void this.transcribe(new Blob(parts,{type:recorder.mimeType}));
    };
    recorder.start(250);
  }

  private async transcribe(blob:Blob){
    try{
      if(!blob.size||blob.size>1500000)throw Error('Recording is empty or too long. Please use shorter sentences.');
      const bytes=new Uint8Array(await blob.arrayBuffer());
      if(this.stopped)return;
      let binary='';
      for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
      const controller=new AbortController();this.controller=controller;
      const timeout=setTimeout(()=>controller.abort(),25000);
      let response:Response;
      try{
        response=await fetch('/api/transcribe',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({session:this.session,audio:btoa(binary),mime:blob.type}),signal:controller.signal});
      }finally{clearTimeout(timeout);}
      const result=await response.json().catch(()=>({}));
      if(this.stopped)return;
      if(!response.ok)throw Error(typeof result.error==='string'&&result.error?result.error:'Speech transcription is temporarily unavailable. Please retry or type your message.');
      this.controller=null;
      if(typeof result.transcript==='string'&&result.transcript.trim()){
        this.callbacks.transcript(result.transcript.trim(),result.detectedLang||'',this.lastSpeech);
      }
    }catch(exc){
      if(!this.stopped){
        this.stop();
        this.callbacks.error(exc instanceof Error?exc.message:'Speech transcription failed. Please retry or type your message.');
      }
    }finally{this.transcribing=false;}
  }

  stop(){
    this.stopped=true;
    clearInterval(this.timer);
    this.controller?.abort();this.controller=null;
    if(this.recorder?.state==='recording')this.recorder.stop();
    this.recorder=null;
    this.stream?.getTracks().forEach(t=>t.stop());this.stream=null;
    this.callbacks.waveform?.(null);
    void this.context?.close();this.context=null;
  }
}
