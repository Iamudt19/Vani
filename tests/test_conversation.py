"""Replay the caller's detours on a fresh database, including an overlapping stay."""
import pathlib
import sys
import tempfile

sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'server/voice'))
import booking, care, desk

with tempfile.TemporaryDirectory() as tmp:
    care.db=pathlib.Path(tmp)/'demo.sqlite'
    care.setup()
    booking.setup()
    desk.setup()
    topics={}
    def say(q,step=None,sid='caller',lang='en'):
        reply=desk.route(sid,q,lang) or booking.turn(sid,q,topics.get(sid,''),lang)
        topics[sid]=reply['topic']
        if step:assert reply.get('step')==step,(q,reply)
        return reply

    for sid in ('first','second'):
        say('book a general bed','arrival',sid)
        say('tomorrow at 10 AM','days',sid)
        say('two days','name',sid)
    assert 'CarePlus Hospital' in say('hello which hospital I am talking')['reply']
    say('can I book a bed in your hospital','type')
    assert 'misheard' in say('kushvaha voice introduction','type')['reply']
    say('general','arrival')
    assert 'misheard' in say('are voice introduction','arrival')['reply']
    say('I will come tomorrow at 10:00 a.m.','days')
    assert 'overlapping' in say('two days','type')['reply']
    assert 'Yes' in say('can I book','type')['reply']
    assert not say('can I book ambulance now','purpose').get('safety')
    say('Book an appointment','doctor')
    say('interrupt wala gana','doctor')
    for q in ['how many beds are there vacant','how many beds are vacant now']:
        assert '5 beds are vacant' in say(q,'doctor')['reply']
    say('yes','doctor')
    say('heart specialist','time')
    say('pause','time')
    say('resume','time')
    say('yes','name')
    say('how many doctors are there','name')
    say('yes','name')
    say('Test Caller','mobile')
    code=say('9876543210','otp')['otp']
    say('how many nurses','otp')
    say(code,'confirm')
    say('how many beds are vacant','confirm')
    assert 'booking' not in say('yes','confirm')
    say('actually change my name to Demo Caller','mobile')
    code=say('9876543210','otp')['otp']
    assert 'Demo Caller' in say(code,'confirm')['reply']
    assert say('confirm')['booking']
    say('book a private bed','arrival')
    say('tomorrow at 11 am','days')
    say('two days','name')
    say('actually make it three days','name')
    say('book ambulance now','name')
    say('no','name')
    say('book ambulance now','name')
    say('yes','purpose')
    assert say('emergency')['safety']
    assert say('I have chest pain')['safety']
    say('book appointment','doctor')
    say('actually forget that book an ambulance for tomorrow','pickup')
    say('Boring Road','destination')
    say('CarePlus Hospital','time')
    say('10 am','name')
    say('cancel')
    for lang,q in [('hi','कितने बेड खाली हैं'),('hinglish','kitne bed khali hain')]:
        say('book appointment','doctor',lang,lang)
        assert 'खाली' in say(q,'doctor',lang,lang)['reply']
        say('हाँ','doctor',lang,lang)
        say('डॉक्टर शर्मा','time',lang,lang)
    say('book a bed','type','correct')
    say('general','arrival','correct')
    say('actually private instead','arrival','correct')
    say('tomorrow at 10 am','days','correct')
    say('actually tomorrow at 11 am','days','correct')
    assert 'B09' in say('2 days','name','correct')['reply']
    assert 'vacant' in say('Is there capacity for another inpatient?','name','correct')['reply']
    say('cancel',sid='correct')

    assert 'CarePlus Hospital' in say('Who did I just call?')['reply']
    assert say('emergency ambulance')['safety']
    assert not say('book a non-emergency ambulance','pickup').get('safety')
    print('Conversation checks passed')
