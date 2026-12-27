"""Call-local conversation repairs. Never pass a repair answer to booking confirmation."""
import re


def local(lang, en, hi, kn):
    return kn if lang == 'kn' else hi if lang in ('hi', 'hinglish') else en


def greeting(lang):
    return local(lang, "Hi, you've reached CarePlus. I'm Vani, the AI receptionist for this demo. How can I help?",
                 "नमस्ते, केयर प्लस में आपका स्वागत है। मैं वाणी हूँ, इस डेमो की एआई रिसेप्शनिस्ट। बताइए, कैसे मदद करूँ?",
                 "ನಮಸ್ಕಾರ, ಕೇರ್ ಪ್ಲಸ್‌ಗೆ ಸ್ವಾಗತ. ನಾನು ವಾಣಿ, ಈ ಡೆಮೊದ ಎಐ ಸಹಾಯಕಿ. ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?")


YES = {'yes', 'yes please', 'yes cancel', 'yes cancel it', 'yeah', 'हाँ', 'हां', 'जी हाँ', 'ಹೌದು', 'ಸರಿ'}
NO = {'no', 'no thanks', 'no continue', 'continue', "don't cancel", 'do not cancel', 'नहीं', 'नही', 'मत करो', 'ಬೇಡ', 'ಇಲ್ಲ'}
STOP = {'cancel', 'cancel it', 'cancel this', 'stop', 'stop booking', 'never mind', 'nevermind',
        'रद्द', 'रद करो', 'रद', 'रद्द करो', 'रद्द कर दो', 'कैंसिल', 'कैंसल', 'कैंसल करो', 'कैंसिल कर दो', 'रुको',
        'ರದ್ದು', 'ರದ್ದು ಮಾಡು', 'ರದ್ದು ಮಾಡಿ', 'ರದ್ದುಮಾಡಿ', 'ಕ್ಯಾನ್ಸಲ್', 'ಕ್ಯಾನ್ಸಲ್ ಮಾಡಿ', 'ನಿಲ್ಲಿಸಿ'}
MISHEARD = {'pencil', 'tensile', 'sil', 'sill', 'can feel', 'can sell', 'cancel please', 'can cell', 'can sail', 'cansel', 'cancelled', 'council', 'पेंसिल', 'ಪೆನ್ಸಿಲ್'}
REPAIR = {
    'cancel': ("Did you mean stop this request? Say yes to stop, or no to continue.",
               "क्या आप यह प्रक्रिया रोकना चाहते हैं? रोकने के लिए हाँ, जारी रखने के लिए नहीं कहें।",
               "ಈ ವಿನಂತಿಯನ್ನು ನಿಲ್ಲಿಸಬೇಕೇ? ನಿಲ್ಲಿಸಲು ಹೌದು, ಮುಂದುವರಿಸಲು ಇಲ್ಲ ಎಂದು ಹೇಳಿ."),
    'heart specialist': ("Did you mean a heart specialist?", "क्या आप दिल के डॉक्टर से मिलना चाहते हैं?", "ನೀವು ಹೃದಯ ತಜ್ಞರನ್ನು ಕೇಳುತ್ತಿದ್ದೀರಾ?"),
    'scheduled': ("Do you mean a scheduled pickup? This demo can't send an ambulance. For an emergency, contact local emergency services now.",
                  "क्या आप पहले से पिकअप तय करना चाहते हैं? यह डेमो एम्बुलेंस नहीं भेज सकता। आपात स्थिति में तुरंत स्थानीय आपात सेवा से संपर्क करें।",
                  "ಮುಂಚಿತವಾಗಿ ಪಿಕಪ್ ನಿಗದಿಪಡಿಸಬೇಕೇ? ಈ ಡೆಮೊ ಆಂಬುಲೆನ್ಸ್ ಕಳುಹಿಸುವುದಿಲ್ಲ. ತುರ್ತು ಪರಿಸ್ಥಿತಿಯಲ್ಲಿ ತಕ್ಷಣ ಸ್ಥಳೀಯ ತುರ್ತು ಸೇವೆಗೆ ಕರೆ ಮಾಡಿ."),
}


