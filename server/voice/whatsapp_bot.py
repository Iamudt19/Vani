"""Text-only WhatsApp Cloud API adapter for the fictional CarePlus demo.

Run one instance with python scripts/whatsapp.py. Only expose /webhooks/whatsapp
through an HTTPS reverse proxy; the existing staff API must stay private.
"""
import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen


class Cloud:
    def __init__(self):
        self.secret = os.environ['WHATSAPP_APP_SECRET']
        self.verify = os.environ['WHATSAPP_VERIFY_TOKEN']
        self.token = os.environ['WHATSAPP_ACCESS_TOKEN']
        self.phone = os.environ['WHATSAPP_PHONE_NUMBER_ID']
        self.version = os.environ['WHATSAPP_GRAPH_VERSION']
        if not re.fullmatch(r'v\d+\.\d+', self.version) or not self.phone.isdigit():
            raise ValueError('Invalid WhatsApp API version or phone number ID')
        if not all((self.secret, self.verify, self.token)):
            raise ValueError('WhatsApp credentials are incomplete')

    def authentic(self, body, signature):
        expected = 'sha256=' + hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)

    def send(self, recipient, text):
        data = dict(messaging_product='whatsapp', to=recipient, type='text',
                    text=dict(body=text[:4096], preview_url=False))
        req = Request(f'https://graph.facebook.com/{self.version}/{self.phone}/messages',
                      data=json.dumps(data).encode(), method='POST',
                      headers={'Authorization': 'Bearer ' + self.token,
                               'Content-Type': 'application/json'})
        with urlopen(req, timeout=20) as response:
            result = json.load(response)
        # API acceptance is not a delivery receipt.
        return result['messages'][0]['id']


