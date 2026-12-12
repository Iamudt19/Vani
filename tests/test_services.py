import pathlib,sys,tempfile
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'server/voice'))
import care,booking,services

def say(q,step=None,s='caller'):
    r=booking.turn(s,q,'')
    if step:assert r.get('step')==step,(q,r)
    return r

def verify(step='confirm',s='caller'):
    code=say('9876543210','otp',s)['otp']
    say('wrong','otp',s)
    return say(code,step,s)

def change(key,action):
    say(action+' booking','reference')
    say(key,'mobile')
    verify('time' if action=='reschedule' else 'confirm')

def cancel(key):
    change(key,'cancel')
    assert say('confirm')['booking']==key
    with care.connect() as c:assert not services.existing(c,key)

with tempfile.TemporaryDirectory() as tmp:
    care.db=pathlib.Path(tmp)/'test.sqlite'
    care.setup();booking.setup();booking.setup()
    for sid in ('caller','other'):
        say('Book an appointment','doctor',sid)
        say('heart specialist','time',sid)
        say('yes','name',sid)
        say('Test Caller','mobile',sid)
        verify(s=sid)
    key=say('confirm')['booking']
    assert 'No changes' in say('confirm',s='other')['reply']
    change(key,'reschedule')
    say('yes','confirm')
    assert say('confirm')['booking']==key
    cancel(key)
    assert 'cannot send' in say('I need an emergency ambulance')['reply']
    say('Book an ambulance','purpose')
    say('scheduled','pickup')
    say('Boring Road','destination')
    say('CarePlus Hospital','time')
    say('tomorrow at 10 AM','name')
    say('Test Rider','mobile')
    verify()
    trip=say('confirm')['booking']
    change(trip,'reschedule')
    say('tomorrow at 11 AM','confirm')
    assert say('confirm')['booking']==trip
    with care.connect() as c:
        assert services.existing(c,trip)['original']==booking.parse_arrival('tomorrow at 11 am')
        assert any(x['id']==trip for x in services.events(c,booking.stamp()))
    cancel(trip)
    say('book private bed','arrival')
    say('tomorrow at 9 am','days')
    say('2','name')
    say('Test Patient','age')
    say('18','mobile')
    verify()
    bed=say('confirm')['booking']
    change(bed,'reschedule')
    say('tomorrow at 11 am','confirm')
    say('confirm')
    with care.connect() as c:
        assert services.existing(c,bed)['original']==booking.parse_arrival('tomorrow at 11 am')
        assert not c.execute('pragma foreign_key_check').fetchall()
    cancel(bed)
    with care.connect() as c:
        original=services.existing(c,'A01')['original']
    assert 'Unavailable' in booking.staff('Reschedule','A01',services.local(original).strftime('%Y-%m-%dT%H:%M'))
    with care.connect() as c:
        assert services.existing(c,'A01')['original']==original
    print('All service flows passed')