def interpret(call, text, spoken):
    """Return (backend question, direct response). Keep the original transcript intact."""
    lang, step = call['lang'], call['step']
    q = ' '.join(text.casefold().strip(' .?!।,').split())
    q = re.sub(r'^(?:(?:okay|ok|please|actually|um|uh)[, ]+)+', '', q)
    q = re.sub(r'[, ]+please$', '', q)
    pending = call.pop('repair', None)
    if pending:
        if q in YES:
            return pending, None
        if q in NO:
            return None, call['prompt']
        # A second unclear answer must not confirm a pending transaction.
        if q in ('confirm', 'okay', 'ok', 'sure', 'yes confirm'):
            call['repair'] = pending
            return None, local(lang, *REPAIR[pending])
    if q in STOP or (step and q in {'cancel the request','cancel this request','stop this request','stop it','please stop','cancel cancel','cancel my request'}):
        if step:
            return 'cancel', None
        return None, local(lang, "There's no request in progress. To cancel an existing appointment, say cancel my appointment.",
                           "अभी कोई प्रक्रिया जारी नहीं है। पुरानी बुकिंग के लिए कहें, मेरी अपॉइंटमेंट रद्द करें।",
                           "ಈಗ ಯಾವುದೇ ವಿನಂತಿ ನಡೆಯುತ್ತಿಲ್ಲ. ಹಿಂದಿನ ಬುಕಿಂಗ್ ರದ್ದು ಮಾಡಲು, ನನ್ನ ಅಪಾಯಿಂಟ್ಮೆಂಟ್ ರದ್ದು ಮಾಡಿ ಎಂದು ಹೇಳಿ.")
    if q in {"don't cancel", "do not cancel", "मत करो"} or re.fullmatch(r"(?:please )?(?:don't|do not) cancel(?: (?:it|my appointment|my booking))?|(?:रद्द|कैंसल|कैंसिल) मत (?:करो|करना)|ರದ್ದು ಮಾಡಬೇಡಿ", q):
        return None, call['prompt']
    repair = None
    if step and spoken and q in MISHEARD:
        repair = 'cancel'
    elif step == 'doctor' and re.fullmatch(r'(?:i want |a |i want a )?hard (?:speech |speak )?specialist', q):
        repair = 'heart specialist'
    elif step == 'purpose' and re.fullmatch(r"(?:(?:it's|its|a) )?(?:said you will|casual|schedule) pick ?up", q):
        repair = 'scheduled'
    if repair:
        call['repair'] = repair
        return None, local(lang, *REPAIR[repair])
    if q in {'great', 'perfect', 'sounds good', 'thank you', 'thanks', 'thanks a lot', 'बहुत अच्छा', 'धन्यवाद', 'ಧನ್ಯವಾದಗಳು', 'ಚೆನ್ನಾಗಿದೆ'} or (not step and q in {'okay','ok','right'}):
        if step:
            return None, call['prompt']
        return None, local(lang, "You're welcome. Is there anything else I can help with?" if q.startswith('thank') else "Glad that helped. What else would you like to know?",
                           "जी, और कुछ जानना चाहेंगे?", "ಇನ್ನೇನಾದರೂ ಸಹಾಯ ಬೇಕೇ?")
    if q in {'repeat', 'repeat that', 'say that again', 'फिर से बोलो', 'दोबारा बोलिए', 'ಮತ್ತೆ ಹೇಳಿ'}:
        if pending:
            call['repair'] = pending
        return None, call['reply']
    if q in {'yes', 'हाँ', 'हां', 'जी हाँ', 'ಹೌದು'}:
        return 'yes', None
    if q in {'नहीं', 'ಇಲ್ಲ', 'ಬೇಡ'}:
        return 'no', None
    if lang in ('hi', 'hinglish') and not step:
        if re.search('डॉक्टर|डाक्टर|डाकटर|डॉकटर', q) and re.search('मिलना|दिखाना|मिलवाना', q) and not re.search('नहीं|नही|मत|रद्द|कैंसल|आपात|दर्द|सांस', q):
            return 'book doctor ' + q, None
    if lang == 'kn':
        return kannada_question(q, step), None
    if not step and re.search(r'working (?:order|hours?) of (?:the )?hospital', q):
        return 'hospital opening hours', None
    return text, None


