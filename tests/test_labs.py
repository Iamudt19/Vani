import pathlib,sys,tempfile
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'server/voice'))
import care,booking,services

with tempfile.TemporaryDirectory() as tmp:
    care.db=pathlib.Path(tmp)/'test.sqlite'
    care.setup();booking.setup();booking.setup()

    def ask(q,step='',lang='hi',sid='hindi'):
        r=booking.turn(sid,q,'',lang)
        print(r['reply'])
        if step:assert r.get('step')==step,(q,r)
        return r
    ask('मुझे लैब टेस्ट बुक करना है','test')
    ask('सीबीसी','time')
    ask('कल सुबह दस बजे','name')
    ask('मेरा नाम रोहित कुमार है','mobile')
    otp=ask('९८७६५४३२१०','otp')['otp']
    ask(otp,'confirm')
    ref=ask('हाँ')['booking']
    assert ref=='LAB-1001'
    with care.connect() as c:
        assert services.existing(c,ref)['original']==booking.parse_arrival('tomorrow at 10 am')
        assert any(e['id']==ref for e in services.events(c,booking.stamp()))
    ask('Mujhe kal subah 10 baje blood test book karna hai','time','hinglish')
    ask('kal subah 11 baje','name','hinglish')
    ask('Rohit Kumar','mobile','hinglish')
    code=ask('9876543210','otp')['otp']
    ask(code,'confirm')
    key=ask('haan',lang='hinglish')['booking']
    def stafftime(h):
        return services.local(booking.parse_arrival(f'tomorrow at {h} am')).strftime('%Y-%m-%dT%H:%M')
    assert 'Unavailable' in booking.staff('Reschedule',key,stafftime(10))
    assert 'moved' in booking.staff('Reschedule',key,stafftime(9))
    assert 'cancelled' in booking.staff('Cancel',key)
    ask('Reschedule lab booking LAB-1001','mobile','en')
    code=ask('9876543210','otp')['otp']
    ask(code,'time')
    ask('tomorrow at 9 pm','time','en')
    ask('tomorrow at 9 am','confirm','en')
    assert ask('confirm',lang='en')['booking']==ref
    ask('LAB 1001 रद्द कर दो','mobile')
    code=ask('9876543210','otp')['otp']
    ask(code,'confirm')
    assert ask('हाँ')['booking']==ref
    with care.connect() as c:
        assert not services.existing(c,ref)
        assert not c.execute('pragma foreign_key_check').fetchall()
    ask('कितने बेड खाली हैं')
    ask('मुझे डॉक्टर शर्मा से मिलना है','time')
