import io, wave, threading, json, os, mimetypes
import subprocess, tempfile, time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from kokoro_onnx import Kokoro
import care, booking, services, desk, checkout, delivery
import storage, waitlist
import reminders
import front_call
import public_booking
from speech_queue import SpeechQueue, SpeechBusy, SpeechTimeout, SpeechFailed
from dotenv import load_dotenv

root = Path(__file__).resolve().parent
load_dotenv(root.parents[1]/".env")
web = root.parents[1] / "web/call/dist"
public = bool(os.getenv('PORT') or os.getenv('RENDER'))
if os.getenv('VANI_DB'):
    care.db = Path(os.environ['VANI_DB'])
if os.getenv('VANI_SKIP_STARTUP_SETUP') != '1':
    care.setup()
    booking.setup()
    desk.setup()
def load_speech_engine():
    model = str(root / 'voice.onnx')
    voices = str(root / 'voices.bin')
    if not public:
        return Kokoro(model, voices)
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.add_session_config_entry('session.intra_op.allow_spinning', '0')
    session = ort.InferenceSession(model, sess_options=options, providers=['CPUExecutionProvider'])
    return Kokoro.from_session(session, voices)


synth = load_speech_engine()
lock = threading.Lock()


def speech(text, voice, speed):
    if voice == 'kn_soumya' and public:
        voice = 'af_heart'
    if voice == 'kn_soumya':
        # Feed text through stdin, not command arguments or a persistent recording.
        with lock, tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'reply.wav'
            subprocess.run(['/usr/bin/say', '-v', 'Soumya', '-r', str(round(165 * speed)),
                            '-o', str(path), '--file-format=WAVE', '--data-format=LEI16@22050'],
                           input=text.encode('utf-8'), check=True, timeout=25)
            return path.read_bytes()
    with lock:
        if voice=='soft_warm':
            style=.55*synth.get_voice_style('af_nicole')+.45*synth.get_voice_style('af_bella')
        else: style=voice
        samples, rate = synth.create(text, voice=style, speed=speed, lang='hi' if voice.startswith('h') else 'en-us')
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as out:
        out.setparams((1, 2, rate, 0, 'NONE', ''))
        out.writeframes((samples.clip(-1,1)*32767).astype('<i2').tobytes())
    return buf.getvalue()

def report_speech(queue_seconds, synthesis_seconds):
    if public:
        print(f'Voice queue {queue_seconds:.2f}s, synthesis {synthesis_seconds:.2f}s', flush=True)


