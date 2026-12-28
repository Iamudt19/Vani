"""Refresh reviewed directory wording from the loopback V8 service using synthetic facts."""
import http.client
import json
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / 'server/voice/v8_phrases.json'
DOCTORS = [('Sharma',9,13,800), ('Verma',14,18,1000), ('Singh',8,13,500),
           ('Gupta',14,19,600), ('Kumar',10,13,700)]


def generate(path, data):
    client = http.client.HTTPConnection('127.0.0.1', 8788, timeout=105)
    try:
        client.request('POST', path, json.dumps(data), {'Content-Type':'application/json'})
        response = client.getresponse()
        if response.status != 200:
            raise RuntimeError(f'V8 returned HTTP {response.status}')
        return json.loads(response.read(1024))['reply']
    finally:
        client.close()


def build():
    phrases = {}
    for lang in ('en','hi'):
        for name,start,end,fee in DOCTORS:
            doctor = 'Dr. '+name
            for i in [None,*range(start*2,end*2)]:
                payload = dict(name=doctor,lang=lang)
                if i is None:
                    key = fee
                    payload['fee'] = fee
                    approved = (f'{doctor} की फीस {fee} रुपये है।' if lang=='hi'
                                else f'The fee for {doctor} is {fee} rupees.')
                else:
                    key = f'{i//2:02}:{30*(i%2):02}'
                    payload['times'] = [key]
                    approved = (f'{doctor} के लिए {key} बजे का समय है।' if lang=='hi'
                                else f'{doctor} is available at {key}.')
                value = generate('/fee' if i is None else '/slots', payload)
                if value == approved:
                    phrases[f'{lang}|{name}|{key}'] = value
    return phrases


if __name__ == '__main__':
    phrases = build()
    if not phrases:
        raise RuntimeError('No approved V8 responses')
    TARGET.write_text(json.dumps(phrases,ensure_ascii=False,indent=2)+'\n', encoding='utf8')
    print('Approved responses',len(phrases))
