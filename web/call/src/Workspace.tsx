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

export function Payment({amount,reference,razorpay,pay}:{amount:number;reference:string;razorpay:boolean;pay:(action:string,extra?:object)=>Promise<any>}){
 const [note,setNote]=useState('');
 const [busy,setBusy]=useState(false);
 async function checkout(real:boolean){
   setBusy(true);setNote('');
   try{
     if(!real){await pay('sandbox');return}
     const order=await pay('order');
     if(!window.Razorpay)await new Promise<void>((ok,fail)=>{
       const script=document.createElement('script');script.src='https://checkout.razorpay.com/v1/checkout.js';
       script.onload=()=>ok();script.onerror=fail;document.head.append(script);
     });
     if(!window.Razorpay)throw Error();
     new window.Razorpay({...order,currency:'INR',name:'CarePlus test',handler:(data:object)=>{
       pay('verify',data).catch(()=>setNote('Could not verify test payment.'));
     }}).open();
   }catch{setNote('Checkout unavailable. No payment confirmed.')}
   finally{setBusy(false)}
 }
 return <div className="sms-bubble">Demo deposit · {reference} · ₹{amount}
   <p><button className="btn-mini" disabled={busy} onClick={()=>checkout(false)}>Simulate deposit</button></p>
   {razorpay&&<button className="btn-mini" disabled={busy} onClick={()=>checkout(true)}>Razorpay test checkout</button>}
   {note}
 </div>
}
declare global{interface Window{Razorpay?:new(options:object)=>{open():void}}}
