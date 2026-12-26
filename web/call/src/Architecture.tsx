import {useEffect,useRef,useState} from 'react';
import './architecture.css';

const journeys = [
  {
    label:'Voice question', example:'How many beds are vacant?',
    steps:[
      ['Listen','Chrome converts microphone audio into text using the Web Speech API.'],
      ['Understand','Python matches the request to a hospital topic. For unclear lookups, it can ask Qwen3 via Ollama.'],
      ['Look up','The backend queries the configured database for current vacancies. A future stay requires a separate check for the full period.'],
      ['Reply','Kokoro turns the answer into WAV audio. The Web Audio API plays it and lets the caller interrupt.']
    ]
  },
  {
    label:'Reservation', example:'I need a private bed for two days.',
    steps:[
      ['Collect details','Vani asks for bed type, arrival and length of stay. Dates and times use India Standard Time.'],
      ['Hold a bed','A database transaction checks overlapping stays and holds. An available bed is held for ten minutes.'],
      ['Verify mobile','Vani asks for the patient details. In real SMS mode, Twilio Verify sends and checks a six-digit code. Demo calls use the caller panel.'],
      ['Confirm','Vani reads back the details and estimate. Confirmation reserves the bed. ICU and emergency requests need staff approval.']
    ]
  },
  {
    label:'Payment', example:'Have you received my payment?',
    steps:[
      ['Choose','For eligible bookings, pay at reception or request an online deposit link. The deposit is capped at ₹500.'],
      ['Deliver','Vani confirms the email address before sending a Razorpay link through Gmail. Browser checkout is also available.'],
      ['Check','For browser checkout, Python checks the HMAC-SHA256 signature. For hosted links it fetches the link directly from Razorpay.'],
      ['Record','Vani checks the payment ID, amount, currency and capture status. Only a captured test payment is recorded as Test paid.']
    ]
  },
  {
    label:'Appointment', example:'Book me a 30-minute doctor or lab visit.',
    steps:[
      ['Find a slot','Vani checks the doctor roster or shared lab calendar for a future 30-minute opening.'],
      ['Verify','The caller provides a fictional mobile number and confirms the mock or opt-in SMS code.'],
      ['Reserve','Availability is checked again before the appointment is confirmed and linked to the shared schedule.'],
      ['Manage','Reception can move or cancel it. The waitlist may offer the freed slot to the next matching patient.']
    ]
  },
  {
    label:'Staff handoff', example:'I have chest tightness and need help.',
    steps:[
      ['Recognize urgency','Rule-based triage identifies emergency signals and routes them through the triage nurse queue.'],
      ['Attach context','Vani creates a local handoff with the request, caller summary and department.'],
      ['Show in Reception','The staff dashboard shows live queues, priority, callback status and conversation review.'],
      ['Continue','Billing, diagnostics, OPD and on-call teams can update the request in the shared workspace.']
    ]
  }
];

const stack=[
  ['Browser','React 19, TypeScript, Vite 6, CSS','Renders voice, live calls, console, reception, quality review, database and architecture views.'],
  ['Audio','Web Speech API, Web Audio API','Handles browser transcription, interruption, replay, mute, playback speed and live call controls. Chrome may process speech online.'],
  ['Server','Python 3.12, ThreadingHTTPServer','Serves the built client and HTTP APIs on port 8770. It can run separate optional Linphone, call and WhatsApp adapters.'],
  ['Language','Python rules, Qwen3 1.7B, Ollama','Rules cover English, Hindi and Hinglish. Local Qwen inference on port 11434 helps classify unclear questions; Python controls writes and safety boundaries.'],
  ['Voice','Kokoro, ONNX Runtime','Synthesizes speech locally with selectable voices. Frequently used audio can be cached.'],
  ['Storage','MongoDB / SQLite','MongoDB or SQLite stores hospital records, appointments, reservations, calls, handoffs, waitlists and payments. The Database view shows the active engine.'],
  ['Channels','Browser, Linphone, Asterisk, Webphone','Browser calls use Web Speech. The telephone adapter supports local SIP calls and live reception transfers. Android or webphone bridges can mirror the caller panel.'],
  ['External services','Twilio Verify, Gmail SMTP, Razorpay','Opt-in SMS verifies mobiles, Gmail sends payment links over TLS port 465, and Razorpay handles test checkout. SMS, email and payments remain explicit demo integrations.'],
  ['Public contact','Hospital WhatsApp number','A browser-only wa.me link opens a generic appointment enquiry. It does not send transcripts or connect to Vani’s booking engine.'],
  ['Development','Git, GitHub, python-dotenv','Git tracks the source. Vite serves the development client on port 5173. Server credentials stay in a private .env file.']
];