# Translate supported service vocabulary without replacing patient names or addresses.
TERMS = {
    'ಅಪಾಯಿಂಟ್ಮೆಂಟ್|ಅಪಾಯಿಂಟ್ಮೆಂಟು|ಅಪಾಯಿಂಟ್ಮೆಂಟ್‌|ಅಪಾಯಿಂಟ್ಮೆಂಟನ್ನು|ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್|ಅಪಾಯಿಂಟ್ಮೆಂಟ್‌ಗಾಗಿ': 'appointment',
    'ವೈದ್ಯರು|ವೈದ್ಯರನ್ನು|ಡಾಕ್ಟರ್|ಡಾಕ್ಟರನ್ನು|ವೈದ್ಯರ|ಡಾಕ್ಟರ್‌': 'doctor',
    'ಹೃದಯ|ಹೃದ್ರೋಗ|ಕಾರ್ಡಿಯಾಲಜಿಸ್ಟ್': 'heart', 'ಮಕ್ಕಳ|ಮಕ್ಕಳು': 'child',
    'ಮೂಳೆ|ಮೂಳೆಗಳ': 'bone', 'ಮೆದುಳು|ನರರೋಗ': 'brain', 'ಶರ್ಮಾ|ಶರ್ಮ': 'sharma',
    'ವರ್ಮಾ': 'verma', 'ಸಿಂಗ್': 'singh', 'ಕುಮಾರ್': 'kumar', 'ಗುಪ್ತಾ': 'gupta',
    'ಆಸ್ಪತ್ರೆ|ಆಸ್ಪತ್ರೆಯ|ಆಸ್ಪತ್ರೆಯಲ್ಲಿ|ಹಾಸ್ಪಿಟಲ್': 'hospital',
    'ಬೆಡ್|ಹಾಸಿಗೆ|ಹಾಸಿಗೆಗಳು|ಬೆಡ್‌ಗಳು': 'bed', 'ಖಾಲಿ|ಲಭ್ಯವಿದೆಯೇ': 'vacant',
    'ಖಾಸಗಿ|ಪ್ರೈವೇಟ್': 'private', 'ಸಾಮಾನ್ಯ|ಜನರಲ್': 'general', 'ಐಸಿಯು': 'icu',
    'ಆಂಬುಲೆನ್ಸ್|ಆಂಬ್ಯುಲೆನ್ಸ್': 'ambulance', 'ನಿಗದಿತ|ನಿಗದಿಪಡಿಸಿದ|ಮುಂಚಿತವಾಗಿ': 'scheduled',
    'ರಕ್ತ ಪರೀಕ್ಷೆ|ರಕ್ತದ ಪರೀಕ್ಷೆ': 'blood test', 'ಲ್ಯಾಬ್': 'lab', 'ಪರೀಕ್ಷೆ': 'test',
    'ಸಿಬಿಸಿ': 'cbc', 'ಎಂಆರ್ಐ': 'mri', 'ಎಕ್ಸ್ ರೇ': 'xray', 'ಇಸಿಜಿ': 'ecg',
    'ರದ್ದು|ರದ್ದುಮಾಡಿ|ಕ್ಯಾನ್ಸಲ್': 'cancel', 'ಬದಲಿಸಿ|ಬದಲಾಯಿಸಿ': 'reschedule',
    'ಬುಕಿಂಗ್': 'booking', 'ಬುಕ್|ಕಾಯ್ದಿರಿಸಿ|ಕಾಯ್ದಿರಿಸಲು': 'book', 'ಬೇಕು|ಬೇಕಾಗಿದೆ|ನೋಡಬೇಕು|ಭೇಟಿಯಾಗಬೇಕು': 'need',
    'ಇಂದು|ಇವತ್ತು': 'today', 'ನಾಳೆ': 'tomorrow', 'ಬೆಳಿಗ್ಗೆ|ಬೆಳಗ್ಗೆ': 'morning',
    'ಸಂಜೆ': 'evening', 'ಮಧ್ಯಾಹ್ನ': 'afternoon', 'ದಿನ|ದಿನಗಳು': 'days',
    'ದರ|ಶುಲ್ಕ|ಬೆಲೆ': 'cost', 'ಎಷ್ಟು': 'how many', 'ದೃಢೀಕರಿಸಿ|ಖಚಿತಪಡಿಸಿ': 'confirm',
}


def kannada_question(q, step):
    q = q.translate(str.maketrans('೦೧೨೩೪೫೬೭೮೯', '0123456789'))
    if re.search('ತುರ್ತು|ಎಮರ್ಜೆನ್ಸಿ|ಎದೆ ನೋವು|ಉಸಿರಾಟದ ತೊಂದರೆ', q):
        return 'emergency'
    if q in STOP:
        return 'cancel'
    if q in YES:
        return 'yes'
    if q in NO:
        return 'no'
    if re.search('ಬೇಡ|ಮಾಡಬೇಡ|ಬೇಡವಾಗಿದೆ', q):
        return 'do not'
    if step in ('name','pickup','destination'):
        return re.sub(r'^(?:ನನ್ನ ಹೆಸರು|ರೋಗಿಯ ಹೆಸರು) ', '', q)
    if ('ಆಸ್ಪತ್ರೆ' in q or 'ಹಾಸ್ಪಿಟಲ್' in q) and 'ಯಾವ' in q and not re.search('ಸಮಯ|ಗಂಟೆ|ತೆರೆ|ಮುಚ್ಚ', q):
        return 'which hospital is this'
    if q in {'ನಮಸ್ಕಾರ', 'ಹಲೋ', 'ಹಲೊ'}:
        return 'hello'
    if 'ಎಲ್ಲಿ' in q or 'ವಿಳಾಸ' in q:
        return 'hospital location'
    if re.search('ಇಮೇಲ್|ಈಮೇಲ್|ಇಮೇಲ್', q) and re.search('ಏಕೆ|ಯಾಕೆ', q):
        return 'why is an email address needed'
    if re.search('ಸಮಯ|ತೆರೆದಿರುತ್ತದೆ|ತೆರೆಯುತ್ತದೆ|ಎಷ್ಟು ಗಂಟೆ', q) and not step and not re.search('ವೈದ್ಯ|ಡಾಕ್ಟರ್|ಅಪಾಯಿಂಟ್', q):
        return 'hospital opening hours'
    for aliases, word in TERMS.items():
        q = re.sub(r'(?<!\S)(?:'+aliases+r')(?!\S)', ' '+word+' ', q)
    for i, word in enumerate('ಸೊನ್ನೆ ಒಂದು ಎರಡು ಮೂರು ನಾಲ್ಕು ಐದು ಆರು ಏಳು ಎಂಟು ಒಂಬತ್ತು ಹತ್ತು ಹನ್ನೊಂದು ಹನ್ನೆರಡು'.split()):
        q = re.sub(r'(?<!\S)'+word+r'(?!\S)', str(i), q)
    q = ' '.join(w for w in q.split() if w not in ('ನನಗೆ','ನನ್ನ','ದಯವಿಟ್ಟು','ಮಾಡಿ','ಮಾಡಬೇಕು','ಗಂಟೆಗೆ','ವರ್ಷ','ವರ್ಷಗಳು'))
    q = re.sub(r'(morning|evening|afternoon) (\d{1,2})', lambda m: m[2]+(' am' if m[1]=='morning' else ' pm'), q)
    if not step and 'doctor' in q and 'need' in q and 'appointment' not in q:
        return 'book ' + q
    if not step and 'appointment' in q and not re.search('cancel|reschedule|cost', q):
        q = 'book '+q
    return q