class Inbox:
    """Durable deduplication. Ambiguous operations require operator review.

    Never replay a booking mutation or outbound send automatically after a crash.
    A queued/ready item is safe to resume; working/sending outcomes are uncertain.
    """
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS inbox (
                id TEXT PRIMARY KEY, sender TEXT, text TEXT, at INTEGER,
                state TEXT, reply TEXT, outbound TEXT)''')
            db.execute("UPDATE inbox SET state='review' WHERE state IN ('working','sending')")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def accept(self, payload, phone, now=None):
        now = int(time.time()) if now is None else now
        if payload.get('object') != 'whatsapp_business_account':
            return
        with self.connect() as db:
            for entry in payload.get('entry', []):
                for change in entry.get('changes', []):
                    value = change.get('value', {})
                    if value.get('metadata', {}).get('phone_number_id') != phone:
                        continue
                    for msg in value.get('messages', []):
                        sender, key = msg.get('from', ''), msg.get('id', '')
                        at = int(msg.get('timestamp', 0))
                        if not (isinstance(sender, str) and re.fullmatch(r'[1-9]\d{7,14}', sender)
                                and isinstance(key, str) and 0 < len(key) <= 256
                                and now - 23 * 3600 < at <= now + 300):
                            continue
                        text = msg.get('text', {}).get('body', '') if msg.get('type') == 'text' else ''
                        if not isinstance(text, str):
                            continue
                        # Keep limits consistent with the booking engine.
                        text = text.strip() if len(text) <= 400 else ''
                        db.execute('INSERT OR IGNORE INTO inbox VALUES (?,?,?,?,?,?,?)',
                                   (key, sender, text, at, 'queued', None, None))

    def next(self):
        with self.connect() as db:
            # At most one worker. Serial processing preserves conversation order.
            return db.execute("SELECT id,sender,text,at,state,reply FROM inbox "
                              "WHERE state IN ('queued','ready') ORDER BY rowid LIMIT 1").fetchone()

    def update(self, key, state, reply=None, outbound=None):
        with self.connect() as db:
            db.execute('UPDATE inbox SET state=?,reply=COALESCE(?,reply),outbound=COALESCE(?,outbound) WHERE id=?',
                       (state, reply, outbound, key))


class Bot:
    def __init__(self, secret):
        # No voice models or microphone dependency for the WhatsApp channel.
        import care, booking, desk
        self.care, self.booking, self.desk = care, booking, desk
        care.setup()
        booking.setup()
        desk.setup()
        self.secret = secret

    def session(self, sender):
        return 'wa-' + hmac.new(self.secret.encode(), sender.encode(), hashlib.sha256).hexdigest()

    def answer(self, sender, text):
        import checkout, delivery, services
        sid = self.session(sender)
        clean = text.lower().strip(' .!?')
        if clean in ('hi', 'hello', 'help', 'menu', 'start'):
            return ('Hello! I am Vani, the automated hospital booking assistant. '
                    'This is a fictional-data demo. I can help with doctor appointments, '
                    'beds, lab tests and scheduled transport. Try "Book appointment with Sharma". '
                    'After confirming, type "payment link" for a Razorpay TEST link, or '
                    '"payment status". Type "staff" to request reception. '
                    'Demo codes are not identity verification. Do not send real medical records.')
        if not text:
            return 'Please send a text message of up to 400 characters. Type help for options.'
        if clean in ('hospital link', 'website', 'hospital website'):
            url = os.getenv('WHATSAPP_HOSPITAL_URL', '').strip()
            parsed = urlsplit(url)
            if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
                return 'The hospital website has not been configured. Please contact reception.'
            return 'Hospital website: ' + url
        delivery.bind(sid, False)
        # Payments are derived from this sender's confirmed booking, never from a
        # supplied URL, amount, reference or another sender's session.
        if clean in ('payment link', 'send payment link', 'payment status', 'check payment status'):
            owner = self.desk.token(sid)
            with self.care.connect() as db:
                row = db.select('desk_payments', ['reference'], {'token': owner},
                                order=[('_order', -1)], limit=1).fetchone()
            if not row:
                return 'Please confirm a booking in this WhatsApp chat first.'
            if 'status' in clean:
                return checkout.request(owner, dict(reference=row[0], action='status'))['message']
            if not checkout.enabled():
                return 'Test payment links are not configured. Please pay at reception.'
            result = []
            checkout.deliver_link(owner, row[0], lambda amount, url: result.append(
                f'Booking {row[0]}: Razorpay TEST deposit INR {amount}. No real payment.\n{url}\n'
                'After testing, type payment status.'))
            return result[0]
        # Keep email/SMS delivery off for this channel. The same deterministic
        # booking rules and existing optional lookup model handle the text.
        result = self.desk.route(sid, 'speak to staff' if clean == 'staff' else text,
                                 'en', payments=False)
        if not result:
            result = self.booking.turn(sid, text, '', 'en')
        result = self.desk.record(sid, 'en', result, payments=False)
        ref = result.get('booking')
        if ref:
            with self.care.connect() as db:
                active = services.existing(db, ref)
                checkout.prepare(db, self.desk.token(sid), ref, active, result)
        reply = result['reply']
        if result.get('otp'):
            reply += f"\nDEMO code: {result['otp']}. This does not verify identity."
        if ref and result.get('deposit'):
            reply += '\nType payment link for a test deposit link, or pay at reception.'
        return reply


def process_one(inbox, cloud, bot, now=None):
    row = inbox.next()
    if not row:
        return False
    key, sender, text, at, state, reply = row
    now = time.time() if now is None else now
    # Conservative cutoff inside Meta's customer-service response window.
    if now - at >= 23 * 3600:
        inbox.update(key, 'expired')
        return True
    if state == 'queued':
        inbox.update(key, 'working')
        try:
            reply = bot.answer(sender, text)
        except Exception:
            # Do not retry a possible booking or payment mutation.
            reply = ('I could not complete that request. Please check your booking with reception '
                     'before repeating it. For payment links, wait a minute and try again.')
        inbox.update(key, 'ready', reply=reply)
    inbox.update(key, 'sending')
    try:
        message_id = cloud.send(sender, reply)
    except Exception:
        inbox.update(key, 'review')
    else:
        inbox.update(key, 'accepted', outbound=message_id)
    return True


def handler(cloud, inbox):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # No patient messages, tokens or webhook challenges in access logs.

        def respond(self, code, body=''):
            body = body.encode()
            self.send_response(code)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path != '/webhooks/whatsapp':
                return self.respond(404)
            args = parse_qs(url.query)
            token = args.get('hub.verify_token', [''])[0]
            if (args.get('hub.mode') == ['subscribe'] and
                    hmac.compare_digest(token.encode(), cloud.verify.encode())):
                return self.respond(200, args.get('hub.challenge', [''])[0])
            return self.respond(403)

        def do_POST(self):
            if self.path != '/webhooks/whatsapp':
                return self.respond(404)
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 256 * 1024:
                    return self.respond(413)
                body = self.rfile.read(length)
                if not cloud.authentic(body, self.headers.get('X-Hub-Signature-256', '')):
                    return self.respond(403)
                payload = json.loads(body)
                if not isinstance(payload, dict):
                    return self.respond(400)
                inbox.accept(payload, cloud.phone)
            except (ValueError, TypeError, AttributeError):
                return self.respond(400)
            except sqlite3.Error:
                return self.respond(503)
            self.respond(200, 'EVENT_RECEIVED')
    return Handler


def main():
    cloud = Cloud()
    inbox = Inbox(Path(__file__).resolve().parents[2] / '.runtime/whatsapp.sqlite')
    bot = Bot(cloud.secret)
    def work():
        while True:
            if not process_one(inbox, cloud, bot):
                time.sleep(0.5)
    threading.Thread(target=work, daemon=True).start()
    port = int(os.getenv('WHATSAPP_PORT', '8780'))
    print(f'WhatsApp webhook listening on http://127.0.0.1:{port}/webhooks/whatsapp', flush=True)
    ThreadingHTTPServer(('127.0.0.1', port), handler(cloud, inbox)).serve_forever()