# Identical in-flight requests share one result. Native inference stays
# serialized to avoid unsafe concurrent use of the same ONNX session.
speech_queue = SpeechQueue(speech, report=report_speech)
class Handler(BaseHTTPRequestHandler):
    def send(self,data,mime,status=200):
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # The client cancelled while synthesis was in progress.

    def payload(self,obj,status=200):
        # /api/records is a map of table names to row arrays; metadata belongs
        # on wrapped responses so existing call clients can iterate every table.
        if isinstance(obj,dict) and self.path.split('?')[0]!='/api/records':
            obj=dict(obj,storage='MongoDB' if storage.backend()=='mongodb' else 'SQLite')
        self.send(json.dumps(obj).encode(),'application/json',status)

    def do_HEAD(self):
        if self.path in ('/', '/health'):
            self.send_response(200)
            self.end_headers()
        else:
            self.send_error(404)

    def do_GET(self):
        path=self.path.split('?')[0]
        if path=='/health' or (public and path=='/'):
            return self.payload({'ready':True})
        if public and path!='/api/queue-count':
            return self.send_error(404)
        if path=='/api/phone/state':
            from urllib.request import Request, build_opener, ProxyHandler
            try:
                with build_opener(ProxyHandler({})).open(Request('http://127.0.0.1:8772/api/monitor'),timeout=2) as response:
                    state=json.loads(response.read(256*1024))
                return self.payload(dict(state,available=True))
            except (OSError,ValueError):
                return self.payload(dict(active=False,available=False,transcripts=[]))
        if path=='/api/telephony':
            return self.payload(dict(channel='sip-demo',sms=False,payments=False,
                                     sampleRate=8000,extension='100',
                                     transfer='staff-summary-v1',receptionExtension='6002'))
        if path=='/api/storage':
            with care.connect() as c:
                collections=[dict(name=name,count=c.select(name,['count(*)']).fetchone()[0])
                             for name in storage.SCHEMA if c.has_table(name)]
            return self.payload(dict(database=os.getenv('MONGODB_DATABASE','vani') if storage.backend()=='mongodb' else care.db.name,
                                     collections=collections))
        if path=='/api/queue-count':
            with care.connect() as c:
                return self.payload(dict(count=c.select('desk_handoffs', ['count(*)'], where={'status': {'$ne': 'Resolved'}}).fetchone()[0]))
        if path in ('/api/records','/api/desk'):
            with care.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                booking.expire(c)
                data=booking.records(c)
                if path=='/api/desk':
                    now=booking.stamp()
                    timeline=booking.schedule(c)+list(services.events(c,now))
                    reminders.sync(c,now)
                    reminders.reception(c,timeline)
                    data=dict(console=desk.console(c),tables=data, schedule=sorted(timeline,key=lambda r:r['arrival']), now=now,
                              waitlist=waitlist.snapshot(c))
            return self.payload(data)
        file=(web/('index.html' if path=='/' else path.lstrip('/'))).resolve()
        if not file.is_relative_to(web) or not file.is_file():
            return self.send_error(404)
        self.send(file.read_bytes(),mimetypes.guess_type(file.name)[0] or 'application/octet-stream')

    def do_POST(self):
        if public and self.path not in ('/api/call','/api/end','/api/ask','/api/voice','/api/create-order','/api/verify-payment','/api/payment-status'):
            return self.send_error(404)
        if self.headers.get_content_type()!='application/json':
            return self.send_error(415)
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=8192:
                return self.send_error(400)
            data=json.loads(self.rfile.read(size))
            if not isinstance(data,dict):return self.send_error(400)
            sid=data.get('session','')
            if not isinstance(sid,str) or len(sid)>80:return self.send_error(400)
            opening = public and self.path == '/api/call' and data.get('greeting') is True
            if public and not opening and self.path in ('/api/call','/api/end'):
                if self.path=='/api/end':
                    front_call.end(sid)
                    owner=public_booking.owner(sid)
                    if owner:
                        booking.end(owner)
                        desk.call(owner,'end')
                return self.payload(dict(session=desk.token(sid)[:8]))
            if self.path in ('/api/reminders','/api/reminders/respond'):
                try:
                    if self.path=='/api/reminders':
                        return self.payload(reminders.inbox(data.get('mailbox')))
                    return self.payload(reminders.respond(data.get('mailbox'),data.get('id'),
                                                         data.get('action'),data.get('time')))
                except ValueError as exc:
                    return self.payload(dict(error=str(exc)),400)
            if self.path=='/api/manual':
                return self.payload(dict(message=desk.manual(data)))
            if self.path=='/api/waitlist':
                try:
                    return self.payload(waitlist.action(data))
                except ValueError as exc:
                    return self.payload(dict(ok=False,message=str(exc)),400)
            actions={'/api/create-order':'order','/api/verify-payment':'verify','/api/payment-status':'status'}
            if self.path in actions or self.path=='/api/payment':
                if public:
                    sid=public_booking.owner(sid)
                    if not sid:return self.send_error(400)
                if self.path in actions:data['action']=actions[self.path]
                try:return self.payload(desk.payment(sid,data))
                except checkout.RazorpayAuthError:return self.payload(dict(error='Payment authentication failed.'),401)
                except (KeyError,TypeError,ValueError):return self.payload(dict(error='Invalid payment details or signature.'),400)
                except Exception as exc:
                    auth=any(x in str(exc).lower() for x in ('authentication','unauthorized','401'))
                    return self.payload(dict(error='Payment provider unavailable.'),401 if auth else 500)
            if self.path=='/api/call' and not opening:
                desk.call(sid,'start')
                return self.payload(dict(session=desk.token(sid)[:8]))
            if self.path=='/api/transfer':
                desk.transfer_outcome(sid,data['reference'],data['outcome'])
                return self.payload({})
            if self.path=='/api/timing':
                with care.connect() as c:
                    c.update('desk_events', {'latency': int(data['ms'])}, {'$and': [{'$and': [{'id': {'$eq': data['event']}}, {'token': {'$eq': desk.token(sid)}}]}, {'latency': {'$eq': None}}]})
                return self.payload({})
            if self.path=='/api/end':
                desk.call(sid,'end')
                booking.end(sid)
                return self.payload({})
            if self.path=='/api/staff':
                if data.get('action')=='Send reminder':
                    return self.payload(dict(message=reminders.send_now(data['id'])))
                return self.payload(dict(message=booking.staff(data['action'],data['id'],data.get('time'))))
            if self.path=='/api/ask':
                q=data['question']
                topic=data.get('topic','')
                if not isinstance(q,str) or not 0<len(q)<=400 or not isinstance(topic,str):
                    return self.send_error(400)
                lang=data.get('lang','en')
                if lang not in ('en','hi','hinglish'):return self.send_error(400)
                if public:
                    return self.payload(public_booking.answer(sid,q,topic,lang))
                inbox_id=data.get('reminderMailbox')
                if inbox_id is not None:reminders.mailbox(inbox_id)
                telephone=data.get('channel')=='sip-demo'
                # An already-open demo tab can opt in without losing its hold.
                upgrade=q.strip().lower().rstrip('.!')=='send real sms' and bool(sid) and not telephone
                if upgrade:
                    with care.connect() as c:
                        row=c.select('booking_calls', ['state'], where={'$and': [{'session': {'$eq': sid}}, {'expires': {'$gt': booking.stamp()}}]}).fetchone()
                    if not row or json.loads(row[0])['step']!='otp':
                        return self.payload(booking.result('Use this command at the verification code step.'))
                    q='resend code'
                sms=delivery.bind(sid,False if telephone else upgrade or data.get('sms') is True)
                if telephone and sms:
                    return self.payload(booking.result('Start a new telephone demo call. SMS is disabled for this channel.'))
                if sms and not all(os.getenv('TWILIO_'+key) for key in ('ACCOUNT_SID','AUTH_TOKEN','PHONE_NUMBER')):
                    return self.payload(booking.result('SMS is unavailable. Start a new demo call.'))
                r=desk.route(sid,q,lang,payments=not telephone,
                             live_transfer=telephone and data.get('transfer') is True)
                if not r:
                    r=booking.turn(sid,q,topic,lang)
                    if sms:delivery.notify(sid,r,lang)
                if sms:r.pop('otp',None)
                if r.get('booking') and inbox_id and not telephone:
                    reminders.subscribe(inbox_id,r['booking'])
                if r.get('step')=='otp':
                    with care.connect() as c:
                        row=c.select('booking_calls', ['state'], where={'session': {'$eq': sid}}).fetchone()
                    if row:r['mobileSuffix']=json.loads(row[0]).get('mobile','')[-4:]
                r['smsEnabled']=sms
                return self.payload(desk.record(sid,lang,r,payments=not telephone))
            if self.path=='/api/voice' or opening:
                text,voice,speed=data['text'],data['voice'],data['speed']
                if voice not in ('kn_soumya','af_heart','am_michael','hf_alpha','hm_omega','soft_warm','af_nicole','af_bella','af_sarah') or speed not in (.8,.85,.9,1) or not isinstance(text,str) or not 0<len(text)<=600:
                    return self.send_error(400)
                try:
                    audio=speech_queue.render(text,voice,speed,cache=data.get('mode')!='naive')
                except SpeechBusy:
                    return self.payload(dict(error='Voice is busy. Please retry or use text.'),503)
                except SpeechTimeout:
                    return self.payload(dict(error='Voice timed out. Please retry or use text.'),504)
                except SpeechFailed:
                    return self.payload(dict(error='Voice is unavailable. Please use text.'),503)
                return self.send(audio,'audio/wav')
            self.send_error(404)
        except (ValueError,TypeError,KeyError):
            self.send_error(400)

if __name__=='__main__':
    if not public:
        threading.Thread(target=reminders.watch,daemon=True).start()
    if checkout.enabled():threading.Thread(target=checkout.watch,daemon=True).start()
    host = '0.0.0.0' if public else '127.0.0.1'
    port = int(os.getenv('PORT') or os.getenv('VANI_PORT','8770'))
    print(f'Listening on {host}:{port}', flush=True)
    ThreadingHTTPServer((host,port),Handler).serve_forever()
