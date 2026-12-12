"""Normalize common Hindi and mixed-language booking phrases."""
import re

WORDS={}
for line in """
blood test|खून की जांच|खून की जाँच|ब्लड टेस्ट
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

def normalize(text,step):
    q=' '.join(text.lower().translate(str.maketrans('०१२३४५६७८९','0123456789','.,!?।')).split())
    if re.search(r'(?:^| )(?:नहीं|नही|nahi|nahin|मत|mat)(?: |$)',q) and step not in ('name','pickup','destination'):
        return 'no' if step else 'do not'
    if step in ('name','pickup','destination') and q not in ('cancel','रद्द','stop','रुको'):
        return re.sub(r'^(?:मेरा नाम|मरीज का नाम|mera naam|mera nam) (.+?)(?: है| hai)?$',r'\1',q)
    q=re.sub(r'(?:कर दो|कर दीजिए|करें|kar do|kar dijiye|करना है|karna hai)$','',q).strip()
    q=re.sub(r'\bdo (din|days)\b','2 days',q)
    for word in sorted(WORDS,key=len,reverse=True):
        if word in q:
            q=re.sub(r'(?<!\S)'+re.escape(word)+r'(?!\S)',WORDS[word],q)
    q=re.sub(r'(morning|evening|afternoon) (\d{1,2}(?::\d\d)?)',lambda m:m[2]+(' am' if m[1]=='morning' else ' pm'),q)
    q=' '.join(w for w in q.split() if w not in 'मुझे है हैं की का के लिए को बजे साल उम्र जी करें mujhe hai hain ki ka ke liye ko baje saal ji'.split())
    if step in ('otp','mobile','age'):
        q=re.sub(r'^(?:मेरा नंबर|मेरा मोबाइल नंबर|ओटीपी|otp|मेरी उम्र) ','',q)
    return q or text

PROMPTS={
'test':('कौन सी जाँच चाहिए? जैसे सीबीसी, ब्लड शुगर, थायराइड, एमआरआई या एक्सरे।','कौन सा test book करना है? जैसे CBC, blood sugar, thyroid, MRI या X-ray.'),
'doctor':('किस डॉक्टर से मिलना है? जैसे डॉक्टर शर्मा।','कौन से doctor का appointment चाहिए?'),
'purpose':('क्या यह तय समय की सवारी है या आपातकाल? यह डेमो असली एम्बुलेंस नहीं भेजता।','Scheduled pickup है या emergency? इस demo से असली ambulance नहीं आएगी।'),
'pickup':('कहाँ से लेना है? काल्पनिक पता बताइए।','Pickup address बताइए।'),
'destination':('कहाँ जाना है?','Destination बताइए।'),
'type':('कौन सा बेड चाहिए? जनरल, प्राइवेट, आईसीयू या इमरजेंसी?','कौन सा bed चाहिए? General, private, ICU या emergency?'),
'arrival':('कब आएँगे? जैसे कल सुबह दस बजे।','Arrival कब है? जैसे कल सुबह दस बजे।'),
'days':('कितने दिनों के लिए? एक से तीस दिन बताइए।','कितने days के लिए?'),
'name':('मरीज़ का पूरा नाम बताइए।','Patient का full name बताइए।'),
'age':('मरीज़ की उम्र बताइए।','Patient की age बताइए।'),
'mobile':('दस अंकों वाला काल्पनिक मोबाइल नंबर बताइए।','दस अंकों का demo mobile number बताइए।'),
'otp':('फ़ोन पैनल में दिख रहा छह अंकों का कोड डालें या बोलें।','Phone panel का छह अंकों वाला OTP बोलें या डालें।'),
'reference':('अपनी बुकिंग का नंबर बताइए।','Booking ID बताइए।'),
'time':('आने का दिन और समय बताइए। जैसे कल सुबह दस बजे।','Date और time बताइए। जैसे कल सुबह दस बजे।')
}

def translate(r,lang):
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
    if text.startswith("You're speaking with "):
        return say('आप '+text.split(' with ')[1].split('. How')[0].replace(' in ', ', ')+' से बात कर रहे हैं। मैं आपकी कैसे मदद करूँ?')
    if step in PROMPTS:
        prompt=PROMPTS[step][mixed]
        if step=='mobile' and 'used for' in text:prompt='बुकिंग के समय दिया गया मोबाइल नंबर बताइए।'
        if step=='time' and 'Say yes' in text:
            info=text.split(' is ',1)[-1].split('. Say')[0]
            label=text.split('Next opening with ')[-1].split(' is ')[0] if 'Next opening with' in text else ''
            prompt=(f'{label} का next slot {info} है।' if mixed else f'{label} के लिए अगला समय {info} है।')+' हाँ कहें या दूसरा समय बताएं।'
        if step=='name' and '. What is' in text:
            prompt=text.split('. What is')[0].replace(' is on hold for ten minutes',' दस मिनट के लिए रोका गया है').replace(' at ', ' · ')+'. '+prompt
        if step=='arrival' and 'rupees' in text:
            prompt=text.split('rupees')[0].replace(' costs ',' ')+'रुपये प्रति दिन। '+prompt
        if 'full for that period' in text:prompt='पूरे समय के लिए बेड खाली नहीं है। दूसरा प्रकार चुनें। '+prompt
        elif 'full' in text and 'beds are full' in text:prompt='इस समय कोई बेड उपलब्ध नहीं है। '+prompt
        if text.startswith(('Invalid','Wrong','Number not','Unavailable','Please repeat','Please give a valid')):prompt='कृपया फिर कोशिश करें। '+prompt
        if text.startswith('You can type'):return say('आप जवाब टाइप कर सकते हैं, कोई सवाल पूछ सकते हैं या रद्द बोल सकते हैं।')
        if text.startswith("I didn't catch"):prompt='मुझे समझ नहीं आया। '+prompt
        return say(prompt)
    if step=='confirm':
        summary=text.split(' Say ')[0].replace('Estimated charge','अनुमानित शुल्क').replace('Estimated bed charges','अनुमानित शुल्क').replace('rupees','रुपये').replace('Cancel ','रद्द करें? ').replace('payable at reception','भुगतान रिसेप्शन पर').replace('Staff approval required','स्टाफ की अनुमति ज़रूरी है')
        return say(summary+(' Confirm करें या stop बोलें।' if mixed else ' पुष्टि के लिए हाँ कहें या रुकने के लिए रद्द कहें।'))
    if r.get('booking'):
        for a,b in [('confirmed','पक्की हुई'),('rescheduled','का समय बदला गया'),('cancelled','रद्द हुई'),('reserved','आरक्षित है'),('Pay at reception','रिसेप्शन पर भुगतान करें'),('Demo only. No vehicle was dispatched.','यह डेमो है। कोई गाड़ी नहीं भेजी गई।'),('requested. Waiting for staff approval.','के लिए अनुरोध दर्ज है। स्टाफ की अनुमति बाकी है।')]:
            text=text.replace(a,b)
        return say('बुकिंग '+text)
    if text.startswith('No active'):return say('इस नंबर पर कोई सक्रिय बुकिंग नहीं मिली।')
    if 'availability changed' in text:return say('उपलब्धता बदल गई है। कोई बदलाव नहीं हुआ। फिर से शुरू करें।')
    if 'cannot send' in text:return say('यह डेमो एम्बुलेंस नहीं भेज सकता। तुरंत स्थानीय आपातकालीन सेवा से संपर्क करें।')
    if text.startswith(('Stopped','Booking cancelled')):return say('प्रक्रिया रोक दी गई है।')
    for a,b in [('beds are vacant right now','बेड अभी खाली हैं'),('with reservations or holds. Ask about a specific arrival time.','बेड पर बुकिंग या होल्ड है।'),('doctors scheduled','डॉक्टर ड्यूटी पर हैं'),(' nurses.', ' नर्स हैं।'),(' costs ',' का शुल्क '),(' rupees',' रुपये'),('There are ', 'कुल '),(' beds.', ' बेड हैं।'),(' is open ',' खुलने का समय '),('OPD hours are ','ओपीडी का समय '),(' works on ',' उपलब्ध हैं '),('Consultation costs ','परामर्श शुल्क '),('No changes made.','कोई बदलाव नहीं किया गया।')]:
        text=text.replace(a,b)
    return say(text)
