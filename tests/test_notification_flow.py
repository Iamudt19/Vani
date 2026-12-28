"""Offline end-to-end test of opt-in, link and verified receipt."""
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'server/voice'))
import booking, care, checkout, desk, notifications, payment_email


def turn(text):
    return desk.record('call','en',desk.route('call',text,'en') or booking.turn('call',text,''))


with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,
        VANI_STORAGE='sqlite', GMAIL_ADDRESS='sender@example.org', GMAIL_APP_PASSWORD='fixture',
        RAZORPAY_KEY_ID='rzp_test_fixture', RAZORPAY_KEY_SECRET='fixture',
        WHATSAPP_ACCESS_TOKEN='fixture', WHATSAPP_PHONE_NUMBER_ID='123',
        WHATSAPP_PAYMENT_TEMPLATE='deposit', WHATSAPP_GRAPH_VERSION='v23.0'):
    care.db = Path(tmp)/'test.sqlite'
    care.setup()
    booking.setup()
    desk.setup()
    api = MagicMock()
    api.payment_link.create.return_value = {'id':'plink_test','short_url':'https://rzp.io/example'}
    with patch.object(checkout,'client',return_value=api), patch('requests.post') as meta, patch.object(payment_email,'transmit') as mail:
        meta.return_value.status_code = 200
        meta.return_value.json.return_value = {'messages':[{'id':'message'}]}
        for phrase in ('Book appointment with Sharma','yes','Demo Person','9876543210'):
            result = turn(phrase)
        turn(result['otp'])
        ref = turn('confirm')['booking']
        assert 'verified mobile' in turn('whatsapp')['reply']
        with patch.object(checkout.delivery,'verified',return_value=True):
            turn('whatsapp')
            turn('caller@example.org')
            assert not meta.called
            assert 'WhatsApp accepted' in turn('yes with feedback')['reply']
        assert meta.call_args.kwargs['json']['to']=='919876543210'
        notifications.poll()
        assert not mail.called
        desk.call('call','end')
        notifications.poll()
        assert mail.call_count==1 and 'rating' in mail.call_args.args[0].get_content()
        with care.connect() as c:
            c.update('desk_payments',{'state':'Test paid','payment_id':'pay_test','paid_at':123},{'reference':ref})
        notifications.poll()
        notifications.poll()
        assert mail.call_count==2
        receipt=mail.call_args.args[0]
        assert receipt['To']=='caller@example.org'
        receipt_plain=(receipt.get_body(preferencelist=('plain',)) or receipt).get_content()
        assert 'Sharma' in receipt_plain and 'IST' in receipt_plain
        print('Notification checks passed')

