import sys, pathlib, tempfile
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'server/voice'))
import care,tempfile,shutil
with tempfile.TemporaryDirectory() as tmp:
    care.db=pathlib.Path(tmp)/'test.sqlite'; care.setup()
    def check(q,expected,prev=''):
        reply=care.answer(q,prev)['reply']
        print(q,reply)
        assert expected in reply
    check('How many doctors?','5 doctors')
    check('How many nurses are on the night shift?','2 nurses')
    check('When can I meet a heart specialist?','Sharma')
    check('When does the hospital close?','9 PM')
    check('Can I get a blood test at 7 in the evening?','6 PM')
    check('How much for MRI and X-ray?','5500')
    check('How much would a private room cost for three days?','9000')
    check('I have only ₹2,000. Can I afford a private room for one day?','exceeds')
    check('What percentage of beds are occupied?','50 percent')
    check('Who works on Friday?','4 doctors')
    check('And Sunday?','No matching','doctors')
    check('Reserve an ICU bed','number 7')
    check('Book an ICU bed','full')
    check('Make bed number two vacant','B02')
    check('How many patients?','4 patients')
    check('Book a general bed for me','number 2')
    check('Book an appointment with Dr. Sharma','A05')
    check('Cancel appointment A01','cancelled')
    check("Change Dr. Sharma's consultation fee to ₹900",'900')
    check('Add nurse Maya to ICU on night shift','Added')
    care.setup()
    with care.connect() as c:
        assert not c.execute('pragma foreign_key_check').fetchall()
        assert len(care.records(c)['nurses'])==8
