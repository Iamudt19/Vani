import React, { useEffect, useMemo, useState } from 'react';
import { VaniLogo } from './components/VaniLogo';
import './pitch.css';

interface PitchPageProps {
  onOpenApp: (view: string) => void;
}

type NodeId = 'problem' | 'solution' | 'progress' | 'tech' | 'market' | 'business' | 'roadmap' | 'team';

interface PitchNode {
  id: NodeId;
  num: string;
  label: string;
  title: string;
  criterion: string;
  color: string;
  x: number; // percentage 0-100
  y: number; // percentage 0-100
  icon: React.ReactNode;
  cta?: { label: string; view: string };
}

const VIEW_W = 1180;
const VIEW_H = 640;
const CX = VIEW_W / 2;
const CY = VIEW_H / 2;

const NODES: PitchNode[] = [
  {
    id: 'problem',
    num: '01',
    label: 'Problem & Validation',
    title: 'Hospital phone lines break down when patients need help most',
    criterion: 'A clear problem, the people who face it, and evidence that it is real.',
    color: '#e11d48',
    x: 50,
    y: 13,
    icon: (
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
        <line x1="12" y1="9" x2="12" y2="13" />
        <line x1="12" y1="17" x2="12.01" y2="17" />
      </svg>
    ),
  },
  {
    id: 'solution',
    num: '02',
    label: 'Solution & Value',
    title: 'A multilingual AI receptionist built for safe, verified hospital bookings',
    criterion: 'A solution that fits the problem and makes a real difference to users.',
    color: '#2563eb',
    x: 79,
    y: 24,
    cta: { label: 'Try Live Voice Call →', view: 'call' },
    icon: (
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M12 3l1.9 5.8H20l-4.9 3.6 1.9 5.8L12 14.6 7 18.2l1.9-5.8L4 8.8h6.1z" />
      </svg>
    ),
  },
  {
    id: 'progress',
    num: '03',
    label: 'Build Progress',
    title: 'Deployed end-to-end today across web, voice, payments, and reception',
    criterion: 'How much works today and how far you have come.',
    color: '#059669',
    x: 86,
    y: 50,
    cta: { label: 'Open Live Calls →', view: 'live' },
    icon: (
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
      </svg>
    ),
  },
  {
    id: 'tech',
    num: '04',
    label: 'Tech & Architecture',
    title: 'Grounded tool-calling with deterministic safety and payment guards',
    criterion: 'Sensible technology choices and a design that can really be built.',
    color: '#0891b2',
    x: 79,
    y: 76,
    cta: { label: 'View Architecture →', view: 'architecture' },
    icon: (
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <polygon points="12 2 2 7 12 12 22 7 12 2" />
        <polyline points="2 17 12 22 22 17" />
        <polyline points="2 12 12 17 22 12" />
      </svg>
    ),
  },
  {
    id: 'market',
    num: '05',
    label: 'Market Research',
    title: 'What exists today in India — and why Vani fits Tier-2/3 hospitals better',
    criterion: 'Knowing your users, existing alternatives, and clear differentiation.',
    color: '#ea580c',
    x: 50,
    y: 85,
    icon: (
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <circle cx="11" cy="11" r="8" />
        <line x1="21" y1="21" x2="16.65" y2="16.65" />
      </svg>
    ),
  },
  {
    id: 'business',
    num: '06',
    label: 'Business Model',
    title: 'Exact costs, where every rupee goes, and what we charge hospitals',
    criterion: 'Transparent unit economics, pricing tiers, and sustainable margins.',
    color: '#d97706',
    x: 21,
    y: 76,
    icon: (
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <rect x="2" y="7" width="20" height="14" rx="2" ry="2" />
        <path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16" />
      </svg>
    ),
  },
  {
    id: 'roadmap',
    num: '07',
    label: 'Roadmap & Plan',
    title: 'Phased rollout from live pilot to hospital-grade HIS integration',
    criterion: 'Realistic next steps, in the right order, with owners.',
    color: '#7c3aed',
    x: 14,
    y: 50,
    cta: { label: 'Open Console →', view: 'console' },
    icon: (
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z" />
        <path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z" />
      </svg>
    ),
  },
  {
    id: 'team',
    num: '08',
    label: 'Team & Q&A',
    title: 'Clear ownership across voice, backend, evaluation, and frontend',
    criterion: 'Everyone knows the project and answers questions clearly.',
    color: '#4f46e5',
    x: 21,
    y: 24,
    cta: { label: 'Open Reception →', view: 'reception' },
    icon: (
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" />
        <circle cx="9" cy="7" r="4" />
        <path d="M23 21v-2a4 4 0 0 0-3-3.87" />
        <path d="M16 3.13a4 4 0 0 1 0 7.75" />
      </svg>
    ),
  },
];

function connectorPath(nxPct: number, nyPct: number): string {
  const tx = (nxPct / 100) * VIEW_W;
  const ty = (nyPct / 100) * VIEW_H;
  const dx = tx - CX;
  const dy = ty - CY;
  // Gentle curved Bezier arc reminiscent of the reference orbital hub
  const bend = 0.14;
  const c1x = CX + dx * 0.35 - dy * bend;
  const c1y = CY + dy * 0.35 + dx * bend * 0.45;
  const c2x = CX + dx * 0.72 + dy * bend * 0.55;
  const c2y = CY + dy * 0.72 - dx * bend * 0.25;
  return `M ${CX} ${CY} C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${tx.toFixed(1)} ${ty.toFixed(1)}`;
}

