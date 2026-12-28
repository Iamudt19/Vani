import React, { useEffect, useRef, useState } from "react";

type DoctorOpt = { id: string; name: string; specialty: string; fee: number };
type LabOpt = { name: string; department: string; fee: number };
type FormDataResp = {
  ok: boolean;
  error?: string;
  id?: string;
  service?: "Bed" | "Doctor" | "Lab" | "Ambulance";
  emailMasked?: string;
  prefill?: { name?: string; age?: number; mobile?: string; kind?: string; arrival?: string; days?: number; test?: string; doctor?: string };
  reference?: string | null;
  state?: string;
  availableBedTypes?: string[];
  fullBedTypes?: string[];
  doctors?: DoctorOpt[];
  labTests?: LabOpt[];
};

const ALL_BEDS = ["General", "Private", "ICU", "Emergency"];

function defaultFutureLocal() {
  const halfHour = 30 * 60 * 1000;
  const istOffset = 330 * 60 * 1000;
  const time = Math.ceil((Date.now() + 2 * 3600 * 1000 + istOffset) / halfHour) * halfHour;
  return new Date(time).toISOString().slice(0, 16);
}

export function BookForm() {
  const token = new URLSearchParams(location.search).get("token") || "";
  const [info, setInfo] = useState<FormDataResp | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState<{ reference: string; reqId: string; message: string; emailMasked: string } | null>(null);

  const [name, setName] = useState("");
  const [age, setAge] = useState("");
  const [mobile, setMobile] = useState("");
  const [kind, setKind] = useState("General");
  const [days, setDays] = useState("1");
  const [arrival, setArrival] = useState(defaultFutureLocal());
  const [doctor, setDoctor] = useState("D01");
  const [test, setTest] = useState("Blood test");
  const [pickup, setPickup] = useState("");
  const [destination, setDestination] = useState("");
  const [consent, setConsent] = useState(false);
  const [email, setEmail] = useState("");
  const directForm = useRef<{ key: string; token: string } | null>(null);

  useEffect(() => {
    void (async () => {
      try {
        const r = await fetch(token ? `/api/booking-form?token=${encodeURIComponent(token)}` : '/api/public-booking/options', { cache: "no-store" });
        const j: FormDataResp = await r.json();
        if (!token && j.ok) j.service = 'Doctor';
        setInfo(j);
        if (j.ok) {
          if (j.prefill?.name) setName(j.prefill.name);
          if (j.prefill?.age !== undefined) setAge(String(j.prefill.age));
          if (j.prefill?.mobile) setMobile(j.prefill.mobile);
          if (j.prefill?.kind) setKind(j.prefill.kind);
          else if (j.availableBedTypes?.length) setKind(j.availableBedTypes[0]);
          if (j.prefill?.days) setDays(String(j.prefill.days));
          if (j.prefill?.arrival) setArrival(j.prefill.arrival);
          if (j.prefill?.test) setTest(j.prefill.test);
          if (j.prefill?.doctor) setDoctor(j.prefill.doctor);
          else if (j.doctors?.length) setDoctor(j.doctors[0].id);
          if (j.reference) {
            setDone({
              reference: j.reference,
              reqId: j.id || "",
              emailMasked: j.emailMasked || "",
              message: `This form was already submitted. Your booking ID is ${j.reference}. Please check your email for your payment link and confirmation.`,
            });
          }
        }
      } catch {
        setInfo({ ok: false, error: "Could not load booking form. Please try again." });
      } finally {
        setLoading(false);
      }
    })();
  }, [token]);

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!info?.ok || busy) return;
    setError("");
    setBusy(true);
    try {
      let submitToken = token;
      if (!submitToken) {
        const key = `${info.service}:${email.trim().toLowerCase()}`;
        if (directForm.current?.key !== key) {
          const start = await fetch('/api/public-booking/start', { method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ service: info.service, email: email.trim(), consent }) });
          const result = await start.json();
          if (!start.ok || !result.ok) { setError(result.error || 'Could not start booking.'); return; }
          directForm.current = { key, token: result.token };
        }
        submitToken = directForm.current!.token;
      }
      const payload = {
        token: submitToken,
        name: name.trim(),
        mobile: mobile.trim(),
        age: info.service === "Bed" ? Number(age) : undefined,
        kind: info.service === "Bed" ? kind : undefined,
        days: info.service === "Bed" ? Number(days) : undefined,
        arrival,
        doctor: info.service === "Doctor" ? doctor : undefined,
        test: info.service === "Lab" ? test : undefined,
        pickup: info.service === "Ambulance" ? pickup.trim() : undefined,
        destination: info.service === "Ambulance" ? destination.trim() : undefined,
        consent,
      };
      const r = await fetch("/api/booking-form/submit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const j = await r.json();
      if (!r.ok || !j.ok) {
        setError(j.error || "Could not submit booking form.");
        return;
      }
      setDone({
        reference: j.reference,
        reqId: j.reqId,
        emailMasked: j.emailMasked,
        message: j.message,
      });
    } catch {
      setError("Network error while submitting. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main style={{ maxWidth: 480, margin: "32px auto", padding: "0 16px", fontFamily: "system-ui, sans-serif", color: "#0f172a" }}>
      <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 16, padding: 24, boxShadow: "0 4px 20px rgba(15,23,42,.05)" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
          <div>
            <h1 style={{ margin: 0, fontSize: 20 }}>CarePlus Hospital</h1>
            <small style={{ color: "#64748b" }}>Booking Form · Patna</small>
          </div>
          {info?.id && (
            <span style={{ background: "#dcf7ed", color: "#085f50", padding: "4px 10px", borderRadius: 999, fontSize: 12, fontWeight: 700 }}>
              {info.id}
            </span>
          )}
        </div>

        {loading && <p>Loading your booking form…</p>}

        {!loading && info && !info.ok && (
          <div style={{ padding: 14, background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 10, color: "#991b1b" }}>
            {info.error}
          </div>
        )}

        {!loading && done && (
          <div style={{ display: "grid", gap: 12, padding: 16, background: "#f0fdf4", border: "1px solid #86efac", borderRadius: 12, color: "#14532d" }}>
            <h2 style={{ margin: 0, fontSize: 18 }}>Booking ID: {done.reference}</h2>
            {done.reqId && <small style={{ color: "#166534" }}>Form Reference: {done.reqId}</small>}
            <p style={{ margin: 0, lineHeight: 1.5 }}>{done.message}</p>
            <small style={{ color: "#166534" }}>
              Open <strong>{done.emailMasked}</strong> to complete your online deposit, then call Vani anytime with ID <strong>{done.reference}</strong> to confirm.
            </small>
          </div>
        )}

        {!loading && info?.ok && !done && (
          <form onSubmit={onSubmit} style={{ display: "grid", gap: 12 }}>
            {!token ? <label style={{ display: 'grid', gap: 4, fontSize: 13, fontWeight: 600 }}>
              Service
              <select style={fieldStyle} value={info.service} onChange={e => setInfo({ ...info, service: e.target.value as FormDataResp['service'] })}>
                {(['Doctor','Bed','Lab','Ambulance'] as const).map(s => <option key={s} value={s}>{s}</option>)}
              </select>
            </label> : <div style={{ fontSize: 13, color: "#475569", background: "#f8fafc", padding: "8px 12px", borderRadius: 10 }}>
              Service: <strong>{info.service}</strong> · Payment link will be sent to <strong>{info.emailMasked}</strong>
            </div>}

            {info.service === "Bed" && (
              <>
                <label style={{ display: "grid", gap: 4, fontSize: 13, fontWeight: 600 }}>
                  Bed type
                  <select value={kind} onChange={(e) => setKind(e.target.value)} style={fieldStyle}>
                    {ALL_BEDS.map((b) => {
                      const isFull = (info.fullBedTypes ?? []).includes(b);
                      return (
                        <option key={b} value={b}>
                          {b} — {isFull ? "Full right now (check future date)" : "Available"}
                        </option>
                      );
                    })}
                  </select>
                </label>
                <label style={{ display: "grid", gap: 4, fontSize: 13, fontWeight: 600 }}>
                  Stay duration (days, 1–30)
                  <input type="number" min={1} max={30} required value={days} onChange={(e) => setDays(e.target.value)} style={fieldStyle} />
                </label>
              </>
            )}

            {info.service === "Doctor" && (
              <label style={{ display: "grid", gap: 4, fontSize: 13, fontWeight: 600 }}>
                Doctor
                <select value={doctor} onChange={(e) => setDoctor(e.target.value)} style={fieldStyle}>
                  {(info.doctors ?? []).map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.name} · {d.specialty} (₹{d.fee})
                    </option>
                  ))}
                </select>
              </label>
            )}

            {info.service === "Lab" && (
              <label style={{ display: "grid", gap: 4, fontSize: 13, fontWeight: 600 }}>
                Lab test
                <select value={test} onChange={(e) => setTest(e.target.value)} style={fieldStyle}>
                  {(info.labTests ?? []).map((t) => (
                    <option key={t.name} value={t.name}>
                      {t.name} · {t.department} (₹{t.fee})
                    </option>
                  ))}
                </select>
              </label>
            )}

            {info.service === "Ambulance" && (
              <>
                <label style={{ display: "grid", gap: 4, fontSize: 13, fontWeight: 600 }}>
                  Pickup location
                  <input required value={pickup} onChange={(e) => setPickup(e.target.value)} placeholder="Street / landmark in Patna" style={fieldStyle} />
                </label>
                <label style={{ display: "grid", gap: 4, fontSize: 13, fontWeight: 600 }}>
                  Destination
                  <input required value={destination} onChange={(e) => setDestination(e.target.value)} placeholder="CarePlus Hospital / address" style={fieldStyle} />
                </label>
              </>
            )}

            <label style={{ display: "grid", gap: 4, fontSize: 13, fontWeight: 600 }}>
              Preferred date &amp; time (IST)
              <input type="datetime-local" required step={info.service === "Bed" ? 60 : 1800} value={arrival} onChange={(e) => setArrival(e.target.value)} style={fieldStyle} />
            </label>

            <label style={{ display: "grid", gap: 4, fontSize: 13, fontWeight: 600 }}>
              Patient full name
              <input required minLength={2} maxLength={60} value={name} onChange={(e) => setName(e.target.value)} placeholder="Full name" style={fieldStyle} />
            </label>

            {info.service === "Bed" && (
              <label style={{ display: "grid", gap: 4, fontSize: 13, fontWeight: 600 }}>
                Patient age
                <input type="number" min={0} max={120} required value={age} onChange={(e) => setAge(e.target.value)} placeholder="e.g. 32" style={fieldStyle} />
              </label>
            )}

            <label style={{ display: "grid", gap: 4, fontSize: 13, fontWeight: 600 }}>
              Mobile number (10 digits)
              <input required type="tel" pattern="[6-9][0-9]{9}" maxLength={10} value={mobile} onChange={(e) => setMobile(e.target.value.replace(/\D/g, "").slice(0, 10))} placeholder="9876543210" style={fieldStyle} />
            </label>

            {!token && <label style={{ display: 'grid', gap: 4, fontSize: 13, fontWeight: 600 }}>
              Email for booking and payment instructions
              <input type="email" required maxLength={254} value={email} onChange={e => setEmail(e.target.value)} style={fieldStyle}/>
            </label>}

            <label style={{ display: "flex", gap: 8, alignItems: "flex-start", fontSize: 12.5, color: "#334155" }}>
              <input type="checkbox" required checked={consent} onChange={(e) => setConsent(e.target.checked)} style={{ marginTop: 2 }} />
              <span>I agree to receive my booking reference ID, online payment link, and confirmation details by email.</span>
            </label>

            {error && (
              <div style={{ padding: 10, background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8, color: "#991b1b", fontSize: 13 }}>
                {error}
              </div>
            )}

            <button
              type="submit"
              disabled={busy || !consent}
              style={{
                padding: "12px 16px",
                borderRadius: 10,
                border: "none",
                background: "#0f766e",
                color: "#fff",
                fontWeight: 700,
                fontSize: 15,
                cursor: busy ? "wait" : "pointer",
              }}
            >
              {busy ? "Submitting…" : "Submit & email payment link"}
            </button>
          </form>
        )}
      </div>
    </main>
  );
}

const fieldStyle: React.CSSProperties = {
  padding: "10px 12px",
  borderRadius: 8,
  border: "1px solid #cbd5e1",
  fontSize: 14,
  width: "100%",
  boxSizing: "border-box",
};
