import threading, json, os, mimetypes, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import care, booking, services, desk, checkout, delivery
import storage, waitlist, reminders, front_call, public_api
from tts_runtime import SpeechRuntime, SpeechUnavailable
from dotenv import load_dotenv

root = Path(__file__).resolve().parent
load_dotenv(root.parents[1]/".env")
web = root.parents[1] / "web/call/dist"
public = bool(os.getenv('PORT') or os.getenv('RENDER'))
if os.getenv('VANI_DB'):
    care.db = Path(os.environ['VANI_DB'])
if public:
    public_api.validate_config()
demo_capacity_counts=None
if public and storage.backend() == 'mongodb':
    # Normal startup must not seed, migrate, create indexes or overwrite data.
    if not storage.database()['_vani_meta'].find_one({'_id':'migration:careplus'}):
        raise RuntimeError('Initialize the database with the explicit migration command first.')
    if public_api.workflow()=='booking' and 'durable_jobs' not in storage.database().list_collection_names():
        raise RuntimeError('Run scripts/upgrade_runtime.py before enabling public bookings.')
    if os.getenv('RENDER_EXTERNAL_HOSTNAME')=='vani-rfih.onrender.com':
        import demo_capacity
        demo_capacity.deploy(storage.database())
        with care.connect(readonly=True) as c:
            demo_capacity_counts=dict(doctors=c.select('doctors',['count(*)']).fetchone()[0],
                generalBeds=c.select('beds',['count(*)'],{'type':'General'}).fetchone()[0])
elif os.getenv('VANI_SKIP_STARTUP_SETUP') != '1':
    care.setup(); booking.setup(); desk.setup()
runtime = SpeechRuntime(root, public=public)
_response_cache = {}
_cache_lock = threading.Lock()


_swr_refreshing = set()
_DESK_TABLES = (
    'hospital', 'doctors', 'nurses', 'beds', 'patients', 'departments', 'services', 'appointments',
    'labs', 'ambulances', 'trips', 'bookings', 'desk_payments', 'desk_calls', 'desk_events',
    'desk_handoffs', 'reminder_inboxes', 'appointment_reminders', 'waitlist', 'waitlist_slots',
    'waitlist_alerts',
)
_RECORD_TABLES = _DESK_TABLES[:13]


def _match_doc(doc, where):
    if not where:
        return True
    for key, cond in where.items():
        if key == '$and':
            if not all(_match_doc(doc, sub) for sub in cond):
                return False
            continue
        if key == '$or':
            if not any(_match_doc(doc, sub) for sub in cond):
                return False
            continue
        val = doc.get(key)
        if not isinstance(cond, dict):
            if val != cond:
                return False
            continue
        for op, operand in cond.items():
            if op == '$eq':
                if val != operand:
                    return False
            elif op == '$ne':
                if val == operand:
                    return False
            elif op == '$in':
                if val not in operand:
                    return False
            elif op == '$nin':
                if val in operand:
                    return False
            elif op == '$lt':
                if val is None or operand is None or not (val < operand):
                    return False
            elif op == '$lte':
                if val is None or operand is None or not (val <= operand):
                    return False
            elif op == '$gt':
                if val is None or operand is None or not (val > operand):
                    return False
            elif op == '$gte':
                if val is None or operand is None or not (val >= operand):
                    return False
    return True


class _SnapshotStore:
    """In-memory read-only view populated via parallel MongoDB reads (1 pass)."""
    is_mongo = True
    readonly = True

    def __init__(self, tables):
        self._tables = tables

    def has_table(self, table):
        return table in self._tables

    def select(self, table, columns=None, where=None, order=(), limit=None):
        fields = storage.SCHEMA[table] if columns is None else columns
        docs = [d for d in self._tables.get(table, ()) if _match_doc(d, where)]
        if fields == ['count(*)']:
            return storage.Result([(len(docs),)], fields)
        if order:
            for col, direction in reversed(list(order)):
                rev = direction < 0
                non_null = [d for d in docs if d.get(col) is not None]
                nulls = [d for d in docs if d.get(col) is None]
                non_null.sort(key=lambda d, k=col: d[k], reverse=rev)
                docs = (non_null + nulls) if rev else (nulls + non_null)
        if limit is not None:
            docs = docs[:limit]
        return storage.Result([tuple(1 if f == '1' else d.get(f) for f in fields) for d in docs], fields)


def _fetch_snapshot(tables):
    db = storage.database()
    def fetch(name):
        docs = list(db[name].find({}, {'_id': 0}))
        docs.sort(key=lambda d: d.get('_order', 0))
        return name, docs
    with ThreadPoolExecutor(max_workers=8) as pool:
        return _SnapshotStore(dict(pool.map(fetch, tables)))


def _attach_live_previews(console_data):
    active=console_data.get('active_calls') or []
    if active:
        with _tx_lock:
            for item in active:
                msgs=_live_transcripts.get(item['session'])
                if msgs:
                    item['lastMessages']=list(msgs[-2:])
    return console_data


def _build_desk_payload(include_console=True):
    if storage.backend() == 'mongodb':
        snap = _fetch_snapshot(_DESK_TABLES if include_console else _RECORD_TABLES)
        data = booking.records(snap)
        if include_console:
            now = booking.stamp()
            timeline = booking.schedule(snap) + list(services.events(snap, now))
            reminders.reception(snap, timeline)
            data = dict(console=_attach_live_previews(desk.console(snap)), tables=data,
                        schedule=sorted(timeline, key=lambda r: r['arrival']),
                        now=now, waitlist=waitlist.snapshot(snap, do_sweep=False))
        return data
    with care.connect(readonly=True) as c:
        data = booking.records(c)
        if include_console:
            now = booking.stamp()
            timeline = booking.schedule(c) + list(services.events(c, now))
            reminders.reception(c, timeline)
            data = dict(console=_attach_live_previews(desk.console(c)), tables=data,
                        schedule=sorted(timeline, key=lambda r: r['arrival']),
                        now=now, waitlist=waitlist.snapshot(c, do_sweep=False))
        return data


