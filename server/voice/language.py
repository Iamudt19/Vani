"""Normalize and localize English, Hindi and Kannada conversation turns."""
import re

WORDS={}
for line in """
blood test|खून की जांच|खून की जाँच|ब्लड टेस्ट|khun janch|khoon janch|khun ki janch|khoon ki janch|blood check|blood test rate
blood sugar|ब्लड शुगर|शुगर टेस्ट
cbc|सीबीसी|सी बी सी
mri|एमआरआई|एम आर आई
ecg|ईसीजी|ई सी जी
ct scan|सीटी स्कैन
xray|एक्स रे|एक्सरे
ultrasound|अल्ट्रासाउंड
thyroid|थायराइड
lab|लैब
test|टेस्ट|जांच|जाँच|jaanch|janch
bed|बेड|बिस्तर|बेड्स|bistar
private|प्राइवेट|निजी
general|जनरल|सामान्य
icu|आईसीयू|आई सी यू
meet|मिलना|दिखाना|milna|dikhana
doctor|डॉक्टर|डाक्टर|डॉ
nurses|नर्स|नर्सें
hospital|अस्पताल|हॉस्पिटल|aspatal
open|खुलता|खुला|khulta
close|बंद|band
appointment|अपॉइंटमेंट|अपॉइंटमेन्ट|अपॉइंटमेंट्स
sharma|शर्मा
verma|वर्मा
singh|सिंह
kumar|कुमार
gupta|गुप्ता
heart|दिल|हृदय|dil
ambulance|एम्बुलेंस|एंबुलेंस
scheduled|शेड्यूल्ड|पहले से तय
emergency|इमरजेंसी|आपातकाल
book|बुक|करनी|करवानी|करवाना|karwani|करानी|कराना|करवाना|karana|karani|karwana
booking|बुकिंग|आरक्षण
want|चाहिए|chahiye|chaiye|चाहता|चाहती
cancel|रद्द|कैंसिल|कैंसल|रद|radd
reschedule|बदलना|बदलें|बदलो|रीशेड्यूल|badalna|badlo
confirm|कन्फर्म|कंफर्म|पुष्टि|पक्का|pakka
yes|जी हाँ|हाँ|हां|haan|han|ha|ठीक है|theek hai
no|नहीं|नही|nahi|nahin
stop|रुको|रोकें
how many|कितने|कितनी|kitne|kitni
cost|कीमत|खर्च|दाम|कितना|kitna|price
vacant|खाली|ख़ाली|khali|khaali
available|उपलब्ध|अवेलेबल
today|आज|aaj
tomorrow|कल|kal
now|अभी|abhi
morning|सुबह|subah
evening|शाम|shaam|sham
afternoon|दोपहर|dopahar
days|दिन|din
monday|सोमवार
tuesday|मंगलवार
wednesday|बुधवार
thursday|गुरुवार
friday|शुक्रवार
saturday|शनिवार
sunday|रविवार
van|वैन
trip|ट्रिप
""".strip().splitlines():
    value,*aliases=line.split('|')
    WORDS.update(dict.fromkeys(aliases,value))
for nums in ('शून्य एक दो तीन चार पांच छह सात आठ नौ दस ग्यारह बारह','zero ek do teen char paanch chhe saat aath nau das gyarah barah'):
    for i,word in enumerate(nums.split()):
        if word!='do':WORDS[word]=str(i)

# Common spoken ages and stay lengths. Keep numeric parsing bounded and exact;
# unrelated words must not be silently discarded from patient details.
for value,aliases in {
    5:'पाँच', 6:'छः छे', 13:'तेरह', 14:'चौदह', 15:'पंद्रह पन्द्रह',
    16:'सोलह', 17:'सत्रह', 18:'अठारह', 19:'उन्नीस', 20:'बीस',
    21:'इक्कीस', 22:'बाईस', 23:'तेईस', 24:'चौबीस', 25:'पच्चीस',
    26:'छब्बीस', 27:'सत्ताईस', 28:'अट्ठाईस अट्ठाइस', 29:'उनतीस',
    30:'तीस', 32:'बत्तीस', 35:'पैंतीस पेंतीस पैंतिस paintis',
    40:'चालीस', 45:'पैंतालीस', 50:'पचास', 60:'साठ', 65:'पैंसठ',
    70:'सत्तर', 75:'पचहत्तर', 80:'अस्सी', 90:'नब्बे', 100:'सौ',
}.items():
    WORDS.update(dict.fromkeys(aliases.split(),str(value)))