function CountUp({ target, suffix = '' }: { target: number; suffix?: string }) {
  const [val, setVal] = useState(0);
  useEffect(() => {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
      setVal(target);
      return;
    }
    const start = performance.now();
    const dur = 820;
    let raf = 0;
    const tick = (now: number) => {
      const t = Math.min(1, (now - start) / dur);
      const eased = 1 - Math.pow(1 - t, 3);
      setVal(Math.round(target * eased));
      if (t < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [target]);
  return <>{val}{suffix}</>;
}

const PERSPECTIVES = {
  patient: {
    tag: 'Patients & Families',
    heading: 'Anxious callers stuck in hold queues',
    points: [
      'Cannot quickly find which specialist fits a symptom or when they sit.',
      'English-only rigid IVRs fail Hindi, Hinglish, and spoken-email callers.',
      'No certainty whether a slot is truly held, paid, or lost after closing hours.',
    ],
  },
  staff: {
    tag: 'Reception Desk',
    heading: 'Overloaded by repetitive calls',
    points: [
      'Same fee, timing, and bed-availability calls interrupt walk-in patients.',
      'Manual callback notes get dropped during shift changes and rush hours.',
      'Unverified callers ask for booking statuses, risking privacy leaks.',
    ],
  },
  hospital: {
    tag: 'Hospital Operations',
    heading: 'Missed calls = missed care & revenue',
    points: [
      'Zero unified timeline of calls, abandoned holds, and payment outcomes.',
      'Double-booking risk when multiple callers race for the last slot.',
      'No audit trail proving emergency callers received approved guidance.',
    ],
  },
} as const;

const FAQ_ITEMS = [
  {
    q: 'What if the AI hallucinates a doctor, fee, or slot?',
    a: 'It cannot commit a booking from free text. Every doctor suggestion, price, and slot check calls a deterministic server tool against live MongoDB Atlas inventory—if a lookup fails or a doctor is off that day, it says so instead of guessing.',
  },
  {
    q: 'How do you handle emergencies like chest pain?',
    a: 'A deterministic emergency guard runs before the language model (<1 ms), immediately bypassing booking flows, displaying/speaking approved 108 emergency guidance, and clearing active draft state. It never diagnoses or delays urgent help for OTP or payment.',
  },
  {
    q: 'How do you protect existing patient booking details?',
    a: 'Checking an existing booking by ID never leaks records directly. Vani sends a 6-digit OTP to the email on file and only reveals booking details after server-side OTP verification succeeds.',
  },
  {
    q: 'What happens if a caller pays slowly or closes the tab?',
    a: 'Online slots use a 10-minute soft hold with a clear countdown. A background payment worker and signed Razorpay webhook reconcile delayed captures before releasing inventory; unpaid holds never claim "confirmed."',
  },
  {
    q: 'Why build this instead of a classic keypad IVR?',
    a: 'Callers speak naturally in English, Hindi, or Hinglish—giving symptoms, day/time preferences, corrections, or spoken emails in any order. Vani adapts mid-conversation and hands off a structured summary to reception when needed.',
  },
  {
    q: 'What if the phone webhook or HD voice tier hits a limit?',
    a: 'The Twilio voice webhook enforces a 10.5-second response budget with automatic model fallback on 404/429/503 and graceful fallback to standard telephony speech, so calls stay connected instead of timing out.',
  },
];

export default function PitchPage({ onOpenApp }: PitchPageProps) {
  const [activeId, setActiveId] = useState<NodeId | null>(null);
  const [hoveredId, setHoveredId] = useState<NodeId | null>(null);
  const [autoTour, setAutoTour] = useState(false);
  const [perspective, setPerspective] = useState<'patient' | 'staff' | 'hospital'>('patient');
  const [compareMode, setCompareMode] = useState<'before' | 'after'>('after');
  const [bizTab, setBizTab] = useState<'unit' | 'quote'>('unit');
  const [monthlyCalls, setMonthlyCalls] = useState<number>(2000);
  const [openFaq, setOpenFaq] = useState<number>(0);
  const [liveStatus, setLiveStatus] = useState<{ ready: boolean; doctors?: number; beds?: number; storage?: string } | null>(null);

  const activeIndex = activeId ? NODES.findIndex((n) => n.id === activeId) : -1;
  const activeNode = activeIndex >= 0 ? NODES[activeIndex] : null;
  const focusId = hoveredId ?? activeId;

  const paths = useMemo(
    () => NODES.map((n) => ({ id: n.id, color: n.color, d: connectorPath(n.x, n.y) })),
    [],
  );

  // Opportunistic live /ready check (gracefully degrades if backend isn't running)
  useEffect(() => {
    let cancelled = false;
    fetch('/ready', { signal: AbortSignal.timeout(4000) })
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (cancelled || !data) return;
        setLiveStatus({
          ready: Boolean(data.ready),
          doctors: data.capacityAtStart?.doctors,
          beds: data.capacityAtStart?.generalBeds,
          storage: data.storage,
        });
      })
      .catch(() => {
        // Offline / local preview without backend — fall back gracefully.
      });
    return () => { cancelled = true; };
  }, []);

  // Auto-tour cycles cleanly through 01 -> 07
  useEffect(() => {
    if (!autoTour) return;
    if (!activeId) setActiveId(NODES[0].id);
    const id = window.setInterval(() => {
      setActiveId((prev) => {
        const idx = NODES.findIndex((n) => n.id === prev);
        return NODES[(idx + 1) % NODES.length].id;
      });
    }, 6500);
    return () => window.clearInterval(id);
  }, [autoTour, activeId]);

  // Keyboard shortcuts
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      if (e.key === 'Escape') {
        setAutoTour(false);
        setActiveId(null);
      } else if (e.key === 'ArrowRight' || e.key === ' ') {
        if (e.key === ' ') e.preventDefault();
        setAutoTour(false);
        setActiveId((prev) => {
          const idx = prev ? NODES.findIndex((n) => n.id === prev) : -1;
          return NODES[(idx + 1) % NODES.length].id;
        });
      } else if (e.key === 'ArrowLeft') {
        setAutoTour(false);
        setActiveId((prev) => {
          const idx = prev ? NODES.findIndex((n) => n.id === prev) : 0;
          return NODES[(idx - 1 + NODES.length) % NODES.length].id;
        });
      } else if (/^[1-8]$/.test(e.key)) {
        setAutoTour(false);
        setActiveId(NODES[Number(e.key) - 1].id);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const stepNode = (dir: 1 | -1) => {
    setAutoTour(false);
    setActiveId((prev) => {
      const idx = prev ? NODES.findIndex((n) => n.id === prev) : (dir === 1 ? -1 : 0);
      return NODES[(idx + dir + NODES.length) % NODES.length].id;
    });
  };

  const renderSlideBody = (id: NodeId) => {
    switch (id) {
      case 'problem': {
        const p = PERSPECTIVES[perspective];
        return (
          <>
            <div className="pitch-seg-tabs" role="tablist" aria-label="Affected stakeholder">
              {(['patient', 'staff', 'hospital'] as const).map((key) => (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  aria-selected={perspective === key}
                  className={`pitch-seg-tab ${perspective === key ? 'is-active' : ''}`}
                  onClick={() => setPerspective(key)}
                >
                  {PERSPECTIVES[key].tag}
                </button>
              ))}
            </div>
            <div className="pitch-grid-2">
              <div className="pitch-card">
                <span className="pitch-card-tag">{p.tag}</span>
                <h4>{p.heading}</h4>
                <ul style={{ margin: '8px 0 0', paddingLeft: 18, fontSize: 13, lineHeight: 1.65, color: '#475569' }}>
                  {p.points.map((pt) => <li key={pt}>{pt}</li>)}
                </ul>
              </div>
              <div className="pitch-chat" aria-label="Evidence from real test calls">
                <span className="pitch-card-tag" style={{ alignSelf: 'flex-start', marginBottom: 2 }}>Real Call Pain We Caught & Fixed</span>
                <div className="pitch-bubble is-user">"I am having leg pain."</div>
                <div className="pitch-bubble is-bad">Old bot: "I could not find that in the hospital database."</div>
                <div className="pitch-bubble is-user">"Ok book Tuesday 10 AM… email is udit add gmail.com"</div>
                <div className="pitch-bubble is-bad">Old bot: Lost context & rejected spoken email format.</div>
              </div>
            </div>
            <p className="pitch-note">
              Validation insight: our earliest rehearsal calls surfaced exact failure modes (symptom mismatch, spoken email errors, silent slot drift, payment uncertainty) that drove Vani's redesign.
            </p>
          </>
        );
      }

      case 'solution':
        return (
          <>
            <div className="pitch-grid-4">
              {[
                ['Doctor Visits', 'Symptom → specialty → live shift match, one doctor at a time.'],
                ['16 Blood Tests', 'Asks exact panel first (CBC, HbA1c, Thyroid…) with real prices & prep notes.'],
                ['Bed Booking', 'General, Private & ICU inventory with strict staff approval on critical care.'],
                ['Ambulance', 'Emergency escalation first; scheduled requests clearly tracked.'],
              ].map(([title, desc]) => (
                <div className="pitch-card" key={title}>
                  <h4>{title}</h4>
                  <p>{desc}</p>
                </div>
              ))}
            </div>
            <div className="pitch-safety-strip">
              <span className="pitch-chip">✓ &lt;1 ms 108 Emergency Bypass</span>
              <span className="pitch-chip">✓ Zero Diagnosis Policy</span>
              <span className="pitch-chip">✓ 10-Min Soft Hold + Live Payment Check</span>
              <span className="pitch-chip">✓ Multilingual QR Pass (EN / हिन्दी / Hinglish)</span>
              <span className="pitch-chip">✓ Email-OTP Gated Lookup</span>
            </div>
            <div className="pitch-seg-tabs">
              <button type="button" className={`pitch-seg-tab ${compareMode === 'before' ? 'is-active' : ''}`} onClick={() => setCompareMode('before')}>Before Vani</button>
              <button type="button" className={`pitch-seg-tab ${compareMode === 'after' ? 'is-active' : ''}`} onClick={() => setCompareMode('after')}>With Vani</button>
            </div>
            <div className="pitch-chat">
              {compareMode === 'before' ? (
                <>
                  <div className="pitch-bubble is-user">"I have stomach pain, book Tuesday 10 AM."</div>
                  <div className="pitch-bubble is-bad">Repeats menu, dumps 15 doctors, forgets details, asks one field at a time with awkward silence, never confirms payment.</div>
                </>
              ) : (
                <>
                  <div className="pitch-bubble is-user">"Stomach pain from last night. Name Udit, 22, email iamudt19@gmail.com."</div>
                  <div className="pitch-bubble is-good">Matches Dr. Das (Gastroenterologist, ₹900), confirms day/slot, offers here-vs-email form, emails Razorpay link with 10-min hold, verifies payment live, and sends a trilingual QR check-in pass.</div>
                </>
              )}
            </div>
          </>
        );

      case 'progress':
        return (
          <>
            <div className="pitch-grid-4">
              <div className="pitch-kpi"><div className="pitch-kpi-val"><CountUp target={182} /></div><div className="pitch-kpi-label">Commits on main</div></div>
              <div className="pitch-kpi"><div className="pitch-kpi-val"><CountUp target={37} /></div><div className="pitch-kpi-label">Test Suites</div></div>
              <div className="pitch-kpi"><div className="pitch-kpi-val"><CountUp target={liveStatus?.doctors ?? 20} /></div><div className="pitch-kpi-label">Doctors in DB</div></div>
              <div className="pitch-kpi"><div className="pitch-kpi-val"><CountUp target={16} /></div><div className="pitch-kpi-label">Blood Test Panels</div></div>
            </div>
            <div className="pitch-checklist">
              {[
                `Live backend (${liveStatus?.ready ? 'Online · ' + (liveStatus.storage ?? 'MongoDB') : 'Render + MongoDB Atlas'})`,
                '4 end-to-end flows: Doctor, Lab, Bed, Ambulance',
                'HD Browser Voice + Twilio SIM Webhook calling',
                'Razorpay test payment links + live reconciliation',
                'Multilingual HTML confirmation + inline QR pass',
                'Email-OTP gated booking-ID lookup & edit',
                'Staff Live Calls, Console, Reception QR check-in',
                'Here-vs-Email pre-filled booking form choice',
              ].map((item) => (
                <div className="pitch-check-item" key={item}>
                  <span className="pitch-check-badge">✓</span>
                  <span>{item}</span>
                </div>
              ))}
            </div>
          </>
        );

      case 'tech':
        return (
          <>
            <div className="pitch-pipeline" aria-label="System architecture flow">
              {[
                ['Patient Voice / SIM', 'WebRTC HD Audio, Browser Mic, or Twilio POST'],
                ['Smart NLU Layer', 'EN / हिन्दी / Hinglish intent + live tool calls'],
                ['Safety & Policy Guards', 'Deterministic 108 check, OTP gate, no hallucination'],
                ['Transactional Core', 'MongoDB Atlas, 10-min hold, Razorpay webhook'],
                ['Delivery & Staff UI', 'Gmail OAuth QR pass, Live Calls & Reception'],
              ].map(([title, sub], i, arr) => (
                <React.Fragment key={title}>
                  <div className="pitch-pipe-node">
                    <strong>{title}</strong>
                    <span>{sub}</span>
                  </div>
                  {i < arr.length - 1 && <span className="pitch-pipe-arrow" aria-hidden="true">→</span>}
                </React.Fragment>
              ))}
            </div>
            <div className="pitch-grid-2">
              <div className="pitch-card">
                <span className="pitch-card-tag">Why Tool-Grounded AI?</span>
                <h4>Separation of language and truth</h4>
                <p>The voice model handles empathy, Hinglish, and corrections—while availability, prices, holds, and payment states come strictly from verified database tools.</p>
              </div>
              <div className="pitch-card">
                <span className="pitch-card-tag">Resilience Built In</span>
                <h4>Graceful under real-world failures</h4>
                <p>10.5s Twilio webhook budget, automatic model fallback on 404/429/503, standard-voice fallback on TTS quota caps, and durable retry workers for payment emails.</p>
              </div>
              <div className="pitch-card">
                <span className="pitch-card-tag">Data & Payments</span>
                <h4>MongoDB Atlas + Razorpay</h4>
                <p>Atomic booking transactions prevent double-bookings; signed Razorpay webhooks and live status checks reconcile payments before sending QR receipts.</p>
              </div>
              <div className="pitch-card">
                <span className="pitch-card-tag">Deployment Stack</span>
                <h4>Vercel · Render · LiveKit · Twilio</h4>
                <p>React 19 + TypeScript frontend, Python production API server, WebRTC low-latency voice, and ephemeral session tokens so API keys never reach browsers.</p>
              </div>
            </div>
          </>
        );

      case 'market':
        return (
          <>
            <div className="pitch-grid-4">
              <div className="pitch-kpi"><div className="pitch-kpi-val">5.47L+</div><div className="pitch-kpi-label">ABDM Health Facilities</div></div>
              <div className="pitch-kpi"><div className="pitch-kpi-val">38,400+</div><div className="pitch-kpi-label">PMJAY Hospitals</div></div>
              <div className="pitch-kpi"><div className="pitch-kpi-val">65–67%</div><div className="pitch-kpi-label">Pop. in Tier 2/3 &amp; Rural</div></div>
              <div className="pitch-kpi"><div className="pitch-kpi-val">16–18%</div><div className="pitch-kpi-label">Tier 2/3 Market CAGR</div></div>
            </div>
            <div className="pitch-grid-2">
              <div className="pitch-card">
                <span className="pitch-card-tag">Existing · EMR &amp; Discovery</span>
                <h4>Practo, Eka Care, HealthPlix</h4>
                <p>Strong for app discovery, prescriptions &amp; doctor-side AI scribes—not built as a 24×7 Hinglish inbound phone receptionist across OPD, 16 blood tests, beds &amp; ambulance.</p>
              </div>
              <div className="pitch-card">
                <span className="pitch-card-tag">Existing · Enterprise Bot Platforms</span>
                <h4>Yellow.ai, Haptik, Gnani.ai</h4>
                <p>Built for giant metro chains with custom dev cycles &amp; enterprise budgets. Too heavy and slow to deploy for standalone 20–200 bed Tier-2/3 hospitals.</p>
              </div>
              <div className="pitch-card">
                <span className="pitch-card-tag">Existing · Telephony &amp; IVR</span>
                <h4>Exotel, Plivo &amp; Keypad IVRs</h4>
                <p>Great domestic telecom pipes &amp; rigid menu trees—no symptom-to-doctor matching, spoken-email repair, or payment-linked QR check-in. <em>(We use them as our pipe, not rival.)</em></p>
              </div>
              <div className="pitch-card">
                <span className="pitch-card-tag">Existing · Manual Desk</span>
                <h4>In-House 3-Shift Reception</h4>
                <p>Handles rare empathy edge cases well, but costs ₹45k–₹54k/mo per single line, misses rush-hour/night calls, and creates unlogged handoffs.</p>
              </div>
            </div>
            <div className="pitch-table-wrap">
              <table className="pitch-table">
                <thead>
                  <tr>
                    <th>What Hospitals Need</th>
                    <th>Keypad IVR</th>
                    <th>EMR Apps</th>
                    <th>Enterprise AI</th>
                    <th className="is-vani">Vani</th>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td>Live EN / हिन्दी / Hinglish voice</td>
                    <td>Rigid menus</td>
                    <td>Text / app-only</td>
                    <td>Yes (custom)</td>
                    <td className="is-vani">Out-of-the-box</td>
                  </tr>
                  <tr>
                    <td>Symptom → 1 doctor + 16 blood tests</td>
                    <td>No</td>
                    <td>Self-search</td>
                    <td>Needs build</td>
                    <td className="is-vani">Pre-built &amp; grounded</td>
                  </tr>
                  <tr>
                    <td>&lt;1 ms 108 guard + OTP lookup gate</td>
                    <td>No</td>
                    <td>Partial</td>
                    <td>Custom rules</td>
                    <td className="is-vani">Built into core</td>
                  </tr>
                  <tr>
                    <td>10-min hold + live payment + QR pass</td>
                    <td>No</td>
                    <td>Partial</td>
                    <td>Add-on</td>
                    <td className="is-vani">Included end-to-end</td>
                  </tr>
                  <tr>
                    <td>Tier-2/3 monthly price &amp; launch</td>
                    <td>₹5k–₹15k</td>
                    <td>Per-doctor SaaS</td>
                    <td>High / custom</td>
                    <td className="is-vani">₹19,999 · days</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p className="pitch-note">
              Sources: National Health Authority / PIB India (ABDM HFR 5.47L+ facilities, AB-PMJAY 38,400+ empanelled hospitals, 10.5L+ doctors on HPR) &amp; India Tier-2/3 healthcare expansion reports (16–18% CAGR vs 12–14% metro).
            </p>
          </>
        );

      case 'business': {
        // Real published rates converted conservatively at $1 = ₹85 (avg 2.5 min/call)
        const minutes = Math.round(monthlyCalls * 2.5);
        const telecomCost = Math.round(minutes * 0.38); // Plivo India domestic ₹0.38/min
        const nluCost = Math.round(monthlyCalls * 0.34); // Smart NLU ($0.30/1M in, $2.50/1M out)
        const ttsCost = Math.round(monthlyCalls * 1.57); // HD TTS ($0.003/10s audio, Jan 2027 rate)
        const variableTotal = telecomCost + nluCost + ttsCost;
        const sharedInfra = 1067; // (Render ₹2,125 + Atlas M10 ₹4,845 + Vercel Pro ₹1,700) / 10 hospitals + ₹200 Plivo DID
        const dedicatedInfra = 7170; // Render ₹2,125 + Atlas M10 ₹4,845 + Plivo DID ₹200
        const totalSharedCogs = variableTotal + sharedInfra;
        const totalDedicatedCogs = variableTotal + dedicatedInfra;
        const costPerCall = (totalSharedCogs / monthlyCalls).toFixed(2);
        const quotedRevenue = monthlyCalls <= 1000 ? 7999 : monthlyCalls <= 3000 ? 19999 : 19999 + Math.round((minutes - 7500) * 2.0);
        const marginPct = Math.round(((quotedRevenue - totalSharedCogs) / quotedRevenue) * 100);
        const planLabel = monthlyCalls <= 1000 ? 'Clinic Starter' : monthlyCalls <= 3000 ? 'Hospital Growth' : 'Growth + ₹2/min overage';
        const fmt = (n: number) => `₹${n.toLocaleString('en-IN')}`;
        const breakEvenBookings = Math.ceil(19999 / 600);

        return (
          <>
            <div className="pitch-seg-tabs" role="tablist" aria-label="Business model view">
              <button type="button" role="tab" aria-selected={bizTab === 'unit'} className={`pitch-seg-tab ${bizTab === 'unit' ? 'is-active' : ''}`} onClick={() => setBizTab('unit')}>Where We Spend &amp; Cost</button>
              <button type="button" role="tab" aria-selected={bizTab === 'quote'} className={`pitch-seg-tab ${bizTab === 'quote' ? 'is-active' : ''}`} onClick={() => setBizTab('quote')}>What We Charge (Quote)</button>
            </div>

            {bizTab === 'unit' && (
              <>
                <div className="pitch-calc-box">
                  <div className="pitch-calc-row">
                    <span>Monthly Call Volume: <strong>{monthlyCalls.toLocaleString('en-IN')} calls</strong> ({minutes.toLocaleString('en-IN')} min @ 2.5 min/call)</span>
                    <input
                      type="range"
                      className="pitch-slider"
                      min={500}
                      max={10000}
                      step={500}
                      value={monthlyCalls}
                      onChange={(e) => setMonthlyCalls(Number(e.target.value))}
                      aria-label="Monthly call volume"
                    />
                  </div>
                  <div className="pitch-grid-4">
                    <div className="pitch-kpi"><div className="pitch-kpi-val">{fmt(totalSharedCogs)}</div><div className="pitch-kpi-label">Our Cost (10-hosp shared)</div></div>
                    <div className="pitch-kpi"><div className="pitch-kpi-val">₹{costPerCall}</div><div className="pitch-kpi-label">All-in Cost / Call</div></div>
                    <div className="pitch-kpi"><div className="pitch-kpi-val">{fmt(quotedRevenue)}</div><div className="pitch-kpi-label">What We Charge ({planLabel})</div></div>
                    <div className="pitch-kpi"><div className="pitch-kpi-val"><span className={marginPct >= 45 ? 'pitch-margin-good' : 'pitch-margin-tight'}>{marginPct}%</span></div><div className="pitch-kpi-label">Gross Margin</div></div>
                  </div>
                </div>
                <div className="pitch-table-wrap">
                  <table className="pitch-table">
                    <thead>
                      <tr>
                        <th>Where We Spend</th>
                        <th>Published Rate</th>
                        <th>Per Call</th>
                        <th>At {monthlyCalls.toLocaleString('en-IN')} calls/mo</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr>
                        <td>India Telephony (Plivo domestic)</td>
                        <td>₹0.38 / min</td>
                        <td>₹0.95</td>
                        <td><strong>{fmt(telecomCost)}</strong> <small style={{ color: '#64748b' }}>(Twilio trial: ₹4.22/min → 11× higher)</small></td>
                      </tr>
                      <tr>
                        <td>Smart NLU (in + out, ~6 turns)</td>
                        <td>$0.30/1M in · $2.50/1M out</td>
                        <td>₹0.34</td>
                        <td><strong>{fmt(nluCost)}</strong></td>
                      </tr>
                      <tr>
                        <td>HD TTS Voice (~60s replies)*</td>
                        <td>$0.003 / 10s (Jan 2027)</td>
                        <td>₹1.57</td>
                        <td><strong>{fmt(ttsCost)}</strong> <small style={{ color: '#64748b' }}>(₹0.79/call in 2026)</small></td>
                      </tr>
                      <tr>
                        <td>Fixed Infra (shared across 10 hosp)</td>
                        <td>(Render ₹2,125 + Atlas M10 ₹4,845 + Vercel ₹1,700)/10 + ₹200 DID</td>
                        <td>₹{(sharedInfra / monthlyCalls).toFixed(2)}</td>
                        <td><strong>{fmt(sharedInfra)}</strong> <small style={{ color: '#64748b' }}>(1-hosp dedicated: {fmt(dedicatedInfra)}, {fmt(totalDedicatedCogs)} total)</small></td>
                      </tr>
                      <tr>
                        <td>Email OTP &amp; Multilingual QR</td>
                        <td>Gmail OAuth (500/day free)</td>
                        <td>₹0.00</td>
                        <td><strong>₹0</strong> <small style={{ color: '#64748b' }}>(optional DLT SMS: ₹0.15–₹0.25/SMS)</small></td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <div className="pitch-grid-2">
                  <div className="pitch-card">
                    <span className="pitch-card-tag">Hospital #1 (Standalone)</span>
                    <h4>₹19,999 rev − ₹12,890 cost = ₹7,109 profit</h4>
                    <p>Dedicated infra (₹7,170) + 2,000 calls (₹5,720). Profitable from the very first hospital (<strong>35.5% margin</strong>).</p>
                  </div>
                  <div className="pitch-card">
                    <span className="pitch-card-tag">10 Hospitals (Shared Core)</span>
                    <h4>₹1,99,990 rev − ₹67,870 cost = ₹1,32,120 profit</h4>
                    <p>₹10,670 infra (incl. 10 DIDs) + 20,000 calls (₹57,200). <strong>66.1% gross margin</strong> (~₹24 lakh ARR).</p>
                  </div>
                </div>
                <p className="pitch-note">
                  *FX assumed at $1 = ₹85. Conservative Jan 1, 2027 TTS rate used so margins hold next year. Browser WebRTC HD Speech costs ~₹2.97/call ($0.005/min in, $0.018/min out) with ₹0 telecom fee. Razorpay 2.36% (incl. GST) is paid by the hospital on patient fees.
                </p>
              </>
            )}

            {bizTab === 'quote' && (
              <>
                <div className="pitch-grid-3">
                  <div className="pitch-price-card">
                    <span className="pitch-card-tag">Small Clinics</span>
                    <h4 style={{ margin: 0 }}>Clinic Starter</h4>
                    <div className="pitch-price-num">₹7,999 <span>/ mo</span></div>
                    <ul className="pitch-price-list">
                      <li>1 phone line + web call</li>
                      <li>Up to 1,000 calls / month</li>
                      <li>Doctors, labs &amp; QR check-in</li>
                    </ul>
                    <span className="pitch-profit-pill">Cost ₹3,927 · Profit ₹4,072</span>
                    <div className="pitch-price-meta">Setup ₹10,000 · Extra ₹2.50/min</div>
                  </div>
                  <div className="pitch-price-card is-featured">
                    <span className="pitch-card-tag">Most Popular</span>
                    <h4 style={{ margin: 0 }}>Hospital Growth</h4>
                    <div className="pitch-price-num">₹19,999 <span>/ mo</span></div>
                    <ul className="pitch-price-list">
                      <li>3 phone lines · 3,000 calls / month</li>
                      <li>Doctors, labs, beds, ambulance &amp; pay</li>
                      <li>Live dashboard &amp; reception screen</li>
                    </ul>
                    <span className="pitch-profit-pill">Avg cost ₹6,787 · Profit ₹13,212</span>
                    <div className="pitch-price-meta">Setup ₹25,000 · Extra ₹2.00/min</div>
                  </div>
                  <div className="pitch-price-card">
                    <span className="pitch-card-tag">Hospital Chains</span>
                    <h4 style={{ margin: 0 }}>Enterprise</h4>
                    <div className="pitch-price-num">₹49,999+ <span>/ mo</span></div>
                    <ul className="pitch-price-list">
                      <li>Unlimited departments &amp; branches</li>
                      <li>Private database &amp; software sync</li>
                      <li>Priority support &amp; custom rules</li>
                    </ul>
                    <span className="pitch-profit-pill">Target margin: 55%+</span>
                    <div className="pitch-price-meta">Setup ₹75,000+ · Custom plan</div>
                  </div>
                </div>
                <div className="pitch-vs-row">
                  <div className="pitch-vs-card">
                    <div>
                      <strong>24×7 Human Phone Desk</strong>
                      <small>3 staff shifts · 1 caller at a time</small>
                    </div>
                    <span className="pitch-vs-price">₹45k–₹54k/mo</span>
                  </div>
                  <div className="pitch-vs-card is-win">
                    <div>
                      <strong>Vani Hospital Growth</strong>
                      <small>Saves ~60% · pays back in {breakEvenBookings} bookings</small>
                    </div>
                    <span className="pitch-vs-price">₹19,999/mo</span>
                  </div>
                </div>
                <p className="pitch-note">
                  Prices exclude 18% GST. One-time setup covers doctor list, prices &amp; staff training. Razorpay's 2.36% fee is paid directly by the hospital on online payments.
                </p>
              </>
            )}
          </>
        );
      }

      case 'roadmap':
        return (
          <>
            <div className="pitch-timeline">
              {[
                {
                  step: 'Phase 1 · Now',
                  color: '#059669',
                  title: 'Live Pilot Foundation',
                  items: ['4 booking flows live on Atlas', 'HD voice + Twilio SIM webhook', 'Razorpay test + trilingual QR', 'Email-OTP booking lookup'],
                  owner: 'Owner: Full Team',
                },
                {
                  step: 'Phase 2 · Next',
                  color: '#2563eb',
                  title: 'Hardening & Quotas',
                  items: ['Paid-tier telephony & voice quota', 'Individual staff RBAC logins', 'Independent payment worker', 'Structured call telemetry'],
                  owner: 'Owner: Udit & Piyush',
                },
                {
                  step: 'Phase 3 · Scale',
                  color: '#7c3aed',
                  title: 'Routing & Transfer',
                  items: ['Dept hours & holiday rules', 'Live warm-transfer w/ summary', 'Callback queues & SLA alerts', 'p50/p95 latency benchmarks'],
                  owner: 'Owner: Aman Rao',
                },
                {
                  step: 'Phase 4 · Pilot+',
                  color: '#d97706',
                  title: 'Hospital Integration',
                  items: ['HIS/EMR sandbox reconciliation', 'DPDP consent & retention policy', 'Multi-hospital tenant config', 'Doctor delay auto-notifications'],
                  owner: 'Owner: Tutul & Udit',
                },
              ].map((ph) => (
                <div className="pitch-phase" key={ph.step} style={{ '--phase-color': ph.color } as React.CSSProperties}>
                  <span className="pitch-phase-step">{ph.step}</span>
                  <h4>{ph.title}</h4>
                  <ul>
                    {ph.items.map((it) => <li key={it}>{it}</li>)}
                  </ul>
                  <span className="pitch-phase-owner">{ph.owner}</span>
                </div>
              ))}
            </div>
            <p className="pitch-note">Sequenced directly from the repository's frontdesk rollout plan—starting with one hospital pilot before multi-tenant HIS writes.</p>
          </>
        );

      case 'team':
        return (
          <>
            <div className="pitch-grid-4">
              {[
                { name: 'Udit', init: 'UD', color: '#0f766e', role: 'Full-Stack & Voice Engine', desc: 'HD voice pipeline, Twilio telephony, Render/Vercel ops, Razorpay & QR flows.' },
                { name: 'Aman Rao', init: 'AR', color: '#2563eb', role: 'Evaluation & Quality', desc: 'Call judge rubrics, safety regression scenarios, and transcript evaluation reports.' },
                { name: 'Piyush', init: 'PI', color: '#7c3aed', role: 'Backend & Scheduling', desc: 'Hospital data modeling, booking rules, reminders, and workflow automation.' },
                { name: 'Tutul', init: 'TU', color: '#d97706', role: 'Frontend & Patient UX', desc: 'Web call interface, staff console flows, and mobile/accessibility polish.' },
              ].map((m) => (
                <div className="pitch-card" key={m.name}>
                  <div className="pitch-avatar" style={{ background: m.color }}>{m.init}</div>
                  <h4>{m.name}</h4>
                  <p style={{ fontWeight: 700, color: '#0f172a', fontSize: 12, marginBottom: 4 }}>{m.role}</p>
                  <p>{m.desc}</p>
                </div>
              ))}
            </div>
            <div className="pitch-faq" aria-label="Likely judge questions and answers">
              {FAQ_ITEMS.map((item, idx) => (
                <div className="pitch-faq-item" key={item.q}>
                  <button
                    type="button"
                    className="pitch-faq-q"
                    aria-expanded={openFaq === idx}
                    onClick={() => setOpenFaq(openFaq === idx ? -1 : idx)}
                  >
                    <span>{item.q}</span>
                    <span>{openFaq === idx ? '−' : '+'}</span>
                  </button>
                  {openFaq === idx && <div className="pitch-faq-a">{item.a}</div>}
                </div>
              ))}
            </div>
          </>
        );
    }
  };

  return (
    <div className="pitch-root">
      <header className="pitch-topbar">
        <div className="pitch-badge">
          <span className={`pitch-badge-dot ${liveStatus?.ready ? '' : 'is-offline'}`} />
          <span>{liveStatus?.ready ? 'Live System Connected' : 'CarePlus Hospital · Pilot Pitch'}</span>
          <span className="pitch-badge-mono">CODERED'26</span>
        </div>
        <div className="pitch-top-actions">
          <button type="button" className="pitch-ghost-btn" onClick={() => onOpenApp('architecture')}>
            Architecture
          </button>
          <button type="button" className="pitch-primary-btn" onClick={() => onOpenApp('call')}>
            Open Live App →
          </button>
        </div>
      </header>

      <main className="pitch-stage">
        <div className="pitch-orbit-wrap" aria-label="Vani pitch evaluation hub">
          <svg className="pitch-svg" viewBox={`0 0 ${VIEW_W} ${VIEW_H}`} preserveAspectRatio="none" aria-hidden="true">
            <ellipse className="pitch-ring pitch-ring-1" cx={CX} cy={CY} rx="185" ry="128" />
            <ellipse className="pitch-ring pitch-ring-2" cx={CX} cy={CY} rx="330" ry="205" />
            <ellipse className="pitch-ring pitch-ring-3" cx={CX} cy={CY} rx="465" ry="265" />

            {paths.map((p, idx) => {
              const isActive = focusId === p.id;
              const isDim = Boolean(focusId) && !isActive;
              const pathId = `pitch-path-${p.id}`;
              return (
                <g key={p.id}>
                  <path
                    id={pathId}
                    d={p.d}
                    stroke={p.color}
                    className={`pitch-connector ${isActive ? 'is-active' : ''} ${isDim ? 'is-dim' : ''}`}
                  />
                  <circle
                    r={isActive ? 5 : 3.8}
                    fill={p.color}
                    className={`pitch-pulse-dot ${isDim ? 'is-dim' : ''}`}
                  >
                    <animateMotion
                      dur={`${3.4 + (idx % 3) * 0.7}s`}
                      repeatCount="indefinite"
                      begin={`${idx * 0.35}s`}
                    >
                      <mpath href={`#${pathId}`} />
                    </animateMotion>
                  </circle>
                </g>
              );
            })}
          </svg>

          <div
            className="pitch-center"
            role="button"
            tabIndex={0}
            aria-label="Start pitch tour from Problem & Validation"
            onClick={() => { setAutoTour(false); setActiveId(NODES[0].id); }}
            onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setActiveId(NODES[0].id); } }}
          >
            <span className="pitch-center-aura" aria-hidden="true" />
            <div className="pitch-center-brand">
              <VaniLogo variant="header" isLive speaking />
            </div>
            <span className="pitch-center-sub">Multilingual AI Hospital Frontdesk</span>
          </div>

          {NODES.map((node, idx) => {
            const isActive = activeId === node.id;
            const isDim = Boolean(hoveredId) && hoveredId !== node.id && !isActive;
            return (
              <button
                key={node.id}
                type="button"
                className={`pitch-node ${isActive ? 'is-active' : ''} ${isDim ? 'is-dim' : ''}`}
                style={{
                  '--nx': `${node.x}%`,
                  '--ny': `${node.y}%`,
                  '--node-color': node.color,
                  '--delay': `${idx * 0.06}s`,
                } as React.CSSProperties}
                onMouseEnter={() => setHoveredId(node.id)}
                onMouseLeave={() => setHoveredId(null)}
                onFocus={() => setHoveredId(node.id)}
                onBlur={() => setHoveredId(null)}
                onClick={() => { setAutoTour(false); setActiveId(node.id); }}
              >
                <span className="pitch-node-icon" aria-hidden="true">{node.icon}</span>
                <span className="pitch-node-pill">
                  <span>{node.label}</span>
                  <span className="pitch-node-num">{node.num}</span>
                </span>
              </button>
            );
          })}

          <div className="pitch-hint" aria-hidden="true">
            Click any node or press <kbd>1</kbd>–<kbd>8</kbd> · <kbd>←</kbd><kbd>→</kbd> to navigate
          </div>
        </div>
      </main>

      {activeNode && (
        <div
          className="pitch-overlay"
          role="dialog"
          aria-modal="true"
          aria-labelledby="pitch-modal-title"
          onClick={(e) => { if (e.target === e.currentTarget) { setAutoTour(false); setActiveId(null); } }}
        >
          <div className="pitch-modal" style={{ '--node-color': activeNode.color } as React.CSSProperties}>
            <div className="pitch-modal-top">
              <div>
                <span className="pitch-modal-kicker">
                  <span>{activeNode.num} / 08</span>
                  <span>·</span>
                  <span>{activeNode.label}</span>
                </span>
                <h2 id="pitch-modal-title" className="pitch-modal-title">{activeNode.title}</h2>
                <p className="pitch-modal-criterion">Judge focus: {activeNode.criterion}</p>
              </div>
              <button
                type="button"
                className="pitch-close-btn"
                aria-label="Close slide and return to orbital hub"
                onClick={() => { setAutoTour(false); setActiveId(null); }}
              >
                ×
              </button>
            </div>

            <div className="pitch-modal-body">{renderSlideBody(activeNode.id)}</div>

            <div className="pitch-modal-foot">
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="pitch-ghost-btn" onClick={() => stepNode(-1)}>← Prev</button>
                <button type="button" className="pitch-ghost-btn" onClick={() => stepNode(1)}>Next →</button>
              </div>
              {activeNode.cta && (
                <button
                  type="button"
                  className="pitch-primary-btn"
                  onClick={() => onOpenApp(activeNode.cta!.view)}
                >
                  {activeNode.cta.label}
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      <nav className="pitch-dock" aria-label="Pitch navigation">
        <button type="button" className="pitch-dock-btn" aria-label="Previous slide" onClick={() => stepNode(-1)}>‹</button>
        <div className="pitch-dock-dots">
          {NODES.map((n) => (
            <button
              key={n.id}
              type="button"
              className={`pitch-dock-dot ${activeId === n.id ? 'is-active' : ''}`}
              style={{ '--dot-color': n.color } as React.CSSProperties}
              aria-label={`Jump to ${n.num} ${n.label}`}
              onClick={() => { setAutoTour(false); setActiveId(n.id); }}
            />
          ))}
        </div>
        <span className="pitch-dock-count">{activeNode ? `${activeNode.num} / 08` : 'HUB'}</span>
        <button
          type="button"
          className={`pitch-dock-pill ${autoTour ? 'is-playing' : ''}`}
          onClick={() => setAutoTour((v) => !v)}
        >
          {autoTour ? 'Pause' : 'Auto-Tour'}
        </button>
        <button type="button" className="pitch-dock-btn" aria-label="Next slide" onClick={() => stepNode(1)}>›</button>
      </nav>
    </div>
  );
}
