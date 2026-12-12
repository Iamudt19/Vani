import pathlib,sys,tempfile,concurrent.futures
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'server/voice'))
import care,booking

def ask(s,q):
    return booking.turn(s,q,'')

def hold(s,kind='private',when='now'):
    assert ask(s,'I want to book a bed')['step']=='type'
    assert ask(s,kind)['step']=='arrival'
    assert ask(s,when)['step']=='days'
    return ask(s,'three days')

def confirm(s):
    assert ask(s,'What is the price of a general bed?')['step']=='name'
    assert ask(s,'A patient full name is Rahul Kumar')['step']=='age'
    assert ask(s,'35')['step']=='mobile'
    assert ask(s,'bad')['step']=='mobile'
    otp=ask(s,'9876543210')['otp']
    assert ask(s,'000000')['step']=='otp'
    assert ask(s,otp)['step']=='confirm'
    return ask(s,'yes confirm')['booking']

def status(key):
    with care.connect() as c:
        return next(b[4] for b in booking.beds(c) if b[0]==key)

with tempfile.TemporaryDirectory() as tmp:
    care.db=pathlib.Path(tmp)/'test.sqlite'
    care.setup(); booking.setup()
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        a,b=pool.map(hold,['one','two'])
    assert {a['step'],b['step']}=={'type','name'}
    assert status('B09')=='On Hold'
    booking.end('one');booking.end('two')
    assert status('B09')=='Vacant'
    hold('p')
    key=confirm('p')
    assert status('B09')=='Reserved'
    assert 'full' in ask('q','How many private beds are available?')['reply']
    assert 'Admitted' in booking.staff('Admit',key)
    assert status('B09')=='Occupied'
    booking.staff('Discharge','B09')
    assert status('B09')=='Cleaning'
    booking.staff('Cleaned','B09')
    assert status('B09')=='Vacant'
    hold('i','icu')
    key=confirm('i')
    assert status('B07')=='Pending approval'
    booking.staff('Admit',key)
    assert status('B07')=='Pending approval'
    booking.staff('Approve',key)
    assert status('B07')=='Reserved'
    ask('i','cancel booking '+key)
    code=ask('i','9876543210')['otp']
    assert ask('i',code)['step']=='confirm'
    assert ask('i','confirm')['booking']==key
    assert status('B07')=='Vacant'
    hold('f','private','tomorrow morning at 10')
    key=confirm('f')
    assert status('B09')=='Vacant'
    with care.connect() as c:
        row=next(r for r in booking.records(c)['beds'] if r[0]=='B09')
        assert row[4:6]==('Reserved','Vacant')
        assert c.execute('SELECT patient FROM bookings WHERE id=?',(key,)).fetchone()[0]=='Rahul Kumar'
    assert '5 beds are vacant' in ask('q','How many beds are vacant?')['reply']
    assert '5 beds are vacant' in ask('q','How many beds are vacant right now?')['reply']
    assert '4 beds are vacant' in ask('q','How many beds are vacant tomorrow at 10 AM?')['reply']
    assert 'B09' in ask('q','How many upcoming reservations?')['reply']
    with care.connect() as c:
        assert [r['id'] for r in booking.schedule(c)]==[key]
    assert hold('overlap')['step']=='type'
    assert 'Wait' in booking.staff('Admit',key)
    booking.staff('Cancel',key)
    hold('z')
    with care.connect() as c:
        c.execute('UPDATE bookings SET expires=0 WHERE status="On Hold"')
        c.execute('UPDATE booking_calls SET expires=0')
    assert 'expired' in ask('z','Rahul')['reply']
    assert status('B09')=='Vacant'
    print('Reservation checks passed')
