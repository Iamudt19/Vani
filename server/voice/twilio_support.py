"""Safe, actionable Twilio errors without exposing credentials or phone numbers."""
import re


def error_message(code, *, voice=False, hindi=False):
    if code in (21608, 14111):
        en = 'Verify the destination in the same Twilio account, or upgrade with an approved compliance profile.'
        hi = 'इसी ट्विलियो खाते में नंबर सत्यापित करें, या स्वीकृत प्रोफ़ाइल के साथ खाता अपग्रेड करें।'
    elif code in (21215, 21408, 60605):
        en = 'Enable the destination country in Twilio Voice or Verify/Messaging Geo Permissions.'
        hi = 'ट्विलियो की संबंधित Geo Permissions में देश की अनुमति जाँचें।'
    elif code in (60203, 60202, 20429):
        en = 'Twilio rate limit reached. Wait before trying again.'
        hi = 'ट्विलियो की प्रयास सीमा पूरी हुई। कुछ देर बाद कोशिश करें।'
    elif code in (20003, 20005, 10001):
        en = 'Check the Twilio account credentials and account status on Render.'
        hi = 'Render पर ट्विलियो खाते की सेटिंग और स्थिति जाँचें।'
    elif code in (21211, 21214, 21614, 60006):
        en = 'Check the destination phone number and country code.'
        hi = 'फ़ोन नंबर और देश का कोड जाँचें।'
    elif code in (21606, 21607):
        en = 'Check that the Twilio sender belongs to this account and supports this service.'
        hi = 'जाँचें कि ट्विलियो का भेजने वाला नंबर इसी खाते का है और सेवा समर्थित है।'
    else:
        en = 'Check Twilio Monitor logs for the failed request and account permissions.'
        hi = 'ट्विलियो मॉनिटर लॉग और खाते की अनुमतियाँ जाँचें।'
    suffix = f' (Twilio {code})' if isinstance(code, int) else ''
    return (hi if hindi else en) + suffix


def call_number(value):
    raw = re.sub(r'[\s().-]', '', str(value or '').strip())
    if re.fullmatch(r'[6-9]\d{9}', raw):
        return '+91' + raw
    if re.fullmatch(r'\+[1-9]\d{7,14}', raw):
        return raw
    return None
