"""Loopback-only manual chat tester. No Meta connection or outbound payments."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server/voice'))
sys.path.insert(0, str(ROOT))

HTML = r'''<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vani · Manual chat test</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#edf3f0;color:#173c33;font:16px system-ui,sans-serif}
main{max-width:780px;margin:32px auto;padding:20px}header{background:#164b40;color:white;padding:24px;border-radius:18px 18px 0 0}
h1{font-size:24px;margin:0 0 8px}header p{margin:0;line-height:1.5;color:#d1eee4}
.notice{background:#fff5da;padding:16px;line-height:1.5}.tips{padding:16px;background:white;line-height:1.6}
button,input{font:inherit}button{cursor:pointer;border:0;background:#17634f;color:white;padding:11px 16px;border-radius:10px}
.tips button{background:#e5f0eb;color:#173c33;margin:4px;font-size:14px}.tips a{color:#17634f}
#chat{height:420px;overflow-y:auto;padding:20px;background:#e6eee9;display:flex;flex-direction:column;gap:12px}
.bubble{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.5;padding:12px 16px;border-radius:14px;max-width:88%;background:white;align-self:flex-start}
.patient{align-self:flex-end;background:#c6ead7}.label{display:block;font-size:12px;font-weight:700;opacity:.65;margin-bottom:4px}
form{display:flex;gap:10px;padding:16px;background:white;border-radius:0 0 18px 18px}input{width:100%;min-width:0;padding:12px;border:1px solid #bfd0c6;border-radius:10px}
button:disabled{opacity:.5}#status{font-size:14px;min-height:24px;margin:10px 0}footer{font-size:13px;line-height:1.5;color:#52675e}
@media(max-width:600px){main{padding:8px;margin:8px auto}#chat{height:48vh}}
</style>
<main><header><h1>Vani · Manual chat test</h1><p>Type as a patient and try the hospital booking assistant.</p></header>
<div class="notice"><strong>Local simulator</strong> · Uses the real chatbot logic and a separate fictional database.
This does not send WhatsApp messages or create payment links.</div>
<div class="tips">Start with a message below, then answer Vani’s questions. Use a fictional name and mobile number.
When shown a DEMO code, type that code into the chat.
<div><button type="button" data-message="hello">Say hello</button><button type="button" data-message="Book appointment with Sharma">Book a doctor</button>
<button type="button" data-message="payment link">Payment link</button><button type="button" data-message="payment status">Payment status</button>
<button type="button" data-message="staff">Request staff</button><button type="button" id="restart">New conversation</button></div></div>
<section id="chat" role="log" aria-label="Chat messages" aria-live="polite"></section>
<form id="form"><input id="message" aria-label="Your message" placeholder="Type hello to begin…" maxlength="400" autocomplete="off" required><button id="send">Send</button></form>
<p id="status" role="status"></p>
<footer>This tests chatbot replies and demo bookings. Live WhatsApp delivery requires Meta setup.
Razorpay is disabled in this tester. A staff request records a queue entry; it does not connect a person.</footer></main>
<script>
const token=__TOKEN__;
let session=sessionStorage.getItem('vani.manual.session')||crypto.randomUUID();
sessionStorage.setItem('vani.manual.session',session);
const chat=document.getElementById('chat'),input=document.getElementById('message'),send=document.getElementById('send'),status=document.getElementById('status');
let busy=false;
function bubble(who,text){const div=document.createElement('div');div.className='bubble'+(who==='You'?' patient':'');const label=document.createElement('span');label.className='label';label.textContent=who;div.append(label,document.createTextNode(text));chat.append(div);chat.scrollTop=chat.scrollHeight;}
async function submit(text){if(busy||!text.trim())return;busy=true;send.disabled=true;status.textContent='Vani is replying…';bubble('You',text);input.value='';
try{const response=await fetch('/chat',{method:'POST',headers:{'Content-Type':'application/json','X-Manual-Token':token},body:JSON.stringify({session,message:text})});const data=await response.json();if(!response.ok)throw new Error(data.error||'Request failed');bubble('Vani',data.reply);status.textContent='';}
catch(error){status.textContent=error.message+' Check the chat state before repeating a booking request.';}
finally{busy=false;send.disabled=false;input.focus();}}
document.getElementById('form').addEventListener('submit',e=>{e.preventDefault();submit(input.value);});
document.querySelectorAll('[data-message]').forEach(button=>button.addEventListener('click',()=>submit(button.dataset.message)));
document.getElementById('restart').addEventListener('click',()=>{if(busy)return;session=crypto.randomUUID();sessionStorage.setItem('vani.manual.session',session);chat.replaceChildren();bubble('Vani','New demo conversation. Type hello to begin. Earlier confirmed demo bookings remain in the test database.');});
bubble('Vani','Ready to test. Type hello or choose Book a doctor.');
</script></html>'''


def main():
    # Do not load .env: the manual tester cannot use live messaging credentials.
    os.environ['VANI_STORAGE'] = 'sqlite'
    os.environ['RAZORPAY_KEY_ID'] = ''
    os.environ['RAZORPAY_KEY_SECRET'] = ''
    directory = ROOT / '.runtime/whatsapp-manual'
    directory.mkdir(parents=True, exist_ok=True)
    import care
    care.db = directory / 'care.sqlite'
    from whatsapp_bot import Bot
    bot = Bot('vani-isolated-manual-test')
    token = secrets.token_urlsafe(32)
    page = HTML.replace('__TOKEN__', json.dumps(token)).encode('utf-8')

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, code, body, mime='application/json; charset=utf-8'):
            self.send_response(code)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != '/':
                return self.respond(404, b'{}')
            self.respond(200, page, 'text/html; charset=utf-8')

        def do_POST(self):
            if self.path != '/chat':
                return self.respond(404, b'{}')
            if not secrets.compare_digest(self.headers.get('X-Manual-Token', '').encode(), token.encode()):
                return self.respond(403, b'{"error":"Refresh the tester and try again."}')
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 4096:
                    raise ValueError()
                data = json.loads(self.rfile.read(size))
                session, message = data['session'], data['message']
                if (not isinstance(session, str) or not 1 <= len(session) <= 80 or
                        not isinstance(message, str) or not 1 <= len(message.strip()) <= 400):
                    raise ValueError()
                # A separate fictional sender for each browser conversation.
                sender = '91' + str(int(hashlib.sha256(session.encode()).hexdigest(), 16) % 10**10).zfill(10)
                reply = bot.answer(sender, message.strip())
            except (ValueError, TypeError, KeyError):
                return self.respond(400, b'{"error":"Please send a message of 1 to 400 characters."}')
            except Exception:
                return self.respond(500, b'{"error":"The booking engine could not finish this request."}')
            self.respond(200, json.dumps({'reply': reply}).encode())

    server = HTTPServer(('127.0.0.1', 8781), Handler)
    print('Manual chatbot tester: http://127.0.0.1:8781/ (no WhatsApp delivery)', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
