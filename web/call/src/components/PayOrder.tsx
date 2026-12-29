import React, { useEffect, useState } from 'react';
import { VaniLogo } from './VaniLogo';

interface PayInfo {
  ok: boolean;
  error?: string;
  reference?: string;
  service?: string;
  detail?: string;
  when?: string;
  amount?: number;
  amountPaise?: number;
  currency?: string;
  key?: string;
  order_id?: string;
  mode?: string;
  state?: string;
  paid?: boolean;
  expired?: boolean;
  holdUntil?: number;
  emailMasked?: string;
}

export function PayOrder() {
  const token = new URLSearchParams(location.search).get('token') || '';
  const [info, setInfo] = useState<PayInfo | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [paidRef, setPaidRef] = useState('');

  useEffect(() => {
    if (!token) {
      setInfo({ ok: false, error: 'Missing payment token in URL.' });
      return;
    }
    fetch(`/api/pay-order?token=${encodeURIComponent(token)}`)
      .then((r) => r.json())
      .then((data: PayInfo) => {
        setInfo(data);
        if (data.paid && data.reference) setPaidRef(data.reference);
      })
      .catch(() => setInfo({ ok: false, error: 'Could not load payment details. Please retry.' }));
  }, [token]);

  async function startRazorpay() {
    if (!info || !info.ok || !info.order_id || !info.key) return;
    setBusy(true);
    setError('');
    try {
      if (!window.Razorpay) {
        await new Promise<void>((resolve, reject) => {
          const s = document.createElement('script');
          s.src = 'https://checkout.razorpay.com/v1/checkout.js';
          s.onload = () => resolve();
          s.onerror = () => reject(new Error('Could not load Razorpay Checkout.'));
          document.head.appendChild(s);
        });
      }
      if (!window.Razorpay) throw new Error('Razorpay Checkout unavailable.');
      const rzp = new window.Razorpay({
        key: info.key,
        amount: info.amountPaise,
        currency: info.currency || 'INR',
        order_id: info.order_id,
        name: 'CarePlus Hospital · Patna',
        description: `${info.service} booking deposit (${info.reference})`,
        theme: { color: '#0f766e' },
        handler: async (response: {
          razorpay_order_id: string;
          razorpay_payment_id: string;
          razorpay_signature: string;
        }) => {
          try {
            const vr = await fetch('/api/pay-order/verify', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ token, ...response }),
            });
            const data = await vr.json();
            if (!vr.ok || !data.paid) {
              throw new Error(data.error || 'Payment verification failed.');
            }
            setPaidRef(info.reference || '');
            setInfo((prev) => (prev ? { ...prev, paid: true, state: data.state } : prev));
          } catch (err) {
            setError(err instanceof Error ? err.message : 'Verification failed.');
          } finally {
            setBusy(false);
          }
        },
        modal: {
          ondismiss: () => setBusy(false),
        },
      });
      rzp.on('payment.failed', () => {
        setError('Payment did not complete. Please retry.');
        setBusy(false);
      });
      rzp.open();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not start checkout.');
      setBusy(false);
    }
  }

  return (
    <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 20, background: '#f8fafc', fontFamily: "'Plus Jakarta Sans', system-ui, sans-serif" }}>
      <div style={{ width: 'min(460px, 100%)', background: '#fff', borderRadius: 24, border: '1px solid rgba(15,23,42,0.08)', boxShadow: '0 20px 55px rgba(15,23,42,0.08)', padding: 28 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 18 }}>
          <VaniLogo variant="header" />
          <span style={{ fontSize: 11, fontWeight: 700, padding: '4px 10px', borderRadius: 999, background: '#fef3c7', color: '#92400e' }}>
            {info?.mode === 'live' ? 'LIVE' : 'TEST MODE'}
          </span>
        </div>

        {!info && <p style={{ color: '#64748b' }}>Loading your booking details…</p>}

        {info && !info.ok && (
          <div style={{ background: '#fff1f2', border: '1px solid #fecdd3', color: '#9f1239', borderRadius: 14, padding: 14 }}>
            <strong>Link unavailable</strong>
            <p style={{ margin: '6px 0 0', fontSize: 13 }}>{info.error}</p>
          </div>
        )}

        {info && info.ok && paidRef && (
          <div style={{ background: '#ecfdf5', border: '1px solid #a7f3d0', color: '#065f46', borderRadius: 16, padding: 18, textAlign: 'center' }}>
            <div style={{ fontSize: 28, marginBottom: 6 }}>✓</div>
            <h2 style={{ margin: '0 0 6px', fontSize: 20 }}>Payment Verified &amp; Confirmed</h2>
            <p style={{ margin: 0, fontSize: 13.5, lineHeight: 1.5 }}>
              Booking <strong>{paidRef}</strong> is confirmed.{info.emailMasked ? ` Your multilingual QR check-in email has been sent to ${info.emailMasked}.` : ''}
            </p>
          </div>
        )}

        {info && info.ok && !paidRef && (
          <>
            <h1 style={{ margin: '0 0 4px', fontSize: 22, fontWeight: 800, color: '#0f172a' }}>
              Complete Deposit Payment
            </h1>
            <p style={{ margin: '0 0 18px', fontSize: 13, color: '#64748b' }}>
              CarePlus Hospital · Patna, Bihar
            </p>

            <div style={{ background: '#f8fafc', borderRadius: 16, border: '1px solid rgba(15,23,42,0.06)', padding: 16, display: 'grid', gap: 8, fontSize: 13.5, marginBottom: 18 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}><span style={{ color: '#64748b' }}>Reference</span><strong>{info.reference}</strong></div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}><span style={{ color: '#64748b' }}>Service</span><strong>{info.detail}</strong></div>
              {info.when && <div style={{ display: 'flex', justifyContent: 'space-between' }}><span style={{ color: '#64748b' }}>Scheduled</span><strong>{info.when}</strong></div>}
              {info.holdUntil && !info.expired && (
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span style={{ color: '#64748b' }}>Hold expires</span>
                  <strong>{new Date(info.holdUntil * 1000).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata' })} IST</strong>
                </div>
              )}
              <div style={{ display: 'flex', justifyContent: 'space-between', borderTop: '1px dashed #cbd5e1', paddingTop: 10, marginTop: 4, fontSize: 16 }}>
                <span style={{ fontWeight: 700 }}>Deposit due</span>
                <strong style={{ color: '#0f766e' }}>₹{info.amount}</strong>
              </div>
            </div>

            {info.expired ? (
              <div style={{ background: '#fff1f2', border: '1px solid #fecdd3', color: '#9f1239', borderRadius: 14, padding: 14, fontSize: 13 }}>
                This payment hold has expired. Please call Vani again to pick a fresh slot.
              </div>
            ) : (
              <button
                type="button"
                disabled={busy}
                onClick={() => void startRazorpay()}
                style={{ width: '100%', padding: '13px 18px', borderRadius: 14, border: 'none', background: '#0f766e', color: '#fff', fontSize: 15, fontWeight: 700, cursor: busy ? 'wait' : 'pointer' }}
              >
                {busy ? 'Opening Razorpay…' : `Pay ₹${info.amount} (Test Checkout)`}
              </button>
            )}

            {error && (
              <p style={{ margin: '12px 0 0', fontSize: 13, color: '#be123c', textAlign: 'center' }}>{error}</p>
            )}
            <p style={{ margin: '14px 0 0', fontSize: 11.5, color: '#64748b', textAlign: 'center' }}>
              Secured by Razorpay Checkout. In test mode, no real money is charged.
            </p>
          </>
        )}
      </div>
    </div>
  );
}
export default PayOrder;
