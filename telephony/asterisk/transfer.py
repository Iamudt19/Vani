#!/usr/bin/python3
"""Private AGI: fixed reception route, outcome reporting and ephemeral audio cleanup."""
import json
import os
from pathlib import Path
import re
import signal
import sys
import time
from urllib.request import Request, build_opener, ProxyHandler
import uuid


def command(value):
    print(value, flush=True)
    response=sys.stdin.readline()
    if not response.startswith('200 '):raise ValueError('AGI command failed')


def report(payload,outcome):
    body=json.dumps(dict(payload,outcome=outcome)).encode()
    url=os.getenv('VANI_PHONE_API_URL','http://host.docker.internal:8770').rstrip('/')
    request=Request(url+'/api/transfer',data=body,headers={'Content-Type':'application/json'})
    with build_opener(ProxyHandler({})).open(request,timeout=5) as response:
        if response.status!=200:raise ValueError('Transfer report failed')


def perform(action,call_id,dial_status='',directory=Path('/handoffs')):
    call_id=str(uuid.UUID(call_id))
    marker=directory/(call_id+'.json')
    audio_files=[directory/(call_id+'-summary.wav'),directory/(call_id+'-unavailable.wav')]
    accepted=directory/(call_id+'.accepted')
    files=[marker,directory/(call_id+'.json.tmp'),*audio_files,accepted]
    try:
        if not marker.is_file():return
        if marker.stat().st_size>512 or time.time()-marker.stat().st_mtime>1200:
            raise ValueError('Expired transfer')
        payload=json.loads(marker.read_text())
        if (set(payload)!={'session','reference'} or not isinstance(payload['session'],str)
                or not 0<len(payload['session'])<=80
                or not re.fullmatch(r'H-[0-9]+',str(payload['reference']))):
            raise ValueError('Invalid transfer')
        if action=='prepare':
            if not all(path.is_file() and path.stat().st_size>44 for path in audio_files):
                report(payload,'Failed')
                return
            command(f'SET VARIABLE VANI_SUMMARY "{directory}/{call_id}-summary"')
            command(f'SET VARIABLE VANI_UNAVAILABLE "{directory}/{call_id}-unavailable"')
            command('SET VARIABLE VANI_TRANSFER "1"')
        elif action=='accepted':
            accepted.touch()
            report(payload,'Connected')
        elif action in ('report','cleanup'):
            outcome={'ANSWER':'Connected' if accepted.exists() else 'Cancelled','NOANSWER':'No answer','BUSY':'Busy',
                     'CHANUNAVAIL':'Unavailable','CONGESTION':'Unavailable',
                     'CANCEL':'Cancelled','':'Cancelled'}.get(dial_status,'Failed')
            report(payload,outcome)
        else:raise ValueError('Invalid AGI action')
    finally:
        if action=='cleanup':
            for path in files:path.unlink(missing_ok=True)


def main():
    signal.signal(signal.SIGHUP,signal.SIG_IGN)
    # Read the AGI environment without logging caller identifiers.
    for line in sys.stdin:
        if not line.strip():break
    try:perform(*sys.argv[1:])
    except Exception:print('Vani transfer AGI could not complete its operation',file=sys.stderr)


if __name__=='__main__':main()
