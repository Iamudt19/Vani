import {useEffect,useState} from 'react';
import {VaniLogo} from './components/VaniLogo';

export function Intro({close}:{close:()=>void}){
 const [exit,setExit]=useState(false);
 useEffect(()=>{
   const t=setTimeout(()=>setExit(true),1300);
   const end=setTimeout(close,1650);
   const skip=(e:KeyboardEvent)=>{if(['Escape','Enter',' '].includes(e.key)){e.preventDefault();close()}};
   window.addEventListener('keydown',skip);
   return ()=>{clearTimeout(t);clearTimeout(end);window.removeEventListener('keydown',skip)};
 },[close]);
 return <div role="dialog" aria-label="Vani Welcome Reveal" className={"vani-intro-overlay "+(exit?"is-exiting":"")} onClick={close}>
   <div className="vani-intro-center"><VaniLogo variant="hero" isLive speaking/>
     <p className="vani-intro-sub">CarePlus Hospital · AI Voice Frontdesk</p>
   </div>
 </div>
}

type PaymentProps={
 amount:number;reference:string;razorpay:boolean;sms:boolean;link?:string;
 pay:(action:string,extra?:object)=>Promise<any>;check:()=>void
};

export function Payment({amount,reference,razorpay,pay,sms,link,check}:PaymentProps){
 const [note,setNote]=useState('');
 const [busy,setBusy]=useState(false);
 const [ordered,setOrdered]=useState(false);
 async function checkout(real:boolean){
   setBusy(true);setNote('');
   const finish=(message:string)=>{setNote(message);setBusy(false)};
   try{
     if(!real){await pay('sandbox');setBusy(false);return}
     const order=await pay('order');
     setOrdered(true);
     if(!window.Razorpay)await new Promise<void>((ok,fail)=>{
       const script=document.createElement('script');script.src='https://checkout.razorpay.com/v1/checkout.js';
       script.onload=()=>ok();script.onerror=()=>fail(Error('Checkout could not load.'));document.head.append(script);
     });
     if(!window.Razorpay)throw Error('Checkout unavailable.');
     let submitted=false;
     const modal=new window.Razorpay({...order,name:'CarePlus test',
       modal:{ondismiss:()=>{if(!submitted)finish('Checkout closed. Payment unconfirmed.')} },
       handler:async(data:object)=>{
         submitted=true;
         try{const result=await pay('verify',data);finish(result.message)}
         catch{finish('Could not verify. Check payment status before retrying.')}
       }});
     modal.on('payment.failed',()=>{setNote('Payment failed. Retry in the checkout or close it.')});
     modal.open();
   }catch(e){finish(e instanceof Error?e.message:'Checkout unavailable.')}
 }
 return <div className="sms-bubble">Test deposit · {reference} · ₹{amount}
   {import.meta.env.DEV&&!sms&&!ordered&&!link&&<p><button className="btn-mini" disabled={busy} onClick={()=>checkout(false)}>Simulate deposit</button></p>}
   {link?<p><a href={link} target="_blank" rel="noreferrer">Open Razorpay test link</a>. Say “resend payment link” if needed.</p>:
     razorpay&&<button className="btn-mini" disabled={busy} onClick={()=>checkout(true)}>Razorpay test checkout</button>}
   <button className="btn-mini" disabled={busy} onClick={check}>Check payment status</button>
   <div role="status">{note}</div>
 </div>
}
declare global{interface Window{Razorpay?:new(options:object)=>{open():void;on:(event:string,cb:()=>void)=>void}}}