def number(text):
    """Parse one whole spoken number; callers enforce age/stay limits."""
    text=' '.join(text.lower().split())
    text=re.sub(r'(?<=[a-z])-(?=[a-z])',' ',text)
    if re.fullmatch(r'\d{1,3}',text):
        return int(text)
    small=dict(zip('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split(),range(20)))
    tens=dict(zip('twenty thirty forty fifty sixty seventy eighty ninety'.split(),range(20,100,10)))
    words=text.split()
    def under_hundred(parts):
        if len(parts)==1:
            return small.get(parts[0],tens.get(parts[0]))
        if len(parts)==2 and parts[0] in tens:
            unit=int(parts[1]) if re.fullmatch(r'[1-9]',parts[1]) else small.get(parts[1])
            if unit is not None and 1<=unit<=9:
                return tens[parts[0]]+unit
        return None
    if words[:2] in (['one','hundred'],['1','hundred']):
        rest=words[2:]
        if rest[:1]==['and']:
            rest=rest[1:]
        if not rest:
            return 100
        tail=under_hundred(rest)
        return 100+tail if tail is not None else None
    return under_hundred(words)

def normalize(text,step):
    if re.search(r'[\u0C80-\u0CFF]', text):
        from server.telephony.dialogue import kannada_question
        return kannada_question(text, step)
    q=' '.join(text.lower().translate(str.maketrans('०१२३४५६७८९','0123456789',',!?।')).split())
    q=re.sub(r'(?<!\d)\.|\.(?!\d)','',q)
    if re.search(r'(?:^| )(?:नहीं|नही|nahi|nahin|मत|mat)(?: |$)',q) and step not in ('name','pickup','destination'):
        return 'no' if step else 'do not'
    if step in ('name','pickup','destination') and q not in ('cancel','रद्द','stop','रुको'):
        return re.sub(r'^(?:मेरा नाम|मरीज का नाम|mera naam|mera nam) (.+?)(?: है| hai)?$',r'\1',q)
    q=re.sub(r'(?:कर दो|कर दीजिए|करें|kar do|kar dijiye|करना है|karna hai)$','',q).strip()
    q=re.sub(r'\bdo (din|days)\b','2 days',q)
    for word in sorted(WORDS,key=len,reverse=True):
        if word in q:
            q=re.sub(r'(?<!\S)'+re.escape(word)+r'(?!\S)',WORDS[word],q)
    q=re.sub(r'(morning|evening|afternoon) (?:के |ke )?(\d{1,2}(?::\d\d)?)',lambda m:m[2]+(' am' if m[1]=='morning' else ' pm'),q)
    q=' '.join(w for w in q.split() if w not in 'मुझे है हैं की का के लिए को बजे साल उम्र जी करें mujhe hai hain ki ka ke liye ko baje saal ji'.split())
    if step in ('otp','mobile','age'):
        q=re.sub(r'^(?:मेरा नंबर|मेरा मोबाइल नंबर|ओटीपी|otp|मेरी उम्र) ','',q)
        if step=='age':
            q=re.sub(r'^मेरी\s+','',q)
    return q or text

PROMPTS={
'test':('कौन सी जाँच चाहिए? जैसे सीबीसी, ब्लड शुगर, थायराइड, एमआरआई या एक्सरे।','कौन सा test book करना है? जैसे CBC, blood sugar, thyroid, MRI या X-ray.'),
'doctor':('किस डॉक्टर से मिलना है? जैसे डॉक्टर शर्मा।','कौन से doctor का appointment चाहिए?'),
'purpose':('क्या यह तय समय की सवारी है या आपातकाल? यह डेमो असली एम्बुलेंस नहीं भेजता।','Scheduled pickup है या emergency? इस demo से असली ambulance नहीं आएगी।'),
'pickup':('एम्बुलेंस आपको कहाँ से लेगी?','Pickup address बताइए।'),
'destination':('कहाँ जाना है?','Destination बताइए।'),
'type':('कौन सा बेड चाहिए? जनरल, प्राइवेट, आईसीयू या इमरजेंसी?','कौन सा bed चाहिए? General, private, ICU या emergency?'),
'arrival':('कब आएँगे? जैसे कल सुबह दस बजे।','Arrival कब है? जैसे कल सुबह दस बजे।'),
'days':('कितने दिनों के लिए? एक से तीस दिन बताइए।','कितने days के लिए?'),
'name':('मरीज़ का पूरा नाम बताइए।','Patient का full name बताइए।'),
'age':('मरीज़ की उम्र बताइए।','Patient की age बताइए।'),
'mobile':('अपना दस अंकों का मोबाइल नंबर बताइए।','अपना दस अंकों का mobile number बताइए।'),
'otp':('फ़ोन पैनल में दिख रहा छह अंकों का कोड डालें या बोलें।','Phone panel का छह अंकों वाला OTP बोलें या डालें।'),
'reference':('अपनी बुकिंग का नंबर बताइए।','Booking ID बताइए।'),
'time':('आने का दिन और समय बताइए। जैसे कल सुबह दस बजे।','Date और time बताइए। जैसे कल सुबह दस बजे।')
}

def translate(r,lang):
    if r.get('symptom') and not r.get('safety') and lang in ('hi','hinglish','kn'):
        text=('ಇದನ್ನು ಕೇಳಿ ವಿಷಾದಿಸುತ್ತೇನೆ. ಇಲ್ಲಿ ರೋಗನಿರ್ಣಯ ಅಥವಾ ನಿರ್ದಿಷ್ಟ ತಜ್ಞರ ಲಭ್ಯತೆಯನ್ನು ದೃಢೀಕರಿಸಲು ಸಾಧ್ಯವಿಲ್ಲ — ಸ್ವಾಗತ ವಿಭಾಗವು ಸರಿಯಾದ ವೈದ್ಯರತ್ತ ಮಾರ್ಗದರ್ಶನ ನೀಡುತ್ತದೆ. ಸ್ವಾಗತ ವಿಭಾಗವನ್ನು ಸಂಪರ್ಕಿಸಬೇಕೇ ಅಥವಾ ಸಾಮಾನ್ಯ ಸಮಾಲೋಚನೆ ಬುಕ್ ಮಾಡಬೇಕೇ?'
              if lang=='kn' else 'यह सुनकर अफ़सोस हुआ। यहाँ मैं बीमारी की पहचान या उस स्थिति के लिए विशेषज्ञ की उपलब्धता की पुष्टि नहीं कर सकती — रिसेप्शन आपको सही विभाग या डॉक्टर से जोड़ सकता है। क्या आप रिसेप्शन से बात करना या सामान्य परामर्श बुक करना चाहेंगे?')
        return dict(r,reply=text)
    if r.get('cancelled') and lang in ('hi', 'hinglish', 'kn'):
        email_only = r.get('cancellationScope') == 'email'
        messages = {
            'hi': 'ईमेल अनुरोध रद्द है; बुकिंग में बदलाव नहीं हुआ।' if email_only else 'आपका मौजूदा अनुरोध रद्द कर दिया गया है।',
            'hinglish': 'Email request cancel hai; booking unchanged hai.' if email_only else 'Aapka current request cancel ho gaya hai.',
            'kn': 'ಇಮೇಲ್ ವಿನಂತಿಯನ್ನು ನಿಲ್ಲಿಸಲಾಗಿದೆ; ಬುಕಿಂಗ್ ಬದಲಾಗಿಲ್ಲ.' if email_only else 'ಪ್ರಸ್ತುತ ವಿನಂತಿಯನ್ನು ನಿಲ್ಲಿಸಲಾಗಿದೆ.',
        }
        return dict(r, reply=messages[lang])
    if lang == 'kn':
        from server.telephony.dialogue import spoken_reply
        if r.get('step') == 'otp' and not r.get('safety'):
            return dict(r, reply='ನಿಮ್ಮ ಮೊಬೈಲ್‌ಗೆ ಬಂದ ಆರು ಅಂಕಿಯ ಪರಿಶೀಲನೆ ಕೋಡ್ ಹೇಳಿ ಅಥವಾ ನಮೂದಿಸಿ.' if not r.get('otp') else 'ಇದು ಡೆಮೊ ಪರಿಶೀಲನೆ ಕೋಡ್ ಮಾತ್ರ. ಪರದೆಯಲ್ಲಿರುವ ಆರು ಅಂಕಿಯ ಕೋಡ್ ಹೇಳಿ ಅಥವಾ ನಮೂದಿಸಿ.')
        return dict(r, reply=spoken_reply(r, 'kn'))
    if lang not in ('hi','hinglish'):return r
    mixed=lang=='hinglish'
    text=r['reply']
    step=r.get('step')
    def say(msg):
        if not mixed:
            for a,b in [('Pathology Lab','पैथोलॉजी लैब'),('Radiology','रेडियोलॉजी'),('Blood test','खून की जाँच'),('Blood sugar','ब्लड शुगर'),('Thyroid','थायराइड'),('Doctor ','डॉक्टर '),('General','जनरल'),('Private','प्राइवेट'),('CBC','सीबीसी'),('MRI','एमआरआई'),('ECG','ईसीजी'),(' AM',' पूर्वाह्न'),(' PM',' अपराह्न'),(' at ',' · '),('Bed ','बेड '),(' days',' दिन'),(' for ',' के लिए '),(' age ',' उम्र ')]:
                msg=msg.replace(a,b)
            for eng,hi in zip('Mon Tue Wed Thu Fri Sat Sun Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(),'सोमवार मंगलवार बुधवार गुरुवार शुक्रवार शनिवार रविवार जनवरी फरवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर'.split()):
                msg=re.sub(r'\b'+eng+r'\b',hi,msg)
        r['reply']=msg
        return r
    if r.get('safety'):
        return say('भारत में आपातकालीन सहायता के लिए अभी 112 पर कॉल करें। पंजीकरण, अपॉइंटमेंट या कॉलबैक का इंतज़ार न करें। मैं निदान, आपातकालीन इलाज या मदद भेजने में सक्षम नहीं हूँ।')
    if text.startswith('Please contact reception for'):
        return say('मरीज़ के रिकॉर्ड या स्टाफ के काम के लिए अस्पताल के रिसेप्शन से संपर्क करें। गोपनीय जानकारी के लिए पहचान की जाँच और उचित अनुमति ज़रूरी है। सिर्फ नाम और फ़ोन नंबर से किसी दूसरे के रिकॉर्ड देखने की अनुमति नहीं मिलती।')
    if text.startswith('I could not find verified'):
        return say('इस सवाल का जवाब देने के लिए सत्यापित जानकारी नहीं मिली। शुल्क, भुगतान या अस्पताल की नीति के बारे में रिसेप्शन से पुष्टि करें।')
    if step == 'form-email':
        return say('बुकिंग के बाकी विवरण भरने के लिए फ़ॉर्म का लिंक ईमेल से भेजा जाता है। यहाँ पता देने पर आप फ़ॉर्म भेजने के लिए कह रहे हैं; इससे भुगतान की पुष्टि नहीं होती। कौन सा ईमेल पता इस्तेमाल करूँ? नहीं चाहिए तो रद्द कहें।')
    if step == 'lookup-id':
        return say('अपने ईमेल में दिया गया चार अंकों का बुकिंग कोड बताएँ या टाइप करें। नहीं चाहिए तो रद्द कहें।')
    if text.startswith('Cancelled the current form'):
        return say('मौजूदा फ़ॉर्म या खोज का अनुरोध रद्द कर दिया गया है। इससे पहले से बुक अपॉइंटमेंट रद्द नहीं होता और भेजा गया ईमेल वापस नहीं आता। और क्या मदद करूँ?')
    if text.startswith('There is no pending link'):
        return say('इस कॉल का कोई बकाया भुगतान लिंक नहीं है। मैं इस कॉल की बुकिंग से जुड़े भुगतान लिंक की स्थिति ही जाँच सकती हूँ।')
    if text.startswith("You're speaking with "):
        return say('आप '+text.split(' with ')[1].split('. How')[0].replace(' in ', ', ')+' से बात कर रहे हैं। मैं आपकी कैसे मदद करूँ?')
    if step in PROMPTS:
        prompt=PROMPTS[step][mixed]
        if step=='arrival' and 'What time will you arrive on ' in text:
            date=text.split('What time will you arrive on ',1)[1].split('?',1)[0]
            prompt=f'{date} का दिन नोट कर लिया है। कितने बजे आएँगे?'
        if step=='mobile' and 'used for' in text:prompt='बुकिंग के समय दिया गया मोबाइल नंबर बताइए।'
        if step=='time' and 'Say yes' in text:
            info=text.split(' is ',1)[-1].split('. Say')[0]
            label=text.split('Next opening with ')[-1].split(' is ')[0] if 'Next opening with' in text else ''
            prompt=(f'{label} का next slot {info} है।' if mixed else f'{label} के लिए अगला समय {info} है।')+' हाँ कहें या दूसरा समय बताएं।'
        if step=='name' and '. What is' in text:
            prompt=text.split('. What is')[0].replace(' is on hold for ten minutes',' दस मिनट के लिए रोका गया है').replace(' at ', ' · ')+'. '+prompt
        if step=='arrival' and 'rupees' in text:
            prompt=text.split('rupees')[0].replace(' costs ',' ')+'रुपये प्रति दिन। '+prompt
        arrival=re.search(r'\bArrival ([^.]+)\.',text)
        if arrival:
            when=arrival[1].replace(' AM',' बजे सुबह').replace(' PM',' बजे अपराह्न')
            prompt=f'आने का समय {when} नोट कर लिया है। '+prompt
        if 'full for that period' in text:prompt='पूरे समय के लिए बेड खाली नहीं है। दूसरा प्रकार चुनें। '+prompt
        elif 'full' in text and 'beds are full' in text:prompt='इस समय कोई बेड उपलब्ध नहीं है। '+prompt
        if text.startswith(('Invalid','Wrong','Number not','Unavailable','Please repeat','Please give a valid')):prompt='कृपया फिर कोशिश करें। '+prompt
        if text.startswith('You can type'):return say('आप जवाब टाइप कर सकते हैं, कोई सवाल पूछ सकते हैं या रद्द बोल सकते हैं।')
        if text.startswith("I didn't catch"):prompt='मुझे समझ नहीं आया। '+prompt
        return say(prompt)
    if step=='confirm':
        summary=text.split(' Say ')[0].replace('Estimated charge','अनुमानित शुल्क').replace('Estimated bed charges','अनुमानित शुल्क').replace('rupees','रुपये').replace('Cancel ','रद्द करें? ').replace('Staff approval required','स्टाफ की अनुमति ज़रूरी है')
        return say(summary+(' Confirm करें या stop बोलें।' if mixed else ' पुष्टि के लिए हाँ कहें या रुकने के लिए रद्द कहें।'))
    if r.get('booking'):
        for a,b in [('confirmed','पक्की हुई'),('rescheduled','का समय बदला गया'),('cancelled','रद्द हुई'),('reserved','आरक्षित है'),('Demo only. No vehicle was dispatched.','यह डेमो है। कोई गाड़ी नहीं भेजी गई।'),('requested. Waiting for staff approval.','के लिए अनुरोध दर्ज है। स्टाफ की अनुमति बाकी है।')]:
            text=text.replace(a,b)
        return say('बुकिंग '+text)
    if text.startswith('No active'):return say('इस नंबर पर कोई सक्रिय बुकिंग नहीं मिली।')
    if 'availability changed' in text:return say('उपलब्धता बदल गई है। कोई बदलाव नहीं हुआ। फिर से शुरू करें।')
    if 'cannot send' in text:return say('यह डेमो एम्बुलेंस नहीं भेज सकता। तुरंत स्थानीय आपातकालीन सेवा से संपर्क करें।')
    if text.startswith(('Stopped','Booking cancelled')):return say('प्रक्रिया रोक दी गई है।')
    for a,b in [('beds are vacant right now','बेड अभी खाली हैं'),('with reservations or holds. Ask about a specific arrival time.','बेड पर बुकिंग या होल्ड है।'),('doctors scheduled','डॉक्टर ड्यूटी पर हैं'),(' nurses.', ' नर्स हैं।'),(' costs ',' का शुल्क '),(' rupees',' रुपये'),('There are ', 'कुल '),(' beds.', ' बेड हैं।'),(' is open ',' खुलने का समय '),('OPD hours are ','ओपीडी का समय '),(' works on ',' उपलब्ध हैं '),('Consultation costs ','परामर्श शुल्क '),('No changes made.','कोई बदलाव नहीं किया गया।')]:
        text=text.replace(a,b)
    return say(text)


_HINGLISH_MARKERS = re.compile(
    r'\b(kya|kitna|kitne|kitni|batao|bataiye|chahiye|chaiye|karna|karwana|karwani|'
    r'karani|karana|meri|mera|mere|mujhe|aaj|kal|parso|baje|subah|shaam|sham|'
    r'dopahar|raat|khali|khaali|sahi|nahi|nahin|theek|thik|pakka|radd|badalna|'
    r'badlo|aspatal|dikhana|milna|paisa|paise|bhugtan|ruko|chhodo)\b',
    re.I,
)


def detect_language(text, fallback='en'):
    """Detect switches each turn; keep numbers, email and short answers neutral."""
    if not isinstance(text, str) or not text.strip() or '@' in text:
        return fallback
    requested = requested_language(text)
    if requested:
        return requested
    if re.search(r'[\u0C80-\u0CFF]', text):
        return 'kn'
    if re.search(r'[\u0900-\u097F]', text):
        return 'hi'
    if len(_HINGLISH_MARKERS.findall(text)) >= 1:
        return 'hinglish'
    # Clear English words/date-time answers switch back to English cleanly
    # instead of staying trapped in a prior Hindi/Kannada turn.
    if re.search(r'\b(?:today|tomorrow|yesterday|monday|tuesday|wednesday|thursday|friday|saturday|sunday|'
                 r'january|february|march|april|june|july|august|september|october|november|december|'
                 r'jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|morning|afternoon|evening|night|'
                 r'what|which|where|when|how|please|would|could|can|want|need|tell|book|cancel|'
                 r'confirm|next|available|appointment|doctor|bed|general|private|icu|emergency|slot|time|date)\b', text, re.I):
        return 'en'
    if re.search(r'\b\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?\b', text, re.I):
        return 'en'
    return fallback


SUPPORTED = ('en', 'hi', 'kn', 'hinglish')


def requested_language(text):
    """Recognize only a language-change command, never a booking confirmation."""
    q = ' '.join(text.casefold().strip(' .!?।').split())
    for lang, names in (('en', 'english|ಇಂಗ್ಲಿಷ್|ಇಂಗ್ಲಿಷ್‌ನಲ್ಲಿ|ಅಂಗ್ಲಿಷ್|ಅಂಗ್ಲಿಷ್‌ನಲ್ಲಿ|अंग्रेजी|अंग्रेज़ी'),
                        ('hi', 'hindi|हिंदी|हिन्दी|ಹಿಂದಿ|ಹಿಂದಿಯಲ್ಲಿ'),
                        ('kn', 'kannada|ಕನ್ನಡ|ಕನ್ನಡದಲ್ಲಿ|कन्नड़')):
        if re.fullmatch(r'(?:(?:please )?(?:speak|reply|answer|switch|talk|continue)(?: to| in)? |(?:please )?in )?(?:'+names+r')(?: please| में बोलो| में बताओ| में जवाब दो| में बात करें| ಮಾತನಾಡಿ| ಮಾತಾಡಿ| ಉತ್ತರಿಸಿ)?', q):
            return lang
    return None
