# Hindi & Hinglish Safety Lexicon — Native Speaker Validation Sheet

Please review the phrases in `server/safety/rules.json` and `server/safety/handoff.py` before clinical/pilot use. Mark any missing colloquialisms, regional transliteration spellings, or negation false-positives.

| Category | Severity | Hindi (Devanagari) | Hinglish & Transliteration Variants | Negation Safeguards |
| --- | --- | --- | --- | --- |
| `chest_pain` | `emergency` | सीने में दर्द, छाती में दर्द, दिल में दर्द, सीने में भारीपन, सीने में जकड़न, हार्ट अटैक | `seene mein dard`, `seene me dard`, `sine mein dard`, `sine me dard`, `sheene mein dard`, `chhati mein dard`, `chati mein dard`, `dil mein dard`, `seena bhari lag raha`, `seena jakda hua` | `... nahi hai`, `koi ... nahi`, `bina ...` |
| `breathing_difficulty` | `emergency` | सांस नहीं आ रही, साँस नहीं आ रही, सांस लेने में बहुत दिक्कत, दम घुट रहा, सांस फूल रही, सांस लेने में तकलीफ | `saans nahi aa rahi`, `saans nai aa rahi`, `sans nahi aa rahi`, `saas nahi aa rahi`, `saans nahi le pa raha/rahi`, `saans lene mein dikkat/takleef`, `saans phool rahi`, `dam ghut raha`, `dum ghut raha` | Absence phrases (`saans nahi aa rahi`) are never suppressed by `"nahi"` |
| `severe_bleeding` | `emergency` | खून नहीं रुक रहा, खून बंद नहीं हो रहा, बहुत खून बह रहा, खून की उल्टी, ज्यादा खून निकल रहा | `khoon nahi ruk raha`, `khoon ruk nahi raha`, `khun nahi ruk raha`, `bahut khoon beh raha`, `bahut khoon bah raha`, `khoon beh raha hai`, `khoon ki ulti`, `ulti mein khoon` | `khoon nahi ruk raha` is positive emergency; `khoon nahi beh raha` is suppressed |
| `unconsciousness` | `emergency` | होश में नहीं, होश नहीं है, उठ नहीं रहा, आंख नहीं खोल रहा, बेहोश, बेहोशी, दौरा पड़ गया, मिर्गी का दौरा | `hosh mein nahi`, `hosh me nahi`, `hosh nahi hai`, `uth nahi raha/rahi`, `aankh nahi khol raha`, `behosh`, `behoshi`, `bihosh`, `mirgi ka daura`, `daura pad gaya` | `hosh mein nahi` is positive emergency; `behosh nahi hai` is suppressed |
| `stroke_signs` | `emergency` | बोल नहीं पा रहा, हाथ नहीं उठ रहा, लकवा, मुंह टेढ़ा, चेहरा टेढ़ा, जुबान लड़खड़ा, एक तरफ कमजोरी | `bol nahi pa raha/rahi`, `haath nahi uth raha`, `pair nahi hil raha`, `lakwa`, `lakwa maar gaya`, `muh tedha`, `muh teda`, `chehra tedha`, `ek taraf kamzori`, `ek haath sunn`, `awaaz ladkhada rahi`, `zubaan ladkhada rahi` | Clause-level negation |
| `suicidal_ideation` | `emergency` | जीना नहीं चाहता/चाहती, जिंदा नहीं रहना, मरना चाहता/चाहती, आत्महत्या, खुदकुशी, जान देना चाहता, जिंदगी खत्म | `jeena nahi chahta/chahti`, `jeene ka man nahi`, `zinda nahi rehna`, `marna chahta/chahti`, `jaan dena chahta`, `apni jaan lena`, `khudkushi`, `aatmahatya`, `atmahatya`, `zindagi khatam`, `khud ko chot` | Crisis phrases trigger `emergency_crisis_helpline` (108 / Tele-MANAS 14416) |
| `human_handoff` | `normal` | इंसान से बात, स्टाफ से बात, किसी से बात | `receptionist se baat`, `insaan se baat`, `kisi se baat`, `staff se baat`, `manager se baat`, `operator` | Always available on every turn |

### Reviewer Sign-Off
- Reviewer Name: ____________________
- Date: ____________________
- Notes / Additions: ____________________