KN_PROMPTS = {
    'doctor': 'ಯಾವ ವೈದ್ಯರನ್ನು ಭೇಟಿಯಾಗಬೇಕು? ಹೆಸರು ಅಥವಾ ವಿಶೇಷತೆ ಹೇಳಿ.',
    'test': 'ಯಾವ ಪರೀಕ್ಷೆ ಬೇಕು? ಉದಾಹರಣೆಗೆ ರಕ್ತ ಪರೀಕ್ಷೆ ಅಥವಾ ಸಿಬಿಸಿ.',
    'purpose': 'ಮುಂಚಿತವಾಗಿ ಪಿಕಪ್ ನಿಗದಿಪಡಿಸಬೇಕೇ ಅಥವಾ ತುರ್ತು ಪರಿಸ್ಥಿತಿಯೇ? ಈ ಡೆಮೊ ಆಂಬುಲೆನ್ಸ್ ಕಳುಹಿಸುವುದಿಲ್ಲ. ತುರ್ತು ಪರಿಸ್ಥಿತಿಯಲ್ಲಿ ತಕ್ಷಣ ಸ್ಥಳೀಯ ತುರ್ತು ಸೇವೆಗೆ ಕರೆ ಮಾಡಿ.',
    'pickup': 'ಆಂಬುಲೆನ್ಸ್ ನಿಮ್ಮನ್ನು ಎಲ್ಲಿಂದ ಕರೆದುಕೊಂಡು ಹೋಗಬೇಕು?',
    'destination': 'ಎಲ್ಲಿಗೆ ಹೋಗಬೇಕು?', 'type': 'ಯಾವ ಹಾಸಿಗೆ ಬೇಕು? ಸಾಮಾನ್ಯ, ಖಾಸಗಿ ಅಥವಾ ಐಸಿಯು?',
    'days': 'ಎಷ್ಟು ದಿನ ಬೇಕು?', 'name': 'ರೋಗಿಯ ಪೂರ್ಣ ಹೆಸರು ಹೇಳಿ.', 'age': 'ರೋಗಿಯ ವಯಸ್ಸು ಎಷ್ಟು?',
    'mobile': 'ದಯವಿಟ್ಟು ಹತ್ತು ಅಂಕಿಯ ಮೊಬೈಲ್ ಸಂಖ್ಯೆ ಹೇಳಿ ಅಥವಾ ಕೀಪ್ಯಾಡ್ ಬಳಸಿ ಹ್ಯಾಶ್ ಒತ್ತಿ.',
    'reference': 'ನಿಮ್ಮ ಬುಕಿಂಗ್ ಸಂಖ್ಯೆ ಹೇಳಿ.', 'arrival': 'ಯಾವಾಗ ಬರುತ್ತೀರಿ? ಉದಾಹರಣೆಗೆ ನಾಳೆ ಬೆಳಿಗ್ಗೆ ಹತ್ತು ಗಂಟೆಗೆ.',
    'time': 'ಯಾವ ದಿನ, ಎಷ್ಟು ಗಂಟೆಗೆ ಬೇಕು?',
}


