import { useState, type FormEvent } from 'react';

const STORAGE_KEY = 'vani.hospitalWhatsApp';
const MESSAGE = 'Hello CarePlus Hospital, I would like help booking an appointment.';

function phoneNumber(value: string): string {
  const digits = value.trim().replace(/[\s()+-]/g, '');
  return /^[1-9]\d{7,14}$/.test(digits) ? digits : '';
}

const configuredNumber = phoneNumber(import.meta.env.VITE_WHATSAPP_NUMBER ?? '');

function initialNumber(): string {
  if (configuredNumber) return configuredNumber;
  try {
    return phoneNumber(localStorage.getItem(STORAGE_KEY) ?? '');
  } catch {
    return '';
  }
}

export default function WhatsAppContact() {
  const [number, setNumber] = useState(initialNumber);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  function configure() {
    setDraft(number ? '+' + number : '');
    setError('');
    setEditing(true);
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = phoneNumber(draft);
    if (!next) {
      setError('Enter a valid number with its country code, using 8–15 digits.');
      return;
    }
    try {
      localStorage.setItem(STORAGE_KEY, next);
      setNotice('Chat number saved. Bot activation requires a WhatsApp Business connection.');
    } catch {
      setNotice('Hospital number set for this visit. Browser storage is unavailable.');
    }
    setNumber(next);
    setEditing(false);
    setError('');
  }

  return (
    <section className="whatsapp-contact" aria-label="Contact the hospital on WhatsApp">
      <div className="whatsapp-contact-row">
        <div>
          <strong>Prefer WhatsApp?</strong>
          <p>Open the hospital’s WhatsApp chat. Automated replies require the hospital to connect Vani through WhatsApp Business.</p>
          {number && <span className="whatsapp-number">Hospital: +{number}</span>}
        </div>
        {number ? (
          <a className="btn-whatsapp" href={`https://wa.me/${number}?text=${encodeURIComponent(MESSAGE)}`}
            target="_blank" rel="noopener noreferrer" aria-label="Chat on WhatsApp (opens in a new tab)">
            Chat on WhatsApp <span aria-hidden="true">↗</span>
          </a>
        ) : (
          <button type="button" className="btn-whatsapp" onClick={configure}>
            Set up WhatsApp
          </button>
        )}
      </div>
      {!configuredNumber && number && !editing && (
        <button type="button" className="whatsapp-edit" onClick={configure}>Change hospital number</button>
      )}
      {editing && (
        <form className="whatsapp-setup" onSubmit={save}>
          <label htmlFor="hospital-whatsapp">Hospital WhatsApp number (include country code)</label>
          <div className="whatsapp-contact-row">
            <input id="hospital-whatsapp" type="tel" autoComplete="off" placeholder="+91 …"
              value={draft} maxLength={30} onChange={event => { setDraft(event.target.value); setError(''); }}
              aria-invalid={Boolean(error)} aria-describedby="whatsapp-number-help" />
            <button type="submit" className="btn-whatsapp">Save number</button>
            <button type="button" className="btn-secondary" onClick={() => setEditing(false)}>Cancel</button>
          </div>
          <p id="whatsapp-number-help">Use the hospital’s number, not the patient’s. Saving it creates a chat link in this browser. It does not activate automated replies.</p>
          {error && <p className="whatsapp-error" role="alert">{error}</p>}
        </form>
      )}
      {notice && <p role="status">{notice}</p>}
    </section>
  );
}