const tables=[
  ['Hospital directory','hospital, departments, services','Opening hours, locations, departments and charges.'],
  ['Staff','doctors, nurses','Specialties, availability, consultation fees and shifts.'],
  ['Inpatient care','beds, patients, bookings','Bed inventory, patient details, holds, admissions and scheduled stays.'],
  ['Scheduled services','appointments, appointment_contacts, labs, ambulances, trips','Doctor visits, tests, vehicle availability and pickup times.'],
  ['Conversation','booking_calls, desk_calls, desk_events','Booking steps, call sessions, timing, transcripts and quality-review data.'],
  ['Reception','desk_handoffs, desk_payments','Staff requests, assignment, queue status, payment preference and deposit state.'],
  ['Waitlists','waitlist_entries, waitlist_offers','Preferred windows, consent, slot offers and patient responses.'],
  ['Verification','sms_calls, sms_bookings, sms_limits','Consent, verification state, protected bookings and resend limits.']
];

const endpoints=[
  ['POST','/api/ask','Route a question, continue a booking, reschedule a visit or check a payment.'],
  ['POST','/api/voice','Return synthesized WAV audio.'],
  ['POST','/api/call, /api/end, /api/timing','Start or refresh a session, end it or record response time.'],
  ['GET','/api/records, /api/desk, /api/queue-count','Read hospital tables, reception schedules, waitlists and open request counts.'],
  ['POST','/api/manual, /api/staff','Manage staff requests, appointments, trips, reservations and bed operations.'],
  ['POST','/api/create-order, /api/verify-payment','Create a server-priced order and verify the checkout response.'],
  ['POST','/api/payment-status, /api/payment','Read deposit status or process a payment action.']
];

const files=[
  ['Browser','web/call/src/','App.tsx and hooks/useVoiceCall.ts manage the call. Dashboard.tsx, Console.tsx and Reception.tsx display staff views. Workspace.tsx handles checkout.'],
  ['Server','server/voice/','app.py starts careplus_app.py. care.py handles information requests. conversation.py and language.py handle topic changes and multilingual prompts.'],
  ['Bookings','server/voice/','booking.py handles beds. services.py and labs.py manage other bookings. desk.py connects the call and staff queues.'],
  ['Delivery','server/voice/','delivery.py verifies phone numbers. payment_email.py sends links. checkout.py tracks orders, deposits and payment status.'],
  ['Signatures','server/tools/razorpay_checkout.py','Creates Razorpay orders and verifies checkout signatures.'],
  ['Checks','tests/','Isolated tests cover hospital lookups, bookings, conversations, staff operations, OTPs and payment delivery.']
];

const currentFeatures=[
  ['6 workspace views','Call, live calls, console, reception, quality and database'],
  ['4 booking types','Beds, doctor visits, lab tests and ambulance trips'],
  ['3 languages','English, Hindi and Hinglish prompts and voice controls'],
  ['5 staff queues','Triage, billing, diagnostics, OPD and on-call handoffs'],
  ['Live channels','Browser, SIP/Linphone and optional caller panel bridges'],
  ['Verified actions','SMS consent, OTP, payment HMAC and server-side availability']
];