def cached_json(key, ttl, builder, *, force=False):
    now = time.monotonic()
    if not force:
        with _cache_lock:
            entry = _response_cache.get(key)
            if entry:
                expires, value = entry
                if expires <= now and key not in _swr_refreshing:
                    _swr_refreshing.add(key)
                    def _refresh():
                        try:
                            fresh = builder()
                            with _cache_lock:
                                _response_cache[key] = (time.monotonic() + ttl, fresh)
                        except Exception:
                            pass
                        finally:
                            with _cache_lock:
                                _swr_refreshing.discard(key)
                    threading.Thread(target=_refresh, daemon=True).start()
                return value
    value = builder()
    with _cache_lock:
        _response_cache[key] = (time.monotonic() + ttl, value)
    return value


def clear_cache(*keys):
    with _cache_lock:
        targets = list(keys) if keys else list(_response_cache.keys())
        for key in targets:
            entry = _response_cache.get(key)
            if entry:
                # Mark stale (0) instead of deleting so callers get instant SWR reads!
                _response_cache[key] = (0.0, entry[1])


def ready():
    try:
        with care.connect(readonly=True) as c:
            c.select('hospital', ['detail'], limit=1).fetchone()
        return {'ready':True,'database':'available','tts':runtime.mode,
                'voiceConfigured':runtime.diagnostics()['configured'], **public_api.capabilities()}
    except Exception:
        return {'ready':False,'database':'unavailable','tts':runtime.mode}


import re as _top_re
_live_transcripts = {}
_tx_lock = threading.Lock()


def _mask_pii(text):
    if not isinstance(text, str):
        return ''
    # Mask 10-digit mobile numbers and 6-digit OTPs in the live monitor view.
    t = _top_re.sub(r'\b[6-9]\d{9}\b', '••••••••••', text)
    t = _top_re.sub(r'\b\d{6}\b', '••••••', t)
    return t[:260]


