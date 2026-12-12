import io, wave, threading, json, os, mimetypes
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from functools import lru_cache
from kokoro_onnx import Kokoro
import care

root = Path(__file__).resolve().parent
web = root.parents[1] / "web/call/dist"
if os.getenv('VANI_DB'):
    care.db = Path(os.environ['VANI_DB'])
care.setup()
synth = Kokoro(str(root/'voice.onnx'), str(root/'voices.bin'))
lock = threading.Lock()


def speech(text, voice, speed):
    with lock:
        samples, rate = synth.create(text, voice=voice, speed=speed, lang='en-us')
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as out:
        out.setparams((1, 2, rate, 0, 'NONE', ''))
        out.writeframes((samples.clip(-1,1)*32767).astype('<i2').tobytes())
    return buf.getvalue()

cached_speech = lru_cache(maxsize=32)(speech)
class Handler(BaseHTTPRequestHandler):
    def send(self,data,mime):
        self.send_response(200)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(data)

    def payload(self,obj):
        self.send(json.dumps(obj).encode(),'application/json')

    def do_GET(self):
        path=self.path.split('?')[0]
        if path=='/api/records':
            with care.connect() as c:
                return self.payload(care.records(c))
        file=(web/('index.html' if path=='/' else path.lstrip('/'))).resolve()
        if not file.is_relative_to(web) or not file.is_file():
            return self.send_error(404)
        self.send(file.read_bytes(),mimetypes.guess_type(file.name)[0] or 'application/octet-stream')

    def do_POST(self):
        if self.headers.get_content_type()!='application/json':
            return self.send_error(415)
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=8192:
                return self.send_error(400)
            data=json.loads(self.rfile.read(size))
            if self.path=='/api/ask':
                q=data['question']
                topic=data.get('topic','')
                if not isinstance(q,str) or not 0<len(q)<=400 or not isinstance(topic,str):
                    return self.send_error(400)
                return self.payload(care.answer(q,topic))
            if self.path=='/api/voice':
                text,voice,speed=data['text'],data['voice'],data['speed']
                if voice not in ('af_heart','am_michael') or speed not in (.8,.9,1) or not isinstance(text,str) or not 0<len(text)<=600:
                    return self.send_error(400)
                render=speech if data.get('mode')=='naive' else cached_speech
                return self.send(render(text,voice,speed),'audio/wav')
            self.send_error(404)
        except (ValueError,TypeError,KeyError):
            self.send_error(400)

if __name__=='__main__':
    ThreadingHTTPServer(('127.0.0.1',int(os.getenv('VANI_PORT','8770'))),Handler).serve_forever()