function Rows({rows}:{rows:string[][]}){
  return <dl className="arch-rows">{rows.map(([title,tech,description])=>
    <div key={title+tech}><dt>{title}</dt><dd><code>{tech}</code><p>{description}</p></dd></div>
  )}</dl>;
}

export default function Architecture(){
  const [selected,select]=useState(0);
  const heading=useRef<HTMLHeadingElement>(null);
  useEffect(()=>{
    const title=document.title;
    document.title='Architecture & tech stack · Vani';
    window.scrollTo(0,0);
    heading.current?.focus({preventScroll:true});
    return ()=>{document.title=title};
  },[]);
  const journey=journeys[selected];
  return <main className="arch">
    <div className="arch-intro">
      <span className="arch-kicker">Vani / System overview</span>
      <h1 ref={heading} tabIndex={-1}>Architecture &amp; tech stack</h1>
      <p>Vani connects a browser voice call to a Python server and a local hospital database. Follow a request from the caller’s first words to the answer they hear.</p>
    </div>
    <section className="arch-feature-grid" aria-label="Current features">
      {currentFeatures.map(([title,value])=><article key={title}><strong>{title}</strong><span>{value}</span></article>)}
    </section>
    <figure className="arch-map">
      <div tabIndex={0} role="region" aria-label="System architecture diagram">
        <img src="/vani-architecture.svg" width="1080" height="638" alt="The React browser sends questions to Python, which coordinates MongoDB or SQLite, Qwen3, Kokoro, Twilio, Gmail and Razorpay. Records and synthesized audio return to the browser."/>
      </div>
      <figcaption><span>Arrows show data flow. The dashed path is optional.<span className="map-hint"> Swipe to explore.</span></span>
        <a href="/vani-architecture.svg" download>Download SVG ↓</a>
      </figcaption>
    </figure>
    <section className="arch-flow" aria-label="Interactive request flow">
      <div role="group" aria-label="Choose a request" className="arch-switch">
        {journeys.map(({label},i)=><button key={label} aria-pressed={selected===i} onClick={()=>select(i)}>{label}</button>)}
      </div>
      <div aria-live="polite">
        <h2>“{journey.example}”</h2>
        <ol>{journey.steps.map(([label,body],i)=><li key={label}><span>0{i+1}</span><h3>{label}</h3><p>{body}</p></li>)}</ol>
      </div>
    </section>
    <section className="arch-panel"><h2>Technology stack</h2><Rows rows={stack}/></section>
    <section className="arch-panel"><h2>How Vani keeps track</h2>
      <h3>One conversation across the workspace</h3>
      <p>A session ID connects each turn to the current booking step across call, live calls, console, reception, quality review and database views. You can ask about vacant beds during a doctor booking and resume at the doctor selection step. Switching views keeps the call alive. A detour does not extend a bed hold.</p>
      <h3>Availability and scheduling</h3>
      <p>Reception shows future reservations separately from physical occupancy. Vani checks the requested interval before assigning a bed, doctor, lab slot or vehicle. Cancellations and rescheduling use the booking reference and mobile verification. Freed doctor and lab slots can trigger waitlist offers.</p>
      <h3>Booking and payment are separate</h3>
      <p>A confirmed booking can have a pending deposit. Selecting reception or sending a link does not record a payment. Vani checks Razorpay on request and polls pending online transactions every 30 seconds while the server runs.</p>
      <h3>Demo boundaries</h3>
      <p>Calls run in the browser. Staff handovers create local queue entries. The demo cannot dispatch an ambulance. SMS and email can reach real recipients when configured. Razorpay uses test mode.</p>
    </section>
    <section className="arch-panel"><h2>Technical reference</h2>
      {[['Database tables',tables],['HTTP endpoints',endpoints],['Project files',files]].map(([label,rows])=>
        <details key={String(label)}><summary>{String(label)}</summary><Rows rows={rows as string[][]}/></details>)}
    </section>
  </main>;
}
