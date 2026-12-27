"""Concise-by-default wording without truncating facts, questions or safety advice.

Only approved equivalent phrases are compacted. Reviews and safety responses
can be longer; arbitrary sentence/token clipping could remove their meaning.
"""
import re

_SHORT_FORMS = {
    'That information is not available in our verified hospital data. Please contact reception for confirmation.':
        'That information is not available in our verified hospital data; please check with reception.',
    'I could not find verified information to answer that question. Please check with hospital reception before relying on a fee, payment requirement or policy.':
        'I cannot verify that information; please check with reception.',
    'I cannot diagnose symptoms or recommend treatment. Reception can help arrange a general physician visit. Would you like to book a doctor?':
        'Would you like reception to help arrange a doctor visit for your symptoms?',
    'No payment is needed to confirm. After booking, you can choose a payment link or pay at reception. Shall I confirm the booking?':
        'Shall I confirm your booking before you choose how to pay?',
    'Booking cancelled. No bed is held.': 'Your request is cancelled and the bed hold is released.',
    'Your session expired. Please start a new booking.': 'Your session expired; please start a new booking.',
    'I can help with hospital information and bookings. Could you rephrase that?':
        'Could you rephrase your hospital or booking question?',
    'Please say or dial just the 4-digit code from your email on the keypad, or say cancel.':
        'What is the 4-digit booking code from your email?',
    'Would you like to tell me the details on this call, or should I email you a booking form link?':
        'Would you prefer booking by voice or an emailed form?',
    'The email is used to deliver your booking form link. Providing an address here asks me to send that form. What email address would you like to use?':
        'What email address should receive your booking form link?',
    'I have noted those details. This email step sends a booking form link so you can complete the remaining details. What email address would you like to use?':
        'What email address should receive the form with your booking details?',
    'To receive the booking form by email, please say or type a complete email address, or say cancel to leave this form request. Providing an address here asks me to send the form; it does not confirm payment.':
        'What email address should receive the booking form link, or would you like to cancel?',
    'Could not send the form email right now. Would you like to continue on this call instead?':
        'The email could not be sent; would you like to continue by voice?',
    'Paused. Say resume when ready. The original time limit still applies.':
        'Paused until the original deadline; say resume when ready.',
}


def concise(text):
    text = re.sub(r'\s+', ' ', str(text)).strip()
    for original, shorter in _SHORT_FORMS.items():
        text = text.replace(original, shorter)
    text = re.sub(r'^(?:Sure!|Of course\.|Got it!)\s+', '', text)
    return text


def apply(result):
    if isinstance(result, dict) and isinstance(result.get('reply'), str):
        result = dict(result)
        if not result.get('safety'):
            result['reply'] = concise(result['reply'])
    return result