def record_live_event(sid, lang, result, caller_text=''):
    """Log privacy-safe metadata, sentiment radar & masked live chat preview."""
    if not sid or not isinstance(result, dict):
        return
    try:
        import sentiment
        tok = desk.token(sid)
        prefix = tok[:8]
        now = booking.stamp()
        reply_text = _mask_pii(str(result.get('reply') or ''))
        if result.get('step') == 'email-confirm':
            caller_text, reply_text = 'Email provided', 'Asked caller to confirm the spelling.'
        elif 'bookings' in result or result.get('service') == 'Lookup':
            caller_text = 'Booking lookup'
            if 'bookings' in result:
                reply_text = 'Verified booking lookup completed.'
        whisper_note = result.pop('_whisperNote', None)
        sentiment.observe(prefix, caller_text, result)
        with _tx_lock:
            buf = _live_transcripts.setdefault(prefix, [])
            if caller_text:
                buf.append({'at': now, 'role': 'caller', 'text': _mask_pii(caller_text)})
            if whisper_note:
                buf.append({'at': now, 'role': 'staff_whisper', 'text': f'Delivered whisper: {whisper_note}'})
            if reply_text:
                buf.append({'at': now, 'role': 'vani', 'text': reply_text,
                            'ref': result.get('booking') or result.get('linkReference') or result.get('paidReference') or ''})
            if len(buf) > 40:
                del buf[:-40]
        service = result.get('department') or result.get('service') or result.get('topic') or 'General'
        stage = result.get('step') or ('Staff request' if result.get('handoff') else 'Booking updated' if result.get('booking') else 'Answer')
        ref = result.get('booking') or result.get('linkReference') or result.get('paidReference') or result.get('handoff')
        source = result.get('source') or 'CarePlus'
        lat = int(result['responseMs']) if isinstance(result.get('responseMs'), (int, float)) else None
        def write(c):
            c.upsert('desk_calls', {'token': tok}, {'seen': now}, dict(started=now, ended=None))
            c.insert('desk_events', dict(
                id=None, token=tok, at=now, language=lang or 'en',
                service=str(service)[:40], stage=str(stage)[:40],
                source=str(source)[:32], reference=str(ref)[:40] if ref else None,
                latency=lat,
            ))
        care.transact(write, guards=[])
        clear_cache('/api/desk','/api/records','queue_count')
    except Exception:
        pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # No bearer sessions, request payloads or provider errors in access logs.

    def send(self,data,mime,status=200,headers=None):
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        origin=self.headers.get('Origin','')
        allowed=os.getenv('VANI_ALLOWED_ORIGINS','https://vani-sepia-five.vercel.app').split(',')
        if origin in [value.strip() for value in allowed]:
            self.send_header('Access-Control-Allow-Origin',origin)
            self.send_header('Vary','Origin')
        for name,value in (headers or {}).items():self.send_header(name,value)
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
        path=self.path.split('?')[0]
        if path in ('/', '/health'):
            self.send_response(200)
            self.end_headers()
        elif path=='/api/twilio/audio':
            from urllib.parse import parse_qs
            import gemini_live
            qs=parse_qs(self.path.split('?',1)[1] if '?' in self.path else '')
            clip_id=(qs.get('id') or [''])[0]
            wav=gemini_live.get_audio(clip_id) if clip_id else None
            if not wav:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type','audio/wav')
            self.send_header('Content-Length',str(len(wav)))
            self.end_headers()
        else:
            self.send_error(404)

    def do_OPTIONS(self):
        self.send(b'', 'text/plain', 204, {'Access-Control-Allow-Methods':'POST, GET, OPTIONS',
                                          'Access-Control-Allow-Headers':'Content-Type, Authorization'})

    def do_GET(self):
        path=self.path.split('?')[0]
        if path=='/health' or (public and path=='/'):
            return self.payload({'alive':True})
        if path=='/api/twilio/audio':
            from urllib.parse import parse_qs
            import gemini_live
            qs=parse_qs(self.path.split('?',1)[1] if '?' in self.path else '')
            clip_id=(qs.get('id') or [''])[0]
            wav=gemini_live.get_audio(clip_id) if clip_id else None
            if not wav:
                return self.send_error(404)
            return self.send(wav,'audio/wav')
        if path=='/ready':
            state=ready()
            if public:
                state.update(workflow=public_api.workflow(),capacityAtStart=demo_capacity_counts,revision=os.getenv('RENDER_GIT_COMMIT','')[:8])
            return self.payload(state,200 if state['ready'] else 503)
        if path=='/api/directory':
            def load_directory():
                with care.connect(readonly=True) as c:
                    keys=['Hospital','Location','OPD days','OPD hours','Visitors','Emergency']
                    rows=c.select('hospital',['detail','value'],{'detail':{'$in':keys}}).fetchall()
                    return dict(directory=dict(hospital=[['detail','value'],*rows]))
            return self.payload(cached_json('directory',30,load_directory))
        if public and path=='/api/queue-count' and not public_api.admin(self.headers):
            return self.payload({'count':0,'available':False})
        if public and not public_api.admin(self.headers):
            return self.payload({'error':'Staff authorization required.'},403)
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
            def load_storage():
                if storage.backend()=='mongodb':
                    db=storage.database()
                    with ThreadPoolExecutor(max_workers=8) as pool:
                        collections=list(pool.map(lambda n:dict(name=n,count=db[n].estimated_document_count()),storage.SCHEMA))
                else:
                    with care.connect(readonly=True) as c:
                        collections=[dict(name=name,count=c.select(name,['count(*)']).fetchone()[0])
                                     for name in storage.SCHEMA if c.has_table(name)]
                return dict(database=os.getenv('MONGODB_DATABASE','vani') if storage.backend()=='mongodb' else care.db.name,
                            collections=collections)
            return self.payload(cached_json('storage',15,load_storage))
        if path=='/api/evals':
            def load_evals():
                import call_judge
                report_path=root.parents[1]/'Aman'/'server'/'eval'/'reports'/'eval_report.json'
                data=json.loads(report_path.read_text(encoding='utf-8')) if report_path.is_file() else {'outcomes':[]}
                data['available']=report_path.is_file()
                try:
                    data['live_reviews']=call_judge.evaluate_recent()
                except Exception:
                    data['live_reviews']=[]
                return data
            try:
                return self.payload(cached_json('evals',30,load_evals))
            except (OSError,ValueError):
                return self.payload({'available':False,'outcomes':[],'live_reviews':[]},500)
        if path=='/api/qr':
            import io, qrcode, qrcode.image.svg
            base=os.getenv('VANI_ALLOWED_ORIGINS','https://vani-sepia-five.vercel.app').split(',')[0].strip().rstrip('/')
            target=base+'/phone'
            img=qrcode.make(target,image_factory=qrcode.image.svg.SvgPathImage,border=2)
            buf=io.BytesIO()
            img.save(buf)
            return self.send(buf.getvalue(),'image/svg+xml')
        if path=='/api/booking-form':
            from urllib.parse import parse_qs
            import booking_forms
            tok_q=(parse_qs(self.path.split('?',1)[1] if '?' in self.path else '').get('token') or [''])[0].strip()
            res=booking_forms.load_form(tok_q)
            return self.payload(res,200 if res.get('ok') else 400)
        if path=='/api/pay-order':
            from urllib.parse import parse_qs
            tok_q=(parse_qs(self.path.split('?',1)[1] if '?' in self.path else '').get('token') or [''])[0].strip()
            res=checkout.load_pay_page(tok_q)
            return self.payload(res,200 if res.get('ok') else 400)
        if path=='/api/checkin/qr':
            from urllib.parse import parse_qs
            import checkin
            tok_q=(parse_qs(self.path.split('?',1)[1] if '?' in self.path else '').get('token') or [''])[0].strip()
            if not checkin.verify_token(tok_q):
                return self.payload({'error':'Invalid or expired check-in pass.'},400)
            return self.send(checkin.qr_svg(checkin.checkin_url(tok_q)),'image/svg+xml')
        if path=='/api/call-detail':
            from urllib.parse import parse_qs
            prefix=(parse_qs(self.path.split('?',1)[1] if '?' in self.path else '').get('session') or [''])[0].strip()
            if not prefix or len(prefix)<4 or len(prefix)>32 or not prefix.isalnum():
                return self.payload({'error':'Invalid session id.'},400)
            def load_detail():
                with care.connect(readonly=True) as c:
                    call_row=next((r for r in c.select('desk_calls',['token','started','seen','ended'],order=[('seen',-1)],limit=200)
                                   if str(r[0]).startswith(prefix)),None)
                    if not call_row:
                        return None
                    tok,started,seen,ended=call_row
                    ev_cur=c.select('desk_events',['at','language','service','stage','source','reference','latency'],
                                    where={'token':tok},order=[('id',-1)],limit=50)
                    events=[dict(zip([col[0] for col in ev_cur.description],r)) for r in ev_cur]
                    ho_cur=c.select('desk_handoffs',['id','at','department','reason','priority','owner','status','summary','transfer'],
                                    where={'token':tok},order=[('id',-1)],limit=20)
                    handoffs=[dict(zip([col[0] for col in ho_cur.description],r)) for r in ho_cur]
                    pay_cur=c.select('desk_payments',['reference','amount','state','preference','booking_state','mode'],
                                     where={'token':tok},order=[('_order',-1)],limit=20)
                    payments=[dict(zip([col[0] for col in pay_cur.description],r)) for r in pay_cur]
                    now_s=booking.stamp()
                    is_live=(ended is None) and bool(seen and seen>now_s-75)
                    import sentiment, whisper
                    with _tx_lock:
                        messages=list(_live_transcripts.get(tok[:8],[]))
                    return dict(
                        session=tok[:8],
                        live=is_live,
                        started=started,
                        seen=seen,
                        ended=ended,
                        duration_s=max(1,int((ended or seen or started)-started)) if started else 0,
                        messages=messages,
                        sentiment=sentiment.snapshot(tok[:8]),
                        whisperPending=whisper.peek(tok[:8]),
                        events=list(reversed(events)),
                        handoffs=handoffs,
                        payments=payments,
                    )
            detail=load_detail()
            if not detail:
                return self.payload({'error':'Call not found.'},404)
            return self.payload(detail)
        if path=='/api/queue-count':
            def load_count():
                with care.connect(readonly=True) as c:
                    return dict(count=c.select('desk_handoffs', ['count(*)'], where={'status': {'$ne': 'Resolved'}}).fetchone()[0])
            return self.payload(cached_json('queue_count',10,load_count))
        if path in ('/api/records','/api/desk'):
            fresh='fresh=1' in (self.path.split('?',1)[1] if '?' in self.path else '')
            return self.payload(cached_json(path,15,lambda:_build_desk_payload(include_console=(path=='/api/desk')),force=fresh))
        file=(web/('index.html' if path=='/' else path.lstrip('/'))).resolve()
        if not file.is_relative_to(web) or not file.is_file():
            return self.send_error(404)
        self.send(file.read_bytes(),mimetypes.guess_type(file.name)[0] or 'application/octet-stream')

    def do_POST(self):
        if self.path.split('?')[0]=='/api/twilio/voice':
            from urllib.parse import parse_qs
            from xml.sax.saxutils import escape
            try:
                size=int(self.headers.get('Content-Length','0'))
                if not 0<=size<=32768:
                    return self.send_error(400)
                raw=self.rfile.read(size).decode('utf-8','replace')
                form={k:v[0] for k,v in parse_qs(raw,keep_blank_values=True).items()}
                call_sid=(form.get('CallSid') or '').strip()
                if not call_sid or len(call_sid)>80:
                    return self.send_error(400)
                sid='twilio-'+call_sid
                call_status=(form.get('CallStatus') or '').lower()
                if call_status in ('completed','canceled','failed','busy','no-answer'):
                    def _end_twilio(s=sid):
                        try:
                            import sentiment, gemini_live
                            desk.recover_dropped_call(s)
                            desk.call(s,'end')
                            booking.end(s)
                            gemini_live.clear_chat(s)
                            sentiment.clear(desk.token(s)[:8])
                            clear_cache('/api/desk','/api/records','queue_count')
                        except Exception:
                            pass
                    threading.Thread(target=_end_twilio,daemon=True).start()
                    return self.send(b'<Response/>','text/xml; charset=utf-8')
                speech=(form.get('SpeechResult') or '').strip()
                digits=(form.get('Digits') or '').strip()
                user_text=speech or digits
                base_url=os.getenv('RENDER_EXTERNAL_URL','https://vani-rfih.onrender.com').rstrip('/')
                hook_url=escape(base_url+'/api/twilio/voice')
                if user_text and user_text.lower().strip(' .!?') in ('bye','goodbye','hang up','end call'):
                    def _bye_twilio(s=sid):
                        try:
                            desk.call(s,'end')
                            booking.end(s)
                        except Exception:
                            pass
                    threading.Thread(target=_bye_twilio,daemon=True).start()
                    twiml='<?xml version="1.0" encoding="UTF-8"?><Response><Say voice="Polly.Aditi" language="en-IN"><prosody rate="fast">Thank you for calling CarePlus Hospital. Goodbye.</prosody></Say><Hangup/></Response>'
                    return self.send(twiml.encode('utf-8'),'text/xml; charset=utf-8')
                req_t0=time.monotonic()
                if not user_text:
                    def _start_twilio(s=sid):
                        try:
                            desk.call(s,'start')
                        except Exception:
                            pass
                    threading.Thread(target=_start_twilio,daemon=True).start()
                    reply='Hello, CarePlus Hospital Patna. Tell me what you want to book and any details you have.'
                else:
                    import gemini_live
                    t0=time.monotonic()
                    result=(gemini_live.converse_turn(sid,user_text,'en',timeout=5.0)
                            if gemini_live.configured()
                            else public_api.answer(sid,user_text,'','en',async_otp=True)) or {}
                    elapsed_ms=int((time.monotonic()-t0)*1000)
                    import logging
                    logging.info('twilio_turn ms=%d step=%s source=%s',elapsed_ms,result.get('step') or 'info',result.get('source') or '')
                    threading.Thread(target=record_live_event,args=(sid,'en',result,user_text),daemon=True).start()
                    reply=str(result.get('reply') or 'Sorry, I did not catch that. How can I help you?')
                    if result.get('handoff'):
                        reply+=' Our team has received your call summary.'
                import gemini_live
                safe_reply=escape(reply)
                # Use Vani's real HD voice (gemini-3.8-flash-lite-tts) via Twilio <Play>,
                # falling back gracefully to Polly.Aditi when synthesis fails or would
                # breach Twilio's 15-second HTTP webhook timeout.
                def _say_or_play(text_to_speak: str, xml_text: str) -> str:
                    budget = 10.5 - (time.monotonic() - req_t0)
                    if gemini_live.configured() and budget >= 2.0:
                        wav = gemini_live.synthesize_tts(text_to_speak, timeout=min(4.5, budget))
                        if wav:
                            cid = gemini_live.cache_audio(wav)
                            return f'<Play>{escape(base_url + "/api/twilio/audio?id=" + cid)}</Play>'
                    return f'<Say voice="Polly.Aditi" language="en-IN">{xml_text}</Say>'

                main_prompt = _say_or_play(reply, safe_reply)
                hints=('book a bed, general, private, ICU, emergency, doctor, Sharma, Singh, Verma, '
                       'Gupta, Kumar, Das, Mishra, blood test, CBC, RBC, MRI, X-ray, ECG, ultrasound, '
                       'yes, confirm, cancel, resend code, email form, email, payment link, payment status, '
                       'reception, REQ, VAN')
                twiml=(
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Response>'
                    f'<Gather input="speech dtmf" action="{hook_url}" method="POST" '
                    f'bargeIn="true" speechTimeout="auto" language="en-IN" timeout="20" hints="{hints}">'
                    f'{main_prompt}'
                    '</Gather>'
                    f'<Gather input="speech dtmf" action="{hook_url}" method="POST" '
                    f'bargeIn="true" speechTimeout="auto" language="en-IN" timeout="20" hints="{hints}">'
                    '<Say voice="Polly.Aditi" language="en-IN">Still here. How can I help?</Say>'
                    '</Gather>'
                    '<Say voice="Polly.Aditi" language="en-IN">Goodbye from CarePlus Hospital.</Say>'
                    '<Hangup/>'
                    '</Response>'
                ).encode('utf-8')
                return self.send(twiml,'text/xml; charset=utf-8')
            except Exception as exc:
                import logging
                logging.warning('Twilio voice webhook error (%s): %s',type(exc).__name__,str(exc)[:180])
                logging.exception('Twilio voice webhook traceback')
                fallback=(
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Response><Say>Sorry, CarePlus Hospital assistant is temporarily unavailable. Please try again shortly.</Say></Response>'
                ).encode('utf-8')
                return self.send(fallback,'text/xml; charset=utf-8')
        webhook=self.path=='/api/razorpay/webhook'
        patient_routes=('/api/session','/api/call','/api/end','/api/ask','/api/prefetch','/api/voice',
                        '/api/create-order','/api/verify-payment','/api/payment-status','/api/payment',
                        '/api/reminders','/api/reminders/respond','/api/notify','/api/twilio/call-me',
                        '/api/livekit/token','/api/gemini/live-session','/api/gemini/live-tool',
                        '/api/checkin','/api/booking-form/submit','/api/pay-order/verify')
        staff=public_api.admin(self.headers) if public else True
        if public and not webhook and self.path not in patient_routes and not staff:
            return self.payload({'error':'Staff authorization required.'},403)
        origin=self.headers.get('Origin','')
        allowed=[value.strip() for value in os.getenv('VANI_ALLOWED_ORIGINS','https://vani-sepia-five.vercel.app').split(',')]
        if public and origin and origin not in allowed and not webhook:
            return self.payload({'error':'Origin not permitted.'},403)
        if self.headers.get_content_type()!='application/json':
            return self.send_error(415)
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=(65536 if webhook else 8192):
                return self.send_error(400)
            raw=self.rfile.read(size)
            if webhook:
                try:
                    res=checkout.webhook(raw,self.headers.get('X-Razorpay-Signature',''),self.headers.get('X-Razorpay-Event-Id'))
                    clear_cache('/api/desk','/api/records','queue_count')
                    return self.payload(res,202)
                except checkout.RazorpayAuthError:return self.payload({'error':'Webhook is not configured.'},503)
                except PermissionError:return self.payload({'error':'Invalid webhook signature.'},401)
                except RuntimeError:return self.payload({'error':'Webhook is not configured.'},503)
            data=json.loads(raw)
            if not isinstance(data,dict):return self.send_error(400)
            if self.path=='/api/session':
                if not public_api.permit('new:'+self.client_address[0],count=30,seconds=60):
                    return self.payload({'error':'Too many sessions. Please wait.'},429)
                return self.payload(public_api.new_session(data.get('mailbox')))
            sid=data.get('session','')
            if not isinstance(sid,str) or len(sid)>80:return self.send_error(400)
            production=public and public_api.workflow()=='booking'
            if production and not staff and not public_api.valid_session(sid):
                return self.payload({'error':'Session expired. Start a new call.'},401)
            if public and not public_api.permit('turn:'+sid,count=60,seconds=60):
                return self.payload({'error':'Too many requests. Please wait.'},429)
            if public and not public_api.permit('ip:'+self.client_address[0],count=180,seconds=60):
                return self.payload({'error':'Too many requests. Please wait.'},429)
            if production and public_api.valid_session(sid):
                # Reminder mailboxes are derived from the authenticated session;
                # caller-supplied mailbox IDs never grant access to another inbox.
                import uuid
                mailbox=str(uuid.UUID(sid.split('.',1)[0]))
                data['mailbox']=mailbox
                data['reminderMailbox']=mailbox
            if public and not production and self.path in ('/api/payment','/api/create-order','/api/verify-payment','/api/payment-status','/api/reminders','/api/reminders/respond','/api/notify'):
                return self.payload({'error':'Bookings and payments are disabled in directory mode.'},403)
            opening = public and self.path == '/api/call' and data.get('greeting') is True
            if public and not opening and self.path in ('/api/call','/api/end'):
                if self.path=='/api/call' and production:
                    def _start_hb(s=sid):
                        try:
                            desk.call(s,'start')
                        except Exception:
                            pass
                    threading.Thread(target=_start_hb,daemon=True).start()
                if self.path=='/api/end':
                    front_call.end(sid)
                    if production:
                        import sentiment, gemini_live
                        desk.recover_dropped_call(sid)
                        booking.end(sid)
                        gemini_live.clear_chat(sid)
                        desk.call(sid,'end')
                        sentiment.clear(desk.token(sid)[:8])
                        clear_cache('/api/desk','/api/records','queue_count')
                return self.payload(dict(session=desk.token(sid)[:8],tts=runtime.mode,
                                         browserSpeechAllowed=runtime.browser_speech_allowed,
                                         **public_api.capabilities()))
            if self.path=='/api/gemini/live-session':
                import gemini_live
                if not gemini_live.configured():
                    return self.payload({'error':'GEMINI_API_KEY is not configured on Render.'},503)
                lang=str(data.get('lang') or 'en')
                if lang not in ('en','hi','hinglish'):lang='en'
                try:
                    issued=gemini_live.create_session(sid,lang)
                    if production and sid:
                        desk.call(sid,'start')
                    return self.payload(issued)
                except Exception as exc:
                    msg=str(exc) or 'HD voice session failed.'
                    status=429 if 'daily limit' in msg.lower() else 502
                    return self.payload({'error':msg},status)
            if self.path=='/api/gemini/live-tool':
                import gemini_live
                name=str(data.get('name') or '').strip()
                arguments=data.get('arguments') if isinstance(data.get('arguments'),dict) else {}
                lang=str(data.get('lang') or 'en')
                if lang not in ('en','hi','hinglish'):lang='en'
                if not name:
                    return self.payload({'error':'Missing tool name.'},400)
                try:
                    out=gemini_live.execute_tool(sid,name,arguments,lang=lang,mailbox=data.get('reminderMailbox'))
                    ui=out.get('ui') or {}
                    if production and sid and ui.get('reply'):
                        threading.Thread(target=record_live_event,args=(sid,lang,ui,str(arguments.get('message') or arguments.get('query') or name)),daemon=True).start()
                    if ui.get('booking') or ui.get('paidReference') or ui.get('receptionReference') or ui.get('handoff') or ui.get('link'):
                        clear_cache('/api/desk','/api/records','queue_count')
                    return self.payload(out)
                except Exception as exc:
                    return self.payload({'result':{'error':f'Tool error ({type(exc).__name__}).'}},500)
            if self.path=='/api/livekit/token':
                import livekit_token, uuid as _uuid
                if not livekit_token.configured():
                    return self.payload({'error':'LiveKit Cloud is not configured on Render.'},503)
                room=str(data.get('room') or ('vani-'+_uuid.uuid4().hex[:8]))
                identity=str(data.get('identity') or ('caller-'+_uuid.uuid4().hex[:6]))
                try:
                    issued=livekit_token.create_token(identity,room)
                    desk.call('lk-'+issued['room'],'start')
                    clear_cache('/api/desk')
                    return self.payload(issued)
                except Exception as exc:
                    return self.payload({'error':f'LiveKit token failed ({type(exc).__name__}).'},500)
            if self.path=='/api/twilio/call-me':
                import re as _re
                number=_re.sub(r'\D','',str(data.get('mobile') or ''))
                if _re.fullmatch(r'[6-9]\d{9}',number):
                    number='+91'+number
                elif _re.fullmatch(r'91[6-9]\d{9}',number):
                    number='+'+number
                else:
                    return self.payload({'error':'Enter a valid 10-digit Indian mobile number.'},400)
                if not all(os.getenv('TWILIO_'+k) for k in ('ACCOUNT_SID','AUTH_TOKEN','PHONE_NUMBER')):
                    return self.payload({'error':'Twilio Voice is not configured on Render.'},503)
                try:
                    from twilio.rest import Client
                    from twilio.http.http_client import TwilioHttpClient
                    base_url=os.getenv('RENDER_EXTERNAL_URL','https://vani-rfih.onrender.com').rstrip('/')
                    client=Client(os.environ['TWILIO_ACCOUNT_SID'],os.environ['TWILIO_AUTH_TOKEN'],
                                  http_client=TwilioHttpClient(timeout=8))
                    call=client.calls.create(
                        to=number,
                        from_=os.environ['TWILIO_PHONE_NUMBER'],
                        url=base_url+'/api/twilio/voice',
                        status_callback=base_url+'/api/twilio/voice',
                        status_callback_event=['completed'],
                    )
                    desk.call('twilio-'+call.sid,'start')
                    clear_cache('/api/desk')
                    return self.payload({'ok':True,'callSid':call.sid,'message':f'Calling {number} from Vani…'})
                except Exception as exc:
                    import logging
                    code=getattr(exc,'code',None)
                    msg=str(getattr(exc,'msg',None) or exc).strip().splitlines()[0][:160]
                    logging.warning('Twilio call-me failed code=%s status=%s msg=%s',
                                    code,getattr(exc,'status',None),msg)
                    known={
                        20003:'Twilio authentication failed (error 20003): check TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN on Render.',
                        21212:'Invalid TWILIO_PHONE_NUMBER (error 21212): check the From number format (+17372212163).',
                        21215:'Twilio Geo Permissions (error 21215): enable India (+91) under Voice → Settings → Geo permissions.',
                        21606:'TWILIO_PHONE_NUMBER is not owned by this Twilio account (error 21606).',
                        21608:'Twilio trial (error 21608): verify this mobile number under Verified Caller IDs in Twilio Console first.',
                        21219:'Twilio trial (error 21219): this destination number must be verified first.',
                        21408:'Twilio permission denied for this region (error 21408).',
                        573003:'Twilio trial (error 573003): TWILIO_PHONE_NUMBER is not assigned to this verified recipient. Check the assigned From number in Twilio Console.',
                    }
                    if code in known:
                        return self.payload({'error':known[code]},400)
                    return self.payload({'error':f'Could not place call (Twilio error {code or type(exc).__name__}): {msg}'},502)
            if self.path=='/api/notify':
                import notifications,payment_email
                ref,channel=data.get('reference'),data.get('channel')
                if data.get('consent') is not True or channel not in ('email','sms','whatsapp','both'):
                    return self.payload({'error':'Choose a channel and explicitly allow delivery.'},400)
                destination=data.get('destination')
                if channel in ('email','both') and not payment_email.address(destination or ''):
                    return self.payload({'error':'Enter a valid email address.'},400)
                if channel!='email':
                    try:
                        with care.connect(readonly=True) as c:
                            checkout.get(c,ref,desk.token(sid))
                            active=services.existing(c,ref,include_holds=True)
                            if not active or not delivery.verified(c,sid,active['mobile']):
                                return self.payload({'error':'Verify the booking mobile before requesting delivery.'},403)
                            if channel!='both':
                                destination=active['mobile']
                    except ValueError:
                        return self.payload({'error':'Payment not found for this booking.'},404)
                channel_name={'email':'Email','sms':'SMS','whatsapp':'WhatsApp','both':'Both'}[channel]
                try:
                    job=care.transact(lambda c: notifications.queue_link(c,ref,desk.token(sid),channel_name,destination),guards=[])
                except ValueError as exc:
                    return self.payload({'error':str(exc)},400)
                return self.payload({'queued':True,'job':job,'channels':['email','sms'] if channel=='both' else [channel],
                                     'message':'Delivery queued; not yet sent.'},202)
            if self.path in ('/api/reminders','/api/reminders/respond'):
                try:
                    if self.path=='/api/reminders':
                        return self.payload(reminders.inbox(data.get('mailbox')))
                    return self.payload(reminders.respond(data.get('mailbox'),data.get('id'),
                                                         data.get('action'),data.get('time')))
                except ValueError as exc:
                    return self.payload(dict(error=str(exc)),400)
            if self.path=='/api/manual':
                result_msg=desk.manual(data)
                care._STATIC_CACHE.pop('doctors',None)
                clear_cache('/api/desk','/api/records','queue_count')
                return self.payload(dict(message=result_msg))
            if self.path=='/api/waitlist':
                try:
                    w_res=waitlist.action(data)
                    clear_cache('/api/desk','/api/records','queue_count')
                    return self.payload(w_res)
                except ValueError as exc:
                    return self.payload(dict(ok=False,message=str(exc)),400)
            actions={'/api/create-order':'order','/api/verify-payment':'verify','/api/payment-status':'status'}
            if self.path in actions or self.path=='/api/payment':
                if self.path in actions:data['action']=actions[self.path]
                if production and data.get('action') not in ('order','verify','status','link','counter'):
                    return self.payload({'error':'Payment action not permitted.'},403)
                try:
                    pay_res=desk.payment(sid,data)
                    clear_cache('/api/desk','/api/records','queue_count')
                    return self.payload(pay_res)
                except checkout.RazorpayAuthError:return self.payload(dict(error='Payment authentication failed.'),401)
                except (KeyError,TypeError,ValueError):return self.payload(dict(error='Invalid payment details or signature.'),400)
                except Exception as exc:
                    auth=any(x in str(exc).lower() for x in ('authentication','unauthorized','401'))
                    return self.payload(dict(error='Payment provider unavailable.'),401 if auth else 500)
            if self.path=='/api/call' and not opening:
                desk.call(sid,'start')
                return self.payload(dict(session=desk.token(sid)[:8],bookingEnabled=True))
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
            if self.path=='/api/prefetch':
                q=str(data.get('question') or '')
                lang=data.get('lang','en')
                if lang not in ('en','hi','hinglish'):lang='en'
                return self.payload(public_api.prefetch(q,lang))
            if self.path=='/api/booking-form/submit':
                import booking_forms
                try:
                    res=booking_forms.submit_form(data.get('token',''),data)
                    clear_cache('/api/desk','/api/records','queue_count')
                    return self.payload(res)
                except ValueError as exc:
                    return self.payload({'ok':False,'error':str(exc)},400)
            if self.path=='/api/pay-order/verify':
                try:
                    res=checkout.verify_pay_page(data.get('token',''),data)
                    clear_cache('/api/desk','/api/records','queue_count')
                    return self.payload(res)
                except ValueError as exc:
                    return self.payload({'ok':False,'error':str(exc)},400)
            if self.path=='/api/whisper':
                import whisper
                sess_prefix=str(data.get('session') or '').strip()
                note=str(data.get('note') or '').strip()
                mode=str(data.get('mode') or 'prepend').strip()
                try:
                    queued=whisper.push(sess_prefix,note,mode)
                    with _tx_lock:
                        buf=_live_transcripts.setdefault(sess_prefix,[])
                        buf.append({'at':booking.stamp(),'role':'staff_whisper','text':f'Queued whisper ({queued["mode"]}): {queued["note"]}'})
                        if len(buf)>40:del buf[:-40]
                    return self.payload(queued)
                except ValueError as exc:
                    return self.payload({'error':str(exc)},400)
            if self.path=='/api/checkin':
                import checkin
                tok_in=str(data.get('token') or data.get('reference') or '').strip()
                res=checkin.redeem(tok_in,allow_raw_ref=bool(data.get('reference') and staff))
                if res.get('ok'):
                    clear_cache('/api/desk','/api/records','queue_count')
                return self.payload(res,200 if res.get('ok') else 400)
            if self.path=='/api/staff/delay':
                import notifications
                doc_id=str(data.get('doctor') or '').strip()
                mins=int(data.get('minutes') or 30)
                if not doc_id or not 5<=mins<=240:
                    return self.payload({'error':'Choose a doctor and delay (5–240 min).'},400)
                try:
                    info=care.transact(lambda c: notifications.queue_doctor_delay(c,doc_id,mins),guards=[])
                    return self.payload({'ok':True,**info,'message':f"Queued delay alert (+{mins} min) for {info['queued']} patient(s) of {info['doctor']}."})
                except ValueError as exc:
                    return self.payload({'error':str(exc)},400)
            if self.path=='/api/staff':
                if data.get('action')=='Send reminder':
                    result_msg=reminders.send_now(data['id'])
                else:
                    result_msg=booking.staff(data['action'],data['id'],data.get('time'))
                clear_cache('/api/desk','/api/records','queue_count')
                return self.payload(dict(message=result_msg))
            if self.path=='/api/ask':
                q=data['question']
                topic=data.get('topic','')
                if not isinstance(q,str) or not 0<len(q)<=400 or not isinstance(topic,str):
                    return self.send_error(400)
                lang=data.get('lang','en')
                if lang not in ('en','hi','hinglish'):return self.send_error(400)
                if public:
                    started=time.monotonic()
                    if public_api.private_question(q):
                        return self.payload(booking.result('Please contact reception for patient records.'))
                    answer=(public_api.answer(sid,q,topic,lang,data.get('reminderMailbox')) if production else
                            front_call.answer(sid,q) if lang=='en' else care.answer(q, readonly=True,public=True))
                    answer['responseMs']=round((time.monotonic()-started)*1000,2)
                    if answer.get('booking') or answer.get('paidReference') or answer.get('receptionReference') or answer.get('handoff') or answer.get('link'):
                        clear_cache('/api/desk','/api/records','queue_count')
                    if production and sid:
                        threading.Thread(target=record_live_event,args=(sid,answer.get('detectedLang',lang),answer,q),daemon=True).start()
                    return self.payload(answer)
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
                if sms and not public_api.sms_configured():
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
                if opening and production:desk.call(sid,'start')
                if opening and runtime.mode in ('browser','text'):
                    return self.payload(dict(session=desk.token(sid)[:8],reply=text,tts=runtime.mode,
                                             browserSpeechAllowed=runtime.browser_speech_allowed))
                try:
                    rendered=runtime.render(text,voice,speed,cache=data.get('mode')!='naive')
                except SpeechUnavailable as exc:
                    if opening:
                        return self.payload(dict(session=desk.token(sid)[:8],reply=text,tts='text',
                                                 browserSpeechAllowed=False,voiceError=str(exc)))
                    return self.payload(dict(error=str(exc),code=exc.code,tts=runtime.mode,
                                             browserSpeechAllowed=runtime.browser_speech_allowed),exc.status)
                return self.send(rendered.audio,'audio/wav',headers={'Server-Timing':rendered.server_timing})
            self.send_error(404)
        except (ValueError,TypeError,KeyError):
            self.send_error(400)
        except storage.TransactionRetryExhausted as exc:
            self.payload({'error':'Database busy. Check booking or payment status before retrying.',
                          'outcomeUnknown':exc.outcome_unknown},503)
        except Exception as error:
            import logging
            logging.error('Request failed route=%s type=%s',self.path if self.path in patient_routes else 'other',type(error).__name__)
            self.payload({'error':'A required service is temporarily unavailable. Please try again later.'},503)

def _warm_desk_cache():
    try:
        snap=_build_desk_payload(include_console=True)
        with _cache_lock:
            _response_cache['/api/desk']=(time.monotonic()+15,snap)
            _response_cache['/api/records']=(time.monotonic()+15,snap['tables'])
    except Exception:
        pass


if __name__=='__main__':
    threading.Thread(target=_warm_desk_cache,daemon=True).start()
    if not public:
        threading.Thread(target=reminders.watch,daemon=True).start()
        if checkout.enabled():threading.Thread(target=checkout.watch,daemon=True).start()
    elif public_api.workflow()=='booking' and os.getenv('VANI_INLINE_WORKER','true')=='true':
        threading.Thread(target=checkout.watch,daemon=True).start()
    host = '0.0.0.0' if public else '127.0.0.1'
    port = int(os.getenv('PORT') or os.getenv('VANI_PORT','8770'))
    print(f'Listening on {host}:{port}', flush=True)
    ThreadingHTTPServer((host,port),Handler).serve_forever()
