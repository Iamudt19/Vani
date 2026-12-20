"""Run inside the isolated reception image; no host ports or real calls.

docker run --rm -v "$PWD:/source:ro" vani-reception-test \
    python3 /source/tests/asterisk_transfer_smoke.py
"""
import array
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave

sys.path.insert(0,'/source')
from scripts.phone import configure

reports=[]
errors=[]
calls=[]
mode='answer'
rtp_packets=0


class API(BaseHTTPRequestHandler):
    def do_POST(self):
        payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        reports.append(payload)
        self.send_response(200);self.end_headers();self.wfile.write(b'{}')
    def log_message(self,*args):pass


class Audio(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            def receive(size):
                data=b''
                while len(data)<size:
                    chunk=self.request.recv(size-len(data))
                    if not chunk:raise EOFError('Incomplete AudioSocket identifier')
                    data+=chunk
                return data
            header=receive(3)
            kind,size=struct.unpack('!BH',header)
            import uuid
            call_id=str(uuid.UUID(bytes=receive(size)))
            assert kind==1
            calls.append(call_id)
            for suffix in ('-summary.wav','-unavailable.wav'):
                with wave.open('/handoffs/'+call_id+suffix,'wb') as audio:
                    audio.setparams((1,2,8000,0,'NONE',''))
                    audio.writeframes(array.array('h',[1500,-1500]*2000).tobytes())
            Path('/handoffs/'+call_id+'.json').write_text(json.dumps(dict(session='sip-smoke',reference='H-1')))
            self.request.sendall(b'\0\0\0')
        except Exception as exc:errors.append(repr(exc))


def sip_endpoint(sock):
    """Minimal private SIP callee: answer, busy or ring without answering."""
    while True:
        try:data,peer=sock.recvfrom(65535)
        except OSError:return
        text=data.decode()
        first=text.split('\r\n',1)[0]
        headers={}
        for line in text.split('\r\n')[1:]:
            if ': ' in line:
                key,value=line.split(': ',1);headers.setdefault(key.lower(),[]).append(value)
        def reply(status,body=''):
            head='SIP/2.0 '+status+'\r\n'
            for key in ('via','from','to','call-id','cseq'):
                for value in headers.get(key,[]):
                    if key=='to' and ';tag=' not in value:value+=';tag=smoke'
                    head+=key+': '+value+'\r\n'
            head+='Contact: <sip:6002@127.0.0.1:5070>\r\n'
            if body:head+='Content-Type: application/sdp\r\n'
            sock.sendto((head+f'Content-Length: {len(body)}\r\n\r\n'+body).encode(),peer)
        if first.startswith('INVITE'):
            if mode=='busy':reply('486 Busy Here')
            elif mode=='noanswer':reply('180 Ringing')
            else:
                body=('v=0\r\no=test 1 1 IN IP4 127.0.0.1\r\ns=Reception\r\n'
                      'c=IN IP4 127.0.0.1\r\nt=0 0\r\nm=audio 25000 RTP/AVP 0\r\n'
                      'a=rtpmap:0 PCMU/8000\r\na=sendrecv\r\n')
                reply('200 OK',body)
        elif first.startswith(('BYE','CANCEL','OPTIONS')):reply('200 OK')


def receive_rtp(sock):
    global rtp_packets
    while True:
        try:sock.recvfrom(4096);rtp_packets+=1
        except OSError:return


def cli(value):
    return subprocess.run(['asterisk','-rx',value],capture_output=True,text=True,timeout=8)


def wait_for(predicate,seconds=10):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        if predicate():return
        time.sleep(.1)
    raise AssertionError('Timed out waiting for isolated transfer result')


def main():
    global mode
    with tempfile.TemporaryDirectory() as tmp:
        configure('127.0.0.1',runtime=Path(tmp))
        config=Path(tmp)/'asterisk'
        pjsip=(config/'pjsip.conf').read_text()
        pjsip=pjsip.replace('[6002]\ntype=aor\n','[6002]\ntype=aor\ncontact=sip:6002@127.0.0.1:5070\n')
        Path('/etc/asterisk/pjsip.conf').write_text(pjsip)
        extensions=(config/'extensions.conf').read_text().replace('bridge:9092','127.0.0.1:9092').replace(',25,rA(', ',1,rA(')
        Path('/etc/asterisk/extensions.conf').write_text(extensions)
        for name in ('modules.conf','manager.conf','http.conf','logger.conf','rtp.conf'):
            Path('/etc/asterisk',name).write_bytes(Path('/source/telephony/asterisk',name).read_bytes())
        os.environ['VANI_PHONE_API_URL']='http://127.0.0.1:8770'
        api=ThreadingHTTPServer(('127.0.0.1',8770),API)
        audio=socketserver.ThreadingTCPServer(('127.0.0.1',9092),Audio)
        sip=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);sip.bind(('127.0.0.1',5070))
        rtp=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);rtp.bind(('127.0.0.1',25000))
        for target,args in ((api.serve_forever,()),(audio.serve_forever,()),(sip_endpoint,(sip,)),(receive_rtp,(rtp,))):
            threading.Thread(target=target,args=args,daemon=True).start()
        log=open(Path(tmp)/'asterisk.log','w+')
        process=subprocess.Popen(['asterisk','-f'],stdout=log,stderr=log)
        try:
            wait_for(lambda:'Asterisk Ready.' in (Path(tmp)/'asterisk.log').read_text(),20)
            wait_for(lambda:'6002' in cli('pjsip show endpoints').stdout,20)
            wait_for(lambda:'AudioSocket' in cli('dialplan show 100@from-linphone').stdout,20)
            cli('core set verbose 3')
            for mode,expected in (('answer','Connected'),('busy','Busy'),('noanswer','No answer')):
                reports.clear();calls.clear()
                result=cli('channel originate Local/100@from-linphone application Wait 3')
                assert result.returncode==0,result.stdout
                wait_for(lambda:any(row['outcome']==expected for row in reports))
                wait_for(lambda:bool(calls) and not Path('/handoffs',calls[0]+'.json').exists())
                assert not errors,errors
                if mode=='answer':assert rtp_packets>5,'Staff received no summary RTP'
                print(f'Asterisk SIP transfer: {expected}; audio and marker cleanup passed',flush=True)
            log.flush();log.seek(0);text=log.read()
            for failure in ('error streaming file','Unable to execute','Failed to execute','invalid option'):
                assert failure not in text,text[-7000:]
        except Exception:
            print('Transfer reports:',reports,'Calls:',calls,'Errors:',errors)
            log.flush();log.seek(0);print(log.read()[-10000:])
            raise
        finally:
            cli('core stop now')
            process.wait(timeout=10)
            api.shutdown();audio.shutdown();sip.close();rtp.close();log.close()


if __name__=='__main__':main()