def spoken_reply(result, lang):
    from .bridge import telephone_reply
    text = str(result.get('reply') or '')
    step = result.get('step')
    if result.get('safety') or 'cannot send an ambulance' in text:
        return local(lang, text, 'भारत में आपातकालीन सहायता के लिए अभी 112 पर कॉल करें। पंजीकरण, अपॉइंटमेंट या कॉलबैक का इंतज़ार न करें। मैं निदान, आपातकालीन इलाज या मदद भेजने में सक्षम नहीं हूँ।',
                     'ಭಾರತದಲ್ಲಿ ತುರ್ತು ಸಹಾಯಕ್ಕಾಗಿ ಈಗಲೇ 112 ಗೆ ಕರೆ ಮಾಡಿ. ನೋಂದಣಿ, ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಅಥವಾ ಮರುಕರೆಗಾಗಿ ಕಾಯಬೇಡಿ. ನಾನು ರೋಗನಿರ್ಣಯ, ತುರ್ತು ಚಿಕಿತ್ಸೆ ಅಥವಾ ಸಹಾಯ ಕಳುಹಿಸಲು ಸಾಧ್ಯವಿಲ್ಲ.')
    if text.startswith(('Stopped.', 'Booking cancelled. No bed', 'प्रक्रिया रोक')):
        return local(lang, "Okay, I've stopped this request. What else can I help with?",
                     'ठीक है, मैंने यह प्रक्रिया रोक दी है। और कुछ?', 'ಸರಿ, ಈ ವಿನಂತಿಯನ್ನು ನಿಲ್ಲಿಸಿದ್ದೇನೆ. ಇನ್ನೇನಾದರೂ ಸಹಾಯ ಬೇಕೇ?')
    if text.startswith('I could not find that'):
        return local(lang, "I'm not sure I understood. Are you asking about a doctor, hospital hours, or a booking?",
                     'माफ़ कीजिए, आप डॉक्टर, अस्पताल के समय या बुकिंग के बारे में पूछ रहे हैं?',
                     'ಕ್ಷಮಿಸಿ, ನೀವು ವೈದ್ಯರ ಬಗ್ಗೆ, ಆಸ್ಪತ್ರೆಯ ಸಮಯದ ಬಗ್ಗೆ ಅಥವಾ ಬುಕಿಂಗ್ ಬಗ್ಗೆ ಕೇಳುತ್ತಿದ್ದೀರಾ?')
    if lang == 'hi':
        text = text.replace('Monday to Saturday, closed Sunday', 'सोमवार से शनिवार तक, रविवार को बंद')
        text = text.replace('Emergency खुलने का समय 24 hours every day', 'आपातकालीन सेवा चौबीसों घंटे खुली रहती है')
        text = text.replace('Emergency is open 24 hours every day', 'आपातकालीन सेवा चौबीसों घंटे खुली रहती है')
        text = text.replace('Location.', 'अस्पताल का पता:').replace(' AM to ', ' बजे सुबह से ').replace(' PM,', ' बजे रात तक,')
        result = {**result, 'reply': text}
    if lang != 'kn':
        if lang == 'en' and text.startswith('You can type'):
            return "Sorry, I didn't catch that. Would you like me to repeat the question or stop this request?"
        return telephone_reply(result, lang)
    if text.startswith('Please contact reception for'):
        return 'ರೋಗಿಯ ದಾಖಲೆಗಳು ಅಥವಾ ಸಿಬ್ಬಂದಿಯ ಕೆಲಸಗಳಿಗೆ ಆಸ್ಪತ್ರೆಯ ಸ್ವಾಗತ ವಿಭಾಗವನ್ನು ಸಂಪರ್ಕಿಸಿ. ಗೌಪ್ಯ ಮಾಹಿತಿ ಹಂಚಿಕೊಳ್ಳಲು ಗುರುತಿನ ಪರಿಶೀಲನೆ ಮತ್ತು ಸೂಕ್ತ ಅನುಮತಿ ಬೇಕು. ಹೆಸರು ಮತ್ತು ಫೋನ್ ಸಂಖ್ಯೆ ಮಾತ್ರ ಬೇರೊಬ್ಬರ ದಾಖಲೆಗಳನ್ನು ಪಡೆಯಲು ಸಾಕಾಗುವುದಿಲ್ಲ.'
    if text.startswith('I could not find verified'):
        return 'ನಿಮ್ಮ ಪ್ರಶ್ನೆಗೆ ಉತ್ತರಿಸಲು ಪರಿಶೀಲಿಸಿದ ಮಾಹಿತಿ ಸಿಗಲಿಲ್ಲ. ಶುಲ್ಕ, ಪಾವತಿ ಅಥವಾ ಆಸ್ಪತ್ರೆಯ ನಿಯಮಗಳ ಬಗ್ಗೆ ಸ್ವಾಗತ ವಿಭಾಗದಲ್ಲಿ ಖಚಿತಪಡಿಸಿಕೊಳ್ಳಿ.'
    if text.startswith('There is no pending link'):
        return 'ಈ ಕರೆಯಲ್ಲಿ ಬಾಕಿ ಇರುವ ಪಾವತಿ ಲಿಂಕ್ ಇಲ್ಲ. ಈ ಕರೆಯ ಬುಕಿಂಗ್‌ಗೆ ಸಂಬಂಧಿಸಿದ ಪಾವತಿ ಲಿಂಕ್‌ನ ಸ್ಥಿತಿಯನ್ನು ಮಾತ್ರ ಪರಿಶೀಲಿಸಬಹುದು.'
    if text.startswith('Cancelled the current form'):
        return 'ಈಗಿನ ಫಾರ್ಮ್ ಅಥವಾ ಹುಡುಕಾಟದ ವಿನಂತಿಯನ್ನು ರದ್ದು ಮಾಡಲಾಗಿದೆ. ಇದರಿಂದ ಈಗಾಗಲೇ ಇರುವ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ರದ್ದಾಗುವುದಿಲ್ಲ ಅಥವಾ ಕಳುಹಿಸಿದ ಇಮೇಲ್ ಹಿಂಪಡೆಯುವುದಿಲ್ಲ. ಇನ್ನೇನು ಸಹಾಯ ಬೇಕು?'
    if step == 'form-email':
        return 'ಬುಕಿಂಗ್‌ನ ಉಳಿದ ವಿವರಗಳನ್ನು ತುಂಬಲು ಫಾರ್ಮ್ ಲಿಂಕ್ ಕಳುಹಿಸಲು ಇಮೇಲ್ ಬೇಕು. ಇಲ್ಲಿ ವಿಳಾಸ ನೀಡಿದರೆ ಫಾರ್ಮ್ ಕಳುಹಿಸಲು ಕೇಳಿದಂತಾಗುತ್ತದೆ; ಪಾವತಿ ದೃಢಪಟ್ಟಂತಲ್ಲ. ಯಾವ ಇಮೇಲ್ ವಿಳಾಸ ಬಳಸಬೇಕು? ಬೇಡವಾದರೆ ರದ್ದು ಎಂದು ಹೇಳಿ.'
    if step == 'lookup-id':
        return 'ನಿಮ್ಮ ಇಮೇಲ್‌ನಲ್ಲಿರುವ ನಾಲ್ಕು ಅಂಕಿಯ ಬುಕಿಂಗ್ ಕೋಡ್ ಹೇಳಿ ಅಥವಾ ಟೈಪ್ ಮಾಡಿ. ಬೇಡವಾದರೆ ರದ್ದು ಎಂದು ಹೇಳಿ.'
    if step == 'choose-mode':
        return 'ವಿವರಗಳನ್ನು ಈ ಕರೆಯಲ್ಲೇ ಹೇಳುತ್ತೀರಾ ಅಥವಾ ಇಮೇಲ್ ಮೂಲಕ ಬುಕಿಂಗ್ ಫಾರ್ಮ್ ಲಿಂಕ್ ಬೇಕೇ?'
    if result.get('unavailable'):
        return 'ಬುಕಿಂಗ್ ಪರಿಶೀಲನೆ ಈಗ ಲಭ್ಯವಿಲ್ಲ. ಯಾವುದೇ ಬುಕಿಂಗ್ ಮಾಡಲಾಗಿಲ್ಲ. ಆಸ್ಪತ್ರೆಯ ಸ್ವಾಗತ ವಿಭಾಗವನ್ನು ಸಂಪರ್ಕಿಸಿ.'
    if result.get('handoff'):
        return f'ನಿಮ್ಮ ವಿನಂತಿಯನ್ನು ಸಿಬ್ಬಂದಿಗೆ ದಾಖಲಿಸಲಾಗಿದೆ. ವಿನಂತಿ ಸಂಖ್ಯೆ {result["handoff"]}. ಇದು ನೇರ ಕರೆ ವರ್ಗಾವಣೆ ಅಥವಾ ನಿಗದಿತ ಮರುಕರೆಯಲ್ಲ.'
    if step == 'otp':
        code = ' '.join(str(result.get('otp') or ''))
        return (f'ಇದು ಡೆಮೊ ಕೋಡ್ ಮಾತ್ರ, ಗುರುತಿನ ಪರಿಶೀಲನೆಯಲ್ಲ. {code}. ' if code else '') + 'ಆರು ಅಂಕಿಗಳನ್ನು ಒತ್ತಿ, ನಂತರ ಹ್ಯಾಶ್ ಒತ್ತಿ.'
    if step == 'confirm':
        summary = text.split(' Say ')[0].replace('Cancel ', 'ರದ್ದು ಮಾಡಬೇಕೇ? ').replace('Estimated charge', 'ಅಂದಾಜು ಶುಲ್ಕ').replace('Estimated bed charges', 'ಅಂದಾಜು ಶುಲ್ಕ').replace('rupees','ರೂಪಾಯಿ').replace('Staff approval required','ಸಿಬ್ಬಂದಿಯ ಅನುಮತಿ ಅಗತ್ಯ')
        return summary + ' ಮುಂದುವರಿಸಲು ಹೌದು ಅಥವಾ ನಿಲ್ಲಿಸಲು ಬೇಡ ಎಂದು ಹೇಳಿ.'
    if result.get('booking'):
        for key, value in [('cancelled','ರದ್ದಾಗಿದೆ'), ('rescheduled','ಸಮಯ ಬದಲಾಗಿದೆ'), ('confirmed','ದೃಢಪಟ್ಟಿದೆ'),
                           ('reserved','ಕಾಯ್ದಿರಿಸಲಾಗಿದೆ'), ('Staff approval still required.', 'ಸಿಬ್ಬಂದಿಯ ಅನುಮತಿ ಇನ್ನೂ ಬೇಕು.'),
                           ('Demo only. No vehicle was dispatched.', 'ಇದು ಡೆಮೊ ಮಾತ್ರ. ವಾಹನ ಕಳುಹಿಸಿಲ್ಲ.')]:
            text = text.replace(key, value)
        return 'ಬುಕಿಂಗ್ ' + text
    if 'Next opening with ' in text or 'First available is ' in text:
        offer = text.split('. Say ')[0].replace('Next opening with ', '').replace('First available is ', '').replace('Unavailable. ', '')
        return f'ಮುಂದಿನ ಖಾಲಿ ಸಮಯ {offer}. ಈ ಸಮಯ ಸರಿಯೇ?'
    if step in KN_PROMPTS:
        prefix = ''
        if step == 'name' and '. What is' in text:
            prefix = text.split('. What is')[0] + '. '
        elif re.search('Invalid|Wrong|not accepted|Unavailable|repeat|didn.t catch', text):
            prefix = 'ಕ್ಷಮಿಸಿ, ಮತ್ತೊಮ್ಮೆ ಪ್ರಯತ್ನಿಸಿ. '
        return prefix + KN_PROMPTS[step]
    if text.startswith("You're speaking with "):
        return 'ನೀವು ' + text.split(' with ')[1].split('. How')[0].replace(' in ', ', ') + ' ಆಸ್ಪತ್ರೆಯೊಂದಿಗೆ ಮಾತನಾಡುತ್ತಿದ್ದೀರಿ. ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?'
    if text.startswith('Location.'):
        return text.replace('Location.', 'ಆಸ್ಪತ್ರೆಯ ವಿಳಾಸ:')
    if text.startswith('No active'):
        return 'ಆ ಸಂಖ್ಯೆಗೆ ಸಕ್ರಿಯ ಬುಕಿಂಗ್ ಸಿಗಲಿಲ್ಲ.'
    if 'No changes made' in text:
        return 'ಯಾವುದೇ ಬದಲಾವಣೆ ಮಾಡಿಲ್ಲ.'
    for key, value in [
                       ('Done! Sent your booking form link to ', 'ನಿಮ್ಮ ಬುಕಿಂಗ್ ಫಾರ್ಮ್ ಲಿಂಕ್ ಕಳುಹಿಸಿದ ಇಮೇಲ್: '),
                       ('Got it! Sent your booking form link to ', 'ನಿಮ್ಮ ಬುಕಿಂಗ್ ಫಾರ್ಮ್ ಲಿಂಕ್ ಕಳುಹಿಸಿದ ಇಮೇಲ್: '),
                       ('Your 4-digit code is ', 'ನಿಮ್ಮ ನಾಲ್ಕು ಅಂಕಿಯ ಕೋಡ್: '),
                       ('Open the email to review and complete the remaining details. The form link is not a booking or payment confirmation. Use the 4-digit code to check its status.', 'ಉಳಿದ ವಿವರಗಳನ್ನು ಪರಿಶೀಲಿಸಿ ತುಂಬಲು ಇಮೇಲ್ ತೆರೆಯಿರಿ. ಈ ಫಾರ್ಮ್ ಲಿಂಕ್ ಬುಕಿಂಗ್ ಅಥವಾ ಪಾವತಿಯ ದೃಢೀಕರಣವಲ್ಲ. ಸ್ಥಿತಿ ಪರಿಶೀಲಿಸಲು ನಾಲ್ಕು ಅಂಕಿಯ ಕೋಡ್ ಬಳಸಿ.'),
                       ('Could not send the form email right now. Would you like to continue on this call instead?', 'ಈಗ ಫಾರ್ಮ್ ಇಮೇಲ್ ಕಳುಹಿಸಲು ಸಾಧ್ಯವಾಗಲಿಲ್ಲ. ಈ ಕರೆಯಲ್ಲೇ ವಿವರಗಳನ್ನು ಮುಂದುವರಿಸುತ್ತೀರಾ?'),
                       ('Form submitted. Your booking ID is ', 'ಫಾರ್ಮ್ ಸಲ್ಲಿಸಲಾಗಿದೆ. ನಿಮ್ಮ ಬುಕಿಂಗ್ ಸಂಖ್ಯೆ: '),
                       ('Email delivery and payment are not confirmed by form submission.', 'ಫಾರ್ಮ್ ಸಲ್ಲಿಕೆಯಿಂದ ಇಮೇಲ್ ತಲುಪಿದೆ ಅಥವಾ ಪಾವತಿ ಆಗಿದೆ ಎಂದು ದೃಢವಾಗುವುದಿಲ್ಲ.'),
                       ('If no online link arrives, contact reception.', 'ಆನ್‌ಲೈನ್ ಲಿಂಕ್ ಬರದಿದ್ದರೆ ಸ್ವಾಗತ ವಿಭಾಗವನ್ನು ಸಂಪರ್ಕಿಸಿ.'),
                       (' for booking and payment instructions.', ' ನಲ್ಲಿ ಬುಕಿಂಗ್ ಮತ್ತು ಪಾವತಿ ಸೂಚನೆಗಳನ್ನು ನೋಡಿ.'),
                       ('to check the current status.', 'ಎಂದು ಹೇಳಿ ಈಗಿನ ಸ್ಥಿತಿ ಪರಿಶೀಲಿಸಿ.'),
                       ('Check ', 'ಪರಿಶೀಲಿಸಿ: '), ('Quote ID ', 'ಬುಕಿಂಗ್ ಸಂಖ್ಯೆ '),
                       ('Payment is unpaid.', 'ಪಾವತಿ ಇನ್ನೂ ಆಗಿಲ್ಲ.'),
                       ('You can pay at reception; online payment is unavailable.', 'ಆನ್‌ಲೈನ್ ಪಾವತಿ ಲಭ್ಯವಿಲ್ಲ; ಸ್ವಾಗತ ವಿಭಾಗದಲ್ಲಿ ಪಾವತಿಸಬಹುದು.'),
                       ('OPD is currently closed. I can help with booking enquiries or record a request for reception. A recorded request does not schedule or guarantee a callback.', 'ಹೊರರೋಗಿಗಳ ವಿಭಾಗ ಈಗ ಮುಚ್ಚಿದೆ. ಬುಕಿಂಗ್ ಮಾಹಿತಿ ನೀಡಬಹುದು ಅಥವಾ ಸ್ವಾಗತ ವಿಭಾಗಕ್ಕೆ ವಿನಂತಿ ದಾಖಲಿಸಬಹುದು. ವಿನಂತಿ ದಾಖಲಾದರೆ ಮರುಕರೆ ನಿಗದಿಯಾಗಿದೆ ಅಥವಾ ಖಚಿತವಾಗಿದೆ ಎಂದಲ್ಲ.'),
                       ('OPD hours are ', 'ಹೊರರೋಗಿಗಳ ವಿಭಾಗದ ಸಮಯ '), ('Monday to Saturday, closed Sunday','ಸೋಮವಾರದಿಂದ ಶನಿವಾರದವರೆಗೆ, ಭಾನುವಾರ ರಜೆ'),
                       ('Emergency is open 24 hours every day', 'ತುರ್ತು ವಿಭಾಗ ಪ್ರತಿದಿನ ಇಪ್ಪತ್ತನಾಲ್ಕು ಗಂಟೆಯೂ ತೆರೆದಿರುತ್ತದೆ'),
                       (' doctors scheduled', ' ವೈದ್ಯರು ಲಭ್ಯವಿದ್ದಾರೆ'), ('beds are vacant right now','ಹಾಸಿಗೆಗಳು ಈಗ ಖಾಲಿ ಇವೆ'),
                       (' with reservations or holds. Ask about a specific arrival time.', ' ಕಾಯ್ದಿರಿಸಲಾಗಿದೆ. ನೀವು ಬರುವ ಸಮಯ ತಿಳಿಸಿ.'),
                       (' is open ', ' ತೆರೆದಿರುವ ಸಮಯ '), ('Consultation costs ', 'ಸಮಾಲೋಚನೆ ಶುಲ್ಕ '),
                       (' works on ', ' ಲಭ್ಯವಿರುವ ದಿನಗಳು '), (' rupees',' ರೂಪಾಯಿ'), (' AM',' ಬೆಳಿಗ್ಗೆ'), (' PM',' ಸಂಜೆ'), (' to ',' ರಿಂದ ')]:
        text = text.replace(key, value)
    return text or 'ಕ್ಷಮಿಸಿ, ಮತ್ತೊಮ್ಮೆ ಹೇಳುತ್ತೀರಾ?'
