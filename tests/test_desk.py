import sys,tempfile,pathlib
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'server/voice'))
import booking,care,services,desk

with tempfile.TemporaryDirectory() as tmp:
    care.db=pathlib.Path(tmp)/'demo.sqlite'
    care.setup();booking.setup();desk.setup();desk.setup()
    sid='test-session'
    def turn(text):
        return desk.record(sid,'en',desk.route(sid,text,'en') or booking.turn(sid,text,''))
    assert turn('I want to book a private bed')['step']=='arrival'
    turn('now');turn('2 days')
    assert 'Unavailable' in desk.manual(dict(action='maintenance',bed='B09'))
    assert turn('Talk to a person')['step']=='name'
    assert turn('I have chest pain')['safety']
    assert 'Maintenance' in desk.manual(dict(action='maintenance',bed='B09'))
    assert 'Vacant' in desk.manual(dict(action='maintenance',bed='B09'))
    assert 'added' in desk.manual(dict(action='nurse',name='Test Nurse',department='General',shift='Morning'))
    assert 'updated' in desk.manual(dict(action='fee',doctor='D01',fee='750'))
    with care.connect() as c:
        t=services.next_slot(c,dict(service='Doctor',resource='D01'),booking.stamp())
        report=desk.console(c)
        assert report['live']==1 and len(report['handoffs'])==2 and len(report['reviews'])==1
        assert sid not in str(report)
    form=dict(action='appointment',doctor='D01',name='Example Patient',mobile='9876543210',time=services.local(t).strftime('%Y-%m-%dT%H:%M'))
    assert 'booked' in desk.manual(form)
    assert 'unavailable' in desk.manual(form)
    assert turn('Book appointment with Sharma')['step']=='time'
    turn('yes');turn('Test Caller')
    code=turn('9876543210')['otp']
    turn(code)
    r=turn('confirm')
    assert r['deposit']==500
    assert 'Simulated' in desk.payment(sid,dict(action='sandbox',reference=r['booking']))['message']
    desk.call(sid,'end')
    with care.connect() as c:
        assert not desk.console(c)['live']
        assert not c.execute('pragma foreign_key_check').fetchall()
    print('Desk checks passed')
